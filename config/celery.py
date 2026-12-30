"""Celery application setup and scheduled alert tasks."""
import os
from celery import Celery
from celery.schedules import crontab

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("smart_grocery")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

app.conf.beat_schedule = {
    "daily-grocery-alerts-morning": {
        "task": "grocery.tasks.run_daily_alerts_for_all_households",
        "schedule": crontab(hour=7, minute=0),
    },
    "daily-checkin-reminders": {
        "task": "grocery.tasks.send_checkin_reminders_task",
        "schedule": crontab(hour=19, minute=0),
    },
}
