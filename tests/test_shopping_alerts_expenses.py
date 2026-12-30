"""Tests for expiry alerts (7/3/1d), deduplication, shopping list idempotency, and expenses."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core import mail
from django.utils import timezone

from grocery.models import (
    Batch,
    Budget,
    Category,
    Item,
    Notification,
    NotificationType,
    ShoppingListEntry,
    Unit,
)
from grocery.services.alerts import get_grouped_expiry_batches, refresh_alerts_for_user
from grocery.services.expenses import get_expense_report, get_monthly_spend
from grocery.services.inventory import add_purchase_batch
from grocery.services.shopping import (
    AlreadyPurchasedError,
    generate_monthly_shopping_list,
    get_or_create_shopping_list,
    mark_entry_purchased,
)


@pytest.mark.django_db
def test_expiry_alert_created_at_7_3_1_days_and_deduplicated(household_user):
    today = timezone.localdate()
    milk = Item.objects.create(user=household_user, name="Milk", category=Category.DAIRY, unit=Unit.LITRE)
    paneer = Item.objects.create(user=household_user, name="Paneer", category=Category.DAIRY, unit=Unit.G)
    curd = Item.objects.create(user=household_user, name="Curd", category=Category.DAIRY, unit=Unit.G)

    add_purchase_batch(household_user, milk, 1, Unit.LITRE, 66, today, today + timedelta(days=1), trigger_alerts=False)
    add_purchase_batch(household_user, paneer, 200, Unit.G, 110, today, today + timedelta(days=3), trigger_alerts=False)
    add_purchase_batch(household_user, curd, 400, Unit.G, 45, today, today + timedelta(days=7), trigger_alerts=False)

    mail.outbox.clear()
    res1 = refresh_alerts_for_user(household_user, today=today, send_emails=True)
    assert res1["created"] >= 3
    assert len(mail.outbox) == 1
    assert Notification.objects.filter(user=household_user, type=NotificationType.EXPIRY_1D).count() == 1
    assert Notification.objects.filter(user=household_user, type=NotificationType.EXPIRY_3D).count() == 1
    assert Notification.objects.filter(user=household_user, type=NotificationType.EXPIRY_7D).count() == 1

    # Running a second time must NOT duplicate notifications
    count_before = Notification.objects.filter(user=household_user, resolved=False).count()
    res2 = refresh_alerts_for_user(household_user, today=today, send_emails=True)
    assert res2["created"] == 0
    assert Notification.objects.filter(user=household_user, resolved=False).count() == count_before

    groups = get_grouped_expiry_batches(household_user, today=today)
    assert len(groups["within_3_days"]) == 2
    assert len(groups["within_7_days"]) == 1


@pytest.mark.django_db
def test_mark_entry_purchased_is_idempotent_and_preserves_manual_entries(household_user):
    today = timezone.localdate()
    month = today.strftime("%Y-%m")
    sl = get_or_create_shopping_list(household_user, month)
    manual = ShoppingListEntry.objects.create(
        shopping_list=sl,
        name="Sea Salt",
        category=Category.OILS_SPICES,
        quantity=Decimal("1.000"),
        unit=Unit.KG,
        expected_price=Decimal("40.00"),
        is_manual=True,
    )

    # Regenerating list must preserve manual entry
    generate_monthly_shopping_list(household_user, month, today=today)
    assert ShoppingListEntry.objects.filter(pk=manual.pk).exists()

    # Purchasing creates exactly one batch
    batch = mark_entry_purchased(household_user, manual, actual_price=Decimal("45.00"))
    assert Batch.objects.filter(user=household_user).count() == 1
    assert batch.price == Decimal("45.00")

    # Marking purchased a second time is rejected and creates no duplicate batch
    with pytest.raises(AlreadyPurchasedError):
        mark_entry_purchased(household_user, manual, actual_price=Decimal("45.00"))
    assert Batch.objects.filter(user=household_user).count() == 1


@pytest.mark.django_db
def test_budget_totals_and_80_100_percent_warnings(household_user):
    today = timezone.localdate()
    month = today.strftime("%Y-%m")
    Budget.objects.create(user=household_user, month=month, amount=Decimal("1000.00"))
    oil = Item.objects.create(user=household_user, name="Oil", category=Category.OILS_SPICES, unit=Unit.LITRE)

    add_purchase_batch(household_user, oil, 1, Unit.LITRE, Decimal("800.00"), today)
    assert get_monthly_spend(household_user, month) == Decimal("800.00")
    report = get_expense_report(household_user, month=month, today=today)
    assert report["alert_level"] == "warning_80"
    assert report["remaining"] == Decimal("200.00")
    assert Notification.objects.filter(user=household_user, type=NotificationType.BUDGET_80, resolved=False).exists()

    add_purchase_batch(household_user, oil, 1, Unit.LITRE, Decimal("250.00"), today)
    report2 = get_expense_report(household_user, month=month, today=today)
    assert report2["alert_level"] == "exceeded_100"
    assert report2["spent"] == Decimal("1050.00")
    assert Notification.objects.filter(user=household_user, type=NotificationType.BUDGET_100, resolved=False).exists()
