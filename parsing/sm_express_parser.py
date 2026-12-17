"""SM Express Logistics consignment notes, read by zone.

Their slip is a printed grid filled in by hand, and the two are worth keeping
apart: what the printer put there survives a scan, and what somebody wrote in
biro inside a hand-drawn circle mostly does not.

Measured against the real slips:

    LR number        printed under the top-right barcode      read reliably
    invoice ref      handwritten beside E-WAY BILL, large     read reliably
    No of Pcs        handwritten, circled, small              usually lost
    Chargeable Wt    handwritten, circled, small              usually lost
    dispatch date    handwritten, bottom-left                 lost

So the first two are taken as values. The other three are read where they are
legible and left blank where they are not — never half-read: on one real slip
the chargeable weight of 12 came back as "2", which is a wrong weight, a wrong
courier charge and a wrong figure in a customer's mail. Blank asks a question;
"2" does not.

Since 8 Dec 2026 the two circled figures get a second look when the page-level
reading misses them: the cell is found by the printed columns beside it, and
read digits-only, two ways (`circled_figure`, and scan_reader.read_figure for
the pictures). On twenty real slips whose sent figures are known, it read 5
piece counts and 8 weights, all right, and left the other 27 blank — before
the widened re-read it had taken the 3 of a 39 kg weight for the whole figure.
Most of the blanks are a digit drawn into the circle; those stay a question.
"""

import re

# The consignment number, printed under the barcode top right and repeated
# down the right-hand tear-off strip.
LR_RE = re.compile(r"\b(\d{8})\b")

# The invoice this slip belongs to, written beside E-WAY BILL. Acme invoice
# numbers are nine digits after a two-letter series, and the series is not
# always written — 262700353 for MU262700353 — so the digits are what matches.
INVOICE_REF_RE = re.compile(r"\b(\d{9})\b")

# Zones, as fractions of the page: (x0, x1, top, bottom). The slip occupies the
# top third of an A4 scan, so these are of the whole page rather than of it.
ZONES = {
    "lr_number": (0.55, 0.95, 0.03, 0.11),
    "invoice_ref": (0.42, 0.80, 0.08, 0.20),
    "dispatch_date": (0.05, 0.42, 0.33, 0.52),
}

DATE_RE = re.compile(r"\b(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{2,4})\b")

# Column headings on the middle table, for the two circled figures.
PCS_HEADINGS = ("noofpcs", "noofpes", "no.ofpcs", "noofpc")
WEIGHT_HEADINGS = ("chargeablewt", "chargeable", "wt.")

VALUE_CONFIDENCE = 0.85


def read(page, zoom=None):
    """Everything this slip will give up. Missing values come back as "".

    `zoom(box)` reads one rectangle of the page rendered larger, and is what
    makes the printed fields legible at all: at page resolution the LR number
    is found, and the invoice reference beside E-WAY BILL is not.
    """
    out = {"lr_number": "", "invoice_ref": "", "box_count": "",
           "weight_kg": "", "dispatch_date": "", "notes": []}

    text = page.get("text") or ""
    words = page.get("words") or []

    out["lr_number"] = _first(LR_RE, text)
    out["box_count"], out["weight_kg"] = _circled_figures(words)

    # Still missing: read the circled figure from the cell itself, found by
    # the printed columns either side of it rather than by its own heading —
    # "No of Pcs" is the heading the circle is drawn through, and it came back
    # as "No.oiR", "NoofRes" or nothing at all.
    figure = getattr(zoom, "figure", None)
    if figure is not None:
        for field, cell in (("box_count", "pieces"), ("weight_kg", "weight")):
            if not out[field]:
                out[field] = circled_figure(page, figure, cell)
    # The date is taken from its corner and from nowhere else. Read off the
    # whole page it matched the printed phone line — "022-68420900/11/12/13" —
    # and dispatched the consignment in 2013.

    if zoom is None:
        return out

    for field, box in ZONES.items():
        if out.get(field):
            continue
        found = zoom(box)
        if field == "dispatch_date":
            out[field] = _date(" ".join(w["text"] for w in found))
        else:
            pattern = LR_RE if field == "lr_number" else INVOICE_REF_RE
            out[field] = _first_word(pattern, found)

    return out


def _first(pattern, text):
    match = pattern.search(text or "")
    return match.group(1) if match else ""


def _first_word(pattern, words):
    """The first word matching, of those the recogniser was sure about.

    Confidence is worth having here and nowhere else on this slip: these two
    fields are printed or written large, so a low score means it read
    something else — a phone number, a form serial — rather than that it
    struggled with the right thing.
    """
    for word in words:
        if word.get("confidence", 1.0) < VALUE_CONFIDENCE:
            continue
        match = pattern.search(word["text"])
        if match:
            return match.group(1)
    return ""


# A dispatch date is this year or near it. Anything else came from something
# that is not a date: a phone extension list, a form number, a pin code.
PLAUSIBLE_YEARS = range(2024, 2036)


def _date(text):
    """'20/8/26' -> '20/08/26'. Day first, as everything here is."""
    for day, month, year in DATE_RE.findall(text or ""):
        day, month = int(day), int(month)
        full = int(year) + 2000 if len(year) <= 2 else int(year)
        if not (1 <= day <= 31 and 1 <= month <= 12):
            continue
        if full not in PLAUSIBLE_YEARS:
            continue
        return f"{day:02d}/{month:02d}/{str(full)[-2:]}"
    return ""


def _circled_figures(words):
    """(pieces, chargeable weight) from the middle table.

    Both are handwritten inside a hand-drawn circle, and both are taken only
    from what the page-level pass already read — no zooming in after them.
    Looking harder here does not find the figure, it finds a fragment of it,
    and half of 12 is 2.

    Each is assigned by which heading it sits nearest. A figure that is not
    clearly nearer one heading than the other is not assigned at all.
    """
    pcs = _heading(words, PCS_HEADINGS)
    weight = _heading(words, WEIGHT_HEADINGS)
    if pcs is None or weight is None:
        return "", ""

    band_top = max(pcs["bottom"], weight["bottom"])
    tall = max(weight["bottom"] - weight["top"], 8.0)

    boxes = value = ""
    for word in words:
        text = word["text"].strip()
        if not re.fullmatch(r"\d{1,4}(?:\.\d{1,3})?", text):
            continue
        if not (band_top - tall * 0.5 <= word["top"] <= band_top + tall * 3):
            continue
        middle = (word["x0"] + word["x1"]) / 2
        to_pcs = abs(middle - (pcs["x0"] + pcs["x1"]) / 2)
        to_weight = abs(middle - (weight["x0"] + weight["x1"]) / 2)
        # And within reach of its own heading: nearer the weight than the
        # pieces is not enough on its own — SHIVAAY's slip (10 Dec 2026) had a
        # "20" off the LR printed down its right edge, ten heading-heights past
        # Chargeable Wt., and it went out as 20 kg (see couriers.POSITIONAL).
        if to_pcs < to_weight * 0.6 and word["x0"] <= pcs["x1"] + tall * 1.5:
            boxes = boxes or text
        elif to_weight < to_pcs * 0.6 and word["x0"] <= weight["x1"] + tall * 4:
            value = value or text
    return boxes, value


# Where the two circled cells sit, in widths of the grid's own columns measured
# from the left edge of the printed "GROSS Wt" heading — the two headings the
# recogniser reads on every slip are GROSS Wt and VOL.Wt beside it, and the
# distance between them is the ruler. Measured on seven slips: the pieces cell
# runs from -2.04 to -1.29 of those widths, the chargeable weight from +1.60 to
# +2.40; the row the figures are written in from the heading's foot down to
# 2.35 heading-heights below it.
FIGURE_CELLS = {
    "pieces": {"cell": (-2.04, -1.29), "look": (-2.35, -0.95), "longest": 3},
    "weight": {"cell": (1.60, 2.40), "look": (1.30, 2.75), "longest": 4},
}
FIGURE_ROW = 2.35
FIGURE_CONFIDENCE = 0.5
FIGURE_SHARE = 0.9
# A reading with nothing else in the cell to agree with it must be surer than
# that. S S AMALGUS (MU 262700575, 9 Dec 2026): 14 kg with its 4 touching the
# circle; the cell alone read "1" at 0.62 and the weight went out as 1 kg.
FIGURE_LONE_CONFIDENCE = 0.75


def _ruler(words):
    """(GROSS Wt, column width) — or None when the grid cannot be measured."""
    for gross in words:
        if "gross" not in gross["text"].lower():
            continue
        tall = gross["bottom"] - gross["top"]
        for vol in words:
            if not re.sub(r"\s+", "", vol["text"]).lower().startswith("vol"):
                continue
            pitch = vol["x0"] - gross["x0"]
            if abs(vol["top"] - gross["top"]) < tall and 2 * tall < pitch < 15 * tall:
                return gross, pitch
    return None


def circled_figure(page, figure, cell):
    """The pieces or the chargeable weight, read from inside its circle.

    `figure(spec)` is scan_reader.read_figure for this page. It reads the cell
    two ways, digits only, and this decides: a reading is believed only when it
    is sure of itself, nothing else read in the cell says otherwise, and it is
    the shape of the figure (1-3 digits of pieces, 1-4 of weight, no leading
    zero). Anything less returns "" — the carton estimate and the question to
    the operator are still there, and a blank asks where a wrong number would
    not.
    """
    words = page.get("words") or []
    ruler = _ruler(words)
    width, height = page.get("width") or 0, page.get("height") or 0
    if ruler is None or not (width and height):
        return ""
    gross, pitch = ruler
    layout = FIGURE_CELLS[cell]
    tall = gross["bottom"] - gross["top"]
    across = lambda at: (gross["x0"] + at * pitch) / width
    spec = {
        "box": (across(layout["look"][0]), across(layout["look"][1]),
                (gross["top"] - 0.8 * tall) / height, (gross["bottom"] + 3.6 * tall) / height),
        "cell": (across(layout["cell"][0]), across(layout["cell"][1]),
                 gross["bottom"] / height, (gross["bottom"] + FIGURE_ROW * tall) / height),
        "text_height": tall / height,
        "pitch": pitch / width,
    }
    try:
        found = figure(spec) or {}
    except Exception:                       # noqa: BLE001 — a second look, never a failure
        return ""
    readings = list(found.get("detected") or [])
    if found.get("cell"):
        readings.append(found["cell"])
    said = {r["digits"] for r in readings if r.get("digits")}
    sure = {r["digits"] for r in readings
            if r.get("digits") and r.get("confidence", 0) >= FIGURE_CONFIDENCE
            and r.get("share", 0) >= FIGURE_SHARE}
    if len(sure) != 1 or said != sure:
        return ""
    if len(readings) == 1 and readings[0].get("confidence", 0) < FIGURE_LONE_CONFIDENCE:
        return ""
    value = sure.pop()
    if len(value) > layout["longest"] or value.startswith("0"):
        return ""
    return value


def _heading(words, markers):
    for word in words:
        squashed = re.sub(r"\s+", "", word["text"]).lower()
        if any(m in squashed for m in markers):
            return word
    return None
