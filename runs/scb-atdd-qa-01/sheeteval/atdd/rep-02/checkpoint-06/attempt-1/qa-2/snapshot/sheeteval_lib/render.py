"""Numeric rendering rules."""
from __future__ import annotations


def render_number(value) -> str:
    """Whole numbers as integers; otherwise up to 2 decimals, no trailing zeros."""
    rounded = round(float(value), 2)
    if rounded == int(rounded):
        return str(int(rounded))
    text = f"{rounded:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text
