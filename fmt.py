"""Money, dates and counts, formatted the way the office reads them.

Every number that reaches a screen or a customer's inbox goes through here.
Money is Decimal end to end: parsed as a string, stored as a string, added as
Decimal, printed by this module. There is no float anywhere in the path, and
`money()` refuses one rather than quietly rounding it into a customer's mail.
"""

import os
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# The office is in Bangalore, so every clock reading in this app — SQLite's
# datetime('now', 'localtime'), time.strftime, date.today() — is Indian
# Standard Time, whatever zone the server itself is set to (5 Oct 2026). Set
# here because every module that reads the clock imports this one first. A
# POSIX rule rather than "Asia/Kolkata", so it needs no zone database: UTC+5:30
# all year, India keeps no daylight saving.
os.environ["TZ"] = "IST-05:30"
time.tzset()

TWO_PLACES = Decimal("0.01")


# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------

def dec(value, default=None):
    """A Decimal from whatever the database or the parser handed over.

    Returns `default` for blanks and unparseable text so callers can decide
    what a missing amount means, rather than being handed a silent zero: on a
    dispatch mail, a missing invoice total and a total of nought are very
    different problems.
    """
    if value is None or value == "":
        return default
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        # A float has already lost the exactness this app exists to keep.
        raise TypeError("money must not be a float — pass a string or Decimal")
    try:
        return Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return default


def money(value, symbol=True):
    """8796 -> '₹8,796.00'; 183932.09 -> '₹1,83,932.09'.

    Indian grouping: the last three digits, then twos. Returns '' for a
    missing amount, so a template can print nothing rather than '₹0.00'.
    """
    amount = dec(value)
    if amount is None:
        return ""
    amount = amount.quantize(TWO_PLACES)
    sign = "-" if amount < 0 else ""
    whole, _, frac = str(abs(amount)).partition(".")

    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])

    return f"{sign}{'₹' if symbol else ''}{whole}.{frac or '00'}"


def rupees_mail(value):
    """1542.54 -> '₹ 1543/-': a freight charge as the mail writes it (5 Oct 2026).

    Rounded to the nearest rupee, a half going up, as Math.round does. Returns
    '' for a missing amount.
    """
    amount = dec(value)
    if amount is None:
        return ""
    return f"₹ {amount.quantize(Decimal('1'), rounding=ROUND_HALF_UP)}/-"


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------
# Stored ISO (sortable), shown and mailed DD/MM/YYYY. Nothing else in the app
# is allowed to know which is which.

def date_in(text):
    """Anything the office or a supplier writes -> ISO 'YYYY-MM-DD', or ''.

    Day first, always. 03-08-2026 is the third of August, never the eighth of
    March — the invoices are Indian and so is everyone typing into this app.
    """
    raw = (text or "").strip().replace("/", "-").replace(".", "-")
    if not raw:
        return ""
    parts = [p for p in raw.split("-") if p]
    if len(parts) != 3:
        return ""
    # An ISO string handed straight back to us.
    if len(parts[0]) == 4:
        y, m, d = parts
    else:
        d, m, y = parts
    try:
        y, m, d = int(y), int(m), int(d)
    except ValueError:
        return ""
    if len(str(y)) == 2:
        y += 2000
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return ""
    # No year a dispatch can carry is before 2020 or past next year. OCR runs
    # neighbouring digits into a year — 04/10/2632 reached the queue — and a
    # date like that is no date at all (5 Oct 2026).
    if not 2020 <= y <= time.localtime().tm_year + 1:
        return ""
    return f"{y:04d}-{m:02d}-{d:02d}"


def date_out(iso):
    """ISO 'YYYY-MM-DD' -> '03/08/2026'. '' stays ''."""
    text = (iso or "").strip()
    if len(text) != 10 or text[4] != "-":
        return text
    y, m, d = text.split("-")
    return f"{d}/{m}/{y}"


def date_short(iso):
    """ISO 'YYYY-MM-DD' -> '05/10/26': the dispatch date as its box shows it
    (5 Oct 2026). '' stays ''; anything else is handed back as it is."""
    text = (iso or "").strip()
    if len(text) != 10 or text[4] != "-":
        return text
    y, m, d = text.split("-")
    return f"{d}/{m}/{y[2:]}"


def stamp_out(stamp):
    """'2026-10-05 14:03:22' (as SQLite keeps it, in IST) -> '05/10/2026 14:03'."""
    text = (stamp or "").strip()
    day, _, clock = text.partition(" ")
    if len(day) != 10 or day[4] != "-":
        return text
    return f"{date_out(day)} {clock[:5]}".strip()


# ---------------------------------------------------------------------------
# Counts
# ---------------------------------------------------------------------------

def date_dots(iso):
    """ISO 'YYYY-MM-DD' -> '18.08.2026'.

    The Blue Dart wording quotes the waybill date in dots rather than slashes.
    It is the same date as the invoice's, written the way that mail writes it.
    """
    text = date_out(iso)
    return text.replace("/", ".") if text else text


def paisa(amount):
    """To the paisa, the way the office's spreadsheet does it: half up.

    Decimal's own default is half-even — 0.125 becomes 0.12 — and Excel makes
    it 0.13. Every freight line goes through this, one line at a time, so the
    lines on screen always add up to the total beside them.
    """
    from decimal import ROUND_HALF_UP
    return Decimal(amount).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def date_dashes(iso):
    """ISO 'YYYY-MM-DD' -> '13-08-2026', as the LR No./ Date row writes it."""
    text = date_out(iso)
    return text.replace("/", "-") if text else text


def plural(count, singular, many=None):
    """1 fan / 2 fans, without an 's' bolted onto 'boxes'."""
    return f"{count} {singular if count == 1 else (many or singular + 's')}"
