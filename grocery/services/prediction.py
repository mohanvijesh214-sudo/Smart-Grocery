"""Monthly consumption prediction service powered by Pandas.

Weighted 90-day moving average:
- Recent window (0-30 days ago):  weight 0.5
- Middle window (31-60 days ago): weight 0.3
- Older window  (61-90 days ago): weight 0.2

Excludes wasted quantities. Subtracts usable stock projected at month start.
Requires >= 14 days of history; otherwise flags needs_estimate=True.
"""
import calendar
import math
from datetime import date, timedelta
from decimal import Decimal

import pandas as pd
from django.conf import settings
from django.utils import timezone

from grocery.models import HouseholdProfile, Item, Unit, UsageLog, UsageReason
from grocery.services.inventory import round_price, round_qty

COUNTABLE_UNITS = {Unit.PACKET, Unit.PIECE}

WINDOWS = (
    ("recent", 0, 30, 0.5),   # [today - 29 .. today]
    ("middle", 30, 60, 0.3),  # [today - 59 .. today - 30]
    ("older", 60, 90, 0.2),   # [today - 89 .. today - 60]
)


def next_month_str(today: date | None = None) -> str:
    today = today or timezone.localdate()
    year, month = today.year, today.month
    if month == 12:
        return f"{year + 1:04d}-01"
    return f"{year:04d}-{month + 1:02d}"


def parse_month(month_str: str) -> tuple[int, int, date, date, int]:
    """Return (year, month, first_day, last_day, days_in_month)."""
    year, month = (int(p) for p in month_str.split("-"))
    days_in_month = calendar.monthrange(year, month)[1]
    return year, month, date(year, month, 1), date(year, month, days_in_month), days_in_month


def _get_last_unit_price(item: Item) -> Decimal:
    last_batch = item.batches.order_by("-purchase_date", "-id").first()
    if last_batch:
        return last_batch.unit_price
    return Decimal("0.00")


def _compute_usable_stock_at(item: Item, target_start: date, daily_rate: float, today: date) -> Decimal:
    """Stock remaining in batches that will not expire before target_start, minus expected use."""
    batches = item.batches.filter(quantity_remaining__gt=0)
    surviving = Decimal("0.000")
    for b in batches:
        if b.expiry_date is None or b.expiry_date >= target_start:
            surviving += b.quantity_remaining

    days_until = max(0, (target_start - today).days)
    expected_before = Decimal(str(round(daily_rate * days_until, 3)))
    return max(Decimal("0.000"), round_qty(surviving - expected_before))


def _round_suggested(qty: float, unit: str) -> Decimal:
    if qty <= 0:
        return Decimal("0.000")
    if unit in COUNTABLE_UNITS:
        return Decimal(str(math.ceil(qty))).quantize(Decimal("0.001"))
    if unit in {Unit.G, Unit.ML}:
        return Decimal(str(math.ceil(qty / 50.0) * 50)).quantize(Decimal("0.001"))
    # kg / litre rounded up to nearest 0.1
    return Decimal(str(round(math.ceil(qty * 10) / 10.0, 3))).quantize(Decimal("0.001"))


def predict_item_monthly_need(
    item: Item,
    target_month: str | None = None,
    today: date | None = None,
    safety_buffer_pct: float | None = None,
) -> dict:
    """Compute weighted monthly prediction for one item."""
    today = today or timezone.localdate()
    target_month = target_month or next_month_str(today)
    _, _, month_start, _, days_in_month = parse_month(target_month)

    min_days = getattr(settings, "PREDICTION_MIN_DAYS", 14)
    history_days = getattr(settings, "PREDICTION_HISTORY_DAYS", 90)
    cutoff = today - timedelta(days=history_days - 1)

    if safety_buffer_pct is None:
        profile = HouseholdProfile.objects.filter(user=item.user).first()
        if profile:
            safety_buffer_pct = float(profile.safety_buffer_percent)
        else:
            safety_buffer_pct = float(getattr(settings, "PREDICTION_SAFETY_BUFFER", 0.10)) * 100.0

    # Strictly exclude wasted logs from demand prediction
    rows = list(
        UsageLog.objects.filter(
            item=item,
            reason=UsageReason.CONSUMED,
            date__gte=cutoff,
            date__lte=today,
        ).values("date", "quantity_used")
    )

    last_unit_price = _get_last_unit_price(item)

    if not rows:
        usable = _compute_usable_stock_at(item, month_start, 0.0, today)
        if item.manual_monthly_estimate is not None and item.manual_monthly_estimate > 0:
            est = float(item.manual_monthly_estimate)
            req = _round_suggested(max(0.0, est - float(usable)), item.unit)
            return {
                "item": item,
                "target_month": target_month,
                "has_enough_history": False,
                "needs_estimate": False,
                "observation_days": 0,
                "weighted_daily_rate": round(est / days_in_month, 4),
                "predicted_monthly_use": round_qty(est),
                "safety_buffer": Decimal("0.000"),
                "usable_stock": usable,
                "required_quantity": req,
                "expected_price": round_price(req * last_unit_price),
                "last_unit_price": last_unit_price,
                "explanation": "Using your manual monthly estimate (no consumption history yet).",
            }
        return {
            "item": item,
            "target_month": target_month,
            "has_enough_history": False,
            "needs_estimate": True,
            "observation_days": 0,
            "weighted_daily_rate": 0.0,
            "predicted_monthly_use": Decimal("0.000"),
            "safety_buffer": Decimal("0.000"),
            "usable_stock": usable,
            "required_quantity": Decimal("0.000"),
            "expected_price": Decimal("0.00"),
            "last_unit_price": last_unit_price,
            "explanation": "Not enough history yet (0 days). Enter a manual monthly estimate.",
        }

    # Build Pandas DataFrame of consumed quantities
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"]).dt.date
    df["quantity_used"] = df["quantity_used"].astype(float)
    df["days_ago"] = df["date"].apply(lambda d: (today - d).days)

    first_date = df["date"].min()
    observation_days = min(history_days, (today - first_date).days + 1)

    if observation_days < min_days:
        usable = _compute_usable_stock_at(item, month_start, 0.0, today)
        if item.manual_monthly_estimate is not None and item.manual_monthly_estimate > 0:
            est = float(item.manual_monthly_estimate)
            req = _round_suggested(max(0.0, est - float(usable)), item.unit)
            return {
                "item": item,
                "target_month": target_month,
                "has_enough_history": False,
                "needs_estimate": False,
                "observation_days": observation_days,
                "weighted_daily_rate": round(est / days_in_month, 4),
                "predicted_monthly_use": round_qty(est),
                "safety_buffer": Decimal("0.000"),
                "usable_stock": usable,
                "required_quantity": req,
                "expected_price": round_price(req * last_unit_price),
                "last_unit_price": last_unit_price,
                "explanation": (
                    f"Only {observation_days} days of history; using your manual estimate."
                ),
            }
        return {
            "item": item,
            "target_month": target_month,
            "has_enough_history": False,
            "needs_estimate": True,
            "observation_days": observation_days,
            "weighted_daily_rate": 0.0,
            "predicted_monthly_use": Decimal("0.000"),
            "safety_buffer": Decimal("0.000"),
            "usable_stock": usable,
            "required_quantity": Decimal("0.000"),
            "expected_price": Decimal("0.00"),
            "last_unit_price": last_unit_price,
            "explanation": (
                f"Only {observation_days} days of history (need {min_days}). "
                "Please enter a manual monthly estimate."
            ),
        }

    # Weighted moving average over observed windows
    weighted_sum = 0.0
    weight_total = 0.0
    window_breakdown = []
    for name, start_ago, end_ago, weight in WINDOWS:
        if observation_days <= start_ago:
            continue
        observed_in_window = min(end_ago, observation_days) - start_ago
        if observed_in_window <= 0:
            continue
        slice_df = df[(df["days_ago"] >= start_ago) & (df["days_ago"] < end_ago)]
        window_total = float(slice_df["quantity_used"].sum())
        daily_rate = window_total / observed_in_window
        weighted_sum += weight * daily_rate
        weight_total += weight
        window_breakdown.append((name, round(daily_rate, 3)))

    weighted_daily_rate = (weighted_sum / weight_total) if weight_total > 0 else 0.0
    predicted_monthly_use = weighted_daily_rate * days_in_month
    safety_buffer = predicted_monthly_use * (safety_buffer_pct / 100.0)
    usable_stock = _compute_usable_stock_at(item, month_start, weighted_daily_rate, today)

    raw_required = max(0.0, predicted_monthly_use + safety_buffer - float(usable_stock))
    required_qty = _round_suggested(raw_required, item.unit)
    expected_price = round_price(required_qty * last_unit_price)

    return {
        "item": item,
        "target_month": target_month,
        "has_enough_history": True,
        "needs_estimate": False,
        "observation_days": observation_days,
        "weighted_daily_rate": round(weighted_daily_rate, 4),
        "predicted_monthly_use": round_qty(predicted_monthly_use),
        "safety_buffer": round_qty(safety_buffer),
        "usable_stock": usable_stock,
        "required_quantity": required_qty,
        "expected_price": expected_price,
        "last_unit_price": last_unit_price,
        "windows": window_breakdown,
        "explanation": (
            f"Based on {observation_days} days of usage "
            f"(~{weighted_daily_rate:.2f} {item.unit}/day, "
            f"+{safety_buffer_pct:.0f}% buffer)."
        ),
    }


def predict_all_items(user, target_month: str | None = None, today: date | None = None) -> list[dict]:
    """Generate predictions for all active items in a household."""
    today = today or timezone.localdate()
    target_month = target_month or next_month_str(today)
    items = (
        Item.objects.filter(user=user, is_archived=False)
        .prefetch_related("batches")
        .order_by("name")
    )
    return [predict_item_monthly_need(item, target_month=target_month, today=today) for item in items]
