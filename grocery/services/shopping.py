"""Shopping list generation, budgeting comparison, and idempotent purchase service."""
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from grocery.models import (
    Batch,
    Budget,
    Category,
    Item,
    ShoppingList,
    ShoppingListEntry,
    Unit,
)
from grocery.services.expenses import get_monthly_spend
from grocery.services.inventory import add_purchase_batch, round_price, round_qty
from grocery.services.prediction import predict_all_items


class AlreadyPurchasedError(ValidationError):
    """Raised when attempting to mark an already-purchased entry as purchased."""


def get_or_create_shopping_list(user, month: str) -> ShoppingList:
    shopping_list, _ = ShoppingList.objects.get_or_create(user=user, month=month)
    return shopping_list


@transaction.atomic
def generate_monthly_shopping_list(
    user,
    month: str,
    today: date | None = None,
) -> ShoppingList:
    """Populate a monthly shopping list from predictions.

    Preserves manually added entries and already-purchased entries when
    regenerating so user edits are never lost.
    """
    today = today or timezone.localdate()
    shopping_list = get_or_create_shopping_list(user, month)

    # Delete only unpurchased auto-generated entries
    shopping_list.entries.filter(is_manual=False, purchased=False).delete()

    existing_item_ids = set(
        shopping_list.entries.exclude(item_id__isnull=True).values_list("item_id", flat=True)
    )

    predictions = predict_all_items(user, target_month=month, today=today)
    for pred in predictions:
        item = pred["item"]
        if item.id in existing_item_ids:
            continue

        if pred["needs_estimate"]:
            # Surface items needing manual estimate so user can fill them in
            ShoppingListEntry.objects.create(
                shopping_list=shopping_list,
                item=item,
                name=item.name,
                category=item.category,
                quantity=Decimal("1.000"),
                unit=item.unit,
                expected_price=pred["last_unit_price"],
                reason=pred["explanation"],
                is_manual=False,
                needs_estimate=True,
            )
            continue

        if pred["required_quantity"] > 0:
            ShoppingListEntry.objects.create(
                shopping_list=shopping_list,
                item=item,
                name=item.name,
                category=item.category,
                quantity=pred["required_quantity"],
                unit=item.unit,
                expected_price=pred["expected_price"],
                reason=pred["explanation"],
                is_manual=False,
                needs_estimate=False,
            )

    shopping_list.save(update_fields=["updated_at"])
    return shopping_list


@transaction.atomic
def mark_entry_purchased(
    user,
    entry: ShoppingListEntry,
    actual_price: Decimal | float | int | str | None = None,
    expiry_date: date | None = None,
    purchase_date: date | None = None,
    actual_quantity: Decimal | float | int | str | None = None,
) -> Batch:
    """Record a shopping entry as purchased, creating one Batch atomically.

    Idempotent: attempting to mark the same entry twice raises
    AlreadyPurchasedError and never creates a duplicate batch.
    """
    entry = (
        ShoppingListEntry.objects.select_for_update()
        .select_related("shopping_list", "item")
        .get(pk=entry.pk, shopping_list__user=user)
    )

    if entry.purchased or entry.purchased_batch_id is not None:
        raise AlreadyPurchasedError(f"'{entry.name}' is already marked as purchased.")

    price = round_price(entry.expected_price if actual_price is None else actual_price)
    if price < 0:
        raise ValidationError("Actual price cannot be negative.")

    qty = round_qty(entry.quantity if actual_quantity is None else actual_quantity)
    if qty <= 0:
        raise ValidationError("Quantity must be greater than zero.")

    today = timezone.localdate()
    purchase_date = purchase_date or today

    item = entry.item
    if item is None:
        # Match existing active item by case-insensitive name, or create one
        item = Item.objects.filter(user=user, name__iexact=entry.name, is_archived=False).first()
        if item is None:
            item = Item.objects.create(
                user=user,
                name=entry.name,
                category=entry.category or Category.OTHER,
                unit=entry.unit or Unit.PIECE,
                low_stock_threshold=Decimal("0.000"),
            )
        entry.item = item

    batch = add_purchase_batch(
        user=user,
        item=item,
        quantity=qty,
        unit=entry.unit,
        price=price,
        purchase_date=purchase_date,
        expiry_date=expiry_date,
        trigger_alerts=True,
    )

    entry.purchased = True
    entry.purchased_batch = batch
    entry.purchased_price = price
    entry.purchased_at = timezone.now()
    entry.quantity = qty
    entry.save(
        update_fields=[
            "item",
            "purchased",
            "purchased_batch",
            "purchased_price",
            "purchased_at",
            "quantity",
        ]
    )
    return batch


def get_shopping_list_summary(shopping_list: ShoppingList, user) -> dict:
    entries = list(shopping_list.entries.select_related("item").all())
    total_expected = sum((e.expected_price for e in entries), Decimal("0.00"))
    unpurchased_total = sum((e.expected_price for e in entries if not e.purchased), Decimal("0.00"))
    purchased_total = sum(
        ((e.purchased_price if e.purchased_price is not None else e.expected_price) for e in entries if e.purchased),
        Decimal("0.00"),
    )

    budget_obj = Budget.objects.filter(user=user, month=shopping_list.month).first()
    budget_amount = budget_obj.amount if budget_obj else Decimal("0.00")
    spent_this_month = get_monthly_spend(user, shopping_list.month)
    remaining_budget = budget_amount - spent_this_month if budget_amount > 0 else Decimal("0.00")
    projected_after_list = remaining_budget - unpurchased_total if budget_amount > 0 else Decimal("0.00")

    within_budget = True if budget_amount <= 0 else (projected_after_list >= 0)
    list_budget_pct = (
        int(min(100, round((float(spent_this_month + unpurchased_total) / float(budget_amount)) * 100)))
        if budget_amount > 0
        else 0
    )

    return {
        "entries": entries,
        "count": len(entries),
        "unpurchased_count": sum(1 for e in entries if not e.purchased),
        "purchased_count": sum(1 for e in entries if e.purchased),
        "total_expected": round_price(total_expected),
        "unpurchased_total": round_price(unpurchased_total),
        "purchased_total": round_price(purchased_total),
        "budget_amount": round_price(budget_amount),
        "spent_this_month": round_price(spent_this_month),
        "remaining_budget": round_price(remaining_budget),
        "projected_after_list": round_price(projected_after_list),
        "within_budget": within_budget,
        "list_budget_pct": list_budget_pct,
        "needs_estimate_count": sum(1 for e in entries if e.needs_estimate and not e.purchased),
    }
