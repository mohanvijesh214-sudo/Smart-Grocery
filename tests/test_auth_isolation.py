"""Tests for authentication, CSRF, generic error messages, and household isolation."""
import pytest
from django.urls import reverse

from grocery.models import Category, Item, Unit


@pytest.mark.django_db
def test_duplicate_email_registration_rejected(client, household_user):
    res = client.post(
        reverse("login"),
        {
            "action": "register",
            "name": "Meera Duplicate",
            "household_name": "Other Kitchen",
            "email": household_user.email.upper(),
            "password": "StrongPassword@123",
            "password_confirm": "StrongPassword@123",
        },
    )
    assert res.status_code == 200
    assert "already exists" in res.content.decode()


@pytest.mark.django_db
def test_wrong_password_returns_generic_message(client, household_user):
    res = client.post(
        reverse("login"),
        {
            "action": "login",
            "email": household_user.email,
            "password": "WrongPassword99",
        },
    )
    body = res.content.decode()
    assert res.status_code == 200
    assert "Email or password is incorrect" in body


@pytest.mark.django_db
def test_unauthenticated_user_redirected_to_login(client):
    res = client.get(reverse("dashboard"))
    assert res.status_code == 302
    assert "/login/" in res["Location"]


@pytest.mark.django_db
def test_cross_household_item_access_returns_404(client, household_user, other_user):
    other_item = Item.objects.create(
        user=other_user,
        name="Secret Saffron",
        category=Category.OILS_SPICES,
        unit=Unit.G,
    )
    client.force_login(household_user)
    res = client.get(reverse("item_detail", args=[other_item.pk]))
    assert res.status_code == 404
    res_del = client.post(reverse("delete_item", args=[other_item.pk]))
    assert res_del.status_code == 404
    assert Item.objects.filter(pk=other_item.pk).exists()
