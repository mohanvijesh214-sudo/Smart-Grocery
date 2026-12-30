"""Thin Django views & HTMX endpoints delegating business logic to services."""
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from grocery.forms import (
    BatchForm,
    BudgetForm,
    EmailLoginForm,
    HouseholdSettingsForm,
    ItemForm,
    MarkPurchasedForm,
    QuickAddGroceryForm,
    RegisterForm,
    ShoppingEntryForm,
    UsageLogForm,
)
from grocery.models import (
    Batch,
    Budget,
    Category,
    HouseholdProfile,
    Item,
    Notification,
    ShoppingList,
    ShoppingListEntry,
    Unit,
    UsageLog,
    UsageReason,
)
from grocery.services.alerts import get_grouped_expiry_batches, refresh_alerts_for_user
from grocery.services.expenses import get_expense_report
from grocery.services.inventory import (
    add_purchase_batch,
    archive_or_delete_item,
    get_inventory_overview,
    get_item_stock_summary,
)
from grocery.services.prediction import next_month_str, predict_item_monthly_need
from grocery.services.smart_input import (
    BARCODE_CATALOG,
    apply_smart_item_action,
    lookup_product,
    parse_voice_command,
)
from grocery.services.shopping import (
    AlreadyPurchasedError,
    generate_monthly_shopping_list,
    get_or_create_shopping_list,
    get_shopping_list_summary,
    mark_entry_purchased,
)
from grocery.services.usage import (
    InsufficientStockError,
    get_usage_trend_series,
    get_weekly_consumption_series,
    log_usage,
    needs_checkin_reminder,
    resolve_batch_usage,
    undo_usage_log,
)

User = get_user_model()

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _safe_redirect(request, candidate: str | None, fallback_name: str, **fallback_kwargs):
    """Redirect only to same-host relative URLs (prevents open redirect attacks)."""
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(candidate)
    if fallback_kwargs:
        return redirect(reverse(fallback_name, kwargs=fallback_kwargs))
    return redirect(fallback_name)


def _valid_month(raw: str | None, default: str | None = None) -> str:
    """Validate YYYY-MM format strictly without assert statements."""
    fallback = default or timezone.localdate().strftime("%Y-%m")
    value = (raw or "").strip()
    if MONTH_RE.fullmatch(value):
        return value
    return fallback


def _parse_finite_decimal(raw: str | None) -> Decimal:
    """Parse a finite Decimal; reject NaN, Infinity, and malformed strings."""
    if raw is None or not str(raw).strip():
        raise ValueError("Empty number")
    val = Decimal(str(raw).strip())
    if not val.is_finite():
        raise ValueError("Number must be finite")
    return val


def _login_rate_key(request, email: str) -> str:
    ip = request.META.get("REMOTE_ADDR", "unknown")
    return f"sg:login_fail:{ip}:{(email or '').strip().lower()}"


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def auth_login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")

    login_form = EmailLoginForm(request=request)
    register_form = RegisterForm()
    active_tab = request.GET.get("tab", "login")

    if request.method == "POST":
        action = request.POST.get("action", "login")
        if action == "register":
            active_tab = "register"
            register_form = RegisterForm(request.POST)
            if register_form.is_valid():
                email = register_form.cleaned_data["email"]
                name = register_form.cleaned_data["name"].strip()
                h_name = register_form.cleaned_data["household_name"].strip() or f"{name.split()[0]}'s Kitchen"
                parts = name.split(" ", 1)
                user = User.objects.create_user(
                    username=email,
                    email=email,
                    password=register_form.cleaned_data["password"],
                    first_name=parts[0],
                    last_name=parts[1] if len(parts) > 1 else "",
                )
                HouseholdProfile.objects.create(user=user, household_name=h_name)
                login(request, user)
                messages.success(request, f"Welcome to {h_name}! Add your first grocery item to get started.")
                return redirect("dashboard")
        else:
            active_tab = "login"
            email_raw = request.POST.get("email", "")
            rate_key = _login_rate_key(request, email_raw)
            max_attempts = getattr(settings, "LOGIN_RATE_LIMIT_MAX", 5)
            window_secs = getattr(settings, "LOGIN_RATE_LIMIT_WINDOW_SECONDS", 900)
            attempts = cache.get(rate_key, 0)
            if attempts >= max_attempts:
                login_form = EmailLoginForm(request=request, data=request.POST)
                login_form.is_valid()
                login_form.add_error(
                    None,
                    "Too many failed sign-in attempts. Please wait 15 minutes and try again.",
                )
                return render(
                    request,
                    "registration/login.html",
                    {
                        "login_form": login_form,
                        "register_form": register_form,
                        "active_tab": active_tab,
                    },
                    status=429,
                )

            login_form = EmailLoginForm(request=request, data=request.POST)
            if login_form.is_valid():
                cache.delete(rate_key)
                login(request, login_form.get_user())
                messages.success(request, "Welcome back! Your kitchen overview is ready.")
                return _safe_redirect(request, request.GET.get("next"), "dashboard")
            cache.set(rate_key, attempts + 1, timeout=window_secs)

    return render(
        request,
        "registration/login.html",
        {
            "login_form": login_form,
            "register_form": register_form,
            "active_tab": active_tab,
        },
    )


def auth_register_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    return redirect("/login/?tab=register")


@require_POST
def auth_logout_view(request):
    logout(request)
    messages.info(request, "You have been signed out.")
    return redirect("login")


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@login_required
def dashboard_view(request):
    today = timezone.localdate()
    month = today.strftime("%Y-%m")
    refresh_alerts_for_user(request.user, today=today)

    inventory = get_inventory_overview(request.user, today=today)
    expense = get_expense_report(request.user, month=month, today=today)
    expiry_groups = get_grouped_expiry_batches(request.user, today=today)
    weekly = get_weekly_consumption_series(request.user, today=today)
    shopping_list = get_or_create_shopping_list(request.user, month)
    shopping_summary = get_shopping_list_summary(shopping_list, request.user)
    remind_checkin, days_since = needs_checkin_reminder(request.user, today=today)

    notifications = list(
        Notification.objects.filter(user=request.user, resolved=False)
        .order_by("read", "-created_at")[:6]
    )

    greeting_hour = timezone.localtime().hour
    greeting = "Good morning" if greeting_hour < 12 else ("Good afternoon" if greeting_hour < 17 else "Good evening")

    return render(
        request,
        "grocery/dashboard.html",
        {
            "active_nav": "dashboard",
            "greeting": greeting,
            "today": today,
            "month": month,
            "inv_counts": inventory["counts"],
            "expense": expense,
            "expiry_groups": expiry_groups,
            "weekly": weekly,
            "shopping_summary": shopping_summary,
            "notifications": notifications,
            "remind_checkin": remind_checkin,
            "days_since_checkin": days_since,
            "existing_items": Item.objects.filter(user=request.user, is_archived=False).order_by("name"),
        },
    )


@login_required
@require_POST
def refresh_alerts_view(request):
    res = refresh_alerts_for_user(request.user, send_emails=False)
    messages.success(
        request,
        f"Alerts refreshed ({res['active_total']} active, {res['created']} new).",
    )
    return _safe_redirect(request, request.POST.get("next"), "dashboard")


@login_required
@require_POST
def mark_notification_read_view(request, pk: int):
    notif = get_object_or_404(Notification, pk=pk, user=request.user)
    notif.read = True
    notif.save(update_fields=["read"])
    if request.headers.get("HX-Request"):
        return HttpResponse("")
    return _safe_redirect(request, request.POST.get("next"), "dashboard")


@login_required
@require_POST
def mark_all_notifications_read_view(request):
    Notification.objects.filter(user=request.user, resolved=False, read=False).update(read=True)
    messages.success(request, "All notifications marked as read.")
    return _safe_redirect(request, request.POST.get("next"), "dashboard")


# ---------------------------------------------------------------------------
# Inventory & Quick Add
# ---------------------------------------------------------------------------

@login_required
def inventory_view(request):
    search = request.GET.get("q", "").strip()
    category = request.GET.get("category", "").strip()
    status = request.GET.get("status", "").strip()

    overview = get_inventory_overview(
        request.user,
        search=search,
        category=category,
        status=status,
    )
    context = {
        "active_nav": "inventory",
        "items": overview["items"],
        "counts": overview["counts"],
        "search": search,
        "selected_category": category,
        "selected_status": status,
        "categories": Category.choices,
        "storage_choices": Item._meta.get_field("storage_location").choices,
        "quick_add_form": QuickAddGroceryForm(),
        "item_form": ItemForm(user=request.user),
        "existing_items": Item.objects.filter(user=request.user, is_archived=False).order_by("name"),
    }
    if request.headers.get("HX-Request") and request.GET.get("partial") == "table":
        return render(request, "grocery/partials/inventory_rows.html", context)
    return render(request, "grocery/inventory.html", context)


@login_required
@require_POST
def quick_add_grocery_view(request):
    form = QuickAddGroceryForm(request.POST)
    next_url = request.POST.get("next")
    if not form.is_valid():
        first_err = next(iter(form.errors.values()))[0] if form.errors else "Please check your entries."
        messages.error(request, f"Could not add grocery: {first_err}")
        return _safe_redirect(request, next_url, "inventory")

    data = form.cleaned_data
    name = data["name"].strip()
    try:
        with transaction.atomic():
            item = Item.objects.filter(user=request.user, name__iexact=name, is_archived=False).first()
            created_item = False
            if item is None:
                item = Item.objects.create(
                    user=request.user,
                    name=name,
                    category=data["category"],
                    unit=data["unit"],
                    storage_location=data["storage_location"],
                    low_stock_threshold=data.get("low_stock_threshold") or Decimal("0.000"),
                )
                created_item = True

            add_purchase_batch(
                user=request.user,
                item=item,
                quantity=data["quantity"],
                unit=data["unit"],
                price=data["price"],
                purchase_date=data["purchase_date"],
                expiry_date=data.get("expiry_date"),
            )
        verb = "Added" if created_item else "Restocked"
        messages.success(request, f"{verb} {data['quantity'].normalize()} {data['unit']} of {item.name}.")
    except ValidationError as exc:
        messages.error(request, exc.message if hasattr(exc, "message") else str(exc))
    return _safe_redirect(request, next_url, "inventory")


@login_required
def item_detail_view(request, pk: int):
    item = get_object_or_404(Item, pk=pk, user=request.user, is_archived=False)
    summary = get_item_stock_summary(item)
    prediction = predict_item_monthly_need(item)
    batches = item.batches.all().order_by("expiry_date", "purchase_date", "id")
    logs = item.usage_logs.all()[:20]

    item_form = ItemForm(instance=item, user=request.user)
    batch_form = BatchForm(item=item)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "edit_item":
            item_form = ItemForm(request.POST, instance=item, user=request.user)
            if item_form.is_valid():
                item_form.save()
                refresh_alerts_for_user(request.user)
                messages.success(request, f"Updated {item.name}.")
                return redirect("item_detail", pk=item.pk)
        elif action == "add_batch":
            batch_form = BatchForm(request.POST, item=item)
            if batch_form.is_valid():
                try:
                    add_purchase_batch(
                        user=request.user,
                        item=item,
                        quantity=batch_form.cleaned_data["quantity_bought"],
                        unit=batch_form.cleaned_data.get("unit") or item.unit,
                        price=batch_form.cleaned_data["price"],
                        purchase_date=batch_form.cleaned_data["purchase_date"],
                        expiry_date=batch_form.cleaned_data.get("expiry_date"),
                    )
                    messages.success(request, f"Added new purchase batch for {item.name}.")
                    return redirect("item_detail", pk=item.pk)
                except ValidationError as exc:
                    batch_form.add_error(None, exc.message if hasattr(exc, "message") else str(exc))
        elif action == "save_estimate":
            est = request.POST.get("manual_monthly_estimate", "").strip()
            try:
                val = _parse_finite_decimal(est)
                if val < 0:
                    raise ValueError
                item.manual_monthly_estimate = val
                item.save(update_fields=["manual_monthly_estimate", "updated_at"])
                messages.success(request, f"Saved monthly estimate for {item.name}.")
                return redirect("item_detail", pk=item.pk)
            except (ValueError, InvalidOperation):
                messages.error(request, "Please enter a valid positive number.")

    return render(
        request,
        "grocery/inventory_item_detail.html",
        {
            "active_nav": "inventory",
            "item": item,
            "summary": summary,
            "prediction": prediction,
            "batches": batches,
            "logs": logs,
            "item_form": item_form,
            "batch_form": batch_form,
        },
    )


@login_required
@require_POST
def delete_item_view(request, pk: int):
    item = get_object_or_404(Item, pk=pk, user=request.user)
    name = item.name
    outcome = archive_or_delete_item(request.user, item)
    if outcome == "archived":
        messages.success(request, f"Removed {name} from inventory (past expense reports kept intact).")
    else:
        messages.success(request, f"Deleted {name}.")
    return redirect("inventory")


@login_required
@require_POST
def update_batch_expiry_view(request, pk: int):
    batch = get_object_or_404(Batch, pk=pk, user=request.user)
    new_date = request.POST.get("expiry_date", "").strip()
    if new_date:
        try:
            parsed = date.fromisoformat(new_date)
            if parsed < batch.purchase_date:
                messages.error(request, "Expiry date cannot be before purchase date.")
            else:
                batch.expiry_date = parsed
                batch.save(update_fields=["expiry_date"])
                refresh_alerts_for_user(request.user)
                messages.success(request, f"Updated expiry date for {batch.item.name}.")
        except ValueError:
            messages.error(request, "Invalid date format.")
    else:
        batch.expiry_date = None
        batch.save(update_fields=["expiry_date"])
        refresh_alerts_for_user(request.user)
        messages.success(request, f"Cleared expiry date for {batch.item.name}.")
    return _safe_redirect(request, request.POST.get("next"), "item_detail", pk=batch.item_id)


# ---------------------------------------------------------------------------
# Usage History & Fast Check-In
# ---------------------------------------------------------------------------

@login_required
def usage_history_view(request):
    today = timezone.localdate()
    filter_item_id = request.GET.get("item", "").strip()
    item_id_int = int(filter_item_id) if filter_item_id.isdigit() else None

    overview = get_inventory_overview(request.user, today=today)
    in_stock_items = [s for s in overview["items"] if s["usable_stock"] > 0]

    logs_qs = UsageLog.objects.filter(user=request.user).select_related("item")
    if item_id_int:
        logs_qs = logs_qs.filter(item_id=item_id_int)
    logs = logs_qs[:40]

    trend = get_usage_trend_series(request.user, item_id=item_id_int, days=14, today=today)
    remind_checkin, days_since = needs_checkin_reminder(request.user, today=today)

    return render(
        request,
        "grocery/usage_history.html",
        {
            "active_nav": "usage",
            "in_stock_items": in_stock_items,
            "all_items": [s["item"] for s in overview["items"]],
            "logs": logs,
            "filter_item_id": item_id_int,
            "trend_data": trend,
            "remind_checkin": remind_checkin,
            "days_since_checkin": days_since,
            "today": today,
            "unit_choices": Unit.choices,
        },
    )


@login_required
@require_POST
def log_usage_view(request):
    form = UsageLogForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please enter a valid positive quantity.")
        return redirect("usage_history")

    item = get_object_or_404(Item, pk=form.cleaned_data["item_id"], user=request.user, is_archived=False)
    try:
        log = log_usage(
            user=request.user,
            item=item,
            quantity=form.cleaned_data["quantity"],
            unit=form.cleaned_data.get("unit") or item.unit,
            usage_date=form.cleaned_data.get("date") or timezone.localdate(),
            reason=form.cleaned_data["reason"],
            note=form.cleaned_data.get("note", ""),
        )
        summary = get_item_stock_summary(item)
        verb = "used" if log.reason == UsageReason.CONSUMED else "wasted"
        messages.success(
            request,
            f"Logged {log.quantity_used.normalize()} {item.unit} {verb} of {item.name}. "
            f"{summary['usable_stock'].normalize()} {item.unit} remaining.",
        )
    except (InsufficientStockError, ValidationError) as exc:
        messages.error(request, exc.message if hasattr(exc, "message") else str(exc))

    return _safe_redirect(request, request.POST.get("next"), "usage_history")


@login_required
@require_POST
def undo_usage_view(request, pk: int):
    log = get_object_or_404(UsageLog, pk=pk, user=request.user)
    item_name = log.item.name
    qty = log.quantity_used.normalize()
    unit = log.item.unit
    undo_usage_log(request.user, log)
    messages.success(request, f"Undid entry: restored {qty} {unit} of {item_name}.")
    return redirect("usage_history")


# ---------------------------------------------------------------------------
# Shopping List
# ---------------------------------------------------------------------------

@login_required
def shopping_list_view(request):
    today = timezone.localdate()
    month = _valid_month(request.GET.get("month"), today.strftime("%Y-%m"))

    shopping_list = get_or_create_shopping_list(request.user, month)
    summary = get_shopping_list_summary(shopping_list, request.user)

    return render(
        request,
        "grocery/shopping_list.html",
        {
            "active_nav": "shopping",
            "month": month,
            "next_month": next_month_str(today),
            "shopping_list": shopping_list,
            "summary": summary,
            "entry_form": ShoppingEntryForm(),
            "purchase_form": MarkPurchasedForm(),
            "today": today,
            "categories": Category.choices,
            "unit_choices": Unit.choices,
        },
    )


@login_required
@require_POST
def generate_shopping_list_view(request):
    raw_month = request.POST.get("month")
    month = _valid_month(raw_month)
    if raw_month and raw_month.strip() != month:
        messages.error(request, "Invalid month format. Showing current month instead.")
        return redirect(f"/shopping-list/?month={month}")
    generate_monthly_shopping_list(request.user, month)
    messages.success(request, f"Generated monthly shopping list for {month} from usage predictions.")
    return redirect(f"/shopping-list/?month={month}")


@login_required
@require_POST
def add_shopping_entry_view(request):
    month = _valid_month(request.POST.get("month"))
    shopping_list = get_or_create_shopping_list(request.user, month)
    form = ShoppingEntryForm(request.POST)
    if form.is_valid():
        entry = form.save(commit=False)
        entry.shopping_list = shopping_list
        entry.is_manual = True
        entry.reason = "Added manually"
        entry.save()
        messages.success(request, f"Added {entry.name} to your shopping list.")
    else:
        messages.error(request, "Please check the item name, quantity, and expected price.")
    return redirect(f"/shopping-list/?month={month}")


@login_required
@require_POST
def update_shopping_entry_view(request, pk: int):
    entry = get_object_or_404(ShoppingListEntry, pk=pk, shopping_list__user=request.user)
    if entry.purchased:
        messages.info(request, "Purchased items cannot be edited.")
        return redirect(f"/shopping-list/?month={entry.shopping_list.month}")
    try:
        was_needs_estimate = entry.needs_estimate
        if "quantity" in request.POST:
            qty = _parse_finite_decimal(request.POST["quantity"])
            if qty <= 0:
                raise ValueError
            entry.quantity = qty
        if "expected_price" in request.POST:
            price = _parse_finite_decimal(request.POST["expected_price"])
            if price < 0:
                raise ValueError
            entry.expected_price = price
        entry.needs_estimate = False
        entry.save(update_fields=["quantity", "expected_price", "needs_estimate"])
        # Save manual estimate only for items that actually lacked enough history
        if was_needs_estimate and entry.item:
            entry.item.manual_monthly_estimate = entry.quantity
            entry.item.save(update_fields=["manual_monthly_estimate"])
        if request.headers.get("HX-Request"):
            summary = get_shopping_list_summary(entry.shopping_list, request.user)
            return render(
                request,
                "grocery/partials/shopping_totals.html",
                {"summary": summary, "month": entry.shopping_list.month},
            )
        messages.success(request, f"Updated {entry.name}.")
    except (ValueError, InvalidOperation):
        messages.error(request, "Please enter valid positive values.")
    return redirect(f"/shopping-list/?month={entry.shopping_list.month}")


@login_required
@require_POST
def delete_shopping_entry_view(request, pk: int):
    entry = get_object_or_404(ShoppingListEntry, pk=pk, shopping_list__user=request.user)
    month = entry.shopping_list.month
    name = entry.name
    entry.delete()
    messages.success(request, f"Removed {name} from the shopping list.")
    return redirect(f"/shopping-list/?month={month}")


@login_required
@require_POST
def mark_shopping_purchased_view(request, pk: int):
    entry = get_object_or_404(ShoppingListEntry, pk=pk, shopping_list__user=request.user)
    month = entry.shopping_list.month
    form = MarkPurchasedForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please check the quantity, price, and expiry date.")
        return redirect(f"/shopping-list/?month={month}")
    try:
        batch = mark_entry_purchased(
            user=request.user,
            entry=entry,
            actual_price=form.cleaned_data["actual_price"],
            expiry_date=form.cleaned_data.get("expiry_date"),
            purchase_date=form.cleaned_data["purchase_date"],
            actual_quantity=form.cleaned_data["actual_quantity"],
        )
        messages.success(
            request,
            f"Purchased {entry.name}! Added {batch.quantity_bought.normalize()} {batch.item.unit} "
            f"to inventory and recorded ₹{batch.price:,.0f} in expenses.",
        )
    except (AlreadyPurchasedError, ValidationError) as exc:
        messages.warning(request, exc.message if hasattr(exc, "message") else str(exc))
    return redirect(f"/shopping-list/?month={month}")


# ---------------------------------------------------------------------------
# Expiry Alerts
# ---------------------------------------------------------------------------

@login_required
def expiry_alerts_view(request):
    today = timezone.localdate()
    refresh_alerts_for_user(request.user, today=today)
    groups = get_grouped_expiry_batches(request.user, today=today)
    return render(
        request,
        "grocery/expiry_alerts.html",
        {
            "active_nav": "expiry",
            "groups": groups,
            "today": today,
        },
    )


@login_required
@require_POST
def resolve_batch_view(request, pk: int):
    batch = get_object_or_404(Batch, pk=pk, user=request.user)
    reason = request.POST.get("reason", UsageReason.CONSUMED)
    raw_qty = request.POST.get("quantity", "").strip()
    try:
        qty = _parse_finite_decimal(raw_qty) if raw_qty else None
    except (ValueError, InvalidOperation):
        messages.error(request, "Please enter a valid positive number for quantity.")
        return redirect("expiry_alerts")
    try:
        log = resolve_batch_usage(
            user=request.user,
            batch=batch,
            reason=reason,
            quantity=qty,
        )
        label = "used" if reason == UsageReason.CONSUMED else "wasted"
        messages.success(
            request,
            f"Marked {log.quantity_used.normalize()} {batch.item.unit} of {batch.item.name} as {label}.",
        )
    except (InsufficientStockError, ValidationError) as exc:
        messages.error(request, exc.message if hasattr(exc, "message") else str(exc))
    return redirect("expiry_alerts")


# ---------------------------------------------------------------------------
# Expenses & Settings
# ---------------------------------------------------------------------------

@login_required
def expenses_view(request):
    today = timezone.localdate()
    month = _valid_month(request.GET.get("month"), today.strftime("%Y-%m"))

    report = get_expense_report(request.user, month=month, today=today)
    budget_form = BudgetForm(initial={"month": month, "amount": report["budget_amount"] or ""})

    return render(
        request,
        "grocery/expenses.html",
        {
            "active_nav": "expenses",
            "report": report,
            "budget_form": budget_form,
            "trend_data": {
                "labels": report["trend_labels"],
                "values": report["trend_values"],
                "budgets": report["trend_budgets"],
            },
            "cat_data": {
                "labels": report["cat_chart_labels"],
                "values": report["cat_chart_values"],
            },
        },
    )


@login_required
@require_POST
def set_budget_view(request):
    form = BudgetForm(request.POST)
    month = _valid_month(request.POST.get("month"))
    if form.is_valid():
        Budget.objects.update_or_create(
            user=request.user,
            month=form.cleaned_data["month"],
            defaults={"amount": form.cleaned_data["amount"]},
        )
        refresh_alerts_for_user(request.user)
        messages.success(
            request,
            f"Monthly budget for {form.cleaned_data['month']} updated to ₹{form.cleaned_data['amount']:,.0f}.",
        )
    else:
        first_err = next(iter(form.errors.values()))[0] if form.errors else "Please enter a valid budget amount."
        messages.error(request, first_err)
    return redirect(f"/expenses/?month={month}")


@login_required
def settings_view(request):
    profile, _ = HouseholdProfile.objects.get_or_create(
        user=request.user,
        defaults={"household_name": f"{request.user.first_name or request.user.username}'s Kitchen"},
    )
    if request.method == "POST":
        form = HouseholdSettingsForm(request.POST, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, "Kitchen settings saved.")
            return redirect("settings")
    else:
        form = HouseholdSettingsForm(instance=profile)
    return render(
        request,
        "grocery/settings.html",
        {"active_nav": "settings", "form": form, "profile": profile},
    )


# ---------------------------------------------------------------------------
# Smart Voice Assistant & Product Scanner API
# ---------------------------------------------------------------------------

def _read_json_body(request) -> dict:
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
        return payload if isinstance(payload, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


@login_required
@require_POST
def smart_parse_voice_view(request):
    payload = _read_json_body(request)
    transcript = str(payload.get("transcript") or request.POST.get("transcript") or "").strip()
    if len(transcript) > 300:
        return JsonResponse({"ok": False, "error": "Voice command is too long."}, status=400)
    parsed = parse_voice_command(request.user, transcript)
    return JsonResponse({"ok": True, **parsed})


@login_required
@require_POST
def smart_lookup_product_view(request):
    payload = _read_json_body(request)
    query = str(payload.get("query") or request.POST.get("query") or "").strip()
    if not query:
        return JsonResponse({"ok": False, "error": "Please scan a barcode or enter a product name."}, status=400)
    try:
        product = lookup_product(request.user, query)
        return JsonResponse({"ok": True, "product": product})
    except ValidationError as exc:
        msg = exc.message if hasattr(exc, "message") else str(exc)
        return JsonResponse({"ok": False, "error": msg}, status=400)


@login_required
@require_POST
def smart_add_item_view(request):
    payload = _read_json_body(request) if request.content_type == "application/json" else request.POST
    target = str(payload.get("target") or "shopping_list").strip()
    name = str(payload.get("name") or "").strip()
    category = str(payload.get("category") or Category.OTHER).strip()
    unit = str(payload.get("unit") or Unit.PIECE).strip()
    storage_location = str(payload.get("storage_location") or "Pantry").strip()
    raw_qty = str(payload.get("quantity") or "1").strip()
    raw_price = str(payload.get("price") or "0").strip()
    raw_expiry = str(payload.get("expiry_date") or "").strip()
    month = _valid_month(payload.get("month"))

    try:
        qty = _parse_finite_decimal(raw_qty)
        price = _parse_finite_decimal(raw_price) if raw_price else Decimal("0.00")
        exp_date = date.fromisoformat(raw_expiry) if raw_expiry else None
        result = apply_smart_item_action(
            request.user,
            target=target,
            name=name,
            category=category,
            unit=unit,
            storage_location=storage_location,
            quantity=qty,
            price=price,
            expiry_date=exp_date,
            month=month,
        )
        dest_label = " & ".join(result["added_to"])
        msg = f"Added {result['quantity']} {result['unit']} {result['name']} to {dest_label} (est. expiry {result['expiry_date']})."
        if request.content_type == "application/json" or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"ok": True, "message": msg, "result": result})
        messages.success(request, msg)
        return _safe_redirect(request, request.POST.get("next"), "shopping_list" if target == "shopping_list" else "inventory")
    except (ValidationError, ValueError, InvalidOperation) as exc:
        msg = exc.message if hasattr(exc, "message") else str(exc)
        if request.content_type == "application/json" or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"ok": False, "error": msg}, status=400)
        messages.error(request, f"Could not add product: {msg}")
        return _safe_redirect(request, request.POST.get("next"), "dashboard")


@login_required
def scanner_page_view(request):
    samples = [
        {"barcode": code, "name": info["name"], "shelf_life_days": info["shelf_life_days"]}
        for code, info in list(BARCODE_CATALOG.items())[:6]
    ]
    return render(
        request,
        "grocery/scanner.html",
        {
            "active_nav": "scanner",
            "sample_barcodes": samples,
            "categories": Category.choices,
            "unit_choices": Unit.choices,
        },
    )
