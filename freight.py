"""Freight, worked out the way the office's own spreadsheet does it.

Source: total.xlsx (sheet "SM"), read cell by cell on 28 Sep 2026 — the
formulas, not only the values they produced:

  SM Express     B6  = weight × rate
                 B7  = invoice × 0.2%                 insurance
                 B9  = B6 + B7
                 B10 = B9 × 18%                       GST
                 B11 = B9 + B10                       total

The sheet also works Delhivery out; the calculator no longer does (30 Sep
2026). Delhivery's freight is typed straight into the mail's table, and the
calculator is for SM Express alone.

Money is Decimal throughout. Every line is rounded to the paisa, half up as
Excel does, before the next line is worked out from it, and the total is the
rounded lines added: 1640.00 + 215.93 = 1855.93; + 334.07 = 2190.00.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import re

import fmt

# (city as the office writes it, road ₹/kg, air ₹/kg or None where the sheet
# has none, other spellings). From columns E–G of the sheet, all 36 rows —
# the seed for the freight_cities table, which the office edits on the
# settings screen and which is what the calculator reads from then on. The
# sheet's own spellings — "locknow", "visak", "Amd", "vijaayawada" — are kept
# as aliases so a scan that reads either way still finds the rate.
SM_RATES = (
    ("RAIPUR", 22, None, ()),
    ("MUMBAI", 16, 80, ("bombay",)),
    ("PUNE", 16, None, ()),
    ("VIJAYAWADA", 25, None, ("vijaayawada",)),
    ("KOLKATA", 25, None, ("calcutta",)),
    ("GOA", 25, None, ("panaji", "margao")),
    ("LUCKNOW", 20, None, ("locknow",)),
    ("VISAKHAPATNAM", 20, None, ("visak", "vizag", "vishakhapatnam")),
    ("RAJKOT", 20, None, ()),
    ("HARYANA", 40, None, ("gurgaon", "gurugram", "faridabad")),
    ("INDORE", 22, None, ()),
    ("JAIPUR", 20, 90, ()),
    ("DELHI", 20, 85, ("newdelhi",)),
    ("AHMEDABAD", 20, 90, ("amd", "ahmadabad")),
    ("GORAKHPUR", 40, None, ()),
    ("BHILWARA", 35, None, ()),
    ("RANCHI", 35, None, ()),
    ("SURAT", 20, None, ()),
    ("NAGPUR", 20, None, ()),
    ("NASIK", 30, None, ("nashik",)),
    ("BHOPAL", 35, None, ()),
    ("AMRAVATI", 35, None, ()),
    ("PANIPAT", 25, None, ()),
    ("AMRITSAR", 40, None, ()),
    ("BHUBANESHWAR", 20, None, ("bhubaneswar",)),
    ("VADODARA", 20, None, ("baroda",)),
    ("LUDHIANA", 25, None, ()),
    ("MOHALI", 45, 95, ()),
    ("NOIDA", None, None, ()),        # in the sheet with no road rate filled in
    ("PATNA", 35, 140, ()),
    ("AGRA", 35, 95, ()),
    ("SOLAPUR", 35, None, ()),
    ("HUBBALLI", 30, None, ("hubli",)),
    ("AIZAWL", 75, None, ("aizwal",)),
    ("ULHASNAGAR", 25, None, ()),
    ("KALYAN", 22, None, ()),
)

# The couriers the calculator works out. Delhivery's freight is typed in the
# mail's table instead; courier_for() still recognises it, for the freight row.
COURIERS = ("SM Express",)
PAISA = Decimal("0.01")


def _squash(text):
    return re.sub(r"[^a-z]", "", (text or "").lower())


def find_city(city="", state="", rows=None):
    """The rate-table row for a destination, or None.

    `rows` is the list to look in, in SM_RATES's shape — the office's own
    list from the database (db.city_tuples); the sheet as shipped if omitted.

    By city first, then — for rows the sheet keeps by state, like HARYANA — by
    state. Matched on letters only, so "NewDelhi", "New Delhi" and "DELHI" are
    the same place.
    """
    for wanted in (city, state):
        key = _squash(wanted)
        if len(key) < 3:
            continue
        for row in (SM_RATES if rows is None else rows):
            names = [_squash(row[0])] + [_squash(a) for a in row[3]]
            if key in names or any(len(n) >= 4 and (n in key or key in n) for n in names):
                return row
    return None


def rate_for(city_name, mode="road"):
    """₹/kg for a city in the table, or None where the sheet has no rate."""
    for name, road, air, _ in SM_RATES:
        if name == city_name:
            return road if mode == "road" else air
    return None


def _dec(value):
    try:
        text = str(value if value is not None else "").replace(",", "").strip()
        return Decimal(text) if text else None
    except InvalidOperation:
        return None


def calculate(courier, weight, rate, invoice):
    """The spreadsheet's working, line by line, and the total.

    Each line is rounded to the paisa before the next is worked out from it,
    and the total is the rounded lines added — the office's own method, so the
    lines on screen always add up to the total beside them.

    Returns (lines, total) where lines is [(label, Decimal)], or (None, None)
    when a figure is missing — a total from half the inputs is not a total.
    """
    weight, rate, invoice = _dec(weight), _dec(rate), _dec(invoice)
    if weight is None or rate is None or invoice is None:
        return None, None
    if courier not in COURIERS:
        return None, None
    base = _paisa(weight * rate)
    insurance = _paisa(invoice * Decimal("0.002"))
    subtotal = base + insurance
    gst = _paisa(subtotal * Decimal("0.18"))
    lines = [("Charge rate (weight × rate)", base), ("Insurance 0.2% of invoice", insurance),
             ("Pre-total", subtotal), ("GST 18%", gst)]
    return lines, subtotal + gst


def _paisa(amount):
    return amount.quantize(PAISA, rounding=ROUND_HALF_UP)


def courier_for(courier_name):
    """Which of the two formulas a dispatch's courier takes, if either."""
    squashed = _squash(courier_name)
    if "delhivery" in squashed:
        return "Delhivery"
    if squashed.startswith("sm") or "smexpress" in squashed:
        return "SM Express"
    return ""


def mail_value(total):
    """'₹ 2190/-' — as the freight row writes it: rounded to the rupee."""
    return fmt.rupees_mail(total)
