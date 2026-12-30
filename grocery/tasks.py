"""Celery scheduled tasks for Smart Grocery alerts and reminders."""
from celery import shared_task
from django.contrib.auth import get_user_model

from grocery.services.alerts import refresh_alerts_for_user

User = get_user_model()


@shared_task(name="grocery.tasks.run_daily_alerts_for_all_households")
def run_daily_alerts_for_all_households() -> dict:
    """Run morning expiry, low-stock, and budget alerts across all active households."""
    totals = {"households": 0, "created": 0, "resolved": 0, "emails_sent": 0}
    for user in User.objects.filter(is_active=True):
        res = refresh_alerts_for_user(user, send_emails=True)
        totals["households"] += 1
        totals["created"] += res["created"]
        totals["resolved"] += res["resolved"]
        totals["emails_sent"] += res["emails_sent"]
    return totals


@shared_task(name="grocery.tasks.send_checkin_reminders_task")
def send_checkin_reminders_task() -> dict:
    """Refresh check-in reminders for households that haven't logged usage in 3+ days."""
    totals = {"households": 0, "created": 0}
    for user in User.objects.filter(is_active=True):
        res = refresh_alerts_for_user(user, send_emails=False)
        totals["households"] += 1
        totals["created"] += res["created"]
    return totals
