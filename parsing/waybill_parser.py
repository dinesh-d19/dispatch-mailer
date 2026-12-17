"""Reads the courier waybill stapled behind a scanned invoice.

What arrives from the office is a bundle: the signed tax invoice scanned, with
no text layer at all, and behind it the courier's waybill — which Delhivery
generates as a real PDF and which therefore *can* be read. Without this module
a bundle reaches the queue with seven things to type; with it, most of them are
already filled in.

The waybill's text comes through with its spaces stripped and the label glued
to its value::

    SHIPPER'SREFERENCENO.:FR262702382
    TOTALINVOICEVALUE:109950.04
    PickupDate:18/08/26
    TOTALNUMBEROFBOXES:10

so the fields are matched against a whitespace-free copy of the page. The two
values that are not labelled — the AWB number and the actual weight — are found
by where they sit rather than by what is next to them.

What a waybill cannot give is the item list. It says only "SAID TO CONTAIN:
CEILING FAN", so fan and spare counts still have to come from the invoice.
"""

import re

FIELD_RES = {
    # The shipper's reference is the reliable one. INVOICENO. is sometimes
    # printed with its value on the following line, and is empty here when the
    # consignment covers more than one invoice.
    "invoice_no": re.compile(r"SHIPPER'SREFERENCENO\.?:([A-Z]{0,3}\d{6,})", re.IGNORECASE),
    # The same number again, on its own line. Worth having because the two do
    # not always agree in completeness: one real waybill prints the shipper
    # reference as 262702361 and its own INVOICE NO. as FR262702361, and the
    # series letters belong on what the customer is told.
    "invoice_no_line": re.compile(r"INVOICENO\.?:([A-Z]{2,3}\d{6,})", re.IGNORECASE),
    "invoice_total": re.compile(r"TOTALINVOICEVALUE:([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE),
    "box_count": re.compile(r"TOTALNUMBEROFBOXES:(\d+)", re.IGNORECASE),
    # The year is "26" or "2026", never any four digits: the page is read with
    # its spaces taken out, so "PickupDate:04/10/26 320639054" arrives as
    # "04/10/26320639054" — and \d{2,4} took the LR's "32" for 2632.
    "dispatch_date": re.compile(r"PickupDate:(\d{1,2}/\d{1,2}/(?:20\d{2}|\d{2}))", re.IGNORECASE),
    "created_date": re.compile(r"CreatedDate:(\d{1,2}/\d{1,2}/(?:20\d{2}|\d{2}))", re.IGNORECASE),
    "customer_name": re.compile(r"Recipient'sName:([^\s]+)", re.IGNORECASE),
}

# Any invoice number anywhere on the page. A consignment can cover two of them
# ("FR262702396,BI262700188") and the operator needs to be told, because the
# mail otherwise names only one of the two invoices in the lorry.
INVOICE_NO_RE = re.compile(r"\b([A-Z]{2}\s?\d{9})\b")

# The AWB — the number the courier tracks by, and what the office calls the LR
# number. It is printed twice at the top of the page and carries no label at
# all, so it is found by being the digit run that repeats. The EWB number and
# the e-invoice reference each appear once, which is what tells them apart.
DIGIT_RUN_RE = re.compile(r"\b(\d{9,12})\b")

WEIGHT_HEADER = "actualweight"
WEIGHT_VALUE_RE = re.compile(r"^\d{1,5}\.\d{1,3}$")


def looks_like_a_waybill(text):
    """Is this page a courier waybill rather than part of the invoice?"""
    squashed = squash(text)
    markers = ("shipper'sreferenceno", "totalnumberofboxes",
               "shipmentinformation", "shipmentpickedfrom")
    return sum(1 for marker in markers if marker in squashed) >= 2


def squash(text):
    return re.sub(r"\s+", "", (text or "")).lower()


def parse_waybill(page):
    """One waybill page -> the fields the queue would otherwise have typed.

    `page` is {"text": str, "words": [...]} as built by invoice_parser.
    Every key is always present; anything unreadable is "".
    """
    result = {
        "invoice_no": "",
        "other_invoice_nos": [],
        "customer_name": "",
        "recipient_names": "",
        "invoice_total": "",
        "lr_number": "",
        "dispatch_date": "",
        "box_count": "",
        "weight_kg": "",
        "notes": [],
    }

    text = page.get("text") or ""
    squashed = re.sub(r"\s+", "", text)

    for key in ("invoice_total", "box_count", "dispatch_date"):
        match = FIELD_RES[key].search(squashed)
        if match:
            result[key] = match.group(1).replace(",", "")

    if not result["dispatch_date"]:
        match = FIELD_RES["created_date"].search(squashed)
        if match:
            result["dispatch_date"] = match.group(1)

    match = FIELD_RES["invoice_no"].search(squashed)
    if match:
        result["invoice_no"] = _space_invoice_no(match.group(1))

    # Prefer whichever of the two carries the series letters, where they are
    # the same number underneath.
    fuller = FIELD_RES["invoice_no_line"].search(squashed)
    if fuller:
        spaced = _space_invoice_no(fuller.group(1))
        ours = re.sub(r"[^0-9]", "", result["invoice_no"])
        theirs = re.sub(r"[^0-9]", "", spaced)
        if not ours or (ours == theirs and len(spaced) > len(result["invoice_no"])):
            result["invoice_no"] = spaced

    numbers = _invoice_numbers(text, result["invoice_no"])
    if numbers:
        if not result["invoice_no"]:
            result["invoice_no"] = numbers[0]
            numbers = numbers[1:]
        result["other_invoice_nos"] = numbers
        if numbers:
            result["notes"].append(
                "this consignment covers more than one invoice ("
                + ", ".join([result["invoice_no"]] + numbers)
                + ") — check which of them this mail is for"
            )

    result["customer_name"] = _recipient(squashed)
    # Every name the recipient is printed under — "Shubham,ShubhamWakchaure" is
    # a short name and the full one — for comparing with the invoice's Bill To.
    match = FIELD_RES["customer_name"].search(squashed)
    result["recipient_names"] = match.group(1) if match else ""
    result["lr_number"] = _awb(text)
    result["weight_kg"] = _weight(page.get("words") or [])

    return result


def _space_invoice_no(raw):
    """'FR262702382' -> 'FR 262702382'.

    The waybill prints it closed up and the tax invoice prints it spaced. The
    invoice's own form wins: it is what the duplicate check keys on and what
    the customer sees in the mail.
    """
    text = raw.strip().upper().replace(" ", "")
    match = re.fullmatch(r"([A-Z]{2})(\d+)", text)
    return f"{match.group(1)} {match.group(2)}" if match else text


def _invoice_numbers(text, first):
    """Every other invoice number on the page, in printed order, deduplicated.

    Read from the text as printed, NOT from the squashed copy. Squashing runs
    the invoice number straight into the e-way-bill number beside it
    ("BI262700188102523174986"), and the second invoice on a two-invoice
    consignment then goes unnoticed — which is exactly the case that needs
    flagging.
    """
    found = []
    for raw in INVOICE_NO_RE.findall(text):
        spaced = _space_invoice_no(raw)
        if spaced != first and spaced not in found:
            found.append(spaced)
    return found


def _recipient(squashed):
    """'Recipient'sName:M/S.MVPATEL&CO,MVPATELCO' -> 'M/S.MVPATEL&CO'.

    The name is printed twice, legal name then trading name, comma separated;
    the first is the one the invoice also uses. It comes through with its
    spaces gone, so it is only ever a label and a matching key — never
    something to put in a mail. The customer book's own spelling is what the
    customer reads.
    """
    match = FIELD_RES["customer_name"].search(squashed)
    if not match:
        return ""
    return match.group(1).split(",")[0].strip()


def _awb(text):
    """The AWB number: the long digit run that is printed more than once."""
    counts = {}
    for run in DIGIT_RUN_RE.findall(re.sub(r"[^\d\s]", " ", text)):
        counts[run] = counts.get(run, 0) + 1
    # Never twelve digits: that is the length of an e-way bill number, and an
    # e-way bill page taken for the waybill prints its own twice (VEDATHMA,
    # GIANIS RETAIL, 9-10 Dec 2026). Every Delhivery AWB on the live server —
    # 203 of them by 11 Dec 2026 — is nine digits.
    # Nor the invoice number, which the waybill also prints twice (SHIPPER'S
    # REFERENCE NO. and INVOICE NO.) and so ties with the AWB: it lost only
    # because the AWB is printed first.
    invoices = {re.sub(r"\D", "", n) for n in INVOICE_NO_RE.findall(text)}
    repeated = [run for run, n in counts.items()
                if n >= 2 and len(run) != 12 and run not in invoices]
    if repeated:
        # The AWB is printed at the top; on a tie take the longest.
        return max(repeated, key=lambda r: (counts[r], len(r)))
    return ""


def _weight(words):
    """The actual weight, read from under its own column heading.

    Unlabelled and sitting in a table cell, so position is the only way to it:
    find the ACTUAL WEIGHT (kg) heading, then take the first decimal number
    below it that starts within the heading's horizontal span.
    """
    header = None
    for word in words:
        if WEIGHT_HEADER in re.sub(r"\s+", "", word["text"]).lower():
            header = word
            break
    if header is None:
        return ""

    left, right = header["x0"] - 6, header["x1"] + 6
    below = [w for w in words if w["top"] > header["bottom"]
             and left <= w["x0"] <= right]
    for word in sorted(below, key=lambda w: w["top"]):
        if WEIGHT_VALUE_RE.fullmatch(word["text"].strip()):
            return word["text"].strip()
    return ""
