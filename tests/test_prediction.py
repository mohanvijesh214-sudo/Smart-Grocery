"""Tests for Pandas weighted prediction, waste exclusion, and manual estimate fallback."""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from grocery.models import Batch, Category, Item, Unit, UsageLog, UsageReason
from grocery.services.prediction import predict_item_monthly_need


@pytest.mark.django_db
def test_prediction_flags_needs_estimate_when_under_14_days(household_user):
    today = date(2026, 12, 27)
    dal = Item.objects.create(
        user=household_user, name="Toor Dal", category=Category.PULSES, unit=Unit.KG
    )
    # Only 10 days of history
    UsageLog.objects.create(
        user=household_user, item=dal, quantity_used=Decimal("1.000"), date=today - timedelta(days=9)
    )
    pred = predict_item_monthly_need(dal, target_month="2027-01", today=today)
    assert pred["needs_estimate"] is True
    assert pred["has_enough_history"] is False


@pytest.mark.django_db
def test_prediction_uses_weighted_windows_and_excludes_waste(household_user):
    today = date(2026, 12, 27)
    rice = Item.objects.create(
        user=household_user, name="Rice", category=Category.GRAINS, unit=Unit.KG
    )
    # Window 0-29 (30d): total 9.0 kg => 0.30 kg/day (weight 0.5)
    UsageLog.objects.create(
        user=household_user, item=rice, quantity_used=Decimal("9.000"), date=today - timedelta(days=5), reason=UsageReason.CONSUMED
    )
    # Huge WASTED entry must be ignored!
    UsageLog.objects.create(
        user=household_user, item=rice, quantity_used=Decimal("50.000"), date=today - timedelta(days=2), reason=UsageReason.WASTED
    )
    # Window 30-59 (30d): total 7.5 kg => 0.25 kg/day (weight 0.3)
    UsageLog.objects.create(
        user=household_user, item=rice, quantity_used=Decimal("7.500"), date=today - timedelta(days=40), reason=UsageReason.CONSUMED
    )
    # Window 60-89 (30d): total 6.0 kg => 0.20 kg/day (weight 0.2)
    UsageLog.objects.create(
        user=household_user, item=rice, quantity_used=Decimal("6.000"), date=today - timedelta(days=89), reason=UsageReason.CONSUMED
    )
    # Weighted daily rate = 0.5*0.30 + 0.3*0.25 + 0.2*0.20 = 0.265 kg/day
    # Jan has 31 days => 8.215 kg. With 0% buffer and 2 kg stock surviving past Jan 1:
    Batch.objects.create(
        user=household_user,
        item=rice,
        quantity_bought=Decimal("5.000"),
        quantity_remaining=Decimal("3.325"),  # minus 5 days * 0.265 = 1.325 => 2.000 usable at Jan 1
        price=Decimal("300.00"),
        purchase_date=today - timedelta(days=1),
        expiry_date=date(2027, 6, 1),
    )

    pred = predict_item_monthly_need(rice, target_month="2027-01", today=today, safety_buffer_pct=0.0)
    assert pred["has_enough_history"] is True
    assert abs(pred["weighted_daily_rate"] - 0.265) < 0.001
    assert pred["required_quantity"] == Decimal("6.300")


@pytest.mark.django_db
def test_prediction_zero_when_stock_exceeds_demand(household_user):
    today = date(2026, 12, 27)
    sugar = Item.objects.create(
        user=household_user, name="Sugar", category=Category.OTHER, unit=Unit.KG
    )
    UsageLog.objects.create(
        user=household_user, item=sugar, quantity_used=Decimal("1.000"), date=today - timedelta(days=20)
    )
    Batch.objects.create(
        user=household_user,
        item=sugar,
        quantity_bought=Decimal("25.000"),
        quantity_remaining=Decimal("25.000"),
        price=Decimal("1000.00"),
        purchase_date=today,
        expiry_date=None,
    )
    pred = predict_item_monthly_need(sugar, target_month="2027-01", today=today)
    assert pred["required_quantity"] == Decimal("0.000")
