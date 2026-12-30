"""Smart voice command parsing, product/barcode lookup, and expiry-date estimation."""
from datetime import date, timedelta
from decimal import Decimal
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from grocery.models import (
    Category,
    Item,
    ShoppingListEntry,
    StorageLocation,
    Unit,
)
from grocery.services.inventory import add_purchase_batch, round_price, round_qty
from grocery.services.shopping import get_or_create_shopping_list

# Default shelf-life in days by category when no specific product rule matches
CATEGORY_SHELF_LIFE_DAYS = {
    Category.DAIRY: 5,
    Category.VEGETABLES: 7,
    Category.FRUITS: 6,
    Category.GRAINS: 120,
    Category.PULSES: 180,
    Category.OILS_SPICES: 180,
    Category.BEVERAGES: 210,
    Category.SNACKS: 90,
    Category.HOUSEHOLD: 365,
    Category.OTHER: 90,
}

CATEGORY_DEFAULT_STORAGE = {
    Category.DAIRY: StorageLocation.FRIDGE,
    Category.VEGETABLES: StorageLocation.FRIDGE,
    Category.FRUITS: StorageLocation.FRIDGE,
    Category.GRAINS: StorageLocation.PANTRY,
    Category.PULSES: StorageLocation.PANTRY,
    Category.OILS_SPICES: StorageLocation.PANTRY,
    Category.BEVERAGES: StorageLocation.SHELF,
    Category.SNACKS: StorageLocation.SHELF,
    Category.HOUSEHOLD: StorageLocation.SHELF,
    Category.OTHER: StorageLocation.PANTRY,
}

# Built-in household barcode & common grocery product catalog (offline-first, instant)
# Format: barcode -> product metadata
BARCODE_CATALOG = {
    "8901262010016": {
        "name": "Amul Taaza Fresh Milk",
        "category": Category.DAIRY,
        "unit": Unit.LITRE,
        "storage_location": StorageLocation.FRIDGE,
        "shelf_life_days": 3,
        "default_qty": "1",
        "estimated_price": "66.00",
    },
    "8901262010023": {
        "name": "Amul Butter",
        "category": Category.DAIRY,
        "unit": Unit.G,
        "storage_location": StorageLocation.FRIDGE,
        "shelf_life_days": 90,
        "default_qty": "100",
        "estimated_price": "60.00",
    },
    "8901725181222": {
        "name": "Aashirvaad Whole Wheat Atta",
        "category": Category.GRAINS,
        "unit": Unit.KG,
        "storage_location": StorageLocation.PANTRY,
        "shelf_life_days": 90,
        "default_qty": "5",
        "estimated_price": "265.00",
    },
    "8901058851298": {
        "name": "Maggi 2-Minute Noodles",
        "category": Category.SNACKS,
        "unit": Unit.PACKET,
        "storage_location": StorageLocation.SHELF,
        "shelf_life_days": 270,
        "default_qty": "1",
        "estimated_price": "15.00",
    },
    "8901063090200": {
        "name": "Britannia Whole Wheat Bread",
        "category": Category.GRAINS,
        "unit": Unit.PACKET,
        "storage_location": StorageLocation.SHELF,
        "shelf_life_days": 5,
        "default_qty": "1",
        "estimated_price": "50.00",
    },
    "8901491101837": {
        "name": "Lay's Classic Salted Chips",
        "category": Category.SNACKS,
        "unit": Unit.PACKET,
        "storage_location": StorageLocation.SHELF,
        "shelf_life_days": 120,
        "default_qty": "1",
        "estimated_price": "20.00",
    },
    "8901030865268": {
        "name": "Tata Tea Gold",
        "category": Category.BEVERAGES,
        "unit": Unit.PACKET,
        "storage_location": StorageLocation.SHELF,
        "shelf_life_days": 365,
        "default_qty": "1",
        "estimated_price": "290.00",
    },
    "8901719110207": {
        "name": "Parle-G Biscuits",
        "category": Category.SNACKS,
        "unit": Unit.PACKET,
        "storage_location": StorageLocation.SHELF,
        "shelf_life_days": 180,
        "default_qty": "1",
        "estimated_price": "10.00",
    },
    "8906007280112": {
        "name": "Fortune Sunlite Oil",
        "category": Category.OILS_SPICES,
        "unit": Unit.LITRE,
        "storage_location": StorageLocation.PANTRY,
        "shelf_life_days": 270,
        "default_qty": "1",
        "estimated_price": "160.00",
    },
    "8904004400138": {
        "name": "Mother Dairy Curd",
        "category": Category.DAIRY,
        "unit": Unit.G,
        "storage_location": StorageLocation.FRIDGE,
        "shelf_life_days": 7,
        "default_qty": "400",
        "estimated_price": "45.00",
    },
}

# Keyword rules for smart category, unit, storage, price, and shelf-life prediction
PRODUCT_KEYWORDS = [
    ("coriander", Category.VEGETABLES, Unit.PIECE, StorageLocation.FRIDGE, 4, "20.00"),
    ("spinach", Category.VEGETABLES, Unit.PIECE, StorageLocation.FRIDGE, 4, "25.00"),
    ("mint", Category.VEGETABLES, Unit.PIECE, StorageLocation.FRIDGE, 4, "15.00"),
    ("milk", Category.DAIRY, Unit.LITRE, StorageLocation.FRIDGE, 3, "66.00"),
    ("paneer", Category.DAIRY, Unit.G, StorageLocation.FRIDGE, 5, "110.00"),
    ("curd", Category.DAIRY, Unit.G, StorageLocation.FRIDGE, 7, "45.00"),
    ("yogurt", Category.DAIRY, Unit.G, StorageLocation.FRIDGE, 7, "50.00"),
    ("butter", Category.DAIRY, Unit.G, StorageLocation.FRIDGE, 90, "60.00"),
    ("cheese", Category.DAIRY, Unit.G, StorageLocation.FRIDGE, 45, "120.00"),
    ("egg", Category.DAIRY, Unit.PIECE, StorageLocation.FRIDGE, 14, "8.00"),
    ("bread", Category.GRAINS, Unit.PACKET, StorageLocation.SHELF, 5, "50.00"),
    ("bun", Category.GRAINS, Unit.PACKET, StorageLocation.SHELF, 4, "35.00"),
    ("tomato", Category.VEGETABLES, Unit.KG, StorageLocation.FRIDGE, 6, "40.00"),
    ("potato", Category.VEGETABLES, Unit.KG, StorageLocation.PANTRY, 21, "35.00"),
    ("onion", Category.VEGETABLES, Unit.KG, StorageLocation.PANTRY, 21, "40.00"),
    ("carrot", Category.VEGETABLES, Unit.KG, StorageLocation.FRIDGE, 10, "50.00"),
    ("capsicum", Category.VEGETABLES, Unit.KG, StorageLocation.FRIDGE, 7, "80.00"),
    ("broccoli", Category.VEGETABLES, Unit.PIECE, StorageLocation.FRIDGE, 5, "60.00"),
    ("cucumber", Category.VEGETABLES, Unit.KG, StorageLocation.FRIDGE, 6, "40.00"),
    ("garlic", Category.VEGETABLES, Unit.G, StorageLocation.PANTRY, 30, "60.00"),
    ("ginger", Category.VEGETABLES, Unit.G, StorageLocation.FRIDGE, 14, "50.00"),
    ("banana", Category.FRUITS, Unit.PIECE, StorageLocation.SHELF, 5, "10.00"),
    ("apple", Category.FRUITS, Unit.KG, StorageLocation.FRIDGE, 14, "180.00"),
    ("mango", Category.FRUITS, Unit.KG, StorageLocation.SHELF, 5, "150.00"),
    ("orange", Category.FRUITS, Unit.KG, StorageLocation.FRIDGE, 12, "90.00"),
    ("lemon", Category.FRUITS, Unit.PIECE, StorageLocation.FRIDGE, 14, "5.00"),
    ("rice", Category.GRAINS, Unit.KG, StorageLocation.PANTRY, 180, "70.00"),
    ("atta", Category.GRAINS, Unit.KG, StorageLocation.PANTRY, 90, "55.00"),
    ("flour", Category.GRAINS, Unit.KG, StorageLocation.PANTRY, 90, "55.00"),
    ("wheat", Category.GRAINS, Unit.KG, StorageLocation.PANTRY, 120, "50.00"),
    ("oat", Category.GRAINS, Unit.PACKET, StorageLocation.PANTRY, 180, "160.00"),
    ("dal", Category.PULSES, Unit.KG, StorageLocation.PANTRY, 180, "160.00"),
    ("lentil", Category.PULSES, Unit.KG, StorageLocation.PANTRY, 180, "150.00"),
    ("chana", Category.PULSES, Unit.KG, StorageLocation.PANTRY, 180, "110.00"),
    ("rajma", Category.PULSES, Unit.KG, StorageLocation.PANTRY, 180, "140.00"),
    ("oil", Category.OILS_SPICES, Unit.LITRE, StorageLocation.PANTRY, 270, "160.00"),
    ("ghee", Category.OILS_SPICES, Unit.LITRE, StorageLocation.PANTRY, 270, "600.00"),
    ("turmeric", Category.OILS_SPICES, Unit.G, StorageLocation.PANTRY, 365, "65.00"),
    ("masala", Category.OILS_SPICES, Unit.PACKET, StorageLocation.PANTRY, 240, "80.00"),
    ("spice", Category.OILS_SPICES, Unit.PACKET, StorageLocation.PANTRY, 240, "70.00"),
    ("salt", Category.OILS_SPICES, Unit.KG, StorageLocation.PANTRY, 730, "28.00"),
    ("pepper", Category.OILS_SPICES, Unit.G, StorageLocation.PANTRY, 365, "90.00"),
    ("sugar", Category.OTHER, Unit.KG, StorageLocation.PANTRY, 365, "48.00"),
    ("tea", Category.BEVERAGES, Unit.PACKET, StorageLocation.SHELF, 365, "290.00"),
    ("coffee", Category.BEVERAGES, Unit.PACKET, StorageLocation.SHELF, 300, "250.00"),
    ("juice", Category.BEVERAGES, Unit.LITRE, StorageLocation.FRIDGE, 7, "110.00"),
    ("biscuit", Category.SNACKS, Unit.PACKET, StorageLocation.SHELF, 180, "25.00"),
    ("chip", Category.SNACKS, Unit.PACKET, StorageLocation.SHELF, 120, "20.00"),
    ("noodle", Category.SNACKS, Unit.PACKET, StorageLocation.SHELF, 270, "15.00"),
    ("soap", Category.HOUSEHOLD, Unit.PIECE, StorageLocation.SHELF, 730, "45.00"),
    ("detergent", Category.HOUSEHOLD, Unit.KG, StorageLocation.SHELF, 730, "180.00"),
    ("shampoo", Category.HOUSEHOLD, Unit.ML, StorageLocation.SHELF, 730, "220.00"),
    ("toothpaste", Category.HOUSEHOLD, Unit.PIECE, StorageLocation.SHELF, 730, "95.00"),
]

# Voice navigation routes & UI actions
NAV_TARGETS = [
    (("expiry alert", "expiry", "expiring", "expired"), "/expiry-alerts/", "Expiry Alerts"),
    (("shopping list", "grocery list", "open list", "my list", "cart"), "/shopping-list/", "Shopping List"),
    (("inventory", "stock", "pantry", "items"), "/inventory/", "Inventory"),
    (("usage history", "usage", "check in", "check-in", "history"), "/usage/", "Usage History"),
    (("expenses", "expense", "budget", "spending", "spend"), "/expenses/", "Expenses"),
    (("settings", "setting", "profile", "preferences"), "/settings/", "Settings"),
    (("dashboard", "home", "overview"), "/", "Dashboard"),
]

UNIT_ALIASES = {
    "kg": Unit.KG,
    "kgs": Unit.KG,
    "kilo": Unit.KG,
    "kilos": Unit.KG,
    "kilogram": Unit.KG,
    "kilograms": Unit.KG,
    "g": Unit.G,
    "gm": Unit.G,
    "gms": Unit.G,
    "gram": Unit.G,
    "grams": Unit.G,
    "l": Unit.LITRE,
    "ltr": Unit.LITRE,
    "ltrs": Unit.LITRE,
    "liter": Unit.LITRE,
    "liters": Unit.LITRE,
    "litre": Unit.LITRE,
    "litres": Unit.LITRE,
    "ml": Unit.ML,
    "milliliter": Unit.ML,
    "millilitre": Unit.ML,
    "packet": Unit.PACKET,
    "packets": Unit.PACKET,
    "pack": Unit.PACKET,
    "packs": Unit.PACKET,
    "pkt": Unit.PACKET,
    "piece": Unit.PIECE,
    "pieces": Unit.PIECE,
    "pc": Unit.PIECE,
    "pcs": Unit.PIECE,
    "bunch": Unit.PIECE,
    "bottle": Unit.PIECE,
    "box": Unit.PIECE,
    "dozen": Unit.PIECE,
}

NUMBER_WORDS = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "half": "0.5",
}


def estimate_shelf_life(name: str, category: str | None = None, storage_location: str | None = None, today: date | None = None) -> dict:
    """Produce a realistic suggested expiry date and explanation for any product."""
    today = today or timezone.localdate()
    lower = (name or "").strip().lower()

    days = None
    inferred_category = category
    inferred_unit = None
    inferred_storage = storage_location
    inferred_price = "0.00"

    for kw, cat, unit, loc, shelf_days, price in PRODUCT_KEYWORDS:
        if kw in lower:
            days = shelf_days
            inferred_category = inferred_category or cat
            inferred_unit = unit
            inferred_storage = inferred_storage or loc
            inferred_price = price
            break

    final_category = inferred_category or Category.OTHER
    final_storage = inferred_storage or CATEGORY_DEFAULT_STORAGE.get(final_category, StorageLocation.PANTRY)
    if days is None:
        days = CATEGORY_SHELF_LIFE_DAYS.get(final_category, 90)

    # Freezer extends shelf life for perishables
    if final_storage == StorageLocation.FREEZER and days < 60:
        days = max(days * 4, 30)

    suggested_expiry = today + timedelta(days=days)
    cat_label = dict(Category.choices).get(final_category, "Other")
    return {
        "category": final_category,
        "unit": inferred_unit or Unit.PIECE,
        "storage_location": final_storage,
        "shelf_life_days": days,
        "expiry_date": suggested_expiry.isoformat(),
        "estimated_price": inferred_price,
        "expiry_reason": f"Estimated {days} day(s) shelf life for {cat_label} ({final_storage}).",
    }


def lookup_product(user, query: str, today: date | None = None) -> dict:
    """Look up a barcode or product name and produce a suggested expiry date.

    Checks:
      1. Built-in barcode catalog (exact barcode match)
      2. Household's existing non-archived Item records (case-insensitive match)
      3. Keyword-based smart estimator for any other grocery name
    """
    today = today or timezone.localdate()
    cleaned = (query or "").strip()
    if not cleaned:
        raise ValidationError("Please scan a barcode or enter a product name.")

    digits_only = re.sub(r"\s+", "", cleaned)

    # 1. Exact barcode lookup
    if digits_only in BARCODE_CATALOG:
        info = BARCODE_CATALOG[digits_only]
        exp_date = today + timedelta(days=info["shelf_life_days"])
        cat_label = dict(Category.choices).get(info["category"], "Other")
        return {
            "found": True,
            "source": "barcode_catalog",
            "barcode": digits_only,
            "name": info["name"],
            "category": info["category"],
            "unit": info["unit"],
            "storage_location": info["storage_location"],
            "quantity": info["default_qty"],
            "estimated_price": info["estimated_price"],
            "shelf_life_days": info["shelf_life_days"],
            "expiry_date": exp_date.isoformat(),
            "expiry_reason": f"Barcode matched! Estimated {info['shelf_life_days']} day(s) shelf life for {cat_label} ({info['storage_location']}).",
        }

    # 2. Existing household inventory item match
    existing = Item.objects.filter(user=user, name__iexact=cleaned, is_archived=False).first()
    if existing is None and not digits_only.isdigit():
        existing = Item.objects.filter(user=user, name__icontains=cleaned, is_archived=False).first()

    if existing is not None:
        last_batch = existing.batches.order_by("-purchase_date", "-id").first()
        est = estimate_shelf_life(
            existing.name,
            category=existing.category,
            storage_location=existing.storage_location,
            today=today,
        )
        price = str(last_batch.price) if last_batch else est["estimated_price"]
        return {
            "found": True,
            "source": "inventory",
            "barcode": digits_only if digits_only.isdigit() else "",
            "name": existing.name,
            "category": existing.category,
            "unit": existing.unit,
            "storage_location": existing.storage_location,
            "quantity": "1",
            "estimated_price": price,
            "shelf_life_days": est["shelf_life_days"],
            "expiry_date": est["expiry_date"],
            "expiry_reason": f"Matched your kitchen item. {est['expiry_reason']}",
        }

    # 3. Smart fallback for unknown barcode or free-text product name
    if digits_only.isdigit() and len(digits_only) >= 6:
        # Unknown barcode: give helpful editable prompt with safe 30-day default expiry
        est_days = 30
        return {
            "found": False,
            "source": "unknown_barcode",
            "barcode": digits_only,
            "name": f"Product {digits_only[-4:]}",
            "category": Category.OTHER,
            "unit": Unit.PACKET,
            "storage_location": StorageLocation.PANTRY,
            "quantity": "1",
            "estimated_price": "0.00",
            "shelf_life_days": est_days,
            "expiry_date": (today + timedelta(days=est_days)).isoformat(),
            "expiry_reason": f"Barcode {digits_only} scanned! Please type the product name & verify expiry date (default {est_days} days).",
        }

    # Free-text grocery name
    nice_name = cleaned[:120].title() if cleaned.islower() else cleaned[:120]
    est = estimate_shelf_life(nice_name, today=today)
    return {
        "found": True,
        "source": "smart_estimate",
        "barcode": "",
        "name": nice_name,
        "category": est["category"],
        "unit": est["unit"],
        "storage_location": est["storage_location"],
        "quantity": "1",
        "estimated_price": est["estimated_price"],
        "shelf_life_days": est["shelf_life_days"],
        "expiry_date": est["expiry_date"],
        "expiry_reason": est["expiry_reason"],
    }


def _extract_expiry_days(text: str) -> int | None:
    """Parse phrases like 'expires in 5 days', 'expiry in 2 weeks', 'expires tomorrow'."""
    if "expires tomorrow" in text or "expiry tomorrow" in text or "expire tomorrow" in text:
        return 1
    if "expires today" in text or "expiry today" in text:
        return 0
    m = re.search(r"(?:expir(?:e|es|y|ing)\s+(?:in\s+)?|shelf\s*life\s+)(\d+)\s*(day|days|week|weeks|month|months)", text)
    if m:
        count = int(m.group(1))
        span = m.group(2)
        if "week" in span:
            return count * 7
        if "month" in span:
            return count * 30
        return count
    return None


def parse_voice_command(user, transcript: str, today: date | None = None) -> dict:
    """Parse a natural-language voice command into a structured action."""
    today = today or timezone.localdate()
    raw = (transcript or "").strip()
    if not raw:
        return {"intent": "unknown", "message": "Please say or type a command (for example: 'Add 2 kg rice')."}

    text = raw.lower()
    for word, digit in NUMBER_WORDS.items():
        text = re.sub(rf"\b{word}\b", digit, text)

    # 1. Theme toggle commands
    if "dark mode" in text or "night mode" in text:
        return {"intent": "theme", "theme": "dark", "message": "Switching to dark mode."}
    if "light mode" in text or "day mode" in text:
        return {"intent": "theme", "theme": "light", "message": "Switching to light mode."}

    # 2. Modal / scanner triggers
    if any(k in text for k in ("scan", "scanner", "barcode", "camera")):
        return {"intent": "open_modal", "modal": "sg-scanner-modal", "message": "Opening product scanner."}
    if any(k in text for k in ("quick add", "add grocery modal")):
        return {"intent": "open_modal", "modal": "sg-quick-add-modal", "message": "Opening Quick Add dialog."}

    # 3. Navigation commands ("open inventory", "show expenses", "go to expiry alerts", etc.)
    is_nav_verb = any(text.startswith(v) or f" {v} " in f" {text} " for v in ("open", "go to", "show", "view", "navigate", "take me to"))
    has_add_verb = any(text.startswith(v) for v in ("add ", "buy ", "put ", "need ", "get ", "bought ", "restock ", "stock "))
    if is_nav_verb and not has_add_verb:
        for keywords, url, label in NAV_TARGETS:
            if any(k in text for k in keywords):
                return {"intent": "navigate", "url": url, "label": label, "message": f"Opening {label}..."}

    # 4. Add item to Shopping List or Inventory
    target = "shopping_list"
    if any(k in text for k in ("to inventory", "to stock", "in stock", "in inventory", "in fridge", "in pantry", "bought ", "restock ", "stock ")):
        target = "inventory"

    # Extract explicit price ("price 120", "for 120 rupees", "rs 120", "₹120")
    price_override = None
    price_match = re.search(r"(?:₹|rs\.?|rupees?|price|for)\s*(\d+(?:\.\d{1,2})?)", text)
    if price_match:
        price_override = price_match.group(1)

    # Extract explicit expiry days
    explicit_expiry_days = _extract_expiry_days(text)

    # Clean command filler words to isolate [qty] [unit] [item name]
    cleaned = text
    cleaned = re.sub(r"^(?:please\s+)?(?:add|buy|put|need|get|bought|restock|stock)\s+", "", cleaned)
    cleaned = re.sub(r"(?:expir(?:e|es|y|ing)\s+(?:in\s+)?|shelf\s*life\s+)\d+\s*(?:days?|weeks?|months?)", "", cleaned)
    cleaned = re.sub(r"expir(?:e|es|y)\s+(?:today|tomorrow)", "", cleaned)
    cleaned = re.sub(r"(?:₹|rs\.?|rupees?|price)\s*\d+(?:\.\d{1,2})?", "", cleaned)
    cleaned = re.sub(r"\bfor\s+\d+(?:\.\d{1,2})?(?:\s*rupees?)?\b", "", cleaned)
    cleaned = re.sub(r"\b(?:to|in|into|on)\s+(?:my\s+|the\s+)?(?:shopping\s+list|grocery\s+list|list|inventory|stock|fridge|pantry)\b", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-")

    qty = "1"
    unit = None
    item_name = cleaned

    # Pattern: "2 kg rice" or "500 g paneer"
    m_qty_unit = re.match(r"^(\d+(?:\.\d+)?)\s*([a-zA-Z]+)?\s+(?:of\s+)?(.+)$", cleaned)
    if m_qty_unit:
        qty = m_qty_unit.group(1)
        maybe_unit = (m_qty_unit.group(2) or "").lower()
        if maybe_unit in UNIT_ALIASES:
            unit = UNIT_ALIASES[maybe_unit]
            item_name = m_qty_unit.group(3).strip()
        else:
            # Word after number was actually part of the item name ("2 milk")
            item_name = f"{maybe_unit} {m_qty_unit.group(3)}".strip()

    if not item_name:
        return {"intent": "unknown", "message": "I heard the command, but couldn't find a product name. Try: 'Add 2 kg rice'."}

    product = lookup_product(user, item_name, today=today)
    if unit:
        product["unit"] = unit
    product["quantity"] = qty
    if price_override is not None:
        product["estimated_price"] = str(round_price(price_override))
    if explicit_expiry_days is not None:
        product["shelf_life_days"] = explicit_expiry_days
        product["expiry_date"] = (today + timedelta(days=explicit_expiry_days)).isoformat()
        product["expiry_reason"] = f"Set from your voice command ({explicit_expiry_days} day(s) from today)."

    target_label = "Shopping List" if target == "shopping_list" else "Inventory"
    return {
        "intent": "add_item",
        "target": target,
        "target_label": target_label,
        "product": product,
        "message": f"Ready to add {qty} {product['unit']} {product['name']} to {target_label} (exp {product['expiry_date']}).",
    }


@transaction.atomic
def apply_smart_item_action(
    user,
    *,
    target: str,
    name: str,
    category: str = Category.OTHER,
    unit: str = Unit.PIECE,
    storage_location: str = StorageLocation.PANTRY,
    quantity: str | Decimal = Decimal("1"),
    price: str | Decimal = Decimal("0.00"),
    expiry_date: date | None = None,
    month: str | None = None,
    today: date | None = None,
) -> dict:
    """Persist a voice-added or scanned product into Shopping List, Inventory, or Both."""
    today = today or timezone.localdate()
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError("Product name is required.")

    qty = round_qty(quantity)
    if not qty.is_finite() or qty <= 0:
        raise ValidationError("Quantity must be greater than zero.")

    amt = round_price(price or Decimal("0.00"))
    if not amt.is_finite() or amt < 0:
        raise ValidationError("Price cannot be negative.")

    if category not in dict(Category.choices):
        category = Category.OTHER
    if unit not in dict(Unit.choices):
        unit = Unit.PIECE
    if storage_location not in dict(StorageLocation.choices):
        storage_location = StorageLocation.PANTRY

    if expiry_date is None:
        est = estimate_shelf_life(clean_name, category=category, storage_location=storage_location, today=today)
        expiry_date = date.fromisoformat(est["expiry_date"])

    if target not in {"shopping_list", "inventory", "both"}:
        raise ValidationError("Invalid destination target.")

    result = {
        "name": clean_name,
        "quantity": str(qty.normalize()),
        "unit": unit,
        "expiry_date": expiry_date.isoformat(),
        "added_to": [],
    }

    existing_item = Item.objects.filter(user=user, name__iexact=clean_name, is_archived=False).first()

    if target in {"inventory", "both"}:
        item = existing_item
        if item is None:
            item = Item.objects.create(
                user=user,
                name=clean_name,
                category=category,
                unit=unit,
                storage_location=storage_location,
                low_stock_threshold=Decimal("0.000"),
            )
            existing_item = item
        add_purchase_batch(
            user=user,
            item=item,
            quantity=qty,
            unit=unit,
            price=amt,
            purchase_date=today,
            expiry_date=expiry_date,
        )
        result["added_to"].append("Inventory")

    if target in {"shopping_list", "both"}:
        target_month = month or today.strftime("%Y-%m")
        sl = get_or_create_shopping_list(user, target_month)
        note = f"Added via Smart Mic/Scanner · Est. exp {expiry_date.strftime('%d %b %Y')}"
        ShoppingListEntry.objects.create(
            shopping_list=sl,
            item=existing_item,
            name=clean_name,
            category=category,
            quantity=qty,
            unit=unit,
            expected_price=amt,
            reason=note,
            is_manual=True,
        )
        result["added_to"].append("Shopping List")

    return result
