"""Invoice line -> product category.

The hard part is that a fan's name never says "fan". The models are called
VIENNA, MICRON, HAWK, BUDDY, PHOENIX 52 WALNUT — there is no keyword rule that
could ever find them. What saves us is the invoice's own Description column,
which says "Ceiling Fan" / "Pedestal Fan" / "Table Fan" on every line.

So two signals are used, in this order:

  1. the item name, against the learned patterns in `products`
  2. the description, against the same patterns

Name before description, and that order is load-bearing. A fan rod is printed
as::

    FAN ROD19MM_(IN INCHES) | Parts of Electric Fans -

The description only says it is a spare part; the name says which one. Reading
the description first would file every rod, remote and canopy as a generic
spare and the mail would tell the customer the wrong thing.

Nothing here is hardcoded: every rule is a row in `products`, seeded on first
run and extendable from the uncategorised screen. `seeds()` is the starting
set, not a fallback consulted at match time.
"""

import difflib
import re

CATEGORIES = ("fan", "motor", "rod", "remote", "canopy", "other_spare", "service")

# Shown on screen and used to build the spares breakdown in the mail.
CATEGORY_LABELS = {
    "fan": "Fan",
    "motor": "Motor",
    "rod": "Rod",
    "remote": "Remote",
    "canopy": "Canopy",
    "other_spare": "Other spare",
    "service": "Service",
}

# Plurals written out, because an 's' bolted on the end gives "canopys" and
# that goes to a customer.
CATEGORY_PLURALS = {
    "fan": "fans",
    "motor": "motors",
    "rod": "rods",
    "remote": "remotes",
    "canopy": "canopies",
    "other_spare": "other spares",
    "service": "services",
}

# Categories that are counted as spares in the mail body. `fan` has its own
# count, and `service` is neither: an installation charge is not a part, and
# telling a customer they are receiving "3 spares" when three of them are a
# fitter's time would be wrong.
SPARE_CATEGORIES = ("motor", "rod", "remote", "canopy", "other_spare")

_SPLIT_RE = re.compile(r"[^a-z0-9]+")
# Letters running into digits, as in ROD19MM. Split so that "rod" is a token of
# its own and the learned pattern can find it.
_LETTER_DIGIT_RE = re.compile(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])")


def normalise(text):
    """'FAN ROD19MM_(IN INCHES)' -> 'fan rod 19 mm in inches'.

    Case, punctuation and spacing are thrown away, and letter/digit runs are
    split apart. What is left is a whitespace-joined token string that the same
    product written three ways on three invoices all reduce to.
    """
    lowered = (text or "").lower()
    spaced = _SPLIT_RE.sub(" ", lowered)
    tokens = []
    for token in spaced.split():
        tokens.extend(t for t in _LETTER_DIGIT_RE.split(token) if t)
    return " ".join(tokens)


def match_key(text):
    """The unique key a pattern or a customer name is stored under."""
    return normalise(text)


# HSN — the supplier's own tax classification, printed on every GST invoice
# line. It is the one signal here that is not a guess: the supplier had to
# choose it, and the tax on the line depends on it. Heading 8414 is fans:
#
#   8414 51   table, floor, wall, window, ceiling or roof fans   -> fan
#             (…5110 table, …5120 ceiling, …5130 pedestal — all seen on
#             real invoices, so matching 84145120 alone would miss two)
#   8414 59   other fans                                         -> fan
#   8414 90   parts                                              -> a spare
#
# SAC codes, for services, begin 99 — 998736 is installation.   -> service
FAN_HSN = ("841451", "841459")
PART_HSN = ("841490",)
SERVICE_SAC = ("99",)
# Coded as goods but charged as a service: 34052000 is the customisation charge
# on an invoice (5 Oct 2026). Nothing is unpacked for it, so it never reaches
# the dispatch's items at all — see is_service_charge.
SERVICE_CHARGE_HSN = ("34052000",)


def is_service_charge(hsn):
    """True for an invoice line that is a charge, not something sent."""
    return re.sub(r"\D", "", hsn or "") in SERVICE_CHARGE_HSN


# A quantity that is a length, said in the item's own name: "FAN ROD 19MM_(IN
# INCHES)" x 688 is 688 inches of rod, not 688 rods (RAINFOREST ECHOES, FR
# 262702890). Only "IN <unit>" — a fan called "GRANDMASTER 70 INCHES" is a size.
LENGTH_UNIT_RE = re.compile(r"[\s_]*\(?\s*\bIN\s*(INCH(?:ES)?|FEET|FT|MTRS?|METRES?|METERS?)\b\s*\)?",
                            re.IGNORECASE)
LENGTH_UNITS = {"inch": "Inches", "inches": "Inches", "feet": "Feet", "ft": "Feet"}


def length_unit(name):
    """'Inches' for an item sold by length, '' otherwise."""
    match = LENGTH_UNIT_RE.search(name or "")
    if not match:
        return ""
    word = match.group(1).lower()
    return LENGTH_UNITS.get(word, "Mtr")


def without_length_unit(name):
    """'FAN ROD 19MM_(IN INCHES)' -> 'FAN ROD 19MM'."""
    return LENGTH_UNIT_RE.sub("", name or "").strip(" _-")


def hsn_kind(hsn):
    """'fan', 'spare', 'service', or None when the code does not settle it.

    A four-digit chapter alone (8414) covers fans and their parts both, so it
    settles nothing and the name is left to decide.
    """
    code = re.sub(r"\D", "", hsn or "")
    if len(code) < 6:
        return None
    if code.startswith(FAN_HSN):
        return "fan"
    if code.startswith(PART_HSN):
        return "spare"
    if code.startswith(SERVICE_SAC) or code in SERVICE_CHARGE_HSN:
        return "service"
    return None


def categorise(item_name, description, patterns, fuzzy=False, hsn=""):
    """Returns (category, source). Both are None/'' when nothing matched.

    The HSN code decides what kind of line it is — a fan, a part, a service —
    and the name decides which part. 84149030 is every fan part there is, so
    a remote and a motor carry the same code; telling the customer "1 No
    Remote" rather than "1 No Spare" needs the name. Where the name names no
    part the office has taught, an HSN-coded part is still a part: it goes out
    as "other spare" rather than holding the dispatch as uncategorised.

    HSN wins over the name on fan versus part. A line the supplier coded as a
    part is not a fan however its model name reads.
    """
    kind = hsn_kind(hsn)
    if kind == "fan":
        return "fan", "hsn"
    if kind == "service":
        return "service", "hsn"

    category, source = _by_name(item_name, description, patterns, fuzzy)
    if kind == "spare":
        if category in SPARE_CATEGORIES:
            return category, source
        return "other_spare", "hsn"
    return category, source


def _by_name(item_name, description, patterns, fuzzy=False):
    """The category the names alone point to.

    `patterns` is {match_key: category} — everything in the products table,
    read once per queue render rather than per line.

    `fuzzy` is set only for lines recovered by OCR, and turns on two extra
    passes described at _squashed_hit and _fuzzy_hit. They are off by default
    because a text-layer invoice says exactly what it says, and a matcher that
    is allowed to be approximate about a clean input will eventually be
    approximate about the wrong thing.
    """
    name_key = normalise(item_name)
    desc_key = normalise(description)

    if name_key and name_key in patterns:
        return patterns[name_key], "product_exact"

    hit = _longest_contained(name_key, patterns)
    if hit:
        return hit, "product_pattern"

    if desc_key and desc_key in patterns:
        return patterns[desc_key], "description"

    hit = _longest_contained(desc_key, patterns)
    if hit:
        return hit, "description"

    if fuzzy:
        hit = _squashed_hit(name_key, patterns)
        if hit:
            return hit, "product_pattern"
        hit = _squashed_hit(desc_key, patterns)
        if hit:
            return hit, "description"
        hit = _fuzzy_hit(desc_key, patterns) or _fuzzy_hit(name_key, patterns)
        if hit:
            return hit, "description"

    return None, ""


def squash(text):
    """'Ceiling Fan' and 'CeilingFan' both -> 'ceilingfan'."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _squashed_hit(key, patterns):
    """Match with the spaces taken out of both sides.

    RapidOCR returns a whole phrase in one box and drops the spaces inside it,
    so "Ceiling Fan" comes back as "CeilingFan" and no token-based rule can see
    it. Longest pattern still wins, and one- or two-character patterns are
    skipped: squashed, they match far too much.
    """
    if not key:
        return None
    haystack = squash(key)
    if not haystack:
        return None
    best = None
    for pattern, category in patterns.items():
        squashed = squash(pattern)
        if len(squashed) < 4:
            continue
        if squashed in haystack:
            if best is None or len(squashed) > len(best[0]):
                best = (squashed, category)
    return best[1] if best else None


def _fuzzy_hit(key, patterns, cutoff=0.86):
    """Last resort for a misread word.

    OCR reads "Ceiling Fan" as "CelingFan" — one letter short, which no exact
    or substring rule will ever find. Whole-string similarity will, and at 0.86
    it still refuses to confuse a rod with a remote.

    Only whole strings are compared, never fragments, and only for OCR lines.
    """
    haystack = squash(key)
    if len(haystack) < 5:
        return None
    candidates = {squash(p): c for p, c in patterns.items() if len(squash(p)) >= 5}
    close = difflib.get_close_matches(haystack, list(candidates), n=1, cutoff=cutoff)
    return candidates[close[0]] if close else None


def _longest_contained(key, patterns):
    """The longest pattern that appears as a whole run of tokens in `key`.

    Longest wins so that a specific rule beats a general one: with both
    'fan rod' and 'rod' taught, 'fan rod 19 mm' takes 'fan rod'.

    Whole tokens only, which is why the padding with spaces is there. Without
    it 'rod' would match inside 'rodeo' — and, more to the point, a one-word
    pattern 'fan' would match 'fan rod 19 mm' and file the rod as a fan. That
    is also why no bare 'fan' pattern is seeded below: the fan signal is the
    two-word description, never the word on its own.
    """
    if not key:
        return None
    haystack = f" {key} "
    best = None
    for pattern, category in patterns.items():
        if not pattern:
            continue
        if f" {pattern} " in haystack:
            if best is None or len(pattern) > len(best[0]):
                best = (pattern, category)
    return best[1] if best else None


def seeds():
    """The rules the app starts with, as (pattern, category) pairs.

    Deliberately small and all but certain. Everything else is learned from the
    uncategorised screen, where a human decides once and it is remembered —
    guessing here would put a wrong count in a customer's mail and nobody would
    know why.
    """
    return [
        # Descriptions, straight off the invoice.
        ("ceiling fan", "fan"),
        ("pedestal fan", "fan"),
        ("table fan", "fan"),
        ("wall fan", "fan"),
        ("fandelier", "fan"),
        # Spares, by name. Motors are their own kind: the office writes
        # "1 No Tron Motor" and "2 Nos Motor", and filed as a generic spare
        # they lost that name in the mail.
        ("motor", "motor"),
        ("osc motor", "motor"),
        ("oscillation motor", "motor"),
        ("fan rod", "rod"),
        ("downrod", "rod"),
        ("down rod", "rod"),
        ("rod", "rod"),
        ("remote", "remote"),
        ("remote control", "remote"),
        ("canopy", "canopy"),
        ("parts of electric fans", "other_spare"),
        # Not goods at all.
        ("installation services of fans", "service"),
        ("erection commissioning and installation services", "service"),
        ("installation", "service"),
    ]
