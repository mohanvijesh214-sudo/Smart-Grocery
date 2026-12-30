"""Database models for Smart Grocery Management System.

Every household-owned entity carries a ForeignKey to ``auth.User`` so strict
per-household data isolation can be enforced at the query layer.
"""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import CheckConstraint, F, Q, UniqueConstraint
from django.db.models.functions import Lower
from django.utils import timezone


class Category(models.TextChoices):
    GRAINS = "grains", "Grains & Flour"
    PULSES = "pulses", "Pulses & Dal"
    DAIRY = "dairy", "Dairy & Eggs"
    VEGETABLES = "vegetables", "Vegetables"
    FRUITS = "fruits", "Fruits"
    OILS_SPICES = "oils_spices", "Oils & Spices"
    BEVERAGES = "beverages", "Beverages"
    SNACKS = "snacks", "Snacks"
    HOUSEHOLD = "household", "Household"
    OTHER = "other", "Other"


class Unit(models.TextChoices):
    KG = "kg", "kg"
    G = "g", "g"
    LITRE = "litre", "Litre"
    ML = "ml", "ml"
    PACKET = "packet", "Packet"
    PIECE = "piece", "Piece"


class StorageLocation(models.TextChoices):
    PANTRY = "Pantry", "Pantry"
    FRIDGE = "Fridge", "Fridge"
    FREEZER = "Freezer", "Freezer"
    SHELF = "Shelf", "Shelf"


class UsageReason(models.TextChoices):
    CONSUMED = "consumed", "Consumed"
    WASTED = "wasted", "Wasted"


class NotificationType(models.TextChoices):
    EXPIRY_7D = "expiry_7d", "Expiring in 7 days"
    EXPIRY_3D = "expiry_3d", "Expiring in 3 days"
    EXPIRY_1D = "expiry_1d", "Expiring tomorrow"
    EXPIRED = "expired", "Expired"
    LOW_STOCK = "low_stock", "Low stock"
    CHECKIN_REMINDER = "checkin_reminder", "Check-in reminder"
    BUDGET_80 = "budget_80", "Budget at 80%"
    BUDGET_100 = "budget_100", "Budget exceeded"


class NotificationSeverity(models.TextChoices):
    URGENT = "urgent", "Urgent"
    WARNING = "warning", "Warning"
    INFO = "info", "Info"


month_validator = RegexValidator(
    regex=r"^\d{4}-(0[1-9]|1[0-2])$",
    message="Month must be in YYYY-MM format.",
)


class HouseholdProfile(models.Model):
    """Household display preferences associated with a user account."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="household_profile",
    )
    household_name = models.CharField(max_length=80, default="My Kitchen")
    email_alerts_enabled = models.BooleanField(default=True)
    safety_buffer_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("10.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.household_name


class Item(models.Model):
    """A grocery item tracked by a household (e.g., Rice, Milk)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="grocery_items",
        db_index=True,
    )
    name = models.CharField(max_length=120)
    category = models.CharField(
        max_length=32,
        choices=Category.choices,
        default=Category.OTHER,
    )
    unit = models.CharField(max_length=16, choices=Unit.choices, default=Unit.KG)
    storage_location = models.CharField(
        max_length=24,
        choices=StorageLocation.choices,
        default=StorageLocation.PANTRY,
    )
    low_stock_threshold = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        default=Decimal("0.000"),
        validators=[MinValueValidator(Decimal("0.000"))],
    )
    manual_monthly_estimate = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.000"))],
    )
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            UniqueConstraint(
                Lower("name"),
                "user",
                condition=Q(is_archived=False),
                name="unique_active_item_name_per_user_ci",
            ),
            CheckConstraint(
                condition=Q(low_stock_threshold__gte=0),
                name="item_low_stock_threshold_non_negative",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "category"]),
            models.Index(fields=["user", "is_archived"]),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.unit})"


class Batch(models.Model):
    """One purchase batch of an Item, tracking its own expiry and price."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="grocery_batches",
        db_index=True,
    )
    item = models.ForeignKey(
        Item,
        on_delete=models.CASCADE,
        related_name="batches",
        db_index=True,
    )
    quantity_bought = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    quantity_remaining = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.000"))],
    )
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    purchase_date = models.DateField(default=timezone.localdate, db_index=True)
    expiry_date = models.DateField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["expiry_date", "purchase_date", "id"]
        constraints = [
            CheckConstraint(
                condition=Q(quantity_bought__gt=0),
                name="batch_quantity_bought_positive",
            ),
            CheckConstraint(
                condition=Q(quantity_remaining__gte=0),
                name="batch_quantity_remaining_non_negative",
            ),
            CheckConstraint(
                condition=Q(quantity_remaining__lte=F("quantity_bought")),
                name="batch_remaining_lte_bought",
            ),
            CheckConstraint(
                condition=Q(price__gte=0),
                name="batch_price_non_negative",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "expiry_date"]),
            models.Index(fields=["user", "purchase_date"]),
        ]

    def __str__(self) -> str:
        exp = self.expiry_date.isoformat() if self.expiry_date else "no expiry"
        return f"{self.item.name}: {self.quantity_remaining}/{self.quantity_bought} {self.item.unit} ({exp})"

    @property
    def unit_price(self) -> Decimal:
        if self.quantity_bought and self.quantity_bought > 0:
            return (self.price / self.quantity_bought).quantize(Decimal("0.01"))
        return Decimal("0.00")

    @property
    def is_expired(self) -> bool:
        return bool(
            self.expiry_date
            and self.expiry_date < timezone.localdate()
            and self.quantity_remaining > 0
        )


class UsageLog(models.Model):
    """A single consumption or wastage event for an Item."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="usage_logs",
        db_index=True,
    )
    item = models.ForeignKey(
        Item,
        on_delete=models.CASCADE,
        related_name="usage_logs",
        db_index=True,
    )
    quantity_used = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    date = models.DateField(default=timezone.localdate, db_index=True)
    reason = models.CharField(
        max_length=16,
        choices=UsageReason.choices,
        default=UsageReason.CONSUMED,
    )
    note = models.CharField(max_length=200, blank=True)
    deductions = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-created_at"]
        constraints = [
            CheckConstraint(
                condition=Q(quantity_used__gt=0),
                name="usage_quantity_positive",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "date", "reason"]),
            models.Index(fields=["item", "date"]),
        ]

    def __str__(self) -> str:
        return f"{self.item.name}: {self.quantity_used} {self.item.unit} ({self.reason})"


class ShoppingList(models.Model):
    """Monthly shopping list per household (unique per user + YYYY-MM)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="shopping_lists",
        db_index=True,
    )
    month = models.CharField(max_length=7, validators=[month_validator])
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-month"]
        constraints = [
            UniqueConstraint(
                fields=["user", "month"],
                name="unique_shopping_list_per_user_month",
            ),
        ]

    def __str__(self) -> str:
        return f"Shopping List {self.month} ({self.user.username})"


class ShoppingListEntry(models.Model):
    """Line item inside a monthly ShoppingList."""

    shopping_list = models.ForeignKey(
        ShoppingList,
        on_delete=models.CASCADE,
        related_name="entries",
    )
    item = models.ForeignKey(
        Item,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shopping_entries",
    )
    name = models.CharField(max_length=120)
    category = models.CharField(
        max_length=32,
        choices=Category.choices,
        default=Category.OTHER,
    )
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    unit = models.CharField(max_length=16, choices=Unit.choices, default=Unit.KG)
    expected_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    reason = models.CharField(max_length=240, blank=True)
    is_manual = models.BooleanField(default=False)
    needs_estimate = models.BooleanField(default=False)
    purchased = models.BooleanField(default=False)
    purchased_batch = models.OneToOneField(
        Batch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_shopping_entry",
    )
    purchased_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    purchased_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["purchased", "name"]
        constraints = [
            CheckConstraint(
                condition=Q(quantity__gt=0),
                name="shopping_entry_quantity_positive",
            ),
            CheckConstraint(
                condition=Q(expected_price__gte=0),
                name="shopping_entry_price_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.quantity} {self.unit})"


class Budget(models.Model):
    """Monthly grocery spending budget per household."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="budgets",
        db_index=True,
    )
    month = models.CharField(max_length=7, validators=[month_validator])
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-month"]
        constraints = [
            UniqueConstraint(
                fields=["user", "month"],
                name="unique_budget_per_user_month",
            ),
            CheckConstraint(
                condition=Q(amount__gt=0),
                name="budget_amount_positive",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.month}: ₹{self.amount}"


class Notification(models.Model):
    """In-app alert with deduplication key and resolution tracking."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
        db_index=True,
    )
    type = models.CharField(max_length=24, choices=NotificationType.choices)
    severity = models.CharField(
        max_length=12,
        choices=NotificationSeverity.choices,
        default=NotificationSeverity.WARNING,
    )
    item = models.ForeignKey(
        Item,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    batch = models.ForeignKey(
        Batch,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    dedupe_key = models.CharField(max_length=140, db_index=True)
    title = models.CharField(max_length=160)
    message = models.TextField()
    read = models.BooleanField(default=False)
    resolved = models.BooleanField(default=False)
    email_sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["resolved", "read", "-created_at"]
        indexes = [
            models.Index(fields=["user", "resolved", "read"]),
            models.Index(fields=["user", "dedupe_key"]),
        ]

    def __str__(self) -> str:
        return f"[{self.type}] {self.title}"
