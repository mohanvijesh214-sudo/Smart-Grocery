"""Inventory management and unit conversion services."""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from grocery.models import Batch, Item, Unit

QTY_QUANT = Decimal("0.001")
PRICE_QUANT = Decimal("0.01")

# Supported conversions to canonical family factor
_CONVERSION_FACTORS = {
    (Unit.KG, Unit.G): Decimal("1000"),
    (Unit.G, Unit.KG): Decimal("0.001"),
    (Unit.LITRE, Unit.ML): Decimal("1000"),
    (Unit.ML, Unit.LITRE): Decimal("0.001"),
}

_UNIT_GROUPS = {
    Unit.KG: [Unit.KG, Unit.G],
    Unit.G: [Unit.G, Unit.KG],
    Unit.LITRE: [Unit.LITRE, Unit.ML],
    Unit.ML: [Unit.ML, Unit.LITRE],
    Unit.PACKET: [Unit.PACKET],
    Unit.PIECE: [Unit.PIECE],
}


def round_qty(value: Decimal | float | int | str) -> Decimal:
    return Decimal(str(value)).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)


def round_price(value: Decimal | float | int | str) -> Decimal:
    return Decimal(str(value)).quantize(PRICE_QUANT, rounding=ROUND_HALF_UP)


def compatible_units(unit: str) -> list[str]:
    return [str(u) for u in _UNIT_GROUPS.get(unit, [unit])]


def convert_quantity(quantity: Decimal | float | int | str, from_unit: str, to_unit: str) -> Decimal:
    """Convert quantity between g/kg or ml/litre; reject incompatible units."""
    qty = Decimal(str(quantity))
    if from_unit == to_unit:
        return round_qty(qty)
    factor = _CONVERSION_FACTORS.get((from_unit, to_unit))
    if factor is None:
        raise ValidationError(
            f"Cannot convert from '{from_unit}' to '{to_unit}'. "
            "Only g/kg and ml/litre conversions are allowed."
        )
    return round_qty(qty * factor)


def get_item_stock_summary(item: Item, today: date | None = None) -> dict:
    """Compute stock totals, nearest expiry, last price, bar percent, and status."""
    today = today or timezone.localdate()
    soon_cutoff = today + timedelta(days=7)

    batches = list(item.batches.all().order_by("expiry_date", "purchase_date", "id"))
    total_remaining = Decimal("0.000")
    usable_stock = Decimal("0.000")
    expired_stock = Decimal("0.000")
    expiring_soon_stock = Decimal("0.000")
    total_bought = Decimal("0.000")
    nearest_expiry: date | None = None
    has_expired_batch = False
    has_expiring_batch = False
    last_batch: Batch | None = None

    for b in batches:
        if last_batch is None or (b.purchase_date, b.id) >= (last_batch.purchase_date, last_batch.id):
            last_batch = b
        total_bought += b.quantity_bought
        if b.quantity_remaining <= 0:
            continue
        total_remaining += b.quantity_remaining
        if b.expiry_date and b.expiry_date < today:
            expired_stock += b.quantity_remaining
            has_expired_batch = True
        else:
            usable_stock += b.quantity_remaining
            if b.expiry_date:
                if nearest_expiry is None or b.expiry_date < nearest_expiry:
                    nearest_expiry = b.expiry_date
                if b.expiry_date <= soon_cutoff:
                    expiring_soon_stock += b.quantity_remaining
                    has_expiring_batch = True

    threshold = item.low_stock_threshold or Decimal("0.000")
    is_out = total_remaining <= 0
    is_low = (not is_out) and threshold > 0 and usable_stock < threshold

    # Determine single primary badge status (priority: expired > expiring > out > low > in_stock)
    if has_expired_batch:
        status = "expired"
        status_label = "Expired"
    elif has_expiring_batch:
        status = "expiring"
        status_label = "Expiring Soon"
    elif is_out:
        status = "out_of_stock"
        status_label = "Out of Stock"
    elif is_low:
        status = "low"
        status_label = "Low Stock"
    else:
        status = "in_stock"
        status_label = "In Stock"

    # Compute stock bar percentage relative to max(2x threshold, last bought)
    reference = max(threshold * 2, last_batch.quantity_bought if last_batch else Decimal("0"), Decimal("1"))
    stock_pct = int(min(100, max(0, (usable_stock / reference) * 100)))
    if total_remaining > 0 and stock_pct < 8:
        stock_pct = 8

    last_unit_price = last_batch.unit_price if last_batch else Decimal("0.00")
    last_price = last_batch.price if last_batch else Decimal("0.00")

    return {
        "item": item,
        "total_stock": round_qty(total_remaining),
        "usable_stock": round_qty(usable_stock),
        "expired_stock": round_qty(expired_stock),
        "expiring_soon_stock": round_qty(expiring_soon_stock),
        "nearest_expiry": nearest_expiry,
        "last_price": round_price(last_price),
        "last_unit_price": round_price(last_unit_price),
        "stock_pct": stock_pct,
        "status": status,
        "status_label": status_label,
        "is_low": is_low,
        "has_expired": has_expired_batch,
        "has_expiring": has_expiring_batch,
        "active_batches_count": sum(1 for b in batches if b.quantity_remaining > 0),
        "compatible_units": compatible_units(item.unit),
    }


def get_inventory_overview(
    user,
    search: str = "",
    category: str = "",
    status: str = "",
    today: date | None = None,
) -> dict:
    """Return enriched inventory rows and household summary counts."""
    today = today or timezone.localdate()
    qs = (
        Item.objects.filter(user=user, is_archived=False)
        .prefetch_related("batches")
        .order_by("name")
    )
    if search:
        qs = qs.filter(name__icontains=search.strip())
    if category:
        qs = qs.filter(category=category)

    all_summaries = [get_item_stock_summary(item, today=today) for item in qs]

    # Counts reflect the user's active inventory (unfiltered by status chip)
    counts = {
        "total": len(all_summaries),
        "in_stock": sum(1 for s in all_summaries if s["status"] == "in_stock"),
        "low": sum(1 for s in all_summaries if s["is_low"] or s["status"] == "out_of_stock"),
        "expiring": sum(1 for s in all_summaries if s["has_expiring"]),
        "expired": sum(1 for s in all_summaries if s["has_expired"]),
        "out_of_stock": sum(1 for s in all_summaries if s["status"] == "out_of_stock"),
    }

    if status:
        if status == "low":
            filtered = [s for s in all_summaries if s["is_low"] or s["status"] == "out_of_stock"]
        elif status == "expiring":
            filtered = [s for s in all_summaries if s["has_expiring"]]
        elif status == "expired":
            filtered = [s for s in all_summaries if s["has_expired"]]
        else:
            filtered = [s for s in all_summaries if s["status"] == status]
    else:
        filtered = all_summaries

    return {"items": filtered, "counts": counts}


@transaction.atomic
def add_purchase_batch(
    user,
    item: Item,
    quantity: Decimal | float | int | str,
    unit: str | None = None,
    price: Decimal | float | int | str = Decimal("0.00"),
    purchase_date: date | None = None,
    expiry_date: date | None = None,
    trigger_alerts: bool = True,
) -> Batch:
    """Validate and record a new purchase batch for an item."""
    if item.user_id != user.id:
        raise ValidationError("Item not found.")

    today = timezone.localdate()
    purchase_date = purchase_date or today

    if purchase_date > today:
        raise ValidationError("Purchase date cannot be in the future.")
    if expiry_date and expiry_date < purchase_date:
        raise ValidationError("Expiry date cannot be earlier than the purchase date.")

    raw_qty = Decimal(str(quantity))
    if raw_qty <= 0:
        raise ValidationError("Quantity must be greater than zero.")

    converted_qty = convert_quantity(raw_qty, unit or item.unit, item.unit)
    total_price = round_price(price)
    if total_price < 0:
        raise ValidationError("Price cannot be negative.")

    batch = Batch.objects.create(
        user=user,
        item=item,
        quantity_bought=converted_qty,
        quantity_remaining=converted_qty,
        price=total_price,
        purchase_date=purchase_date,
        expiry_date=expiry_date,
    )

    if trigger_alerts:
        from grocery.services.alerts import refresh_alerts_for_user

        refresh_alerts_for_user(user, today=today)

    return batch


@transaction.atomic
def archive_or_delete_item(user, item: Item) -> str:
    """Archive an item with history so expense reports stay accurate; else delete."""
    if item.user_id != user.id:
        raise ValidationError("Item not found.")

    has_history = item.batches.exists() or item.usage_logs.exists()
    if has_history:
        item.is_archived = True
        item.save(update_fields=["is_archived", "updated_at"])
        item.notifications.update(resolved=True)
        return "archived"
    item.delete()
    return "deleted"


def get_total_usable_stock(item: Item, as_of: date | None = None) -> Decimal:
    """Sum non-expired remaining stock for an item as of the given date."""
    as_of = as_of or timezone.localdate()
    total = (
        item.batches.filter(quantity_remaining__gt=0)
        .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=as_of))
        .aggregate(total=Sum("quantity_remaining"))["total"]
    )
    return round_qty(total or Decimal("0.000"))
