"""Custom template filters for INR currency, quantities, and status badges."""
from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


@register.filter
def inr(value) -> str:
    """Format a number as Indian Rupees with Indian digit grouping (₹1,23,456)."""
    try:
        amount = Decimal(str(value or 0)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return "₹0"

    sign = "-" if amount < 0 else ""
    amount = abs(amount)
    int_part, dec_part = f"{amount:.2f}".split(".")

    if len(int_part) > 3:
        last3 = int_part[-3:]
        rest = int_part[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        int_formatted = ",".join(reversed(groups)) + "," + last3
    else:
        int_formatted = int_part

    if dec_part == "00":
        return f"{sign}₹{int_formatted}"
    return f"{sign}₹{int_formatted}.{dec_part}"


@register.filter
def qty_fmt(value) -> str:
    """Format decimal quantities cleanly without trailing zeros."""
    try:
        num = Decimal(str(value or 0)).normalize()
    except (InvalidOperation, ValueError):
        return "0"
    if num == 0:
        return "0"
    return f"{num:f}".rstrip("0").rstrip(".") if "." in f"{num:f}" else f"{num:f}"


@register.filter
def month_label(month_str: str) -> str:
    """Convert '2026-12' -> 'December 2026'."""
    from datetime import date

    try:
        year, month = str(month_str).split("-")
        return date(int(year), int(month), 1).strftime("%B %Y")
    except Exception:
        return str(month_str)


@register.filter
def short_month_label(month_str: str) -> str:
    """Convert '2026-12' -> 'Dec'."""
    from datetime import date

    try:
        year, month = str(month_str).split("-")
        return date(int(year), int(month), 1).strftime("%b")
    except Exception:
        return str(month_str)


@register.filter
def get_item(mapping, key):
    if isinstance(mapping, dict):
        return mapping.get(key)
    return None
