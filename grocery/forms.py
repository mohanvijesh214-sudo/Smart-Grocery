"""Validated Django forms for all Smart Grocery modules."""
from decimal import Decimal

from django import forms
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils import timezone

from grocery.models import (
    Batch,
    Budget,
    Category,
    HouseholdProfile,
    Item,
    ShoppingListEntry,
    StorageLocation,
    Unit,
    UsageReason,
)

User = get_user_model()

INPUT_CLS = (
    "w-full rounded-xl border border-outline/40 bg-surface-card px-4 py-2.5 "
    "text-base text-on-surface placeholder:text-on-surface-muted/70 "
    "focus:border-brand-green focus:outline-none focus:ring-2 focus:ring-brand-green/25 "
    "transition-colors"
)


class StyledFormMixin:
    def _apply_styles(self):
        for name, field in self.fields.items():
            widget = field.widget
            if isinstance(widget, (forms.CheckboxInput,)):
                widget.attrs.setdefault("class", "h-5 w-5 rounded border-outline/40 text-brand-green focus:ring-brand-green")
            else:
                existing = widget.attrs.get("class", "")
                widget.attrs["class"] = f"{INPUT_CLS} {existing}".strip()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._apply_styles()


class RegisterForm(StyledFormMixin, forms.Form):
    name = forms.CharField(
        label="Your name",
        min_length=2,
        max_length=60,
        widget=forms.TextInput(attrs={"placeholder": "Meera Sharma", "autocomplete": "name"}),
    )
    household_name = forms.CharField(
        label="Kitchen / household name",
        max_length=80,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Sharma Kitchen"}),
    )
    email = forms.EmailField(
        label="Email address",
        widget=forms.EmailInput(attrs={"placeholder": "meera@sharmafamily.in", "autocomplete": "email"}),
    )
    password = forms.CharField(
        label="Password",
        min_length=8,
        widget=forms.PasswordInput(attrs={"placeholder": "At least 8 characters", "autocomplete": "new-password"}),
    )
    password_confirm = forms.CharField(
        label="Confirm password",
        widget=forms.PasswordInput(attrs={"placeholder": "Repeat password", "autocomplete": "new-password"}),
    )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists() or User.objects.filter(username__iexact=email).exists():
            raise ValidationError("An account with this email address already exists.")
        return email

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("password")
        p2 = cleaned.get("password_confirm")
        if p1 and p2 and p1 != p2:
            self.add_error("password_confirm", "Passwords do not match.")
        if p1:
            dummy_user = User(
                username=cleaned.get("email", ""),
                email=cleaned.get("email", ""),
                first_name=cleaned.get("name", ""),
            )
            try:
                validate_password(p1, user=dummy_user)
            except ValidationError as exc:
                self.add_error("password", exc)
        return cleaned


class EmailLoginForm(StyledFormMixin, forms.Form):
    email = forms.EmailField(
        label="Email address",
        widget=forms.EmailInput(attrs={"placeholder": "meera@sharmafamily.in", "autocomplete": "email"}),
    )
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(attrs={"placeholder": "Enter your password", "autocomplete": "current-password"}),
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user_cache = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        email = (cleaned.get("email") or "").strip().lower()
        password = cleaned.get("password") or ""
        if email and password:
            user = authenticate(self.request, username=email, password=password)
            if user is None:
                # Allow login by matching email field if username differs (e.g., seeded/admin user)
                match = User.objects.filter(email__iexact=email).first()
                if match:
                    user = authenticate(self.request, username=match.username, password=password)
            # Generic failure message (SRS FR-09)
            if user is None or not user.is_active:
                raise ValidationError("Email or password is incorrect. Please try again.")
            self.user_cache = user
        return cleaned

    def get_user(self):
        return self.user_cache


class ItemForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Item
        fields = [
            "name",
            "category",
            "unit",
            "storage_location",
            "low_stock_threshold",
            "manual_monthly_estimate",
        ]
        labels = {
            "low_stock_threshold": "Low stock alert level",
            "manual_monthly_estimate": "Manual monthly estimate (optional)",
        }
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "e.g., Aashirvaad Whole Wheat Atta"}),
            "low_stock_threshold": forms.NumberInput(attrs={"step": "0.1", "min": "0"}),
            "manual_monthly_estimate": forms.NumberInput(attrs={"step": "0.1", "min": "0", "placeholder": "Used when < 14 days history"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self._lock_unit = bool(
            self.instance
            and self.instance.pk
            and (self.instance.batches.exists() or self.instance.usage_logs.exists())
        )
        if self._lock_unit:
            self.fields["unit"].disabled = True
            self.fields["unit"].help_text = "Unit cannot be changed after batches or usage exist."

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise ValidationError("Item name is required.")
        qs = Item.objects.filter(user=self.user, name__iexact=name, is_archived=False)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError(f"You already have '{name}' in your inventory.")
        return name


class QuickAddGroceryForm(StyledFormMixin, forms.Form):
    """Single-step Quick Add: creates or reuses an item AND adds a purchase batch."""

    name = forms.CharField(
        label="Grocery name",
        max_length=120,
        widget=forms.TextInput(attrs={"placeholder": "e.g., Amul Taaza Fresh Milk", "list": "existing-items-list"}),
    )
    category = forms.ChoiceField(choices=Category.choices, initial=Category.OTHER)
    storage_location = forms.ChoiceField(choices=StorageLocation.choices, initial=StorageLocation.PANTRY)
    quantity = forms.DecimalField(
        min_value=Decimal("0.001"),
        max_digits=10,
        decimal_places=3,
        widget=forms.NumberInput(attrs={"step": "any", "placeholder": "2"}),
    )
    unit = forms.ChoiceField(choices=Unit.choices, initial=Unit.KG)
    price = forms.DecimalField(
        label="Total price paid (₹)",
        min_value=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"step": "0.01", "placeholder": "120"}),
    )
    purchase_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    expiry_date = forms.DateField(
        required=False,
        label="Expiry date (optional)",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    low_stock_threshold = forms.DecimalField(
        required=False,
        min_value=Decimal("0.000"),
        max_digits=10,
        decimal_places=3,
        label="Low stock alert (optional)",
        widget=forms.NumberInput(attrs={"step": "any", "placeholder": "0.5"}),
    )

    def clean(self):
        cleaned = super().clean()
        p_date = cleaned.get("purchase_date")
        e_date = cleaned.get("expiry_date")
        today = timezone.localdate()
        if p_date and p_date > today:
            self.add_error("purchase_date", "Purchase date cannot be in the future.")
        if p_date and e_date and e_date < p_date:
            self.add_error("expiry_date", "Expiry date cannot be before purchase date.")
        return cleaned


class BatchForm(StyledFormMixin, forms.ModelForm):
    unit = forms.ChoiceField(choices=Unit.choices, required=False, label="Unit")

    class Meta:
        model = Batch
        fields = ["quantity_bought", "price", "purchase_date", "expiry_date"]
        labels = {
            "quantity_bought": "Quantity",
            "price": "Total price paid (₹)",
        }
        widgets = {
            "quantity_bought": forms.NumberInput(attrs={"step": "any", "min": "0.001"}),
            "price": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            "purchase_date": forms.DateInput(attrs={"type": "date"}),
            "expiry_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, item: Item | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if item:
            self.fields["unit"].initial = item.unit
        if not self.instance.pk:
            self.fields["purchase_date"].initial = timezone.localdate()

    def clean(self):
        cleaned = super().clean()
        p_date = cleaned.get("purchase_date")
        e_date = cleaned.get("expiry_date")
        today = timezone.localdate()
        if p_date and p_date > today:
            self.add_error("purchase_date", "Purchase date cannot be in the future.")
        if p_date and e_date and e_date < p_date:
            self.add_error("expiry_date", "Expiry date cannot be before purchase date.")
        return cleaned


class UsageLogForm(StyledFormMixin, forms.Form):
    item_id = forms.IntegerField(widget=forms.HiddenInput())
    quantity = forms.DecimalField(
        min_value=Decimal("0.001"),
        max_digits=10,
        decimal_places=3,
    )
    unit = forms.ChoiceField(choices=Unit.choices, required=False)
    date = forms.DateField(
        initial=timezone.localdate,
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    reason = forms.ChoiceField(choices=UsageReason.choices, initial=UsageReason.CONSUMED)
    note = forms.CharField(max_length=200, required=False)


class ShoppingEntryForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = ShoppingListEntry
        fields = ["name", "category", "quantity", "unit", "expected_price"]
        labels = {"expected_price": "Expected price (₹)"}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "e.g., Fortune Sunlite Oil"}),
            "quantity": forms.NumberInput(attrs={"step": "any", "min": "0.001"}),
            "expected_price": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
        }


class MarkPurchasedForm(StyledFormMixin, forms.Form):
    actual_quantity = forms.DecimalField(
        label="Quantity bought",
        min_value=Decimal("0.001"),
        max_digits=10,
        decimal_places=3,
        widget=forms.NumberInput(attrs={"step": "any"}),
    )
    actual_price = forms.DecimalField(
        label="Actual price paid (₹)",
        min_value=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "0.01"}),
    )
    purchase_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    expiry_date = forms.DateField(
        required=False,
        label="Expiry date (optional)",
        widget=forms.DateInput(attrs={"type": "date"}),
    )

    def clean(self):
        cleaned = super().clean()
        p_date = cleaned.get("purchase_date")
        e_date = cleaned.get("expiry_date")
        if p_date and p_date > timezone.localdate():
            self.add_error("purchase_date", "Purchase date cannot be in the future.")
        if p_date and e_date and e_date < p_date:
            self.add_error("expiry_date", "Expiry date cannot be before purchase date.")
        return cleaned


class BudgetForm(StyledFormMixin, forms.Form):
    month = forms.RegexField(
        regex=r"^\d{4}-(0[1-9]|1[0-2])$",
        max_length=7,
        widget=forms.HiddenInput(),
        error_messages={"invalid": "Month must be in YYYY-MM format."},
    )
    amount = forms.DecimalField(
        label="Monthly budget (₹)",
        min_value=Decimal("1.00"),
        max_digits=10,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "1", "min": "1", "placeholder": "9000"}),
    )


class HouseholdSettingsForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = HouseholdProfile
        fields = ["household_name", "email_alerts_enabled", "safety_buffer_percent"]
        labels = {
            "household_name": "Household / kitchen name",
            "email_alerts_enabled": "Send email alerts for expiring items & budget limits",
            "safety_buffer_percent": "Prediction safety buffer (%)",
        }

    def clean_safety_buffer_percent(self):
        val = self.cleaned_data.get("safety_buffer_percent")
        if val is not None and (val < 0 or val > 100):
            raise ValidationError("Safety buffer must be between 0% and 100%.")
        return val
