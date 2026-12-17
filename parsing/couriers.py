"""Which courier carried the consignment, and what its LR number is.

Acme uses whichever carrier suits the destination, so a day's dispatches
carry documents from half a dozen different companies, in half a dozen
different layouts, nearly all of them scanned. The customer is told which
courier has their goods, so the name has to come off the document rather than
be assumed.

Each courier is identified by wording that only its own paperwork carries —
a tracking domain, a CIN, a company name — matched against a whitespace-free
copy of the page, because OCR runs words together and the spacing cannot be
relied on.

Three of these print their LR number and three do not:

    Delhivery                     printed, and its page has a real text layer
    The Professional Couriers     printed  HRD364362185
    PK Travels                    printed  L.R No: 749/214167
    SM Express Logistics          printed  71704111
    KALLADA LOGISTICS             printed  LR No MDW/260048
    MAHALINGESH ROADLINES         printed  LR No:TRM/57454
    M.S.S Transport               printed  G.C. No. 8948176, on the line below its label
    IDEAL EXPRESS CARGO           printed  No. 57697, the receipt book's own number
    Sai Krishna Transport         HANDWRITTEN on the docket
    Blue Dart                     no docket at all — handwritten on the invoice

Where it is handwritten, nothing here pretends to read it. Recognition of
handwriting is not good enough to put a tracking number in a customer's mail,
so the row is held and the operator types what they can see.
"""

import re

import sm_express_parser

# Blue Dart consignments arrive with no courier document at all: the airway
# bill number is written by hand across the top of the invoice itself. That
# used to be taken as the signal and the courier set to Blue Dart — but a
# docket from a courier never seen before looks the same, and went out as Blue
# Dart. A bundle with no recognised docket is now left for the operator to
# name; this is what they are pointed at.
DEFAULT_WHEN_NO_DOCKET = "Blue Dart"

COURIERS = (
    {
        "name": "Delhivery",
        # Its waybill is a generated PDF with a real text layer, which is why
        # these read like form labels rather than branding.
        "markers": ("delhivery", "shipper'sreferenceno", "totalnumberofboxes",
                    "shipmentpickedfrom"),
        "lr": (),                 # see waybill_parser: the repeated digit run
        "handwritten_lr": False,
    },
    {
        "name": "The Professional Couriers",
        "markers": ("tpcindia", "professionalcouriers", "atlantglobalindia",
                    "propremium", "popremm"),
        # HRD364362185 — a branch code and a serial, printed under AIRWAY BILL
        # No. Case-sensitive on purpose: the branch code is upper case, and
        # matching loosely would pick up ordinary words followed by digits.
        "lr": (re.compile(r"\b([A-Z]{3}\s?\d{8,12})\b"),),
        "handwritten_lr": False,
    },
    {
        "name": "SM Express Logistics",
        "markers": ("smexpresslogistics", "smexpresslogisticspvt"),
        # 71704111, printed beside the barcode. The first bare eight-digit run
        # on the page; the customer account number below it is longer.
        "lr": (re.compile(r"\b(\d{8})\b"),),
        "handwritten_lr": False,
    },
    {
        "name": "PK Travels",
        "markers": ("pktravels", "ivcargo", "pkspeedparcel"),
        # "L.R No: 749/214167", which OCR returns as "L.RNo:749/214167" — so
        # every separator is optional, and the match is case-insensitive
        # because the label is printed in capitals.
        "lr": (re.compile(r"l\.?\s*r\.?\s*no\.?\s*:?\s*([0-9]{2,}(?:/[0-9]+)?)",
                          re.IGNORECASE),),
        "handwritten_lr": False,
    },
    {
        "name": "Sai Krishna Transport Company",
        "markers": ("saikrishnatransport", "sktco", "forsktco"),
        "lr": (),
        "handwritten_lr": True,
    },
    {
        "name": "Shree Laxmi Cargo",
        "markers": ("shreelaxmicargo", "shreelaxmi"),
        # "No.: 15830/G" — a book number and a branch letter.
        "lr": (re.compile(r"No\.?\s*:?\s*(\d{3,6}\s*/\s*[A-Z]{1,3})\b"),),
        "handwritten_lr": False,
    },
    # The four below (5 Dec 2026) were typed by hand on every dispatch until
    # now. Their names are spelt the way the office already types them, so the
    # mails and the Mail Log read the same before and after.
    {
        "name": "KALLADA LOGISTICS",
        "markers": ("kalladalogistics", "kalladatravels", "madiwalakallada"),
        # "LR No MDW/260048": the Madiwala branch's series, a slash, a serial.
        "lr": (None,),            # SERIES_LR_RE, set below the table
        "handwritten_lr": False,
    },
    {
        "name": "MAHALINGESH ROADLINES",
        "markers": ("mahalingeshroadlines",),
        # "LR No:TRM/57454". The e-way bill number printed under it is not it.
        "lr": (None,),            # SERIES_LR_RE
        "handwritten_lr": False,
    },
    {
        "name": "M.S.S Transport",
        "markers": ("metturtransports", "m.s.stransport", "msstransport"),
        # "G.C. No." heads the right-hand box and the number is printed large on
        # the line below it, beside the booking date: "30-11-2026 8948176".
        "lr": (re.compile(r"G\.?\s*C\.?\s*No\.?\s*[:.]?[ \t]*(?<![\d/-])(\d{6,8})(?![\d/-])", re.IGNORECASE),
               re.compile(r"G\.?\s*C\.?\s*No\.?[^\n]*\n[^\n]*?(?<![\d/-])(\d{6,8})(?![\d/-])",
                          re.IGNORECASE)),
        "handwritten_lr": False,
    },
    {
        "name": "IDEAL EXPRESS CARGO",
        "markers": ("idealexpresscargo",),
        # A receipt book: everything is handwritten except its own serial,
        # printed in red after "No." at the start of a line — "No. 57697".
        "lr": (re.compile(r"(?m)^\s*No\.?\s*[:.]?\s*(\d{4,7})\b"),),
        "handwritten_lr": False,
    },
    {
        "name": "Blue Dart",
        "markers": ("bluedart",),
        "lr": (re.compile(r"\b(\d{11,12})\b"),),
        "handwritten_lr": False,
    },
)

# "LR No MDW/260048", "LR No:TRM/57454", "LRNo KLPM001/501868" (Kallada's
# Kalassipalayam branch): a branch series in capitals, sometimes with a number
# of its own, a slash and a serial. The label is matched in any case, the
# series only in capitals.
SERIES_LR_RE = re.compile(
    r"(?i:l\.?\s*r\.?\s*no\.?)\s*[:.]?\s*([A-Z]{2,5}\d{0,4}\s*/\s*\d{4,8})(?!\d)")
for _courier in COURIERS:
    if _courier["lr"] == (None,):
        _courier["lr"] = (SERIES_LR_RE,)

# Fields that are found by where they sit on the docket rather than by what is
# written next to them. A courier consignment note is a printed grid filled in
# by hand: the headings are printed and reliable, the values under them are ink.
#
# For SM Express, per the office:
#   the LR number is below the barcode
#   the number of boxes is under No. of Pcs
#   the CHARGEABLE weight is the rightmost of the three weight columns —
#     not the gross weight, because chargeable is what the courier bills on
#     and what our own charge is worked out from
#   the dispatch date is in the bottom-left corner, by the consignor signature
POSITIONAL = {
    # ------------------------------------------------------------------ SM --
    # LR below the barcode; boxes under No. of Pcs; the CHARGEABLE weight is
    # the rightmost of the three weight columns — not the gross, because
    # chargeable is what the courier bills on and so what we bill on; the date
    # is in the bottom-left corner by the consignor signature.
    "SM Express Logistics": {
        "weight_kg": {
            # "wt." with the dot matches the bare "Wt." that the Chargeable
            # heading is often reduced to, and nothing else here: "grosswt" and
            # "vol.wt" both end without one. Without it the rightmost anchor is
            # VOL.Wt and the crop looks a whole column too far left — which is
            # how a docket printing no weight at all returned 12, the piece
            # count from the box beside it.
            "under": ("chargeablewt", "chargeable", "wt.", "vol.wt", "volwt", "grosswt"),
            "anchor": "rightmost",
            "pattern": r"\d{1,4}(?:\.\d{1,3})?",
            "take": "rightmost",
            # Only as far right as the weight's own cell. Across 19 slips read
            # by eye the weight sat within 1.4 heading-heights of the heading's
            # end; SHIVAAY's slip (NB 262700277, 10 Dec 2026) had a "20" from
            # the LR printed down its edge at 10.6, and it went out as 20 kg
            # where 1 kg was written.
            "reach": 4,
            # SM writes the weight directly under its heading, so the crop
            # stays narrow: widen it and it reaches the piece count.
            "zoom_pad": (1, 3, 0.5, 4),
        },
        "box_count": {
            "under": ("no.ofpcs", "noofpcs", "no.ofpes", "noofpes"),
            "pattern": r"\d{1,3}",
            # Only as far right as the heading's own cell. Unbounded, the 18 kg
            # written under Chargeable Wt. on the same line was taken as 18
            # cartons (SRI KRISHNA, NB 262700249, 9 Dec 2026).
            "reach": 1.5,
            "zoom_pad": (1, 1.5, 0.5, 4),
        },
        "dispatch_date": {
            "corner": (0.0, 0.55, 0.72, 1.0),
            "pattern": r"\d{1,2}\s*/\s*\d{1,2}\s*/\s*\d{2,4}",
        },
    },

    # -------------------------------------------------------- Professional --
    # The weight is in the "Wt. KG. GMS." box on the right-hand edge, and that
    # is the chargeable weight — always written there.
    #
    # NOT under the ACTUAL WEIGHT heading, which is a different box further
    # left and is left empty. Anchoring on that heading found 0.510 anyway, by
    # reaching across the page into the box next door, which would have picked
    # up whatever happened to be there on a docket that filled both in.
    "The Professional Couriers": {
        "weight_kg": {
            "under": ("wt.",),
            "anchor": "leftmost",
            "pattern": r"\d{1,4}\.\d{1,3}",
            # The Professional writes it well to the right of "Wt.", under the
            # KG. and GMS. columns that share the same box.
            "zoom_pad": (2, 8, 0.5, 5),
        },
        "box_count": {
            "under": ("pieces:", "pieces"),
            "anchor": "leftmost",
            "pattern": r"\d{1,3}",
        },
        "dispatch_date": {
            "under": ("dt:",),
            "anchor": "leftmost",
            "pattern": r"\d{1,2}/\d{1,2}/\d{2,4}",
        },
    },

    # ------------------------------------------------------------- PK Travels
    # Its waybill is printed from a web page, so the labels survive OCR intact
    # and the fields are found by what is beside them rather than by position.
    "PK Travels": {
        "dispatch_date": {"regex": r"Date\s*:?\s*(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})"},
        # "2 Box of" or "3 Bandal", at the start of the line under Qty.
        "box_count": {"regex": r"^\s*(\d{1,3})\s*(?:Bandal|Box\s*of)\b"},
    },

    # ------------------------------------------- KALLADA / MAHALINGESH / M.S.S
    # Printed from the carriers' own booking software, so the labels survive.
    "KALLADA LOGISTICS": {
        "dispatch_date": {"regex": r"Date\s*(\d{1,2}/\d{1,2}/\d{4})"},
        # Under "Quantity", at the right of its column. Not "Totals 2 460" off
        # the text: on one slip the OCR set the 1 on a line of its own.
        "box_count": {"under": ("quantity",), "anchor": "leftmost", "pattern": r"\d{1,3}"},
    },
    "MAHALINGESH ROADLINES": {
        "dispatch_date": {"regex": r"Date\s*:?\s*(\d{1,2}-\d{1,2}-\d{4})"},
        # "5 VALUE:60996 INV:3759": the total quantity starts the value line.
        "box_count": {"regex": r"^\s*(\d{1,3})\s+VALUE\s*:"},
    },
    "M.S.S Transport": {
        "dispatch_date": {"regex": r"Booking\s*date[^\n]*\n\s*(\d{1,2}-\d{1,2}-\d{4})"},
        # "Items C BOX (1) BILL".
        "box_count": {"regex": r"Items\s*[A-Za-z ]*?\(\s*(\d{1,3})\s*[)）]"},
    },
    # Handwritten apart from its serial.
    "IDEAL EXPRESS CARGO": {},

    # ------------------------------------------------- Sai Krishna Transport --
    # Everything on this docket that matters is handwritten: the LR number, the
    # date, the weight. Nothing is claimed from it beyond the courier's name.
    "Sai Krishna Transport Company": {},

    # ------------------------------------------------- Shree Laxmi Cargo --
    # A booking slip printed from a template: the fields are labelled and the
    # labels survive OCR, so they are found by what is beside them.
    "Shree Laxmi Cargo": {
        "dispatch_date": {"regex": r"Date\s*:?\s*(\d{1,2}\s*-\s*[A-Za-z]{3}\s*-\s*\d{2,4})"},
        # No word boundary after Kg: the columns run together under OCR and
        # the weight arrives as "FAN 10 Kg9,995.00", where the value that
        # follows is the declared value, not part of the unit.
        "weight_kg": {"regex": r"(\d+(?:\.\d+)?)\s*Kg(?![a-z])"},
        "invoice_ref": {"regex": r"\b(\d{9})\b"},
    },

    # ------------------------------------------------------------- Blue Dart --
    # No docket at all. The waybill number is written across the top of the
    # invoice — see invoice_parser._no_docket and pick_handwritten_lr — and
    # Blue Dart are neither billed per consignment nor quoted a carton count.
    "Blue Dart": {},

    # -------------------------------------------------------------- Delhivery --
    # A generated PDF with a real text layer, read in full by waybill_parser:
    # invoice number, recipient, total, AWB, pickup date, boxes and weight.
    "Delhivery": {},
}

# How far below a heading its value may sit, as a multiple of the heading's own
# height. Two lines: enough for a value written a little low, not so much that
# it reaches the row beneath.
UNDER_DEPTH = 2.6


def read_positional(page, courier_name, zoom=None):
    """The fields this courier's layout puts in a known place.

    `zoom(box)` is optional and is used only for what the first pass missed:
    the same corner of the same page, rendered larger. A consignment note is
    filled in on a dot-matrix printer through carbon paper, and on a faint copy
    the difference between reading 0.700 and reading nothing is resolution —
    one Professional docket gave up its weight and its piece count, the next
    gave up neither, and the pages are the same layout.
    """
    spec = POSITIONAL.get(courier_name)
    if not spec:
        return {}
    words = page.get("words") or []
    if not words:
        return {}

    text = page.get("text") or ""
    out = {}
    for field, rule in spec.items():
        if "under" in rule:
            value = _under(words, rule["under"], rule["pattern"],
                           rule.get("take", "first"), rule.get("anchor", "rightmost"),
                           reach=rule.get("reach"))
            if not value and zoom is not None:
                value = _under_zoomed(page, rule, zoom)
        elif "corner" in rule:
            value = _in_corner(words, rule["corner"], rule["pattern"])
        else:
            value = pattern_search(re.compile(rule["regex"], re.MULTILINE), text) or ""
        if value:
            out[field] = value
    return out


def _under_zoomed(page, rule, zoom):
    """Look again under the same heading, in a crop rendered larger.

    A second look is worth having and is also the easiest way to invent a
    number: a crop wide enough to catch a value written off to one side is wide
    enough to catch the contents of the box next door. One SM docket printed no
    weight at all and this happily returned 12 — the piece count — because
    something in the crop matched the pattern.

    So two things are required of a candidate. It must match the pattern, and
    it must sit **below the heading** inside the crop, which is where a value
    written under a heading is. The headings themselves are found again in the
    crop and used as the floor.
    """
    words = page.get("words") or []
    width, height = page.get("width") or 0, page.get("height") or 0
    if not (width and height):
        return ""

    anchors = [w for w in words
               if any(h in squash(w["text"]) for h in rule["under"])]
    if not anchors:
        return ""
    anchor = (min(anchors, key=lambda w: w["x0"])
              if rule.get("anchor", "rightmost") == "leftmost"
              else max(anchors, key=lambda w: w["x1"]))

    # How far around the heading to look, in multiples of its own height. Per
    # rule, because the layouts differ: the Professional writes its weight well
    # to the right of "Wt.", SM writes it directly underneath.
    left, right, up, down = rule.get("zoom_pad", (2, 8, 0.5, 5))
    tall = max(anchor["bottom"] - anchor["top"], 8.0)
    box = (
        max(anchor["x0"] - tall * left, 0) / width,
        min(anchor["x1"] + tall * right, width) / width,
        max(anchor["top"] - tall * up, 0) / height,
        min(anchor["bottom"] + tall * down, height) / height,
    )

    found = zoom(box)
    if not found:
        return ""

    # The heading, as re-read inside the crop. Anything at or above it is part
    # of the header row, not a value.
    headings = [w for w in found
                if any(h in squash(w["text"]) for h in rule["under"])]
    floor = max((w["bottom"] for w in headings), default=None)
    if floor is None:
        # The heading did not survive the crop, so there is nothing to measure
        # against and no way to tell a value from its neighbour. Refuse rather
        # than guess.
        return ""

    compiled = re.compile(rule["pattern"])
    matches = [w for w in found
               if w["top"] >= floor and compiled.fullmatch(_clean_number(w["text"]))]
    if not matches:
        return ""
    chosen = (max(matches, key=lambda w: w["x0"])
              if rule.get("take") == "rightmost" else matches[0])
    return _clean_number(chosen["text"])


def _clean_number(text):
    """A figure read off a faint carbon copy, tidied just enough to match.

    Two things happen to the weight in the Wt. KG. GMS. box: the leading zero
    of 0.700 is thin enough to be lost, giving ".700", or it is read as a
    symbol, giving "@.700". Restoring a leading zero in front of a decimal
    point is not inventing a digit — the value cannot mean anything else.

    Nothing else is corrected. Two dots means it was misread badly enough that
    the answer should be typed rather than guessed, and it returns nothing.
    """
    # A letter in the middle of a figure is a digit that was misread — an O for
    # a zero, an l for a one — and dropping it silently turns 7O0 into 70. That
    # is a wrong number rather than a missing one, which is the worse of the
    # two, so anything with a letter in it is refused outright.
    if re.search(r"[A-Za-z]", text or ""):
        return ""
    kept = re.sub(r"[^0-9.]", "", text or "")
    if kept.startswith("."):
        kept = "0" + kept
    if kept.count(".") > 1 or not kept:
        return ""
    return kept


def _under(words, headings, pattern, take="first", anchor_side="rightmost", reach=None):
    """The value written below one of `headings`.

    Which heading to anchor on depends on the docket. Where several weight
    columns run left to right the one wanted is the last of them — Gross,
    Volumetric, then Chargeable — so the rightmost. Where the heading is
    several words over one box ("Wt. KG. GMS."), anchoring on the rightmost
    puts the left edge of the search past the value itself, so the leftmost is
    what is wanted.
    """
    compiled = re.compile(pattern)
    anchors = [w for w in words
               if any(h in squash(w["text"]) for h in headings)]
    if not anchors:
        return ""
    anchor = (min(anchors, key=lambda w: w["x0"]) if anchor_side == "leftmost"
              else max(anchors, key=lambda w: w["x1"]))

    height = max(anchor["bottom"] - anchor["top"], 8.0)
    # From the top of the heading, not its bottom. "Pieces : 1" writes the
    # value level with its label rather than under it, and starting at the
    # bottom missed it by nine pixels — so the carton count fell back to an
    # estimate on a docket that printed it plainly.
    top = anchor["top"] - height * 0.3
    bottom = anchor["bottom"] + height * UNDER_DEPTH
    # From the heading's left edge rightwards: a value written under the last
    # heading sits at or after it, never before.
    left = anchor["x0"] - height
    # And, where the rule says so, no further right than `reach` heading-heights
    # past the heading's end: the value under it, not the one in the next cell.
    right = anchor["x1"] + height * reach if reach is not None else float("inf")

    found = [w for w in words
             if top <= w["top"] <= bottom and w["x0"] >= left and w["x0"] <= right
             and compiled.fullmatch(w["text"].strip())]
    if not found:
        return ""
    chosen = max(found, key=lambda w: w["x0"]) if take == "rightmost" else \
        min(found, key=lambda w: w["x0"])
    return chosen["text"].strip()


def _in_corner(words, box, pattern):
    """The first value matching `pattern` inside a fraction of the page.

    Used where a field has no heading above it at all — the dispatch date on an
    SM docket is written beside "Consignor Signature" in the bottom-left.
    """
    compiled = re.compile(pattern)
    width = max((w["x1"] for w in words), default=0)
    height = max((w["bottom"] for w in words), default=0)
    if not width or not height:
        return ""
    x0, x1, y0, y1 = box
    for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if not (x0 * width <= word["x0"] <= x1 * width):
            continue
        if not (y0 * height <= word["top"] <= y1 * height):
            continue
        match = compiled.search(word["text"])
        if match:
            return re.sub(r"\s+", "", match.group(0))
    return ""


# Read from wherever it is printed, in whatever the courier calls it.
WEIGHT_RES = (
    re.compile(r"actual\s*weight[^\d]{0,40}(\d{1,4}\.\d{1,3})", re.IGNORECASE),
    re.compile(r"gross\s*w\w*[^\d]{0,30}(\d{1,4}\.\d{1,3})", re.IGNORECASE),
    re.compile(r"(\d{1,4}\.\d{1,3})\s*kg", re.IGNORECASE),
)


# Fallbacks for any courier's slip (5 Oct 2026), used only where the courier's
# own rule and the positional reading found nothing. Each needs its label: a
# bare number on a docket could as well be a phone, a PIN or an account.
# Label and number on one line: "Consignment Note" is also the title printed
# across the top of a slip, and the number on the line below it can be anything.
LABELLED_LR_RE = re.compile(
    r"(?:consignment[ \t]*note|docket|(?<![a-z])l\.?[ \t]*r\.?|(?<![a-z])c\.?[ \t]*n\.?|tracking|"
    r"(?<![a-z])g\.?[ \t]*c\.?[ \t]*no|"
    r"(?<![e\-\s])[ \t]*way[ \t]*bill|(?<![a-z])awb)"
    r"[ \t]*(?:no|number|#|num)?\.?[ \t]*[:#\-]?[ \t]*"
    # MDW/260048 and 749/224051 as well as HRD364362185 (5 Dec 2026).
    r"((?-i:[A-Z]{2,5})\d{0,4}[ \t]*/[ \t]*\d{4,8}|\d{2,4}[ \t]*/[ \t]*\d{5,8}|[A-Z]{0,3}[ \t]?\d{6,12})(?![\d/])",
    re.IGNORECASE)
LABELLED_WEIGHT_RES = (
    re.compile(r"(?:actual|charged|chargeable|gross|gr|net)\.?\s*w(?:eigh)?t\.?\s*(?:\(?kgs?\)?)?\s*[:\-]?\s*"
               r"(\d{1,4}(?:\.\d{1,3})?)(?!\d)", re.IGNORECASE),
    re.compile(r"(?<![\d.])(\d{1,4}(?:\.\d{1,3})?)\s*kgs?\b", re.IGNORECASE),
)
LABELLED_BOXES_RES = (
    re.compile(r"(?:no\.?\s*of\s*(?:pkgs?|packages|articles|boxes|cartons|pcs)|"
               r"total\s*(?:cartons|packages|boxes|pkgs?)|pkgs?|cartons|boxes)\s*[:\-]?\s*(\d{1,3})(?![\d.x])",
               re.IGNORECASE),
    re.compile(r"(?<![\d.])(\d{1,3})\s*(?:boxes|cartons|pkgs?|packages)\b", re.IGNORECASE),
)
# What a long number on a docket is when it is not the LR.
# "OfficeNo:080-26702448,26709947" is a phone line too: the second number has
# no label of its own, so the line's STD code ("080-") gives it away.
NOT_AN_LR = re.compile(r"ph|tel|mob|a/?c|acc|ack|irn|gst|pin|e-?way|ewb|cin|phone|fax|account|"
                       r"office|contact|help|care|mail|www|@|\b0\d{2,4}\s*-\s*\d",
                       re.IGNORECASE)


def _safe(read, text):
    """A fallback reading that cannot take the rest of the slip down with it."""
    try:
        return read(text) or ""
    except Exception:                              # noqa: BLE001 — a fallback, by design
        return ""


def read_labelled_lr(text):
    """An LR written after its label: LR No, Docket No, CN No, Tracking No…"""
    match = LABELLED_LR_RE.search(text or "")
    return re.sub(r"\s+", "", match.group(1)) if match else ""


def read_labelled_weight(text):
    for pattern in LABELLED_WEIGHT_RES:
        match = pattern.search(text or "")
        if match and float(match.group(1)) > 0:
            return match.group(1)
    return ""


def read_labelled_boxes(text):
    for pattern in LABELLED_BOXES_RES:
        match = pattern.search(text or "")
        if match and 0 < int(match.group(1)) < 1000:
            return match.group(1)
    return ""


def standout_number(text):
    """The first long number standing on its own on a docket — the one printed
    large beside the barcode — offered to the operator, never taken: lines that
    say what their number is (Ph, A/c, GSTIN, PIN, E-way…) are passed over."""
    for line in (text or "").splitlines():
        if NOT_AN_LR.search(line):
            continue
        for run in re.findall(r"(?<![\w/.(-])(\d{8,12})(?![\w/.)-])", line):
            # Not an STD code, and not a mobile: ten digits from 6 to 9 is a
            # phone in India ("TIRUPATHI(9000000001)" on a Chittoor slip).
            if run.startswith("0") or (len(run) == 10 and run[0] in "6789"):
                continue
            return run
    return ""


def squash(text):
    return re.sub(r"\s+", "", (text or "")).lower()


# Carriers learned since this module was written: names an operator has
# confirmed on a docket. Filled from settings at startup, so a carrier seen
# once is recognised for ever after without anybody changing code.
LEARNED = []


def remember(name):
    name = (name or "").strip()
    if name and name not in LEARNED and not any(
            c["name"].lower() == name.lower() for c in COURIERS):
        LEARNED.append(name)


def identify(text):
    """Which courier's document is this? Returns the entry, or None.

    One marker is enough because each is wording no other courier's paperwork
    carries — a tracking domain, a company name. Scored so that a page
    mentioning two of one courier's markers beats a page mentioning one of
    another's, which matters on a docket that names a partner carrier.
    """
    squashed = squash(text)
    if not squashed:
        return None
    best, best_score = None, 0
    for courier in COURIERS:
        score = sum(1 for marker in courier["markers"] if marker in squashed)
        if score > best_score:
            best, best_score = courier, score
    if best:
        return best

    # Then anything an operator has confirmed on a docket before.
    for name in LEARNED:
        if squash(name) and squash(name) in squashed:
            return {"name": name, "markers": (squash(name),), "lr": (),
                    "handwritten_lr": False, "learned": True}
    return None


# The e-way bill names the carrier outright:
#   Transporter 29ABCDE0001F1Z5-SMEXPRESSLOGISTICSPRIVATELIMITED
# which is worth more than a faint docket, because it is generated text rather
# than a scan of a carbon copy. It is the second way in when the docket itself
# cannot be read.
TRANSPORTER_RE = re.compile(
    r"Transporter\s*(?:Name|ID)?\s*[:\-]?\s*([0-9A-Z]{15})?\s*[-–]?\s*([A-Za-z][A-Za-z .&]{4,})",
    re.IGNORECASE,
)


# Words that appear in the name of a carrier and almost nothing else. A
# letterhead line containing one of these is the company's own name.
CARRIER_WORDS = ("LOGISTICS", "COURIERS", "COURIER", "CARGO", "TRANSPORT",
                 "ROADLINES", "ROADWAYS", "CARRIERS", "TRAVELS", "PARCEL",
                 "PACKERS", "MOVERS", "EXPRESS", "FREIGHT")

# Noise that sits around the name on a docket.
NAME_NOISE = ("FOR", "THE", "M/S", "GSTIN", "PAN", "CIN", "PH", "PHONE", "MOB")


# Words that belong to the document rather than the company. "PARCEL/LUGGAGE
# RECEIPT" contains a carrier word and is a title; so does an advertising line
# about express service, domestic and international.
NOT_A_NAME = {"RECEIPT", "NOTE", "COPY", "BILL", "JURISDICTION", "SUBJECT",
              "SERVICE", "SERVICES", "DOMESTIC", "INTERNATIONAL", "CONSIGNMENT",
              "DELIVERY", "BOOKING", "OFFICE", "GODOWN", "BRANCH",
              # An e-way bill's own field labels. "Transporter" sits directly
              # in front of the transporter's name, and swallowing it both
              # spoils the name and sinks the capitals test that tells a
              # letterhead from a sentence.
              "TRANSPORTER", "CONSIGNOR", "CONSIGNEE", "SUPPLIER", "RECIPIENT",
              "VEHICLE", "GENERATED", "ADDRESS",
              # "TRACK YOUR PARCEL" in a docket's footer (M.S.S, 5 Dec 2026).
              "TRACK", "YOUR", "TRACKYOUR"}


def discover_name(text):
    """The carrier's name, read off a docket this module has never seen.

    New carriers turn up constantly, and a list of each one's vocabulary is out
    of date the day it is written — VRL Logistics and Ideal Express Cargo both
    arrived in one day's post. So the name is taken the way a person takes it:
    the letterhead line that reads like a company.

    The name is the words *ending* at the carrier word, not starting from it:
    "VRL LOGISTICS LTD FSSLIC.No.:1001..." is VRL Logistics, and
    "For IDEAL EXPRESS CARGO" is Ideal Express Cargo. Returns "" when nothing
    reads like a name, which leaves the operator to type it.
    """
    for raw in (text or "").splitlines():
        found = _name_in_line(raw)
        if found:
            return found
    return ""


def _name_in_line(line):
    text = re.sub(r"[^A-Za-z0-9&./ -]", " ", line or "")
    text = re.sub(r"^\s*(?:for|m/s\.?)\s+", "", text, flags=re.IGNORECASE)
    # An e-way bill gives the transporter as GSTIN-then-name, run together:
    # "29ABCDE0002F1Z5-CHITTOORTRANSPORT". Neither the GSTIN nor the bare state
    # code that a shorter form leaves behind is part of the company's name, and
    # neither may reach the customer's mail.
    text = re.sub(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]-(?=[A-Za-z])", "", text)
    text = re.sub(r"\b[A-Z]{2}-(?=[A-Z])", "", text)
    try:
        import names
        text = names.respace(text)
    except Exception:
        pass

    words = [w for w in text.split() if w.strip(".-&")]
    upper = [re.sub(r"[^A-Za-z]", "", w).upper() for w in words]
    if not any(w in CARRIER_WORDS for w in upper):
        return ""

    last = max(i for i, w in enumerate(upper) if w in CARRIER_WORDS)
    # Carry on through carrier words that run together: EXPRESS CARGO.
    while last + 1 < len(upper) and upper[last + 1] in CARRIER_WORDS:
        last += 1
    first = last
    while first > 0 and (last - first) < 3:
        candidate = upper[first - 1]
        if not candidate or candidate in NAME_NOISE or candidate in NOT_A_NAME:
            break
        if not re.fullmatch(r"[A-Z][A-Z&.-]*", words[first - 1].upper()):
            break
        first -= 1

    picked = words[first:last + 1]
    if len(picked) < 2:
        return ""
    if any(re.sub(r"[^A-Za-z]", "", w).upper() in NOT_A_NAME for w in picked):
        return ""
    # A letterhead is capitals; a sentence that happens to contain "transport"
    # is not.
    letters = [c for w in picked for c in w if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.7:
        return ""
    name = " ".join(picked).strip(" .-&")
    return name if 6 <= len(name) <= 45 else ""


def identify_from_transporter(text):
    """The carrier named on an e-way bill's Transporter line, or None."""
    for line in (text or "").splitlines():
        if "transporter" not in line.lower():
            continue
        courier = identify(line)
        if courier:
            return courier
    return None


# Wording that says "this is a carrier's document" without saying whose. It
# exists because the alternative is worse: a docket from a carrier not in the
# table above looked like nothing at all, so the bundle appeared to have no
# docket — and a bundle with no docket is a Blue Dart consignment. One real
# invoice went out from SHREE LAXMI CARGO labelled Blue Dart, with an empty
# waybill number, because of it.
#
# Two are required. One on its own appears on invoices too.
DOCKET_MARKERS = ("consignee", "consigner", "consignor", "freightcharges",
                  "topay", "docketcharges", "consignmentnote", "lorryreceipt",
                  "airwaybill", "pkgs", "gcnote")


def looks_like_a_docket(text):
    """Is this a carrier's document, whoever the carrier is?"""
    squashed = squash(text)
    return sum(1 for marker in DOCKET_MARKERS if marker in squashed) >= 2


# A tax invoice says so, in one of a few ways. This is the page type worth
# recognising positively, because everything else in a dispatch bundle is a
# courier's document by elimination — and that is a rule no new carrier can
# break, where a list of their vocabulary is out of date the day it is written.
#
# It had to be: IDEAL EXPRESS CARGO's receipt says "Parcel/Luggage Receipt",
# "Received From", "Delivery to" and not one word this module was looking for,
# so a real dispatch came through as Blue Dart with no waybill number.
INVOICE_MARKERS = ("taxinvoicecumdeliverynote", "taxinvoice", "billto")

# Below this a page is a blank or a smudge, not a document.
ENOUGH_TEXT = 40


def looks_like_an_invoice(text):
    squashed = squash(text)
    if "taxinvoice" in squashed:
        return True
    return "invoiceno" in squashed and "billto" in squashed


def looks_like_a_courier_page(text):
    """Is this page anything other than the invoice itself?

    Named for what it is used for rather than what it tests. A bundle is an
    invoice and the paperwork that travelled with it, so a page carrying real
    text that is not the invoice is that paperwork — whoever issued it, and
    whatever they call the fields on it.
    """
    if identify(text) is not None or is_eway_bill(text) or looks_like_a_docket(text):
        return True
    if looks_like_an_invoice(text):
        return False
    return len(squash(text)) >= ENOUGH_TEXT


# The GST e-way bill that travels with the consignment. It names the
# transporter, which is why it trips courier identification — but it is not the
# courier's docket, and the numbers on it are the e-way bill number and the
# HSN, not an LR. Reading one as a docket put the ceiling-fan HSN 84145120 into
# a customer's mail as their tracking number.
#
# Two of these are needed, not one, and a page calling itself a consignment note
# is never one (5 Oct 2026): SM Express print a box headed "E-WAYBILL No." on
# their own docket, which squashes to "e-waybillno" — and both SM slips of that
# day were set aside as e-way bills, LR, weight and box count with them.
EWAY_MARKERS = ("e-waybillno", "ewaybillno", "part-aslip", "partaslip", "waybilldate",
                "gstinofsupplier", "placeofdispatch", "placeofdelivery",
                "reasonfortransportation", "transactiontype", "validfrom", "valueofgoods")
DOCKET_TITLES = ("consignmentnote", "consignmentnoteno")


# The e-way bill's own title. On its own it is enough: no docket calls itself
# a Part-A slip. VEDATHMA's two bundles (LP 262700670/671, 10 Dec 2026) were
# scanned with the left edge of that page cut off — "aceofDispatch",
# "alidFrom" — so the labels above fell short of two, the page was read as a
# Delhivery waybill (it names DELHIVERY LIMITED as transporter), and the
# e-way bill number, printed twice on it, went out as the LR.
EWAY_TITLES = ("part-aslip", "partaslip", "part-a-slip")


def is_eway_bill(text):
    squashed = squash(text)
    if any(title in squashed for title in DOCKET_TITLES):
        return False
    if any(title in squashed for title in EWAY_TITLES):
        return True
    return sum(1 for marker in EWAY_MARKERS if marker in squashed) >= 2


def read_lr(text, courier):
    """The LR or airway bill number, or "" where it is handwritten.

    Matched against the text as printed rather than a squashed copy: these are
    reference numbers, and squashing runs them into whatever is beside them.
    """
    if not courier or courier.get("handwritten_lr"):
        return ""
    for pattern in courier["lr"]:
        match = pattern_search(pattern, text)
        if match:
            return re.sub(r"\s+", "", match)
    return ""


def pattern_search(pattern, text):
    compiled = re.compile(pattern) if isinstance(pattern, str) else pattern
    match = compiled.search(text or "")
    return match.group(1) if match else None


def read_weight(text):
    """The consignment weight in kilograms, if the docket prints one."""
    for pattern in WEIGHT_RES:
        match = pattern.search(text or "")
        if match:
            return match.group(1)
    return ""


# Blue Dart waybill numbers on this account all begin the same way, because
# they come off one book: 16446491036, 16446491176, 16446491051. The series is
# not used to invent digits — it is used to tell a clean read from a bad one,
# because the recogniser is confident either way and its confidence score says
# nothing about whether the digits are right.
#
# Measured against five real invoices: two came back exact, one was a single
# digit out (16446441051 for ...91051) and two were unrecognisable
# (08116494191 for 16446491180). Every one of the bad reads fails this check.
BLUE_DART_SERIES = "1644649"
BLUE_DART_LENGTH = 11


def pick_handwritten_lr(runs, series=BLUE_DART_SERIES, length=BLUE_DART_LENGTH):
    """Choose the waybill number from what was read off the top of an invoice.

    Returns (digits, trusted). `trusted` is never a reason to skip a human —
    the number goes to a customer as their tracking reference and a wrong one
    is worse than a blank. It decides how loudly the queue asks: a read that
    matches the series and the length is offered quietly, anything else is
    flagged as probably wrong.
    """
    if not runs:
        return "", False

    # A leading zero means an STD code, not a waybill. The top of an invoice
    # carries the branch telephone number in the same large digits as the
    # handwritten LR, and it reads far more cleanly than handwriting does — so
    # it wins on every invoice where the handwriting is faint. Acme's own
    # 08042929292 went out in an LR field once already, and 08035004859 (the
    # Sadashivanagar landline) was sitting in the next one.
    candidates = [r for r in runs
                  if len(r["digits"]) >= 8 and not r["digits"].startswith("0")]
    if not candidates:
        return "", False

    # The waybill is written above the letterhead, so it is the topmost run.
    # Anything further down is the phone number, the IRN or the invoice number.
    best = candidates[0]
    for run in candidates:
        if run["digits"].startswith(series) and len(run["digits"]) == length:
            best = run
            break

    digits = best["digits"]
    trusted = digits.startswith(series) and len(digits) == length
    return digits, trusted


def read_page(page, zoom=None):
    """A non-Delhivery courier docket -> the fields the queue would have typed.

    Deliberately narrow. These dockets are scans of carbon copies, mostly
    filled in by hand, and the only things worth taking off them are the ones
    that are printed: who the courier is, and — for some of them — the
    reference number.
    """
    text = page.get("text") or ""
    courier = identify(text)
    name = courier["name"] if courier else ""

    # Positional fields win over the text scan: on a consignment note the
    # heading a value sits under is what says which weight it is, and reading
    # the first number that happens to be near the word "weight" picks up the
    # gross weight or the liability limit instead.
    placed = read_positional(page, name, zoom=zoom)

    # SM Express have a module of their own: their slip is a printed grid with
    # five fields worth having, in five different places, and one of them —
    # the invoice number written beside E-WAY BILL — has no equivalent on any
    # other courier's paperwork.
    invoice_ref = placed.pop("invoice_ref", "")
    # Where the carrier is not one we know, read its name off the letterhead so
    # the operator is offered it rather than an empty box.
    courier_guess = "" if courier else discover_name(text)
    if name == "SM Express Logistics":
        slip = sm_express_parser.read(page, zoom=zoom)
        invoice_ref = slip["invoice_ref"]
        for field in ("lr_number", "box_count", "weight_kg", "dispatch_date"):
            if slip[field] and not placed.get(field):
                placed[field] = slip[field]

    handwritten = bool(courier and courier.get("handwritten_lr"))
    lr = placed.get("lr_number") or read_lr(text, courier)
    if not lr and not handwritten:
        lr = _safe(read_labelled_lr, text)
    return {
        "courier_name": name,
        "courier_guess": courier_guess,
        "invoice_ref": invoice_ref,
        "lr_number": lr,
        # Nothing labelled: the long number standing alone is offered, not kept.
        "lr_guess": "" if lr or handwritten else _safe(standout_number, text),
        "lr_is_handwritten": handwritten,
        "weight_kg": placed.get("weight_kg") or read_weight(text) or _safe(read_labelled_weight, text),
        "invoice_no": "",
        "other_invoice_nos": [],
        "customer_name": "",
        "invoice_total": "",
        "dispatch_date": placed.get("dispatch_date", ""),
        "box_count": placed.get("box_count", "") or _safe(read_labelled_boxes, text),
        "notes": [],
    }
