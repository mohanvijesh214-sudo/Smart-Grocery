"""Usage tracking service with atomic FEFO deduction and exact undo."""
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from grocery.models import Batch, Item, UsageLog, UsageReason
from grocery.services.inventory import convert_quantity, round_qty


class InsufficientStockError(ValidationError):
    """Raised when requested usage exceeds available usable stock."""


@transaction.atomic
def log_usage(
    user,
    item: Item,
    quantity: Decimal | float | int | str,
    unit: str | None = None,
    usage_date: date | None = None,
    reason: str = UsageReason.CONSUMED,
    note: str = "",
    trigger_alerts: bool = True,
) -> UsageLog:
    """Deduct stock using FEFO (earliest-expiring non-expired batch first).

    Expired batches are intentionally skipped during normal check-in and must
    be explicitly marked as Used or Wasted on the Expiry Alerts screen.
    """
    if item.user_id != user.id:
        raise ValidationError("Item not found.")

    today = timezone.localdate()
    usage_date = usage_date or today
    if usage_date > today:
        raise ValidationError("Usage date cannot be in the future.")

    if reason not in {UsageReason.CONSUMED, UsageReason.WASTED}:
        raise ValidationError("Reason must be either 'consumed' or 'wasted'.")

    raw_qty = Decimal(str(quantity))
    if raw_qty <= 0:
        raise ValidationError("Quantity used must be greater than zero.")

    needed = convert_quantity(raw_qty, unit or item.unit, item.unit)

    # Lock non-expired batches with stock in FEFO order (no-expiry last, oldest purchase first)
    batches = list(
        Batch.objects.select_for_update()
        .filter(user=user, item=item, quantity_remaining__gt=0)
        .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
        .order_by(F("expiry_date").asc(nulls_last=True), "purchase_date", "id")
    )

    available = sum((b.quantity_remaining for b in batches), Decimal("0.000"))
    if needed > available:
        raise InsufficientStockError(
            f"Not enough usable stock for {item.name}. "
            f"Available: {available.normalize()} {item.unit}."
        )

    remaining_to_take = needed
    deductions: list[dict] = []
    for batch in batches:
        if remaining_to_take <= 0:
            break
        take = min(batch.quantity_remaining, remaining_to_take)
        batch.quantity_remaining = round_qty(batch.quantity_remaining - take)
        batch.save(update_fields=["quantity_remaining"])
        deductions.append({"batch_id": batch.id, "quantity": str(round_qty(take))})
        remaining_to_take = round_qty(remaining_to_take - take)

    log = UsageLog.objects.create(
        user=user,
        item=item,
        quantity_used=needed,
        date=usage_date,
        reason=reason,
        note=(note or "").strip(),
        deductions=deductions,
    )

    if trigger_alerts:
        from grocery.services.alerts import refresh_alerts_for_user

        refresh_alerts_for_user(user, today=today)

    return log


@transaction.atomic
def resolve_batch_usage(
    user,
    batch: Batch,
    reason: str = UsageReason.CONSUMED,
    quantity: Decimal | float | int | str | None = None,
    usage_date: date | None = None,
    note: str = "",
) -> UsageLog:
    """Explicitly mark a specific (including expired) batch as used or wasted."""
    if batch.user_id != user.id:
        raise ValidationError("Batch not found.")

    batch = Batch.objects.select_for_update().get(pk=batch.pk, user=user)
    if batch.quantity_remaining <= 0:
        raise ValidationError("This batch has no remaining stock.")

    if reason not in {UsageReason.CONSUMED, UsageReason.WASTED}:
        raise ValidationError("Invalid reason.")

    take = batch.quantity_remaining if quantity is None else round_qty(quantity)
    if take <= 0:
        raise ValidationError("Quantity must be greater than zero.")
    if take > batch.quantity_remaining:
        raise InsufficientStockError(
            f"Only {batch.quantity_remaining.normalize()} {batch.item.unit} remaining in this batch."
        )

    batch.quantity_remaining = round_qty(batch.quantity_remaining - take)
    batch.save(update_fields=["quantity_remaining"])

    today = timezone.localdate()
    log = UsageLog.objects.create(
        user=user,
        item=batch.item,
        quantity_used=take,
        date=usage_date or today,
        reason=reason,
        note=note or f"Resolved expiry batch #{batch.id}",
        deductions=[{"batch_id": batch.id, "quantity": str(take)}],
    )

    from grocery.services.alerts import refresh_alerts_for_user

    refresh_alerts_for_user(user, today=today)
    return log


@transaction.atomic
def undo_usage_log(user, log: UsageLog) -> None:
    """Restore exact batch quantities deducted by a UsageLog and delete it."""
    if log.user_id != user.id:
        raise ValidationError("Usage entry not found.")

    for entry in log.deductions or []:
        batch_id = entry.get("batch_id")
        qty = round_qty(entry.get("quantity", "0"))
        if not batch_id or qty <= 0:
            continue
        batch = Batch.objects.select_for_update().filter(pk=batch_id, user=user).first()
        if batch:
            restored = min(batch.quantity_bought, round_qty(batch.quantity_remaining + qty))
            batch.quantity_remaining = restored
            batch.save(update_fields=["quantity_remaining"])

    log.delete()

    from grocery.services.alerts import refresh_alerts_for_user

    refresh_alerts_for_user(user)


def needs_checkin_reminder(user, today: date | None = None) -> tuple[bool, int | None]:
    """Return (should_remind, days_since_last_checkin)."""
    today = today or timezone.localdate()
    if not Item.objects.filter(user=user, is_archived=False).exists():
        return False, None

    last_log = (
        UsageLog.objects.filter(user=user)
        .order_by("-date", "-created_at")
        .first()
    )
    if not last_log:
        return True, None

    days_since = (today - last_log.date).days
    threshold = getattr(settings, "CHECKIN_REMINDER_DAYS", 3)
    return days_since >= threshold, days_since


def get_weekly_consumption_series(user, today: date | None = None) -> dict:
    """Daily consumed vs wasted totals over the last 7 days for Chart.js."""
    today = today or timezone.localdate()
    start = today - timedelta(days=6)
    days = [start + timedelta(days=i) for i in range(7)]

    rows = (
        UsageLog.objects.filter(user=user, date__gte=start, date__lte=today)
        .values("date", "reason")
        .annotate(total=Sum("quantity_used"))
    )
    consumed_map: dict[date, float] = {}
    wasted_map: dict[date, float] = {}
    for row in rows:
        if row["reason"] == UsageReason.CONSUMED:
            consumed_map[row["date"]] = float(row["total"] or 0)
        else:
            wasted_map[row["date"]] = float(row["total"] or 0)

    labels = [d.strftime("%a") for d in days]
    consumed = [round(consumed_map.get(d, 0.0), 2) for d in days]
    wasted = [round(wasted_map.get(d, 0.0), 2) for d in days]

    total_consumed = sum(consumed)
    total_wasted = sum(wasted)
    efficiency_pct = (
        round((total_consumed / (total_consumed + total_wasted)) * 100)
        if (total_consumed + total_wasted) > 0
        else 100
    )

    return {
        "labels": labels,
        "consumed": consumed,
        "wasted": wasted,
        "total_consumed": round(total_consumed, 2),
        "total_wasted": round(total_wasted, 2),
        "efficiency_pct": efficiency_pct,
    }


def get_usage_trend_series(user, item_id: int | None = None, days: int = 30, today: date | None = None) -> dict:
    """Consumption trend over the last N days for Usage History chart."""
    today = today or timezone.localdate()
    start = today - timedelta(days=days - 1)
    qs = UsageLog.objects.filter(user=user, date__gte=start, date__lte=today)
    if item_id:
        qs = qs.filter(item_id=item_id)

    rows = qs.values("date", "reason").annotate(total=Sum("quantity_used"))
    consumed_map: dict[date, float] = {}
    wasted_map: dict[date, float] = {}
    for row in rows:
        if row["reason"] == UsageReason.CONSUMED:
            consumed_map[row["date"]] = float(row["total"] or 0)
        else:
            wasted_map[row["date"]] = float(row["total"] or 0)

    all_days = [start + timedelta(days=i) for i in range(days)]
    return {
        "labels": [d.strftime("%d %b") for d in all_days],
        "consumed": [round(consumed_map.get(d, 0.0), 2) for d in all_days],
        "wasted": [round(wasted_map.get(d, 0.0), 2) for d in all_days],
    }
