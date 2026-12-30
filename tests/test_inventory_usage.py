"""Tests for unit conversion, batch stock sum, FEFO deduction, negative guard, and undo."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from grocery.models import Category, Item, Unit, UsageReason
from grocery.services.inventory import (
    add_purchase_batch,
    convert_quantity,
    get_item_stock_summary,
)
from grocery.services.usage import InsufficientStockError, log_usage, undo_usage_log


def test_unit_conversions_and_incompatible_rejected():
    assert convert_quantity(500, Unit.G, Unit.KG) == Decimal("0.500")
    assert convert_quantity(Decimal("1.25"), Unit.KG, Unit.G) == Decimal("1250.000")
    assert convert_quantity(750, Unit.ML, Unit.LITRE) == Decimal("0.750")
    assert convert_quantity(Decimal("2"), Unit.LITRE, Unit.ML) == Decimal("2000.000")
    assert convert_quantity(3, Unit.PACKET, Unit.PACKET) == Decimal("3.000")
    with pytest.raises(ValidationError):
        convert_quantity(1, Unit.KG, Unit.LITRE)
    with pytest.raises(ValidationError):
        convert_quantity(2, Unit.PACKET, Unit.KG)


@pytest.mark.django_db
def test_multiple_batches_sum_to_total_stock(household_user):
    today = timezone.localdate()
    milk = Item.objects.create(
        user=household_user, name="Milk", category=Category.DAIRY, unit=Unit.LITRE
    )
    add_purchase_batch(household_user, milk, 1, Unit.LITRE, 65, today, today + timedelta(days=2))
    add_purchase_batch(household_user, milk, 500, Unit.ML, 35, today, today + timedelta(days=5))
    summary = get_item_stock_summary(milk, today=today)
    assert summary["total_stock"] == Decimal("1.500")


@pytest.mark.django_db
def test_fefo_deduction_empties_earliest_expiring_batch_first(household_user):
    today = timezone.localdate()
    milk = Item.objects.create(
        user=household_user, name="Milk", category=Category.DAIRY, unit=Unit.LITRE
    )
    b1 = add_purchase_batch(household_user, milk, 1, Unit.LITRE, 65, today, today + timedelta(days=2))
    b2 = add_purchase_batch(household_user, milk, 2, Unit.LITRE, 130, today, today + timedelta(days=5))

    log = log_usage(household_user, milk, 1500, Unit.ML, usage_date=today, reason=UsageReason.CONSUMED)
    b1.refresh_from_db()
    b2.refresh_from_db()
    assert b1.quantity_remaining == Decimal("0.000")
    assert b2.quantity_remaining == Decimal("1.500")

    # Undo restores exact batches
    undo_usage_log(household_user, log)
    b1.refresh_from_db()
    b2.refresh_from_db()
    assert b1.quantity_remaining == Decimal("1.000")
    assert b2.quantity_remaining == Decimal("2.000")


@pytest.mark.django_db
def test_usage_greater_than_stock_refused_and_stock_unchanged(household_user):
    today = timezone.localdate()
    rice = Item.objects.create(
        user=household_user, name="Rice", category=Category.GRAINS, unit=Unit.KG
    )
    b = add_purchase_batch(household_user, rice, 2, Unit.KG, 120, today)
    with pytest.raises(InsufficientStockError):
        log_usage(household_user, rice, 3, Unit.KG, usage_date=today)
    b.refresh_from_db()
    assert b.quantity_remaining == Decimal("2.000")


@pytest.mark.django_db
def test_expired_batch_not_auto_consumed(household_user):
    today = timezone.localdate()
    curd = Item.objects.create(
        user=household_user, name="Curd", category=Category.DAIRY, unit=Unit.G
    )
    add_purchase_batch(
        household_user, curd, 500, Unit.G, 40, today - timedelta(days=10), today - timedelta(days=1)
    )
    with pytest.raises(InsufficientStockError):
        log_usage(household_user, curd, 100, Unit.G, usage_date=today)
