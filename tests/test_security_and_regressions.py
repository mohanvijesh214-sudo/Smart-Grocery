"""Regression tests for security audit and QA bugfixes."""
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from grocery.forms import BudgetForm, HouseholdSettingsForm, ItemForm
from grocery.models import (
    Batch,
    Category,
    HouseholdProfile,
    Item,
    ShoppingList,
    ShoppingListEntry,
    Unit,
)


@pytest.mark.django_db
def test_open_redirect_blocked_on_login(client, household_user):
    cache.clear()
    res = client.post(
        "/login/?next=https://evil.example/phish",
        {
            "action": "login",
            "email": household_user.email,
            "password": "Password@123",
        },
    )
    assert res.status_code == 302
    assert res["Location"] == reverse("dashboard")


@pytest.mark.django_db
def test_open_redirect_blocked_on_post_next(client, household_user):
    client.force_login(household_user)
    res = client.post(reverse("refresh_alerts"), {"next": "https://evil.example"})
    assert res.status_code == 302
    assert res["Location"] == reverse("dashboard")


@pytest.mark.django_db
def test_login_rate_limiting_blocks_after_5_failures(client):
    cache.clear()
    for _ in range(5):
        r = client.post(
            reverse("login"),
            {"action": "login", "email": "brute@example.com", "password": "wrongpassword"},
        )
        assert r.status_code == 200
    blocked = client.post(
        reverse("login"),
        {"action": "login", "email": "brute@example.com", "password": "wrongpassword"},
    )
    assert blocked.status_code == 429
    assert "Too many failed sign-in attempts" in blocked.content.decode()


@pytest.mark.django_db
def test_security_headers_and_health_and_accounts_login_redirect(client, household_user):
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    acc_login = client.get("/accounts/login/")
    assert acc_login.status_code == 302
    assert acc_login["Location"] == reverse("login")

    client.force_login(household_user)
    resp = client.get(reverse("dashboard"))
    assert resp.status_code == 200
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("Referrer-Policy") == "same-origin"
    assert "camera=(self)" in resp.headers.get("Permissions-Policy", "")
    assert "microphone=(self)" in resp.headers.get("Permissions-Policy", "")
    assert "object-src 'none'" in resp.headers.get("Content-Security-Policy", "")
    assert "weekly-chart-data" in resp.content.decode()


@pytest.mark.django_db
def test_resolve_batch_handles_invalid_nan_inf_quantities_without_500(client, household_user):
    client.force_login(household_user)
    today = timezone.localdate()
    item = Item.objects.create(user=household_user, name="Milk", category=Category.DAIRY, unit=Unit.LITRE)
    batch = Batch.objects.create(
        user=household_user,
        item=item,
        quantity_bought=Decimal("2.000"),
        quantity_remaining=Decimal("2.000"),
        price=Decimal("120.00"),
        purchase_date=today,
    )
    for bad in ["abc", "NaN", "Infinity", "-3"]:
        res = client.post(
            reverse("resolve_batch", args=[batch.pk]),
            {"reason": "consumed", "quantity": bad},
        )
        assert res.status_code == 302
    batch.refresh_from_db()
    assert batch.quantity_remaining == Decimal("2.000")


@pytest.mark.django_db
def test_invalid_months_rejected_without_500(client, household_user):
    client.force_login(household_user)
    for bad_month in ["not-a-month", "2026-99", "2026-00"]:
        res = client.post(reverse("generate_shopping_list"), {"month": bad_month})
        assert res.status_code == 302
        form = BudgetForm(data={"month": bad_month, "amount": "5000"})
        assert not form.is_valid()


@pytest.mark.django_db
def test_quick_add_atomic_no_orphaned_item_on_unit_mismatch(client, household_user):
    client.force_login(household_user)
    today = timezone.localdate().isoformat()
    rice = Item.objects.create(user=household_user, name="Basmati", category=Category.GRAINS, unit=Unit.KG)
    # Trying to restock kg item using litre must fail cleanly without creating a duplicate/bad batch
    res = client.post(
        reverse("quick_add_grocery"),
        {
            "name": "Basmati",
            "category": "grains",
            "storage_location": "Pantry",
            "quantity": "1",
            "unit": "litre",
            "price": "100",
            "purchase_date": today,
        },
    )
    assert res.status_code == 302
    assert Batch.objects.filter(item=rice).count() == 0


@pytest.mark.django_db
def test_item_form_locks_unit_when_batches_exist(household_user):
    today = timezone.localdate()
    item = Item.objects.create(user=household_user, name="Dal", category=Category.PULSES, unit=Unit.KG)
    Batch.objects.create(
        user=household_user,
        item=item,
        quantity_bought=Decimal("1.000"),
        quantity_remaining=Decimal("1.000"),
        price=Decimal("140.00"),
        purchase_date=today,
    )
    form = ItemForm(
        data={
            "name": "Dal",
            "category": Category.PULSES,
            "unit": Unit.PIECE,
            "storage_location": "Pantry",
            "low_stock_threshold": "0.5",
        },
        instance=item,
        user=household_user,
    )
    assert form.is_valid()
    saved = form.save()
    assert saved.unit == Unit.KG


@pytest.mark.django_db
def test_safety_buffer_percent_bounded_0_to_100(household_user):
    profile = household_user.household_profile
    form = HouseholdSettingsForm(
        data={"household_name": "Test Kitchen", "email_alerts_enabled": True, "safety_buffer_percent": "250"},
        instance=profile,
    )
    assert not form.is_valid()
    assert "safety_buffer_percent" in form.errors


@pytest.mark.django_db
def test_update_shopping_entry_preserves_manual_estimate_when_not_needed(client, household_user):
    client.force_login(household_user)
    month = timezone.localdate().strftime("%Y-%m")
    item = Item.objects.create(user=household_user, name="Rice", category=Category.GRAINS, unit=Unit.KG)
    sl = ShoppingList.objects.create(user=household_user, month=month)
    entry = ShoppingListEntry.objects.create(
        shopping_list=sl,
        item=item,
        name="Rice",
        category=Category.GRAINS,
        quantity=Decimal("2.000"),
        unit=Unit.KG,
        expected_price=Decimal("120.00"),
        needs_estimate=False,
    )
    res = client.post(
        reverse("update_shopping_entry", args=[entry.pk]),
        {"quantity": "5", "expected_price": "300"},
    )
    assert res.status_code == 302
    item.refresh_from_db()
    assert item.manual_monthly_estimate is None
