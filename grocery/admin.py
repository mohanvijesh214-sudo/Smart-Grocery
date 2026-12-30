from django.contrib import admin

from .models import (
    Batch,
    Budget,
    HouseholdProfile,
    Item,
    Notification,
    ShoppingList,
    ShoppingListEntry,
    UsageLog,
)


@admin.register(HouseholdProfile)
class HouseholdProfileAdmin(admin.ModelAdmin):
    list_display = ("household_name", "user", "email_alerts_enabled", "safety_buffer_percent")


class BatchInline(admin.TabularInline):
    model = Batch
    extra = 0


@admin.register(Item)
class ItemAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "category", "unit", "low_stock_threshold", "is_archived")
    list_filter = ("category", "unit", "is_archived")
    search_fields = ("name",)
    inlines = [BatchInline]


@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = ("item", "user", "quantity_remaining", "quantity_bought", "price", "purchase_date", "expiry_date")
    list_filter = ("purchase_date", "expiry_date")


@admin.register(UsageLog)
class UsageLogAdmin(admin.ModelAdmin):
    list_display = ("item", "user", "quantity_used", "reason", "date")
    list_filter = ("reason", "date")


class ShoppingListEntryInline(admin.TabularInline):
    model = ShoppingListEntry
    extra = 0


@admin.register(ShoppingList)
class ShoppingListAdmin(admin.ModelAdmin):
    list_display = ("month", "user", "updated_at")
    inlines = [ShoppingListEntryInline]


@admin.register(Budget)
class BudgetAdmin(admin.ModelAdmin):
    list_display = ("month", "user", "amount", "updated_at")


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "type", "severity", "read", "resolved", "created_at")
    list_filter = ("type", "severity", "read", "resolved")
