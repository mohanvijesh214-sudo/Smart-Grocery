"""Tests for Voice Assistant command parsing, Product Scanner lookup, and expiry-date estimation."""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.urls import reverse

from grocery.models import Batch, Category, Item, ShoppingListEntry, Unit
from grocery.services.smart_input import lookup_product, parse_voice_command


@pytest.mark.django_db
def test_barcode_lookup_returns_product_and_estimated_expiry(household_user):
    today = date(2026, 12, 29)
    milk = lookup_product(household_user, "8901262010016", today=today)
    assert milk["found"] is True
    assert milk["source"] == "barcode_catalog"
    assert milk["name"] == "Amul Taaza Fresh Milk"
    assert milk["category"] == Category.DAIRY
    assert milk["expiry_date"] == (today + timedelta(days=3)).isoformat()


@pytest.mark.django_db
def test_unknown_barcode_returns_editable_fallback_with_expiry(household_user):
    today = date(2026, 12, 29)
    res = lookup_product(household_user, "8909999999999", today=today)
    assert res["found"] is False
    assert res["source"] == "unknown_barcode"
    assert res["expiry_date"] == (today + timedelta(days=30)).isoformat()


@pytest.mark.django_db
def test_voice_parse_add_item_with_qty_unit_price_and_expiry(household_user):
    today = date(2026, 12, 29)
    parsed = parse_voice_command(
        household_user,
        "Add 2 kg rice for 150 rupees expires in 90 days",
        today=today,
    )
    assert parsed["intent"] == "add_item"
    assert parsed["target"] == "shopping_list"
    p = parsed["product"]
    assert p["quantity"] == "2"
    assert p["unit"] == Unit.KG
    assert Decimal(p["estimated_price"]) == Decimal("150.00")
    assert p["expiry_date"] == (today + timedelta(days=90)).isoformat()


@pytest.mark.django_db
def test_voice_parse_navigation_theme_and_scanner(household_user):
    nav = parse_voice_command(household_user, "Open expiry alerts")
    assert nav["intent"] == "navigate"
    assert nav["url"] == "/expiry-alerts/"

    theme = parse_voice_command(household_user, "Switch to dark mode")
    assert theme["intent"] == "theme"
    assert theme["theme"] == "dark"

    scan = parse_voice_command(household_user, "Open scanner")
    assert scan["intent"] == "open_modal"
    assert scan["modal"] == "sg-scanner-modal"


@pytest.mark.django_db
def test_smart_api_endpoints_add_to_shopping_list_and_inventory(client, household_user):
    client.force_login(household_user)

    r_parse = client.post(
        reverse("smart_parse_voice"),
        data=json.dumps({"transcript": "Add 500 g paneer"}),
        content_type="application/json",
    )
    assert r_parse.status_code == 200
    pdata = r_parse.json()
    assert pdata["ok"] is True
    assert pdata["intent"] == "add_item"
    assert pdata["product"]["expiry_date"]

    r_lookup = client.post(
        reverse("smart_lookup_product"),
        data=json.dumps({"query": "8901063090200"}),
        content_type="application/json",
    )
    assert r_lookup.status_code == 200
    ldata = r_lookup.json()
    assert ldata["product"]["name"] == "Britannia Whole Wheat Bread"

    r_add = client.post(
        reverse("smart_add_item"),
        data=json.dumps({
            "target": "both",
            "name": "Britannia Whole Wheat Bread",
            "category": "grains",
            "unit": "packet",
            "storage_location": "Shelf",
            "quantity": "2",
            "price": "100",
            "expiry_date": ldata["product"]["expiry_date"],
        }),
        content_type="application/json",
    )
    assert r_add.status_code == 200
    assert r_add.json()["ok"] is True
    assert Item.objects.filter(user=household_user, name="Britannia Whole Wheat Bread").exists()
    assert Batch.objects.filter(user=household_user).count() == 1
    assert ShoppingListEntry.objects.filter(shopping_list__user=household_user, name="Britannia Whole Wheat Bread").exists()
