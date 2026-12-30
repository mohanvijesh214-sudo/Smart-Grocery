"""Seed realistic Indian household sample data (Sharma Kitchen)."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from grocery.models import (
    Batch,
    Budget,
    Category,
    HouseholdProfile,
    Item,
    StorageLocation,
    Unit,
    UsageLog,
    UsageReason,
)
from grocery.services.alerts import refresh_alerts_for_user
from grocery.services.shopping import generate_monthly_shopping_list

User = get_user_model()


class Command(BaseCommand):
    help = "Populate database with realistic demo household data (Sharma Kitchen)."

    def handle(self, *args, **options):
        today = timezone.localdate()
        email = "meera@sharmafamily.in"
        user, created = User.objects.get_or_create(
            username=email,
            defaults={
                "email": email,
                "first_name": "Meera",
                "last_name": "Sharma",
            },
        )
        user.set_password("Kitchen@2026")
        user.save()

        HouseholdProfile.objects.update_or_create(
            user=user,
            defaults={
                "household_name": "Sharma Kitchen",
                "email_alerts_enabled": True,
                "safety_buffer_percent": Decimal("10.00"),
            },
        )

        # Idempotent clear of previous seed items for clean rerun
        if not created and Item.objects.filter(user=user).exists():
            self.stdout.write(self.style.WARNING("Demo data already exists for Sharma Kitchen; refreshing alerts."))
            refresh_alerts_for_user(user, today=today)
            return

        items_spec = [
            ("Basmati Rice", Category.GRAINS, Unit.KG, StorageLocation.PANTRY, "2.000", "8.000", "10.000", "480.00", 120),
            ("Aashirvaad Whole Wheat Atta", Category.GRAINS, Unit.KG, StorageLocation.PANTRY, "2.000", "5.000", "10.000", "265.00", 90),
            ("Organic Toor Dal", Category.PULSES, Unit.KG, StorageLocation.PANTRY, "1.000", "0.250", "2.000", "175.00", 150),
            ("Amul Taaza Fresh Milk", Category.DAIRY, Unit.LITRE, StorageLocation.FRIDGE, "1.000", "1.000", "2.000", "66.00", 1),
            ("Fresh Paneer", Category.DAIRY, Unit.G, StorageLocation.FRIDGE, "200.000", "200.000", "400.000", "110.00", 3),
            ("Mother Dairy Curd", Category.DAIRY, Unit.G, StorageLocation.FRIDGE, "200.000", "400.000", "500.000", "45.00", 6),
            ("Farm Fresh Eggs", Category.DAIRY, Unit.PIECE, StorageLocation.FRIDGE, "6.000", "8.000", "12.000", "96.00", 10),
            ("Fortune Sunlite Oil", Category.OILS_SPICES, Unit.LITRE, StorageLocation.PANTRY, "1.000", "0.500", "2.000", "320.00", 180),
            ("Sugar", Category.OTHER, Unit.KG, StorageLocation.PANTRY, "1.000", "0.300", "2.000", "95.00", 240),
            ("Fresh Coriander Bunch", Category.VEGETABLES, Unit.PIECE, StorageLocation.FRIDGE, "1.000", "1.000", "1.000", "20.00", -1),
            ("Onions", Category.VEGETABLES, Unit.KG, StorageLocation.PANTRY, "1.000", "2.500", "4.000", "120.00", 14),
            ("Tata Tea Gold", Category.BEVERAGES, Unit.PACKET, StorageLocation.SHELF, "1.000", "2.000", "2.000", "290.00", 210),
        ]

        created_items = {}
        for name, cat, unit, loc, thresh, rem, bought, price, exp_days in items_spec:
            it = Item.objects.create(
                user=user,
                name=name,
                category=cat,
                unit=unit,
                storage_location=loc,
                low_stock_threshold=Decimal(thresh),
            )
            created_items[name] = it
            p_date = today - timedelta(days=5 if exp_days >= 0 else 10)
            e_date = today + timedelta(days=exp_days)
            Batch.objects.create(
                user=user,
                item=it,
                quantity_bought=Decimal(bought),
                quantity_remaining=Decimal(rem),
                price=Decimal(price),
                purchase_date=p_date,
                expiry_date=e_date,
            )

        # Historical batches across previous 5 months for 6-month spending trend chart
        historical_spend = [
            (1, "grains", "Basmati Rice", "480.00"),
            (1, "dairy", "Amul Taaza Fresh Milk", "1450.00"),
            (1, "vegetables", "Onions", "1280.00"),
            (1, "oils_spices", "Fortune Sunlite Oil", "940.00"),
            (1, "pulses", "Organic Toor Dal", "1120.00"),
            (2, "dairy", "Amul Taaza Fresh Milk", "1820.00"),
            (2, "grains", "Aashirvaad Whole Wheat Atta", "2250.00"),
            (2, "vegetables", "Onions", "1950.00"),
            (2, "oils_spices", "Fortune Sunlite Oil", "2180.00"),
            (3, "dairy", "Amul Taaza Fresh Milk", "1600.00"),
            (3, "grains", "Basmati Rice", "2100.00"),
            (3, "pulses", "Organic Toor Dal", "1850.00"),
            (4, "dairy", "Amul Taaza Fresh Milk", "1750.00"),
            (4, "grains", "Basmati Rice", "1900.00"),
            (4, "vegetables", "Onions", "1650.00"),
            (5, "dairy", "Amul Taaza Fresh Milk", "1500.00"),
            (5, "grains", "Basmati Rice", "1650.00"),
            (5, "oils_spices", "Fortune Sunlite Oil", "1450.00"),
        ]
        for months_ago, _cat, item_name, amt in historical_spend:
            d = today - timedelta(days=30 * months_ago + 3)
            it = created_items[item_name]
            Batch.objects.create(
                user=user,
                item=it,
                quantity_bought=Decimal("5.000"),
                quantity_remaining=Decimal("0.000"),
                price=Decimal(amt),
                purchase_date=d,
                expiry_date=None,
            )

        # Monthly budgets (current + past 5 months)
        for months_ago in range(0, 6):
            d = today - timedelta(days=30 * months_ago)
            Budget.objects.update_or_create(
                user=user,
                month=d.strftime("%Y-%m"),
                defaults={"amount": Decimal("7500.00") if months_ago == 2 else Decimal("9000.00")},
            )

        # 75 days of realistic consumption history so Pandas predictions work immediately
        for days_ago in range(0, 75, 5):
            d = today - timedelta(days=days_ago)
            UsageLog.objects.create(
                user=user,
                item=created_items["Basmati Rice"],
                quantity_used=Decimal("1.500") if days_ago < 30 else Decimal("1.250"),
                date=d,
                reason=UsageReason.CONSUMED,
                note="Regular family cooking",
            )
            UsageLog.objects.create(
                user=user,
                item=created_items["Amul Taaza Fresh Milk"],
                quantity_used=Decimal("2.000"),
                date=d,
                reason=UsageReason.CONSUMED,
                note="Morning tea & breakfast",
            )
            if days_ago % 10 == 0:
                UsageLog.objects.create(
                    user=user,
                    item=created_items["Organic Toor Dal"],
                    quantity_used=Decimal("0.500"),
                    date=d,
                    reason=UsageReason.CONSUMED,
                )

        # One wasted entry for chart contrast
        UsageLog.objects.create(
            user=user,
            item=created_items["Fresh Coriander Bunch"],
            quantity_used=Decimal("1.000"),
            date=today - timedelta(days=2),
            reason=UsageReason.WASTED,
            note="Wilted in fridge",
        )

        # Additional current-month spending batches so budget sits around ~65%
        extra_current = [
            ("Basmati Rice", "650.00"),
            ("Amul Taaza Fresh Milk", "1120.00"),
            ("Fresh Paneer", "480.00"),
            ("Onions", "780.00"),
            ("Fortune Sunlite Oil", "520.00"),
            ("Organic Toor Dal", "490.00"),
        ]
        for item_name, amt in extra_current:
            Batch.objects.create(
                user=user,
                item=created_items[item_name],
                quantity_bought=Decimal("1.000"),
                quantity_remaining=Decimal("0.000"),
                price=Decimal(amt),
                purchase_date=today - timedelta(days=min(10, max(1, today.day - 1))),
                expiry_date=None,
            )

        refresh_alerts_for_user(user, today=today)
        generate_monthly_shopping_list(user, today.strftime("%Y-%m"), today=today)

        self.stdout.write(
            self.style.SUCCESS(
                "Seeded Sharma Kitchen demo account successfully!\n"
                "  Login Email:    meera@sharmafamily.in\n"
                "  Login Password: Kitchen@2026"
            )
        )
