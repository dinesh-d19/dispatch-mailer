"""Reading dispatch details out of a notification email.

The courier's own paperwork is a scan of a carbon copy filled in with a biro,
and the fields that matter most — the carton count, the chargeable weight, the
dispatch date — are the ones written by hand and the ones OCR loses. The same
figures arrive typed in an email.

So this reads them from the text, where they are certain, and the document
pipeline stays for what only the document has.

Entry scope differs by courier, and the differences are business rules rather
than parsing ones:

    Blue Dart      LR and date only. Cartons and freight in the mail are
                   ignored: Blue Dart are not billed per consignment here.
    SM Express     LR, date, cartons, freight — freight checked against the
                   rate table rather than taken on trust.
    Professional   the same, with the weight where it is quoted.
    Delhivery      LR, date, cartons, freight — freight taken exactly as
                   printed, with no formula applied to it.
"""

import re

# "the Blue Dart Lr No. 16446491051 Dated 18.08.2026"
#
# The courier is a run of capitalised words immediately before "Lr No.", which
# is what keeps it to the name. Matched case-sensitively on purpose: with the
# whole pattern case-insensitive the run walked backwards through the sentence
# and came out as "chment for the Invoice and the SM Express". The lower-case
# "and the" in front of the name is what stops it.
LR_LINE_RE = re.compile(
    r"((?:[A-Z][A-Za-z.&]*\s+){0,3}[A-Z][A-Za-z.&]*)\s+(?i:Lr\s*No\.?)\s*[:\-]?\s*"
    r"([A-Z0-9][A-Z0-9/\-]{5,20})\s*(?i:Dated|Dt\.?|on)\s*"
    r"([0-9]{1,2}[./\-][0-9]{1,2}[./\-][0-9]{2,4})"
)

CARTONS_RE = re.compile(
    r"Total\s*Cartons\s*[:\-]?\s*\n?\s*([0-9]{1,4})", re.IGNORECASE)

# "Freight Charges To Be Paid SM Express : Amount : 6772/-"
FREIGHT_RE = re.compile(
    r"(?:Freight|Amount)\s*[^0-9\n]{0,40}?([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*/?-?",
    re.IGNORECASE)

WEIGHT_RE = re.compile(
    r"(?:Chargeable\s*(?:Wt\.?|Weight)|Weight)\s*[:\-]?\s*([0-9]+(?:\.[0-9]{1,3})?)\s*(?:kgs?|kg)?",
    re.IGNORECASE)

# The same fields in the office's table layout (Acme_Dispatch_Invoice.docx),
# where each label sits on its own line above its value:
#
#     Logistics Partner           LR No./ Date
#     SM Express Logistics        71644940
#                                 13-08-2026
#
# The LR number and its date are on two lines now, and were one line split by
# a slash before ("71644940/13-08-2026"); either is read. The number may itself
# contain a slash (NTPT/287569), so the date is taken from the end. The rows'
# old names — "Courier", "Freight Charges To Be Courier Partner" — are read too.
COURIER_BLOCK_RE = re.compile(r"^\s*(?:Courier|Logistics\s*Partner)\s*\n\s*(\S[^\n]*?)\s*$",
                              re.MULTILINE)
LR_BLOCK_RE = re.compile(
    r"^\s*LR\s*No\.?\s*/\s*Date\s*\n\s*(\S[^\n]*?)\s*(?:/|\n)\s*"
    r"([0-9]{1,2}[.\-][0-9]{1,2}[.\-][0-9]{2,4})\s*$", re.MULTILINE | re.IGNORECASE)
FREIGHT_BLOCK_RE = re.compile(
    r"Freight\s*Charges\s*(?:To\s*Be\s*Courier\s*Partner|\(\s*To\s*Be\s*Paid\s*To\s*Logistics\s*Partner\s*\))"
    r"\s*\n\s*(?:Rs\.?\s*)?([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.IGNORECASE)

# What is taken from a mail for each courier, and what is left alone.
ENTRY_SCOPE = {
    "Blue Dart": {"lr_number", "dispatch_date"},
    "SM Express Logistics": {"lr_number", "dispatch_date", "box_count",
                             "freight_amount", "weight_kg"},
    "The Professional Couriers": {"lr_number", "dispatch_date", "box_count",
                                  "freight_amount", "weight_kg"},
    "PK Travels": {"lr_number", "dispatch_date", "box_count", "freight_amount"},
    "Sai Krishna Transport Company": {"lr_number", "dispatch_date", "box_count",
                                      "freight_amount"},
    "Delhivery": {"lr_number", "dispatch_date", "box_count", "freight_amount"},
}

# Couriers whose freight is entered exactly as the mail states it, with no
# rate table applied. Everything else is checked against the rates instead,
# because a figure that disagrees with them is worth knowing about.
FREIGHT_AS_STATED = {"Delhivery"}

DEFAULT_SCOPE = {"lr_number", "dispatch_date", "box_count", "freight_amount"}


def parse(text, couriers_known=None):
    """Read a dispatch mail. Returns every field, and what may be used.

    `fields` is everything found. `usable` is `fields` with the courier's entry
    scope applied — the difference is deliberate: a Blue Dart mail may well
    quote a carton count, and it is still not one this app enters.
    """
    text = _clean(text)
    found = {
        "courier_name": "",
        "lr_number": "",
        "dispatch_date": "",
        "box_count": "",
        "freight_amount": "",
        "weight_kg": "",
    }

    match = LR_LINE_RE.search(text)
    if match:
        found["courier_name"] = _courier(match.group(1), couriers_known)
        found["lr_number"] = match.group(2).strip().rstrip(".")
        found["dispatch_date"] = _date(match.group(3))
    else:
        block = LR_BLOCK_RE.search(text)
        if block:
            found["lr_number"] = block.group(1).strip()
            found["dispatch_date"] = _date(block.group(2))
        courier_block = COURIER_BLOCK_RE.search(text)
        if courier_block:
            found["courier_name"] = _courier(courier_block.group(1), couriers_known)

    for key, pattern in (("box_count", CARTONS_RE),
                         ("weight_kg", WEIGHT_RE)):
        hit = pattern.search(text)
        if hit:
            found[key] = hit.group(1)

    block = FREIGHT_BLOCK_RE.search(text)
    freight = block.group(1).replace(",", "") if block else _freight(text)
    if freight:
        found["freight_amount"] = freight

    scope = ENTRY_SCOPE.get(found["courier_name"], DEFAULT_SCOPE)
    usable = {k: v for k, v in found.items()
              if v and (k in scope or k == "courier_name")}

    return {
        "fields": found,
        "usable": usable,
        "entry_scope": sorted(scope),
        "freight_as_stated": found["courier_name"] in FREIGHT_AS_STATED,
        "ignored": sorted(k for k, v in found.items()
                          if v and k not in scope and k != "courier_name"),
    }


def _clean(text):
    """Mail arrives with CRLF, non-breaking spaces and quoted-printable gaps."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n") \
                       .replace(" ", " ").replace("=\n", "")


def _courier(written, known=None):
    """The courier as this app names it, from however the mail wrote it."""
    squashed = re.sub(r"[^a-z]", "", (written or "").lower())
    for name in (known or list(ENTRY_SCOPE)):
        if re.sub(r"[^a-z]", "", name.lower()) in squashed or squashed in re.sub(
                r"[^a-z]", "", name.lower()):
            return name
    # "TPC" and other short forms the office writes.
    if squashed in ("tpc", "professional", "professionalcouriers"):
        return "The Professional Couriers"
    if squashed.startswith("sm"):
        return "SM Express Logistics"
    return (written or "").strip()


def _date(written):
    """'18.08.2026' or '20/8/26' -> ISO. Day first, as everything here is."""
    parts = [p for p in re.split(r"[^0-9]+", written or "") if p]
    if len(parts) != 3:
        return ""
    day, month, year = (int(p) for p in parts)
    if year < 100:
        year += 2000
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return ""
    return f"{year:04d}-{month:02d}-{day:02d}"


def _freight(text):
    """The freight amount, from the line that is about freight.

    Searched line by line rather than across the whole mail: "Amount" appears
    beside the invoice total as well, and the two are not the same number.
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not re.search(r"freight", line, re.IGNORECASE):
            continue
        hit = FREIGHT_RE.search(line)
        if hit:
            return hit.group(1).replace(",", "")
        # The label and the figure are not always on one line. Written as a
        # table — "Freight Charges To Be Paid Delhivery" then "Amount : 2130/-"
        # — the amount sits on the next, and looking only at the labelled line
        # found nothing at all.
        if i + 1 < len(lines):
            hit = FREIGHT_RE.search(lines[i + 1])
            if hit:
                return hit.group(1).replace(",", "")
    return ""
