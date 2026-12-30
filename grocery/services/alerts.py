"""Alert generation, deduplication, expiry grouping, and email dispatch service."""
from datetime import date, timedelta
from decimal import Decimal

from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from grocery.models import (
    Batch,
    Budget,
    HouseholdProfile,
    Item,
    Notification,
    NotificationSeverity,
    NotificationType,
)
from grocery.services.expenses import get_monthly_spend
from grocery.services.usage import needs_checkin_reminder


def _create_or_keep_alert(
    *,
    user,
    dedupe_key: str,
    alert_type: str,
    severity: str,
    title: str,
    message: str,
    item: Item | None = None,
    batch: Batch | None = None,
    active_keys: set[str],
    newly_created: list[Notification],
) -> None:
    """Create an alert only if no active (unresolved) alert exists for dedupe_key."""
    active_keys.add(dedupe_key)
    existing = Notification.objects.filter(
        user=user,
        dedupe_key=dedupe_key,
        resolved=False,
    ).first()
    if existing:
        # Update wording silently if needed without duplicating
        return
    notif = Notification.objects.create(
        user=user,
        type=alert_type,
        severity=severity,
        item=item,
        batch=batch,
        dedupe_key=dedupe_key,
        title=title,
        message=message,
    )
    newly_created.append(notif)


@transaction.atomic
def refresh_alerts_for_user(
    user,
    today: date | None = None,
    send_emails: bool = False,
) -> dict:
    """Evaluate expiry (7/3/1d + expired), low stock, budget, and check-in alerts.

    Safe and idempotent to run multiple times per day. Resolves alerts whose
    underlying condition has cleared.
    """
    today = today or timezone.localdate()
    active_keys: set[str] = set()
    newly_created: list[Notification] = []

    # 1. Expiry alerts for batches with stock > 0 and expiry_date set
    soon_cutoff = today + timedelta(days=7)
    batches = (
        Batch.objects.filter(
            user=user,
            quantity_remaining__gt=0,
            expiry_date__isnull=False,
            expiry_date__lte=soon_cutoff,
            item__is_archived=False,
        )
        .select_related("item")
        .order_by("expiry_date")
    )

    for b in batches:
        days_left = (b.expiry_date - today).days
        qty_text = f"{b.quantity_remaining.normalize()} {b.item.unit}"
        if days_left < 0:
            alert_type = NotificationType.EXPIRED
            severity = NotificationSeverity.URGENT
            dedupe_key = f"batch:{b.id}:expired"
            title = f"{b.item.name} expired"
            message = f"{qty_text} expired {abs(days_left)} day(s) ago. Mark as used or wasted."
        elif days_left <= 1:
            alert_type = NotificationType.EXPIRY_1D
            severity = NotificationSeverity.URGENT
            when = "today" if days_left == 0 else "tomorrow"
            dedupe_key = f"batch:{b.id}:expiry_1d"
            title = f"{b.item.name} expires {when}"
            message = f"{qty_text} remaining. Use soon to avoid food waste."
        elif days_left <= 3:
            alert_type = NotificationType.EXPIRY_3D
            severity = NotificationSeverity.WARNING
            dedupe_key = f"batch:{b.id}:expiry_3d"
            title = f"{b.item.name} expires in {days_left} days"
            message = f"{qty_text} remaining (best before {b.expiry_date.strftime('%d %b')})."
        else:
            alert_type = NotificationType.EXPIRY_7D
            severity = NotificationSeverity.WARNING
            dedupe_key = f"batch:{b.id}:expiry_7d"
            title = f"{b.item.name} expires in {days_left} days"
            message = f"{qty_text} remaining (best before {b.expiry_date.strftime('%d %b')})."

        _create_or_keep_alert(
            user=user,
            dedupe_key=dedupe_key,
            alert_type=alert_type,
            severity=severity,
            title=title,
            message=message,
            item=b.item,
            batch=b,
            active_keys=active_keys,
            newly_created=newly_created,
        )

    # 2. Low-stock alerts
    items = Item.objects.filter(user=user, is_archived=False, low_stock_threshold__gt=0).prefetch_related("batches")
    for item in items:
        usable = sum(
            (
                b.quantity_remaining
                for b in item.batches.all()
                if b.quantity_remaining > 0 and (b.expiry_date is None or b.expiry_date >= today)
            ),
            Decimal("0.000"),
        )
        if usable < item.low_stock_threshold:
            _create_or_keep_alert(
                user=user,
                dedupe_key=f"item:{item.id}:low_stock",
                alert_type=NotificationType.LOW_STOCK,
                severity=NotificationSeverity.WARNING,
                title=f"{item.name} is running low",
                message=(
                    f"Only {usable.normalize()} {item.unit} left "
                    f"(minimum: {item.low_stock_threshold.normalize()} {item.unit})."
                ),
                item=item,
                active_keys=active_keys,
                newly_created=newly_created,
            )

    # 3. Budget alerts (80% and 100%)
    month = today.strftime("%Y-%m")
    budget = Budget.objects.filter(user=user, month=month).first()
    if budget and budget.amount > 0:
        spent = get_monthly_spend(user, month)
        pct = (spent / budget.amount) * 100
        if pct >= 100:
            _create_or_keep_alert(
                user=user,
                dedupe_key=f"budget:{month}:100",
                alert_type=NotificationType.BUDGET_100,
                severity=NotificationSeverity.URGENT,
                title=f"{today.strftime('%B')} budget exceeded",
                message=f"Spent ₹{spent:,.0f} of ₹{budget.amount:,.0f} ({pct:.0f}% used).",
                active_keys=active_keys,
                newly_created=newly_created,
            )
        elif pct >= 80:
            _create_or_keep_alert(
                user=user,
                dedupe_key=f"budget:{month}:80",
                alert_type=NotificationType.BUDGET_80,
                severity=NotificationSeverity.WARNING,
                title=f"{today.strftime('%B')} budget at {pct:.0f}%",
                message=f"Spent ₹{spent:,.0f} of ₹{budget.amount:,.0f}. Plan purchases carefully.",
                active_keys=active_keys,
                newly_created=newly_created,
            )

    # 4. 3-day check-in reminder
    should_remind, days_since = needs_checkin_reminder(user, today=today)
    if should_remind:
        msg = (
            "Log your grocery usage to keep predictions accurate."
            if days_since is None
            else f"It has been {days_since} days since your last check-in."
        )
        _create_or_keep_alert(
            user=user,
            dedupe_key=f"checkin:{today.strftime('%Y-%W')}",
            alert_type=NotificationType.CHECKIN_REMINDER,
            severity=NotificationSeverity.INFO,
            title="Time for a quick check-in",
            message=msg,
            active_keys=active_keys,
            newly_created=newly_created,
        )

    # 5. Auto-resolve alerts whose condition no longer holds
    resolved_count = (
        Notification.objects.filter(user=user, resolved=False)
        .exclude(dedupe_key__in=active_keys)
        .update(resolved=True)
    )

    # 6. Dispatch email alerts if enabled
    emails_sent = 0
    if send_emails and newly_created and user.email:
        profile = HouseholdProfile.objects.filter(user=user).first()
        if not profile or profile.email_alerts_enabled:
            emailable = [
                n for n in newly_created if n.type in {
                    NotificationType.EXPIRED,
                    NotificationType.EXPIRY_1D,
                    NotificationType.EXPIRY_3D,
                    NotificationType.EXPIRY_7D,
                    NotificationType.BUDGET_100,
                }
            ]
            if emailable:
                lines = [f"- {n.title}: {n.message}" for n in emailable]
                send_mail(
                    subject=f"Smart Grocery: {len(emailable)} kitchen alert(s)",
                    message="Here is what needs attention in your kitchen:\n\n" + "\n".join(lines),
                    from_email=None,
                    recipient_list=[user.email],
                    fail_silently=True,
                )
                Notification.objects.filter(id__in=[n.id for n in emailable]).update(email_sent=True)
                emails_sent = len(emailable)

    return {
        "created": len(newly_created),
        "resolved": resolved_count,
        "emails_sent": emails_sent,
        "active_total": len(active_keys),
    }


def get_grouped_expiry_batches(user, today: date | None = None) -> dict:
    """Group remaining dated batches into Expired, Within 3 Days, Within 7 Days, and Later."""
    today = today or timezone.localdate()
    d3 = today + timedelta(days=3)
    d7 = today + timedelta(days=7)

    batches = (
        Batch.objects.filter(
            user=user,
            quantity_remaining__gt=0,
            expiry_date__isnull=False,
            item__is_archived=False,
        )
        .select_related("item")
        .order_by("expiry_date", "item__name")
    )

    groups = {
        "expired": [],
        "within_3_days": [],
        "within_7_days": [],
        "later": [],
    }
    for b in batches:
        days_left = (b.expiry_date - today).days
        entry = {"batch": b, "days_left": days_left}
        if days_left < 0:
            groups["expired"].append(entry)
        elif b.expiry_date <= d3:
            groups["within_3_days"].append(entry)
        elif b.expiry_date <= d7:
            groups["within_7_days"].append(entry)
        else:
            groups["later"].append(entry)

    return {
        **groups,
        "urgent_count": len(groups["expired"]) + len(groups["within_3_days"]),
        "total_alert_count": (
            len(groups["expired"]) + len(groups["within_3_days"]) + len(groups["within_7_days"])
        ),
    }
