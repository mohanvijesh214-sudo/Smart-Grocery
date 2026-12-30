"""Template context processor for shared navigation shell state."""
from grocery.models import HouseholdProfile, Notification, Unit


def grocery_shell_context(request):
    if not request.user.is_authenticated:
        return {}

    profile = HouseholdProfile.objects.filter(user=request.user).first()
    household_name = profile.household_name if profile else f"{request.user.first_name or request.user.username}'s Kitchen"

    unread_alert_count = Notification.objects.filter(
        user=request.user,
        resolved=False,
        read=False,
    ).count()

    expiry_badge_count = Notification.objects.filter(
        user=request.user,
        resolved=False,
        type__in=["expired", "expiry_1d", "expiry_3d", "expiry_7d"],
    ).count()

    return {
        "household_name": household_name,
        "unread_alert_count": unread_alert_count,
        "expiry_badge_count": expiry_badge_count,
        "unit_choices": Unit.choices,
    }
