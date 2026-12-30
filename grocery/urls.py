"""URL routing for Smart Grocery Management System."""
from django.urls import path

from . import views

urlpatterns = [
    # Authentication
    path("login/", views.auth_login_view, name="login"),
    path("register/", views.auth_register_view, name="register"),
    path("logout/", views.auth_logout_view, name="logout"),

    # Dashboard
    path("", views.dashboard_view, name="dashboard"),
    path("alerts/refresh/", views.refresh_alerts_view, name="refresh_alerts"),
    path("notifications/<int:pk>/read/", views.mark_notification_read_view, name="notification_read"),
    path("notifications/read-all/", views.mark_all_notifications_read_view, name="notifications_read_all"),

    # Inventory
    path("inventory/", views.inventory_view, name="inventory"),
    path("inventory/quick-add/", views.quick_add_grocery_view, name="quick_add_grocery"),
    path("inventory/<int:pk>/", views.item_detail_view, name="item_detail"),
    path("inventory/<int:pk>/delete/", views.delete_item_view, name="delete_item"),
    path("batches/<int:pk>/expiry/", views.update_batch_expiry_view, name="update_batch_expiry"),

    # Usage History
    path("usage/", views.usage_history_view, name="usage_history"),
    path("usage/log/", views.log_usage_view, name="log_usage"),
    path("usage/<int:pk>/undo/", views.undo_usage_view, name="undo_usage"),

    # Shopping List
    path("shopping-list/", views.shopping_list_view, name="shopping_list"),
    path("shopping-list/generate/", views.generate_shopping_list_view, name="generate_shopping_list"),
    path("shopping-list/add/", views.add_shopping_entry_view, name="add_shopping_entry"),
    path("shopping-list/entries/<int:pk>/update/", views.update_shopping_entry_view, name="update_shopping_entry"),
    path("shopping-list/entries/<int:pk>/delete/", views.delete_shopping_entry_view, name="delete_shopping_entry"),
    path("shopping-list/entries/<int:pk>/purchase/", views.mark_shopping_purchased_view, name="mark_shopping_purchased"),

    # Expiry Alerts
    path("expiry-alerts/", views.expiry_alerts_view, name="expiry_alerts"),
    path("expiry-alerts/batches/<int:pk>/resolve/", views.resolve_batch_view, name="resolve_batch"),

    # Expenses & Settings
    path("expenses/", views.expenses_view, name="expenses"),
    path("expenses/budget/", views.set_budget_view, name="set_budget"),
    path("settings/", views.settings_view, name="settings"),

    # Smart Voice Assistant & Product Scanner
    path("scan/", views.scanner_page_view, name="scanner"),
    path("api/smart/parse-voice/", views.smart_parse_voice_view, name="smart_parse_voice"),
    path("api/smart/lookup-product/", views.smart_lookup_product_view, name="smart_lookup_product"),
    path("api/smart/add/", views.smart_add_item_view, name="smart_add_item"),
]
