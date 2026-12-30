"""Expense tracking, monthly budget warnings (80% / 100%), and category reports."""
from datetime import date
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from grocery.models import Batch, Budget, Category
from grocery.services.inventory import round_price
from grocery.services.prediction import parse_month


def _shift_month(year: int, month: int, delta: int) -> str:
    idx = (year * 12 + (month - 1)) + delta
    y, m0 = divmod(idx, 12)
    return f"{y:04d}-{m0 + 1:02d}"


def get_monthly_spend(user, month: str) -> Decimal:
    """Total money spent on purchase batches whose purchase_date falls in month."""
    _, _, start, end, _ = parse_month(month)
    total = (
        Batch.objects.filter(user=user, purchase_date__gte=start, purchase_date__lte=end)
        .aggregate(total=Sum("price"))["total"]
    )
    return round_price(total or Decimal("0.00"))


def get_expense_report(user, month: str | None = None, today: date | None = None) -> dict:
    """Build complete expense & budget report with category breakdown and 6-month trend."""
    today = today or timezone.localdate()
    month = month or today.strftime("%Y-%m")
    year, mon, start, end, _ = parse_month(month)

    spent = get_monthly_spend(user, month)
    budget = Budget.objects.filter(user=user, month=month).first()
    budget_amount = budget.amount if budget else Decimal("0.00")

    if budget_amount > 0:
        remaining = round_price(budget_amount - spent)
        pct_used = round((float(spent) / float(budget_amount)) * 100, 1)
        bar_pct = int(min(100, round(pct_used)))
        if pct_used >= 100:
            alert_level = "exceeded_100"
            alert_message = f"Budget exceeded! You have spent ₹{spent:,.0f} of ₹{budget_amount:,.0f} ({pct_used:.0f}%)."
        elif pct_used >= 80:
            alert_level = "warning_80"
            alert_message = f"Approaching budget limit ({pct_used:.0f}% used). ₹{remaining:,.0f} remaining."
        else:
            alert_level = "ok"
            alert_message = f"₹{remaining:,.0f} remaining for the month ({pct_used:.0f}% used)."
    else:
        remaining = Decimal("0.00")
        pct_used = 0.0
        bar_pct = 0
        alert_level = "no_budget"
        alert_message = "Set a monthly budget to track spending warnings at 80% and 100%."

    # Spend by category
    category_labels = dict(Category.choices)
    cat_rows = (
        Batch.objects.filter(user=user, purchase_date__gte=start, purchase_date__lte=end)
        .values("item__category")
        .annotate(total=Sum("price"))
        .order_by("-total")
    )
    categories = []
    for row in cat_rows:
        amt = round_price(row["total"] or Decimal("0.00"))
        cat_pct = round((float(amt) / float(spent)) * 100, 1) if spent > 0 else 0
        categories.append(
            {
                "key": row["item__category"],
                "label": category_labels.get(row["item__category"], "Other"),
                "amount": amt,
                "percent": cat_pct,
            }
        )

    # 6-month trend
    trend_months = [_shift_month(year, mon, i) for i in range(-5, 1)]
    trend_labels = []
    trend_values = []
    trend_budgets = []
    budget_map = dict(Budget.objects.filter(user=user, month__in=trend_months).values_list("month", "amount"))
    for m in trend_months:
        _, _, m_start, _, _ = parse_month(m)
        trend_labels.append(m_start.strftime("%b"))
        trend_values.append(float(get_monthly_spend(user, m)))
        trend_budgets.append(float(budget_map.get(m, Decimal("0.00"))))

    recent_purchases = (
        Batch.objects.filter(user=user, purchase_date__gte=start, purchase_date__lte=end)
        .select_related("item")
        .order_by("-purchase_date", "-id")[:15]
    )

    return {
        "month": month,
        "spent": spent,
        "budget_amount": budget_amount,
        "remaining": remaining,
        "pct_used": pct_used,
        "bar_pct": bar_pct,
        "alert_level": alert_level,
        "alert_message": alert_message,
        "categories": categories,
        "cat_chart_labels": [c["label"] for c in categories],
        "cat_chart_values": [float(c["amount"]) for c in categories],
        "trend_months": trend_months,
        "trend_labels": trend_labels,
        "trend_values": trend_values,
        "trend_budgets": trend_budgets,
        "recent_purchases": recent_purchases,
    }
