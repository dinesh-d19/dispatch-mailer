"""Pulls Invoice No / From / Customer / Date / Items out of a Acme supplier
tax invoice PDF.

Tuned against the "Acme Exports" format:

    Acme Exports              <- supplier name is the first line of text
    15 Krishnanagar Ind Area,
    ...
    Tax Invoice cum Delivery Note              GSTIN : ...
                                                Invoice No :  FR 262702169
                                                Invoice Date :  03-08-2026
    Bill To :                         Ship To :
    Name :  M/S MANGALDEEP            Name :  M/S MANGALDEEP
    ...
    S.no  Model                          HSN  Description  Qty  Unit Price  Total
    1     VIENNA (52) (DC) (ABS) MATTE   ...  Ceiling Fan   2      9147.46  18294.92
          WHITE
    2     VIENNA (52) (DC) (ABS) BRUSH   ...  Ceiling Fan   1      8470.34   8470.34
          NICKEL

Items are read from word coordinates, not from extract_tables(). The item area
is one open box with column dividers but no rules between rows, so pdfplumber
collapses the whole box into a single table row and the mapping from item name
to quantity is lost. Instead we take the column x-boundaries from the vertical
rules, group words into visual lines by y, and bucket each word into a column.
A line that carries a quantity starts a new item; a line with text only in the
Model column is a wrapped continuation of the name above it.

Any field that can't be found is left blank with a note in parse_notes, so the
review screen degrades to manual entry instead of guessing.

Extended for the dispatch mailer, additively -- the gate pass app reads only
sl_no / item_name / quantity and is unaffected by the extra keys:

  * each item also carries `description` (the "Ceiling Fan" column), which is
    the only reliable signal for categorising a fan, because fan model names
    -- VIENNA, MICRON, HAWK, BUDDY -- contain no word that says "fan"
  * each item also carries `unit_price` and `line_total`
  * the invoice's grand total is read into `invoice_total`

All three are Decimal-safe strings ("7454.24"), never floats: this number is
quoted to a customer in an email.
"""

import datetime
from decimal import Decimal
import re

import pdfplumber

# Imported at the bottom of the module's own imports on purpose: the transfer
# parser imports this one back, for the shared column logic and letterhead
# reading. Python resolves the cycle because neither uses the other at import
# time, only inside functions.
import categorise
import couriers
import names
import stock_transfer_parser
import waybill_parser

# The label alone. What follows it on the same line is the number on a text
# PDF; on a scan the recogniser may put the number on the line above or below
# ("IRN:... FR 262703034" / "Invoice No:" / "Invoice Date: 03-10-2026"), and
# reading "whatever comes next" took the invoice date for the number.
INVOICE_NO_LABEL_RE = re.compile(r"Invoice\s*No\.?\s*[:\uff1a]?", re.IGNORECASE)
# The supplier's invoice numbers: two series letters and nine digits.
INVOICE_NUMBER_RE = re.compile(r"\b([A-Z]{2})\s?(\d{9})\b")
INVOICE_DATE_RE = re.compile(r"Invoice\s*Date\s*:?\s*([0-9]{1,2}-[0-9]{1,2}-(?:20[0-9]{2}|[0-9]{2}))", re.IGNORECASE)
# What a scan leaves in front of a customer's name: the honorific, read as
# "M/S", "M/s" or "MIS", sometimes behind a stray "e:" from the label.
NAME_HONORIFIC_RE = re.compile(r"^(?:[A-Za-z]{1,2}\s*[:\uff1a]\s*)?(?:M\s*/\s*S\.?\s*|MIS\b\.?\s*)", re.IGNORECASE)
BILL_TO_NAME_RE = re.compile(
    r"Name\s*\.?\s*[:\uff1a]?\s*(?:M/S\.?\s*)?(.+?)(?=\s+Name\s*\.?\s*[:\uff1a]|\n|$)",
    re.IGNORECASE,
)

# Header labels that mark the start of the item table, in column order.
NAME_HEADERS = ("model", "item")
QTY_HEADERS = ("qty", "quantity")
# "Qty" as recognition misreads it on a scan: "Qly", "Oty", "Qtv", "0ty". LA
# ESPADA's BI 262700352 (28 Oct 2026) printed "Qly", the item table was never
# found, and its DIANA and CLIFF BLACK were missing from the joined mail. Only
# ever matched on the line that also carries the name heading.
# And "aty" (GIANIS RETAIL, FR 262703816, 9 Dec 2026): the Q read as an a.
QTY_MISREAD_RE = re.compile(r"[qo0a][tl1i|][yv]")
SL_HEADERS = ("s.no", "sl", "sno")
# "Model No" is a code column, never the name -- see _name_column_index.
NUMBER_HEADING_RE = re.compile(r"\bno\.?\b|\bcode\b|\bnumber\b")

# Set as the only note when one of our own printed passes is uploaded. db.py
# matches on it so the operator is told what is actually wrong, rather than
# being sent to fix a missing customer name that was never going to be there.
GATE_PASS_UPLOADED_NOTE = (
    "this is a printed gate pass, not a supplier invoice — upload the "
    "supplier's tax invoice instead"
)

# The grand total, tried in order. The first is what the Acme Exports invoice
# prints; the others are the phrasings that show up on the other formats.
#
# Every one of them requires digits immediately after the label, which is what
# stops "Total Amount in words: Eight Thousand ... Only" from matching and
# putting the word "Eight" in a customer's mail.
# "[Il1|]nvoice": OCR reads the capital I as a small l — "Total lnvoice Amount"
# on BI 262700281 — and the total was lost (10 Oct 2026).
INVOICE_TOTAL_RES = (
    re.compile(r"Total\s*[Il1|]{1,2}nvoice\s+Amount[^\n]*?Rs\.?\s*([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE),
    re.compile(r"Grand\s+Total[^\n]*?Rs\.?\s*([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE),
    re.compile(r"Grand\s+Total\s*:?\s*([\d,]+\.\d{2})", re.IGNORECASE),
    re.compile(r"Total\s+Amount\s*(?:\([^)]*\))?\s*:?\s*Rs\.?\s*([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE),
)

# Column headings, matched on their text rather than their position. Suppliers
# reorder and insert columns; see _name_column_index for what that cost once.
DESC_HEADERS = ("description", "particulars", "item description")
HSN_HEADERS = ("hsn", "hsn/sac", "hsn / sac", "hsn code", "hsn/sac code", "sac")

# A fan's HSN code, found anywhere on its row. The fallback for a scan where the
# HSN column's heading did not survive recognition: every fan and fan part is
# under heading 8414, and a run of eight digits starting 8414 is not a price, a
# quantity or a model number on any invoice this app has seen.
HSN_IN_ROW_RE = re.compile(r"(?<!\d)(8414\d{4})(?!\d)")
PRICE_HEADERS = ("unit price", "rate", "price", "unit rate")
LINE_TOTAL_HEADERS = ("total", "amount", "value", "taxable value")

# A dispatch bundle is not one document. What actually arrives is the signed
# invoice scanned (no text layer at all) with the courier's waybill stapled
# behind it — and the waybill IS a text PDF, generated by Delhivery.
#
# Left alone, that one page of text was enough to convince the parser the
# bundle was readable, so instead of "this is a scan, type it in" the operator
# got six separate complaints about fields that were never going to be found.
# Waybill pages are therefore set aside before anything else is decided.
#
# The waybill's text comes through with its spaces stripped
# ("SHIPPER'SREFERENCENO.:FR262702382"), so the markers are matched against a
# whitespace-free copy. Two are required, so an invoice that merely mentions a
# shipment is not mistaken for one.
WAYBILL_MARKERS = (
    "shipper'sreferenceno",
    "totalnumberofboxes",
    "shipmentinformation",
    "shipmentpickedfrom",
)

# Text that marks the end of the item area, whichever appears first.
#
# Compared with the spaces taken out of both sides. A recognised page loses
# them — "Total Amountinwords:" — and the marker then never matched, so the
# item area ran to the foot of the page and the terms and conditions were
# appended to the item name, one continuation line at a time.
# The totals block closes the item area on the LAST page of an invoice. On any
# page before it there is no totals block at all — the table simply runs on —
# and the only thing under the items is the footer that every page carries.
#
# Without a marker for that footer the item area ran to the bottom of page one
# of a two-page invoice, and the last item's name came out as
# "GRANDMASTERMATTEWHITE70 INCHES AccountName:AcmeLLP Bank:AxisBankLtd.,
# ... Terms&Conditions: 1.Goodsoncesoldcannotbetakenback..." — which is what
# would have been read out to the customer as what they had been sent.
ITEM_AREA_END_MARKERS = (
    # the totals block, on the final page
    "total amount in words", "taxable amount", "bank details",
    "amount in words", "total invoice amount",
    # the footer, on every page
    "account name", "terms & conditions", "terms and conditions",
    "ifsc code", "account no", "signature of the customer",
    "authorised signatory",
)


def _squashed(text):
    return re.sub(r"\s+", "", (text or "").lower())


ITEM_AREA_END_SQUASHED = tuple(_squashed(m) for m in ITEM_AREA_END_MARKERS)

LINE_TOLERANCE = 3.0  # points; words within this vertical distance are one line

# The tolerance above is in PDF points, and it is wrong the moment the page did
# not come from a PDF. A page recognised by OCR is measured in image pixels at
# 200 dpi, so everything on it is about 2.8x further apart: "Model" and "Qty"
# sat 4 units apart on the same printed line and were judged to be on different
# rows, and the item table was never found at all.
#
# So the tolerance is derived from the page instead of assumed: a fraction of
# how tall the words on it actually are. That is the same number as before on a
# PDF, and the right one on a scan, at any resolution.
def _tolerance(words):
    heights = sorted((w["bottom"] - w["top"]) for w in words
                     if w["bottom"] > w["top"])
    if not heights:
        return LINE_TOLERANCE
    median = heights[len(heights) // 2]
    return max(LINE_TOLERANCE, median * 0.45)

EDGE_TOLERANCE = 2.0  # points; vertical rules closer than this are the same divider


def parse_invoice(pdf_path, ocr=None, read_top=None, read_zoom=None, read_figure=None):
    """Read one invoice PDF.

    `ocr` is an optional callable taking a list of page indexes and the pdf
    path, and returning pages in the same shape as the ones read here. It is
    used only when the invoice pages carry no text of their own — a scan — and
    it is injected rather than imported so that this module keeps working, and
    keeps being testable, on a machine with no OCR engine installed.
    """
    try:
        with pdfplumber.open(pdf_path) as pdf:
            pages = [
                {"text": p.extract_text() or "", "words": p.extract_words(),
                 "edges": list(p.edges), "index": i}
                for i, p in enumerate(pdf.pages)
            ]
    except Exception as exc:
        result = blank_result()
        result["notes"].append(f"could not read PDF: {exc}")
        return result

    return parse_pages(pages, ocr=ocr, pdf_path=pdf_path, read_top=read_top,
                       read_zoom=read_zoom, read_figure=read_figure)


def blank_result():
    """Every key the rest of the app reads, so no caller has to test for one."""
    return {
        "supplier_name": "",
        # The supplier's own GSTIN. Its first two digits are the state the
        # invoice was raised in, which is the only reliable thing on the page
        # that says which branch the goods left from — the mail opens
        # "dispatched from Bangalore", and that is not always Bangalore.
        "supplier_gstin": "",
        "customer_name": "",
        "invoice_no": "",
        "invoice_date": "",
        "invoice_total": "",
        "is_stock_transfer": False,
        "has_waybill": False,
        "lr_number": "",
        "courier_name": "",
        "courier_guess": "",
        "lr_is_handwritten": False,
        "lr_guess": "",
        # Whether that guess matches the shape of a real waybill number for
        # this account. Never a reason to skip a person — it decides how loudly
        # the queue says the reading is probably wrong.
        "lr_guess_trusted": False,
        "dispatch_date_from_waybill": "",
        "customer_name_source": "invoice",
        # True when the invoice pages carry no text layer — what was uploaded
        # is a scan of the signed invoice, not the billing software's own PDF.
        # Which of the two it is decides which document gets attached to the
        # mail, and the scan is the one the customer should receive.
        "is_scanned_invoice": False,
        # True when the fields below were recovered by OCR rather than read
        # from a text layer. OCR is good but it is not certain, so the queue
        # says so and every figure stays editable.
        "read_by_ocr": False,
        "weight_kg": "",
        "box_count": "",
        "invoice_ref": "",
        # How the courier and its LR number were arrived at, so a figure in a
        # customer's mail can be traced back to the thing it was read off.
        "extraction_path": "",
        "box_count_estimated": False,
        "requires_human_review": False,
        "confidence_score": 0.0,
        "other_invoice_nos": [],
        # Which fields were taken from the waybill rather than read off the
        # invoice. The invoice always outranks the waybill, so when the invoice
        # is later recovered by OCR these are the ones it may correct.
        "waybill_filled": [],
        "items": [],
        "notes": [],
    }


def parse_pages(pages, ocr=None, pdf_path=None, read_top=None, read_zoom=None,
                read_figure=None):
    """The parse itself, over pages that have already been loaded."""
    result = blank_result()

    waybill_pages = [p for p in pages if _looks_like_a_waybill(p["text"])]
    pages = [p for p in pages if p not in waybill_pages]
    result["has_waybill"] = bool(waybill_pages)

    waybill = _read_courier_pages(waybill_pages, pdf_path, read_zoom, read_figure)

    if not pages or not any(p["text"].strip() for p in pages):
        result["is_scanned_invoice"] = True

        # Nothing on the invoice pages, so read them with our own eyes. This is
        # the only path that reaches OCR: a text layer is always believed over
        # a recognised one.
        if ocr is not None and pages:
            recognised = ocr(pdf_path, [p.get("index", i) for i, p in enumerate(pages)])
            if recognised and any(p["text"].strip() for p in recognised):
                result = parse_pages(recognised, ocr=None, pdf_path=pdf_path,
                                     read_top=read_top, read_zoom=read_zoom,
                                     read_figure=read_figure)
                result["is_scanned_invoice"] = True
                result["read_by_ocr"] = True
                # OR, not assignment. Before OCR nothing on a fully scanned
                # bundle looks like a courier document, so `waybill_pages` here
                # is empty — and assigning it threw away the courier page the
                # recognised parse had just found. Every non-Delhivery bundle
                # then asked for an LR copy it already had stapled to it.
                result["has_waybill"] = result.get("has_waybill") or bool(waybill_pages)
                if waybill:
                    _apply_waybill(result, waybill)
                return result

        if waybill and not pages:
            # Not an unreadable invoice — no invoice at all. The SM Express
            # bundle for Sumangali was a single page: the consignment note on
            # its own, with nothing stapled behind it. Telling the operator the
            # scan came out badly sends them back to the scanner to redo a job
            # that was never done, when what is missing is the invoice itself.
            _apply_waybill(result, waybill)
            result["notes"].append(
                "there is no invoice in this file — it holds the courier's "
                "document only. The consignment details came off that; the "
                "invoice details have to be typed in, or the invoice scanned "
                "and uploaded with it."
            )
        elif waybill:
            _apply_waybill(result, waybill)
            result["notes"].append(
                "the invoice pages are a scan, so the items could not be read. "
                "Everything else came off the courier document behind them — "
                "check it, and add the items."
            )
        else:
            result["notes"].append(
                "this PDF has no text in it — it is a scan or photo, so nothing "
                "can be read automatically. Type the details in below."
            )
        return result

    text = pages[0]["text"]

    # A gate pass this app printed earlier, fed back into the uploader. It
    # happens: the printed pass and the supplier invoice sit in the same folder
    # and look alike at a glance.
    #
    # Left to run, the parser produces confident nonsense rather than failing:
    # the two A5 halves of an A4 sheet are read as one line of text, so every
    # field comes out doubled ("FR 262702140 Date : 31-07-2026 Invoice No : FR
    # 262702140 ..."), the supplier reads as "Sl. No. : FZ-00057 Sl. No. :
    # FZ-00057", and the item count doubles. The operator was then told only
    # "no customer — could not be read from the PDF", which points at the wrong
    # problem entirely.
    if _looks_like_a_gate_pass(text):
        result["notes"].append(GATE_PASS_UPLOADED_NOTE)
        return result

    # A stock transfer memo moves goods between branches rather than selling
    # them. It still leaves the gate, so it still needs a pass, but its TO
    # number is not an invoice number and its destination is a branch rather
    # than a customer. Routed to its own module so that tightening one document
    # type cannot quietly shift the other.
    if stock_transfer_parser.looks_like_stock_transfer(text):
        transfer = stock_transfer_parser.parse_stock_transfer(pages)
        # A transfer memo moves goods between our own branches: there is no
        # customer to mail and no invoice total to quote. The keys are filled
        # in anyway so that every caller reads one shape, and the flag is what
        # the dispatch queue holds the row back on.
        transfer.setdefault("invoice_total", "")
        transfer["is_stock_transfer"] = True
        return transfer

    _parse_supplier(text, result)
    _parse_invoice_no(text, result)
    _parse_field(INVOICE_DATE_RE, text, result, "invoice_date", "invoice date")
    if not result.get("invoice_date"):
        _invoice_date_beside_label(text, result)
    _parse_customer(text, result)
    _parse_destination(text, result)
    _parse_supplier_gstin(text, result)

    # A long invoice continues its item table onto later pages, under a repeated
    # letterhead and a repeated column header. Every page that carries an item
    # header contributes items, in page order.
    items = []
    for page in pages:
        try:
            items.extend(extract_items(page["words"], page["edges"]))
        except Exception as exc:
            result["notes"].append(f"could not read the item table: {exc}")
            break
    for i, item in enumerate(items, start=1):
        item["sl_no"] = i
    result["items"] = items

    if not result["items"]:
        result["notes"].append("could not find an item table, add items manually")

    # The total lives at the foot of the last page, below the item box.
    _parse_invoice_total("\n".join(p["text"] for p in pages), result)

    # A readable invoice still has nothing to say about the LR number, the
    # weight or the box count. Those only exist on the courier's document.
    if waybill and waybill.get("courier_name"):
        _apply_waybill(result, waybill)
        result["extraction_path"] = "courier_docket"
    elif waybill_pages:
        # A courier page is in the bundle but it did not name a carrier this
        # app knows. Whatever else it gave up — a weight, a box count — is
        # still worth keeping; only the identity is missing.
        if waybill:
            _apply_waybill(result, waybill)
        _unreadable_docket(result, waybill_pages)
    else:
        _no_docket(result, pages, pdf_path, read_top)
        result["extraction_path"] = "direct_invoice_top_margin"

    # Last, the invoice's own words: "LR No: …" or "Docket: …" typed into its
    # notes by the office, where no courier document gave one (5 Oct 2026).
    _fallback(result, "the LR on the invoice", _lr_from_invoice_text, result, pages)
    _fallback(result, "the e-way bill", _identify_from_eway, result, waybill_pages)
    _fallback(result, "the total on the e-way bill", _total_from_eway, result, waybill_pages)
    _fallback(result, "the e-way bill check", _not_the_eway_number, result, waybill_pages + pages)
    _fallback(result, "the carton estimate", _estimate_box_count, result)
    _fallback(result, "the item check", _check_items_add_up, result, pages)
    _score(result)
    return result


def _identify_from_eway(result, waybill_pages):
    """Name the carrier from the e-way bill when the docket could not.

    The e-way bill's Transporter line is generated text rather than a scan of a
    carbon copy, so where a faint docket gives up nothing this still does.
    """
    if result.get("courier_name"):
        return
    for page in waybill_pages:
        courier = couriers.identify_from_transporter(page.get("text") or "")
        if courier:
            result["courier_name"] = courier["name"]
            result["extraction_path"] = "eway_transporter"
            result["notes"].append(
                f"the courier was taken from the e-way bill's transporter line, "
                f"not from a docket — check it is {courier['name']}"
            )
            return


# "E-Way Bill No: 192632376342" — twelve digits, on the e-way bill and printed
# again on some carriers' slips.
EWAY_NO_RE = re.compile(
    r"(?:way\s*bill\s*no\.?"
    # The e-way bill's "Unique No." (its first letter lost where the scan is
    # cropped), and Delhivery's own "EWBN :" — both the e-way bill number.
    r"|\b[uU]?nique\s*No\.?|\bEWBN)\s*[:.]?\s*(\d{4}\s?\d{4}\s?\d{4})(?!\d)",
    re.IGNORECASE)


def _not_the_eway_number(result, pages):
    """The e-way bill number is never the LR (5 Dec 2026).

    A Mahalingesh Roadlines bundle offered 192632376342 as "the number on the
    slip": it is the e-way bill's, printed large at the foot of that page and
    again on the slip. A customer tracking it with the carrier finds nothing.
    """
    numbers = {re.sub(r"\s", "", n) for n in
               EWAY_NO_RE.findall("\n".join(p.get("text") or "" for p in pages))}
    for key in ("lr_number", "lr_guess"):
        value = result.get(key) or ""
        if value and re.sub(r"\D", "", value) in numbers:
            result[key] = ""
            result["notes"].append(f"{value} is the e-way bill number, not the LR — "
                                   "type the LR from the courier's slip")


def _fallback(result, what, step, *args):
    """Run one of the later, best-effort steps without risking the rest.

    Everything read before it is kept if it trips over a page nobody has
    seen the like of; the row says which part to check by hand, instead of the
    whole scan failing to read (5 Oct 2026).
    """
    try:
        step(*args)
    except Exception as exc:                       # noqa: BLE001 — by design
        result["notes"].append(f"{what} could not be worked out ({type(exc).__name__}) — check it by hand")


TAXABLE_RE = re.compile(r"Taxable\s*Amount\s*:?\s*(?:Rs\.?|₹)?\s*([\d,]+\.\d{2})", re.IGNORECASE)


def _check_items_add_up(result, pages):
    """The items read, against the invoice's own taxable amount (15 Oct 2026).

    Every line's amount added up must come to the "Taxable Amount" printed
    under the table. When it does not, a line was missed or two were read as
    one — KAMAL 52 MATTE WHITE once vanished into the row above it — and the
    operator is told, with the difference, rather than the mail going out with
    a fan missing from it. Only where every line's amount was read.
    """
    match = TAXABLE_RE.search("\n".join(p.get("text") or "" for p in pages))
    items = result.get("items") or []
    if not match or not items or not all(str(i.get("line_total") or "").strip() for i in items):
        return
    printed = Decimal(match.group(1).replace(",", ""))
    read = sum(Decimal(str(i["line_total"]).replace(",", "")) for i in items)
    if abs(printed - read) > 1:
        short = "short of" if read < printed else "more than"
        result["notes"].append(
            f"the items read add up to Rs. {read:.2f}, {short} the invoice's taxable amount of "
            f"Rs. {printed:.2f} (a difference of Rs. {abs(printed - read):.2f}) — a line may have "
            f"been missed or two read as one: check the items against the invoice")


def _lr_from_invoice_text(result, pages):
    if result.get("lr_number") or result.get("lr_is_handwritten"):
        return
    written = couriers.read_labelled_lr("\n".join(p.get("text") or "" for p in pages))
    if written:
        result["lr_number"] = written
        result["lr_guess"] = ""
        result["notes"].append(f"the LR number {written} was read off the invoice itself")


def _estimate_box_count(result):
    """Fall back to the invoice's own quantities where the slip gives nothing.

    Marked as an estimate rather than passed off as a count, because it is one:
    a fan can be two cartons and several spares can share a third, which is why
    the warehouse writes the number by hand in the first place. It is a
    starting figure for somebody to correct, and the row says so.
    """
    # A count of 0 is no count: the courier left the box empty (5 Oct 2026).
    if str(result.get("box_count") or "").strip().lstrip("0"):
        return
    result["box_count"] = ""
    # Every line's quantity added up, never the number of lines — and nothing
    # that is not unpacked: SAC 99… services, the 34052000 customisation charge.
    total = 0
    for item in result.get("items") or []:
        code = re.sub(r"\D", "", str(item.get("hsn") or ""))
        if code.startswith("99") or code == "34052000":
            continue
        if categorise.length_unit(item.get("item_name")):
            total += 1                   # 688 inches of fan rod is one thing, not 688
            continue
        try:
            quantity = int(str(item.get("quantity") or "0").strip() or 0)
        except ValueError:
            quantity = 0
        total += max(quantity, 1)        # a line with its quantity lost is still at least one thing
    if total <= 0:
        return
    result["box_count"] = str(total)
    result["box_count_estimated"] = True
    result["notes"].append(
        f"no carton count on the courier's paperwork — {total} is the invoice's "
        f"own quantities added up, which is a guess at the cartons, not a count"
    )


def _score(result):
    """How much of this was read, and how much was inferred.

    Anything inferred means somebody has to look: the score is for sorting a
    queue, the flag is for stopping a mail.
    """
    score, review = 1.0, False
    if not result.get("invoice_no"):
        score -= 0.3; review = True
    if result.get("read_by_ocr"):
        score -= 0.1
    if result.get("lr_is_handwritten") and not result.get("lr_number"):
        score -= 0.2; review = True
    if result.get("lr_guess") and not result.get("lr_guess_trusted"):
        score -= 0.1; review = True
    if result.get("box_count_estimated"):
        score -= 0.1; review = True
    if not result.get("courier_name"):
        score -= 0.2; review = True
    if result.get("extraction_path") == "eway_transporter":
        score -= 0.05; review = True
    result["confidence_score"] = round(max(score, 0.0), 2)
    result["requires_human_review"] = review


def normalised(result):
    """The extraction as a flat payload, in the agreed shape."""
    return {
        "invoice_number": result.get("invoice_no") or None,
        "courier_name": result.get("courier_name") or None,
        "lr_number": result.get("lr_number") or None,
        "box_count": int(result["box_count"]) if str(result.get("box_count") or "").isdigit() else None,
        "chargeable_weight": result.get("weight_kg") or None,
        "dispatch_date": _iso(result.get("dispatch_date_from_waybill")),
        "invoice_reference": result.get("invoice_ref") or None,
        "extraction_path": result.get("extraction_path") or None,
        "confidence_score": result.get("confidence_score", 0.0),
        "requires_human_review": bool(result.get("requires_human_review")),
    }


def _iso(written):
    got = _as_date(written)
    return got.isoformat() if got else None


DOCKET_DATE_TOLERANCE_DAYS = 60


def _same_customer_name(a, b):
    """One customer under two spellings? See names.same_customer."""
    return names.same_customer(a, b)


def _check_documents_agree(result, waybill):
    """The tax invoice against the courier's document in the same PDF (16 Oct 2026).

    One upload carried FR 262703204 to LA ESPADA, and behind it the Delhivery
    waybill for a different lorry: BI 262700317 to N.K. TRADERS. Nothing
    compared the two, and the mail was built from the waybill's side.

    The invoice number is what ties the two documents together, so it decides
    (17 Oct 2026). A waybill that lists this invoice's number belongs to it,
    however it spells the customer — "Shubham, ShubhamWakchaure" for the
    invoice's "MR ShubhamWakchaure" was held as a mismatch, and that was
    wrong. A waybill that lists other numbers only is another lorry's. Only
    where the waybill prints no invoice number at all is the customer compared,
    and then generously (names.same_customer).

    Delhivery only, as the office asked: theirs is a printed waybill naming
    the invoice and the recipient outright. Other couriers' slips are filled in
    by hand, and a misread reference there is no reason to hold a mail.

    A disagreement is recorded, not resolved: the invoice's own fields stand,
    and the dispatch is held until somebody has looked (db.hold_reasons).
    """
    if waybill.get("courier_name") != "Delhivery":
        return
    found = {}
    filled = set(result.get("waybill_filled") or [])
    ours_no = result.get("invoice_no") or ""
    ours_name = result.get("customer_name") or ""
    theirs_names = waybill.get("recipient_names") or waybill.get("customer_name") or ""
    listed = [n for n in [waybill.get("invoice_no") or ""] + list(waybill.get("other_invoice_nos") or [])
              if re.sub(r"\D", "", n)]
    invoice_compared = bool(ours_no and "invoice_no" not in filled and listed)
    if invoice_compared:
        digits = re.sub(r"\D", "", ours_no)
        agrees = any(d == digits or (len(d) >= 6 and (d in digits or digits in d))
                     for d in (re.sub(r"\D", "", n) for n in listed))
        if agrees:
            return                        # the waybill names this invoice: they belong together
        longest = max(listed, key=lambda n: (bool(re.search(r"[A-Z]", n)), len(n)))
        found["invoice"] = [ours_no, longest]
    names_differ = (ours_name and theirs_names and result.get("customer_name_source") != "waybill"
                    and not _same_customer_name(ours_name, theirs_names))
    if names_differ and (found or not invoice_compared):
        shown = NAME_HONORIFIC_RE.sub("", waybill.get("customer_name") or theirs_names).strip()
        found["customer"] = [ours_name, shown or theirs_names]
    if found:
        result["document_mismatch"] = found
        result["notes"].append(
            "the tax invoice and the courier's document do not match ("
            + "; ".join(f"{k}: {a} on the invoice, {b} on the courier's" for k, (a, b) in found.items())
            + ") — check they belong together")


def _check_invoice_ref(result, ref):
    """The invoice number written on the courier's slip, against the invoice.

    SM Express slips carry it beside E-WAY BILL, and it is the one thing on a
    docket that says which invoice it belongs to. Where the two disagree, the
    slip is stapled to the wrong invoice — which is how a customer is told
    their goods are travelling under somebody else's waybill.
    """
    result["invoice_ref"] = ref
    ours = re.sub(r"[^0-9]", "", result.get("invoice_no") or "")
    if not ref or not ours or ref == ours or ref in ours or ours in ref:
        return
    result["notes"].append(
        f"the courier slip is marked for invoice {ref}, but this is invoice "
        f"{result['invoice_no']} — check they belong together"
    )


def _reconcile_docket_date(docket, invoice, result):
    """The date on the courier's docket, checked against the invoice's own.

    A consignment note is handwritten or dot-matrix printed, and the year is
    the part that suffers: one real docket for a 10-08-2026 invoice came back
    as 10/08/24. Sent as a dispatch date that is two years old, and nobody
    would notice until a customer did.

    So where the day and the month agree with the invoice, the invoice's year
    is taken — the two documents are made the same day. Where they do not agree
    and the dates are far apart, the docket's is dropped and a person fills it
    in, which is the safe way to be wrong.
    """
    if not docket:
        return ""
    theirs, ours = _as_date(docket), _as_date(invoice)
    if theirs is None and ours is not None:
        # A year that cannot be right (2632): the day and month are usually
        # fine, so they are tried in the invoice's year, and kept if that falls
        # within the usual few days of the invoice.
        retried = _same_day_in(docket, ours.year)
        if retried is not None and abs((retried - ours).days) <= DOCKET_DATE_TOLERANCE_DAYS:
            result["notes"].append(
                f"the courier docket's year was unreadable ({docket}); taking the "
                f"invoice's year: {retried.strftime('%d/%m/%Y')}")
            return retried.strftime("%d/%m/%y")
        return ""
    if theirs is None or ours is None:
        return docket
    if abs((theirs - ours).days) <= DOCKET_DATE_TOLERANCE_DAYS:
        return docket

    if (theirs.day, theirs.month) == (ours.day, ours.month):
        result["notes"].append(
            f"the courier docket reads {docket}; taking the year from the "
            f"invoice, which is dated {invoice}"
        )
        return ours.strftime("%d/%m/%y")

    result["notes"].append(
        f"the courier docket reads {docket}, which is nowhere near the invoice "
        f"date of {invoice} — type the dispatch date in"
    )
    return ""


MONTH_NAMES = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


def _as_date(text):
    """A written date to a real one, or None. Day first, always.

    Handles "22-Aug-26" as well as "22/08/26": one carrier's booking slip
    spells the month, and without this its date could not be checked against
    the invoice's at all.
    """
    written = (text or "").strip()
    named = re.match(r"^\s*(\d{1,2})\s*[-/ ]\s*([A-Za-z]{3,})\s*[-/ ]\s*(\d{2,4})\s*$",
                     written)
    if named:
        month = MONTH_NAMES.get(named.group(2)[:3].lower())
        if month:
            year = int(named.group(3))
            year += 2000 if year < 100 else 0
            try:
                return datetime.date(year, month, int(named.group(1)))
            except ValueError:
                return None

    parts = [p for p in re.split(r"[^0-9]+", written) if p]
    if len(parts) != 3:
        return None
    try:
        day, month, year = (int(p) for p in parts)
    except ValueError:
        return None
    if len(str(parts[0])) == 4:                 # already ISO
        year, month, day = (int(p) for p in parts)
    if year < 100:
        year += 2000
    if not plausible_year(year):
        return None
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def plausible_year(year):
    """A year a dispatch in this app can carry: 2020 up to next year.

    OCR runs neighbouring digits into a date's year — an acknowledgement
    number, an LR number — and 2632 reached the queue as a dispatch date.
    """
    return 2020 <= year <= datetime.date.today().year + 1


def _same_day_in(text, year):
    """The day and month written in `text`, in the given year — or None."""
    parts = [p for p in re.split(r"[^0-9]+", text or "") if p]
    if len(parts) < 2:
        return None
    try:
        return datetime.date(year, int(parts[1]), int(parts[0]))
    except ValueError:
        return None


def _unreadable_docket(result, pages):
    """There is a courier document in the bundle, but nothing on it was read.

    The absence of a docket is the whole of what identifies Blue Dart, so "no
    docket I could read" must never be allowed to pass for "no docket". A
    carrier this app has not met before would otherwise be mailed out as Blue
    Dart carrying whatever the top of the invoice happened to read as: on ARA
    Interiors that was 08035004859, which is our own Sadashivanagar landline.

    So the courier is left blank for the operator, with the name off the
    letterhead offered as a starting point. The docket is preferred over the
    e-way bill for that name — the e-way bill gives the transporter with a
    state code stuck to the front of it.
    """
    result["extraction_path"] = "courier_docket"
    ordered = ([p for p in pages if not couriers.is_eway_bill(p.get("text") or "")]
               + [p for p in pages if couriers.is_eway_bill(p.get("text") or "")])
    for page in ordered:
        name = couriers.discover_name(page.get("text") or "")
        if name:
            result["courier_guess"] = name
            return


def _no_docket(result, pages, pdf_path=None, read_top=None):
    """No courier document at all — which is itself the signal.

    A Blue Dart consignment comes back with nothing but the invoice, and the
    airway bill number written by hand across the top of it. So the courier is
    known by the absence of a docket, and the number has to be read off
    handwriting.

    Recognition of handwriting is not good enough to put a tracking number in a
    customer's mail: on a real invoice it returned 164116491010 for a number
    that is not that. So it is offered as a starting point for the operator to
    correct — `lr_guess`, never `lr_number` — and the row is held until
    somebody has looked at it.
    """
    # Not named Blue Dart any more, though it usually is: a docket from a
    # courier this app has never seen can fail to be recognised as a docket at
    # all, and then went out labelled Blue Dart. The courier is left blank and
    # the operator picks it — Blue Dart is one click in the list.
    result["courier_name"] = ""
    result["notes"].append("no courier document was recognised in the bundle — "
                           "choose the courier (Blue Dart, if the number is written "
                           "by hand on the invoice)")
    result["lr_is_handwritten"] = True

    if read_top is not None and pdf_path:
        # Read on its own, from a crop of the top strip at a higher resolution
        # than the rest of the page. Over a full page at 200 dpi the recogniser
        # had almost nothing to work with.
        index = pages[0].get("index", 0) if pages else 0
        digits, trusted = couriers.pick_handwritten_lr(read_top(pdf_path, index))
        result["lr_guess"] = digits
        result["lr_guess_trusted"] = trusted
        if trusted:
            # A number in Blue Dart's own waybill series, 11 digits from 1644649,
            # written across the top of the invoice: that is a Blue Dart
            # consignment, said by the number itself. An unknown courier's
            # docket — why the courier is otherwise left blank — cannot produce
            # one. 82 of the last 30 days' 408 dispatches were Blue Dart picked
            # by hand (5 Nov 2026). The number is still only offered: it is
            # handwriting, and the row waits for somebody to confirm it.
            result["courier_name"] = couriers.DEFAULT_WHEN_NO_DOCKET
            result["notes"][-1] = (f"no courier document in the bundle; the number written on the "
                                   f"invoice reads {digits}, a Blue Dart waybill number — so the "
                                   f"courier is Blue Dart. Check the number before sending")
    elif pages:
        result["lr_guess"] = _handwritten_top_line(pages[0])


def _handwritten_top_line(page):
    """The first thing written above the letterhead, if it is mostly digits."""
    for line in (page.get("text") or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        digits = sum(1 for ch in stripped if ch.isdigit())
        if digits >= 8 and digits >= len(stripped) * 0.7:
            return re.sub(r"[^0-9]", "", stripped)
        break          # only the very top line; below it is the letterhead
    return ""


def _read_courier_pages(pages, pdf_path=None, read_zoom=None, read_figure=None):
    """The courier's own fields, from whichever page actually carries them.

    A bundle can hold more than one page that names the courier. The GST e-way
    bill names the transporter too, and it sits between the invoice and the
    docket — but it is not a docket, and the long numbers on it are the e-way
    bill number and the HSN. Taking the first matching page put the ceiling-fan
    HSN into a customer's mail as their tracking number.

    So dockets are preferred over e-way bills, and among dockets the one that
    actually yields an LR number wins. An e-way bill is still worth having as a
    last resort: it names the courier, which is more than nothing.
    """
    if not pages:
        return None

    dockets = [p for p in pages if not couriers.is_eway_bill(p.get("text") or "")]
    eways = [p for p in pages if couriers.is_eway_bill(p.get("text") or "")]

    def zoom_for(page):
        if read_zoom is None or not pdf_path:
            return None
        index = page.get("index", 0)

        def zoom(box):
            return read_zoom(pdf_path, index, box)
        if read_figure is not None:
            # The handwritten figure in a ruled cell, read digits-only — the
            # SM slip's circled pieces and weight (8 Dec 2026).
            zoom.figure = lambda spec: read_figure(pdf_path, index, spec)
        return zoom

    best = None
    for page in dockets:
        read = _read_courier_page(page, zoom_for(page))
        if read.get("lr_number"):
            return read
        if best is None and read.get("courier_name"):
            best = read
    if best is not None:
        return best

    for page in eways:
        read = _read_courier_page(page, zoom_for(page))
        if read.get("courier_name"):
            # Named by the e-way bill, so the reference number on it is not an
            # LR and must not be offered as one.
            read["lr_number"] = ""
            return read
    return _read_courier_page(dockets[0], zoom_for(dockets[0])) if dockets else None


def _read_courier_page(page, zoom=None):
    """One courier document -> its fields.

    Delhivery's waybill is worth reading in full: it is a text PDF carrying the
    invoice number, the recipient, the total, the weight and the box count.
    Every other courier's docket is a scanned carbon copy filled in by hand,
    and the only things reliably on it are the courier's own name and, for some
    of them, a printed reference number.
    """
    courier = couriers.identify(page.get("text") or "")
    if courier and courier["name"] == "Delhivery":
        read = waybill_parser.parse_waybill(page)
        read["courier_name"] = "Delhivery"
        read["lr_is_handwritten"] = False
        return read
    return couriers.read_page(page, zoom=zoom)


def _apply_waybill(result, waybill):
    """Fill in from the waybill, without overwriting anything the invoice said.

    The invoice is the authority on everything it carries — it is the document
    the customer is being billed against. The waybill fills the gaps, and on a
    scanned bundle that is nearly all of them.
    """
    # An estimated carton count is not a value the docket has to defer to. The
    # estimate runs inside the OCR pass, where the courier pages have been set
    # aside and there is nothing else to go on — so by the time the real count
    # arrives from the waybill, a guess is already sitting in its place. A
    # Delhivery waybill printing TOTAL NUMBER OF BOXES: 1 lost to it.
    if not str(waybill.get("box_count") or "").strip().lstrip("0"):
        waybill["box_count"] = ""              # "0" on a docket is no count at all
    if waybill.get("box_count") and result.get("box_count_estimated"):
        result["box_count"] = ""
        result["box_count_estimated"] = False
        # And the note that went with it, or the row keeps saying the count was
        # guessed after the docket has supplied a real one.
        result["notes"] = [n for n in result["notes"]
                           if "quantities added up" not in n]

    # A waybill for a consignment billed on two invoices (FR262703033,
    # BI262700288) carries a reference number and a TOTAL INVOICE VALUE that
    # belong to the whole lorry, not to this invoice: on a scan, read before its
    # invoice page, they made each upload "invoice 262703033" — and the second
    # was refused as a duplicate of the first (5 Oct 2026).
    listed = {re.sub(r"\D", "", n) for n in
              [waybill.get("invoice_no") or ""] + list(waybill.get("other_invoice_nos") or [])}
    several = len({n for n in listed if n}) > 1
    if several and waybill.get("invoice_total"):
        # Not this invoice's total, but worth keeping: what all of the lorry's
        # invoices add up to, to check (or fill in) a joined mail's total.
        result["consignment_total"] = waybill["invoice_total"]
    for key in ("invoice_no", "invoice_total", "lr_number", "weight_kg",
                "box_count", "customer_name"):
        if several and key in ("invoice_no", "invoice_total"):
            continue
        if not result.get(key) and waybill.get(key):
            result[key] = waybill[key]
            result["waybill_filled"].append(key)
            if key == "customer_name":
                result["customer_name_source"] = "waybill"

    # One reconciliation, for one specific failure. OCR reads the invoice
    # number off the scan and sometimes loses the series letters in front of
    # it — "262702361" for FR 262702361. The waybill prints the same number and
    # got it whole, so where one is the tail of the other, the longer wins.
    # Nothing else about the waybill is allowed to overrule the invoice.
    theirs = (waybill.get("invoice_no") or "").replace(" ", "")
    ours = (result.get("invoice_no") or "").replace(" ", "")
    if theirs and ours and theirs != ours and theirs.endswith(ours):
        result["invoice_no"] = waybill["invoice_no"]
        result["waybill_filled"].append("invoice_no")

    if not result.get("invoice_date") and waybill.get("dispatch_date"):
        pass  # the pickup date is not the invoice date; never guess one from the other

    result["courier_name"] = waybill.get("courier_name", "")
    result["courier_guess"] = waybill.get("courier_guess", "")
    _check_invoice_ref(result, waybill.get("invoice_ref", ""))

    # There is a docket, so anything the no-docket path left behind is wrong.
    #
    # It runs inside the OCR pass, where the courier pages have already been
    # set aside and the invoice pages look like a bundle with no docket at all.
    # It therefore called this a Blue Dart consignment and read the top margin
    # for a handwritten waybill number — and on a Delhivery dispatch that put
    # 08042929292, Acme's own telephone number off the letterhead, into the
    # LR field ready to be sent to a customer.
    result["extraction_path"] = "courier_docket"
    # A long number standing alone on the docket, where nothing labelled one:
    # offered to the operator ("the slip reads …, Use it"), never sent as is.
    result["lr_guess"] = "" if result.get("lr_number") else (waybill.get("lr_guess") or "")
    result["lr_guess_trusted"] = False
    result["lr_is_handwritten"] = bool(waybill.get("lr_is_handwritten"))
    if waybill.get("dispatch_date"):
        result["waybill_filled"].append("dispatch_date_from_waybill")
    result["dispatch_date_from_waybill"] = _reconcile_docket_date(
        waybill.get("dispatch_date", ""), result.get("invoice_date", ""), result
    )
    # Deduped against the number this dispatch settled on, not against
    # whatever the waybill read first. Where OCR dropped the series letters and
    # the waybill kept them, the same invoice appeared twice and the row warned
    # that the consignment covered two of them.
    ours = re.sub(r"[^0-9]", "", result.get("invoice_no") or "")
    result["other_invoice_nos"] = [
        n for n in waybill.get("other_invoice_nos", [])
        if re.sub(r"[^0-9]", "", n) != ours
    ]
    _check_documents_agree(result, waybill)

    # A complaint about something the waybill has just supplied is noise, and
    # noise on a queue row is what stops the real reasons being read.
    resolved = {
        "could not find the invoice total": "invoice_total",
        "could not find invoice number": "invoice_no",
        "could not find customer name": "customer_name",
    }
    result["notes"] = [
        note for note in result["notes"]
        if not (note in resolved and result.get(resolved[note]))
        # Said by the pass over the scanned invoice pages, which had not seen
        # the courier's page; a courier named since makes it untrue, and an
        # untrue note hides the true ones (16 Oct 2026).
        and not (result.get("courier_name") and note.startswith("no courier document was recognised"))
    ]
    result["notes"].extend(waybill.get("notes", []))


# The same labels with the spaces taken out, for a recognised page. OCR runs
# words together — "Total InvoiceAmount（Inclusiveofalltaxes) Rs 146975.00" —
# and `Invoice\s+Amount` needs a space that is no longer there. Matched line by
# line so the amount cannot be picked up from a different row of the page.
INVOICE_TOTAL_SQUASHED_RES = (
    # "Total lInvoice Amount" (FR 262703818, 9 Dec 2026): an l before the I.
    re.compile(r"total[il1|]{1,2}nvoiceamount.*?rs\.?([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE),
    re.compile(r"grandtotal.*?rs\.?([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE),
    re.compile(r"totalamount(?!inwords).*?rs\.?([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE),
    # The amount read before its "Rs", which landed on the next line: "Total
    # InvoiceAmount(Inclusiveofalltaxes) 18995.00" / "Rs" (LP 262700663, 9 Dec
    # 2026). Paise required, so nothing but an amount qualifies.
    re.compile(r"total[il1|]{1,2}nvoiceamount\D{0,40}?([\d,]+\.\d{2})(?!\d)", re.IGNORECASE),
)


def _parse_invoice_total(text, result):
    """The grand total, inclusive of tax -- the figure the customer pays.

    Read from the whole document rather than page one: on a two-page invoice
    the item table runs over and the totals block is only on the last page.
    """
    for pattern in INVOICE_TOTAL_RES:
        m = pattern.search(text)
        if m:
            result["invoice_total"] = _money(m.group(1))
            return

    lines = text.splitlines()
    # One line at a time first; then each label with the line under it, where
    # the amount was set below its label — "Total InvoiceAmount（Inclusive of
    # all taxes)" over "Rs 89958.00" on both DIGITAL GADGETS scans (29 Oct 2026).
    for span in (1, 2):
        for i in range(len(lines) - span + 1):
            squashed = re.sub(r"\s+", "", "".join(lines[i:i + span]))
            for pattern in INVOICE_TOTAL_SQUASHED_RES:
                m = pattern.search(squashed)
                if m:
                    amount = _money(m.group(1))
                    if amount:
                        result["invoice_total"] = amount
                        return

    result["notes"].append("could not find the invoice total")


# The scan of an e-way bill often loses each line's first letter at the margin
# ("ocument No.", "alueofGoods"), so it is optional.
EWAY_VALUE_RE = re.compile(r"v?alueofgoods[:：]?(?:rs\.?|₹)?([\d,]+\.\d{2})", re.IGNORECASE)
EWAY_DOCUMENT_RE = re.compile(r"d?ocumentno\.?[:：]?([A-Z]{2}\d{9})", re.IGNORECASE)


def _total_from_eway(result, pages):
    """The total off the e-way bill, where the invoice's own could not be read.

    The e-way bill's "Value of Goods" is this invoice's total, generated rather
    than printed — but only on an e-way bill whose Document No. is this
    invoice: a lorry's other invoice has an e-way bill of its own. The operator
    is told where it came from.
    """
    if result.get("invoice_total") or not result.get("invoice_no"):
        return
    ours = re.sub(r"\D", "", result["invoice_no"])
    for page in pages:
        squashed = re.sub(r"\s+", "", page.get("text") or "")
        document, value = EWAY_DOCUMENT_RE.search(squashed), EWAY_VALUE_RE.search(squashed)
        if not (document and value) or re.sub(r"\D", "", document.group(1)) != ours:
            continue
        result["invoice_total"] = value.group(1).replace(",", "")
        result["notes"] = [n for n in result["notes"] if n != "could not find the invoice total"]
        result["notes"].append(f"the invoice total was taken from the e-way bill's value of goods "
                               f"(Rs. {result['invoice_total']}) — check it against the invoice")
        return


def _looks_like_a_waybill(text):
    """Is this page a courier's document rather than part of the invoice?

    Two ways in. Delhivery's waybill is a generated PDF whose form labels are
    the giveaway, and two of them are required so that an invoice merely
    mentioning a shipment is not mistaken for one. Every other courier is
    recognised by its own branding — see couriers.identify.
    """
    # Our own paperwork first. A courier page is recognised by elimination —
    # it is a page that is not the tax invoice — and a stock transfer memo and
    # a gate pass are neither. Left to the elimination rule they are taken for
    # the courier's document and set aside, which empties the invoice side of
    # the bundle and means the memo never reaches the check that would have
    # refused it at the door.
    if (stock_transfer_parser.looks_like_stock_transfer(text)
            or _looks_like_a_gate_pass(text)):
        return False

    squashed = re.sub(r"\s+", "", (text or "").lower())
    if sum(1 for marker in WAYBILL_MARKERS if marker in squashed) >= 2:
        return True
    return couriers.looks_like_a_courier_page(text)


def _looks_like_a_gate_pass(text):
    """Is this one of our own printed passes rather than a supplier invoice?

    Both markers are required, and a supplier invoice carries neither: a tax
    invoice has no signature block and never calls itself a gate pass. Asking
    for both keeps an invoice that merely mentions a gate pass in its terms
    from being turned away.
    """
    low = text.lower()
    return "gate pass" in low and "authorised by" in low


def _parse_supplier(text, result):
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if first_line:
        result["supplier_name"] = first_line
    else:
        result["notes"].append("could not find supplier name")


def invoice_number_in(text):
    """'FR 262703034' from anything carrying one — a line, a file name — or ''."""
    match = INVOICE_NUMBER_RE.search(text or "")
    return f"{match.group(1)} {match.group(2)}" if match else ""


# A series letter read twice: "FR R262703554" for FR 262703554 (4 Nov 2026).
STRAY_SERIES_LETTER_RE = re.compile(r"^([A-Z]{2})\s*([A-Z])\s*(\d{9})$")


def _without_stray_letter(number):
    """The number with a repeated series letter taken out, otherwise as read."""
    match = STRAY_SERIES_LETTER_RE.match(number)
    if match and match.group(2) in match.group(1):
        return f"{match.group(1)} {match.group(3)}"
    return number


def _parse_invoice_no(text, result):
    """The invoice number, beside its label or on the line just above or below.

    What is written after "Invoice No:" on the same line is taken as it is, as
    it always was. A scan can leave that empty and put the number elsewhere, so
    the neighbouring lines are searched for one in the supplier's own form —
    never "whatever comes next", which on one scan was the invoice date.
    """
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        label = INVOICE_NO_LABEL_RE.search(line)
        if not label:
            continue
        after = line[label.end():].strip(" :\uff1a\t")
        if after and re.search(r"\d{4,}", after) and not re.search(r"date|ack", after, re.IGNORECASE):
            result["invoice_no"] = _without_stray_letter(after.strip())
            return
        for j in (i + 1, i - 1, i + 2):
            if 0 <= j < len(lines):
                near = invoice_number_in(lines[j])
                if near:
                    result["invoice_no"] = near
                    return
    result["notes"].append("could not find invoice number")


HEADER_DATE_RE = re.compile(r"(?<![\d-])(\d{1,2}-\d{1,2}-20\d{2})(?![\d-])")


def _invoice_date_beside_label(text, result):
    """The invoice date, read onto a line of its own above the label.

    BERKSHIRE AND TEA (FR 262703842, 10 Dec 2026) came through as "IRN:
    10-12-2026" over "Invoice Date:" with nothing after it. Taken only when the
    label is there and the head of the invoice, above Bill To, holds one such
    date and no other (the Ack. date is printed year first and never matches).
    """
    head = re.split(r"bill\s*to", text or "", maxsplit=1, flags=re.IGNORECASE)[0]
    if not re.search(r"invoice\s*date", head, re.IGNORECASE):
        return
    dates = set(HEADER_DATE_RE.findall(head))
    if len(dates) == 1:
        result["invoice_date"] = dates.pop()
        result["notes"] = [n for n in result["notes"] if n != "could not find invoice date"]


def _parse_field(pattern, text, result, key, label):
    m = pattern.search(text)
    if m:
        result[key] = m.group(1).strip()
    else:
        result["notes"].append(f"could not find {label}")


# "Jaipur-302021-Rajasthan": the city, the six-digit PIN and the state, run
# together as the invoice prints them. Bill To and Ship To sit side by side,
# so one line usually carries two — and the second is where it is going.
DESTINATION_RE = re.compile(r"([A-Za-z][A-Za-z .]*?)\s*-\s*(\d{6})\s*-\s*([A-Za-z()]+)")


def _parse_destination(text, result):
    """Where the consignment is going, off the Ship To address.

    Only for the freight calculator to pre-select a city; nothing is held back
    if it is not found, and nothing about the customer is taken from it.
    """
    for line in (text or "").splitlines():
        found = DESTINATION_RE.findall(line)
        if found:
            city, pin, state = found[-1]
            result["ship_city"] = city.strip()
            result["ship_pin"] = pin
            result["ship_state"] = re.sub(r"\(.*?\)", "", state).strip()
            return


def _parse_customer(text, result):
    idx = text.lower().find("bill to")
    search_text = text[idx:] if idx != -1 else text
    m = BILL_TO_NAME_RE.search(search_text)
    if m:
        name = _clean_name(m.group(1))
        if not name:
            # The line held nothing but its labels ("Name Name") and the name
            # was read onto the line under them; it came through as "Name".
            after = search_text[m.end():].lstrip("\n").split("\n", 1)[0]
            name = _clean_name(re.split(r"\s{2,}|\s+(?=M\s*/\s*S\b)", after.strip(), maxsplit=1)[0])
        # The Ship To name, beside it on the same line, is usually the same
        # name read a second time — with the gaps the recogniser saw in a
        # different place. Every gap either reading kept goes back in.
        line_end = search_text.find("\n", m.end())
        rest = search_text[m.end(): line_end if line_end != -1 else len(search_text)]
        ship = BILL_TO_NAME_RE.search(rest)
        if ship:
            ship_name = _clean_name(ship.group(1))
            # The S of "M/S" read twice in one copy and not the other:
            # "M/S SNEPTUNEHOUSE" beside "M/SNEPTUNEHOUSE" is NEPTUNE HOUSE.
            # Where the two differ by nothing but a leading S, the one without
            # it is the name.
            a, b = (re.sub(r"\s+", "", x).upper() for x in (name, ship_name))
            if a == "S" + b:
                name = ship_name
            elif b == "S" + a:
                ship_name = name
            name = names.merge_spacing(name, ship_name)
        if _looks_like_an_address(name):
            name = _bill_to_ms_name(search_text)
            if not name:
                result["notes"].append("the customer's name could not be read — the scan put "
                                       "an address where the name should be; pick the customer")
        result["customer_name"] = name
    else:
        result["notes"].append("could not find customer name")


# The Name label and the name do not always land on the same line of a scan:
# the label sits a little lower than the name printed beside it, and the
# recogniser files it with the line below — the address. BERKSHIRE AND TEA
# (FR 262703842) came through as "KhatlaB-47,LalmalsawmaMemorial" and SHIVAAY
# LUXURY LIVING (NB 262700277) as "AddreSS:PL151,OPP.SAMAYPARTYPLOT" (10 Dec
# 2026). A name with the word Address in it, or a figure and a comma, is an
# address.
def _looks_like_an_address(name):
    return bool(re.search(r"\baddre?ss", name or "", re.IGNORECASE)
                or (re.search(r"\d", name or "") and "," in (name or "")))


def _bill_to_ms_name(search_text):
    """The first "M/S …" in the Bill To block — where the name went when its
    label was filed with the line below — or "" if it is not an honest name."""
    block = re.split(r"GSTIN|S\.?\s*no\b", search_text, maxsplit=1, flags=re.IGNORECASE)[0]
    for match in re.finditer(r"[:\uff1a]?\s*M\s*/\s*S\b\.?\s*(.+?)(?=\s+Name\b|\n|$)", block):
        name = _clean_name(match.group(1))
        if name and not _looks_like_an_address(name):
            return name
    return ""


# The supplier's GSTIN is printed beside the invoice title. The customer's is
# further down and always labelled GSTIN/PAN, which is why the slash is
# excluded here: matching it would give the branch as wherever the customer is.
SUPPLIER_GSTIN_RE = re.compile(
    r"GSTIN\s*(?!/)[:\uff1a]?\s*([0-9]{2}[A-Z0-9]{10,13})", re.IGNORECASE
)


def _parse_supplier_gstin(text, result):
    match = SUPPLIER_GSTIN_RE.search(text or "")
    if match:
        result["supplier_gstin"] = match.group(1).upper()


def _clean_name(raw):
    """Strip the punctuation a recogniser leaves at the front of a name.

    OCR reads the colon after "Name" as a separate box, and a full-width one
    ("：") at that — so the captured name arrives as "： M/S MVPATELandCO".
    """
    text = (raw or "").strip()
    text = text.lstrip(":：-–—.\u00a0 ").strip()
    # The Bill To and Ship To labels read side by side, before either name:
    # "Name Name M/S LAESPADA" (FR 262703817, 9 Dec 2026). A label is not the name.
    text = re.sub(r"^(?:Name\b\s*[.:：]*\s*)+", "", text, flags=re.IGNORECASE).strip()
    # "e:M/S NEWINDIA ELECTRIC-CITY", "MIS LA ESPADA": the honorific is not
    # the name. Kept only if nothing would be left without it.
    bare = NAME_HONORIFIC_RE.sub("", text).strip()
    text = bare or text
    # When OCR loses the colon after the Ship To "Name", the label itself is
    # read onto the end of the Bill To name: "...PVT LTD Name".
    text = re.sub(r"\s+Name\s*[:：]?\s*$", "", text).strip()
    # The Ship To name read onto the end of the Bill To name where the Ship To
    # "Name" label was lost, leaving only its colon and honorific: "EXIMSEATINGS
    # :M/S EXIMSEATINGS" (LP 262700587, 4 Nov 2026). The name stops there.
    text = re.split(r"\s+[:：]\s*(?:M\s*/\s*S|MIS)\b", text, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    # Or with the label read but its colon lost: "SMARTESSENCIALINDIAPVTLTD Name
    # SMARTESSENCIALINDIAPVTLTD" (FR 262703547, 3 Nov 2026).
    # And "SSAMALGUS Name.:M/S SSAMALGUS" (MU 262700575, 9 Dec 2026), the
    # label read with a full stop and nothing after it.
    text = re.split(r"\s+Name\b\s*[.:：]*\s*(?=\S)", text, maxsplit=1)[0].strip()
    # The Ship To heading read onto the end of the Bill To name, where the two
    # boxes sit side by side: "DIGITALGADGETS Ship To:" (FR 262703485, 29 Oct
    # 2026) — no longer the same customer as its BI, so the two were not joined.
    return re.sub(r"\s+Ship\s*To\s*[:：]?\s*$", "", text, flags=re.IGNORECASE).strip()


# ---------------------------------------------------------------------------
# Item table, read from word coordinates.
# ---------------------------------------------------------------------------

def extract_items(words, edges):
    """words: pdfplumber extract_words() output. edges: page.edges.
    Returns [{sl_no, item_name, quantity, description, unit_price, line_total}]."""
    tol = _tolerance(words)
    header = _find_header(words, tol)
    if header is None:
        return []
    try:
        straight = _straightened(words, header[0], header[1], tol)
    except Exception:                              # noqa: BLE001 — read it as it lies
        straight = words
    if straight is not words:
        words = straight
        header = _find_header(words, tol)
        if header is None:
            return []

    name_col, qty_col, sl_col, header_bottom = header
    body = _item_area_words(words, header_bottom, edges, tol)
    if not body:
        return []

    header_words = [w for w in words
                    if abs(w["top"] - name_col["top"]) <= tol]
    bounds = _column_bounds(edges, header_bottom, fallback=(name_col, qty_col, sl_col),
                            header_words=header_words)
    headings = _heading_texts(header_words, bounds)
    name_idx = _name_column_index(headings, bounds, name_col)

    # The code column, used only when a row has no name at all. It is whatever
    # sits between the Sl No. column and the name — on a BI invoice that is
    # "Model No", and on an FR invoice there is nothing there, so no fallback.
    sl_idx = _column_index(sl_col, bounds) if sl_col else 0
    code_idx = name_idx - 1 if name_idx - 1 > sl_idx else None

    # Read by heading text, and every one of them optional: an invoice that
    # prints no Description column still yields items, they just arrive
    # uncategorised instead of being guessed at.
    extras = {
        "description": _heading_index(headings, DESC_HEADERS, after=name_idx),
        "hsn": _heading_index(headings, HSN_HEADERS),
        "sl": sl_idx,
        "unit_price": _heading_index(headings, PRICE_HEADERS, after=name_idx),
        "line_total": _heading_index(headings, LINE_TOTAL_HEADERS, after=name_idx, last=True),
    }
    return _assemble_items(body, bounds, name_idx, code_idx, extras)


def _heading_texts(header_words, bounds):
    """{column index: the heading over it, lowercased}."""
    grouped = {}
    for w in header_words:
        grouped.setdefault(_column_index(w, bounds), []).append(w)
    return {
        idx: " ".join(w["text"] for w in sorted(ws, key=lambda w: w["x0"])).strip().lower()
        for idx, ws in grouped.items()
    }


def _heading_index(headings, wanted, after=-1, last=False):
    """The column headed by one of `wanted`, or None if this invoice has none.

    `after` keeps the search to the right of the item name. The words that make
    up these headings also occur in the name half of the table — without it, a fan
    called TOTAL SILVER would be read as the amount column. `last=True` picks
    the rightmost match, which is how the line amount is told apart from a
    taxable value printed beside it.
    """
    hits = [idx for idx, text in sorted(headings.items())
            if idx > after and any(w in text for w in wanted)]
    if not hits:
        return None
    return hits[-1] if last else hits[0]


def _name_column_index(texts, bounds, name_word):
    """Which column holds the item name, read from the column headings.

    Suppliers lay the table out differently. One invoice is headed

        S.no | Model | HSN | Description | Qty | Unit Price | Total

    and another, from the same supplier under a different series, is

        S.no | Model No | Model Name | HSN | Description | Batch_no | Qty | ...

    so the name is not reliably "the column after S.no". Assuming it was is
    what made a BI invoice come through with items called `0003 B` and `0006`
    -- the model numbers -- instead of `HAWK BLACK` and `BUDDY`.

    Reading it from the heading text means a new column appearing to the left
    of the name shifts nothing, and a column headed with a number is never
    mistaken for the name.
    """
    # "Model Name" wins outright where both it and "Model No" are present —
    # and by the word "name" alone, whatever the scan made of "Model": LA
    # ESPADA's FR 262703817 (9 Dec 2026) read it as "Modei Name", the column
    # fell back to "Model No" and the four fans came through as 00056 and 0001.
    for idx, text in sorted(texts.items()):
        if re.search(r"\bname\b", text) and not NUMBER_HEADING_RE.search(text):
            return idx
    # Otherwise a column headed exactly "Model" or "Item".
    for idx, text in sorted(texts.items()):
        if text.rstrip(".") in NAME_HEADERS:
            return idx
    # Last resort: something name-ish that is explicitly not a number column.
    for idx, text in sorted(texts.items()):
        if any(h in text for h in NAME_HEADERS) and not NUMBER_HEADING_RE.search(text):
            return idx
    return _column_index(name_word, bounds)


def _heading_word(text, headers):
    """Is this word one of these headings?

    By its first word, not its whole text. A text layer gives "Model" and
    "Name" as two words, but recognition reads a heading as one phrase —
    "Model No", "Model Name" — and matching the whole text against "model"
    missed every one of them: on a scanned BI invoice the item table was never
    found at all, and VILLAGE MODES came through with no items.
    """
    parts = text.strip().lower().split()
    return bool(parts) and parts[0].rstrip(".:") in headers


def _qty_misread(text):
    parts = text.strip().lower().split()
    return bool(parts) and bool(QTY_MISREAD_RE.fullmatch(parts[0].rstrip(".:")))


def _find_header(words, tol=LINE_TOLERANCE):
    """Locate the item-table header row. Returns (name_word, qty_word, sl_word, bottom).

    Found as a line carrying both a name heading and a quantity heading. The
    first "Model" or "Qty" anywhere on the page is not good enough: a stray one
    above the table used to be taken, found no partner on its own line, and
    the real header below it was never looked at.
    """
    qty_words = [w for w in words if _heading_word(w["text"], QTY_HEADERS) or _qty_misread(w["text"])]
    for qty_word in sorted(qty_words, key=lambda w: w["top"]):
        names = [w for w in words
                 if _one_line(w, qty_word, tol)
                 and _heading_word(w["text"], NAME_HEADERS)]
        if not names:
            names = _tilted_name_headings(words, qty_word, tol)
        if not names:
            continue
        # "Model Name" over "Model No" where a BI invoice prints both; the
        # column is settled by heading text later, this only anchors the row.
        names.sort(key=lambda w: ("name" not in w["text"].lower(), w["x0"]))
        name_word = names[0]
        sl_word = None
        for w in words:
            if not _one_line(w, name_word, tol):
                continue
            if w["text"].strip().lower().rstrip(".") in SL_HEADERS and w["x1"] <= name_word["x0"]:
                sl_word = w
        bottom = max(w["bottom"] for w in words
                     if _one_line(w, qty_word, tol) or _one_line(w, name_word, tol))
        return name_word, qty_word, sl_word, bottom
    return None


# The steepest tilt a heading row is followed along: about 3.4 degrees. More
# than any scan the office has sent, far less than a row's height per column.
MAX_TILT = 0.06
# Headings that lie along the same printed row as the name and the quantity.
ALONG_HEADINGS = ("hsn", "hsn/sac", "description", "unit", "unitprice", "price", "rate", "total",
                  "amount", "batch", "batch_no", "s.no", "sno", "sl")


def _tilted_name_headings(words, qty_word, tol):
    """The name headings of a heading row scanned too far askew for its words
    to share a line.

    FR 262703485 (DIGITAL GADGETS, 29 Oct 2026) went through the scanner with
    "Qty" 33px below "Model": recognition gave the heading back as three lines
    — "S.no Model" / "HSN Description" / "Qty UnitPrice Total" — the table was
    never found and the joined mail lost all five fans. A "Model" to the left of
    "Qty", within MAX_TILT of level, is taken only where another heading
    (HSN, Description, Total ...) lies on the straight line through the two:
    that is what makes it one printed row and not a word from the next one.
    """
    def middle(w):
        return (w["x0"] + w["x1"]) / 2, (w["top"] + w["bottom"]) / 2

    qx, qy = middle(qty_word)
    found = []
    for name in words:
        if not _heading_word(name["text"], NAME_HEADERS) or name["x1"] > qty_word["x0"]:
            continue
        nx, ny = middle(name)
        run, rise = qx - nx, qy - ny
        if run <= 0 or abs(rise) > MAX_TILT * run + tol:
            continue
        along = 0
        for w in words:
            if w is name or w is qty_word or not _heading_word(w["text"], ALONG_HEADINGS):
                continue
            wx, wy = middle(w)
            if abs(wy - (ny + rise * (wx - nx) / run)) <= tol:
                along += 1
        if along:
            found.append(name)
    return found


def _straightened(words, name_word, qty_word, tol):
    """The words of a page scanned askew, as if it had gone in straight.

    The heading is one printed line, so the slope from its name heading to its
    quantity heading is the page's tilt. FR 262703031 went through the scanner
    at under a degree — "Qty" 13px above "Model" across the table — and that
    was enough to put each row's quantity on a line of its own and lose every
    one of them (5 Oct 2026). Each word is moved up or down by the tilt at its
    own position; a page whose heading is level is returned untouched.
    """
    def middle(w, axis):
        return (w["x0"] + w["x1"]) / 2 if axis == "x" else (w["top"] + w["bottom"]) / 2
    run = middle(qty_word, "x") - middle(name_word, "x")
    rise = middle(qty_word, "y") - middle(name_word, "y")
    if not run or abs(rise) <= tol / 2:
        return words
    slope = rise / run
    anchor = middle(name_word, "x")
    out = []
    for w in words:
        shift = slope * (middle(w, "x") - anchor)
        out.append({**w, "top": w["top"] - shift, "bottom": w["bottom"] - shift})
    return out


def _one_line(a, b, tol=LINE_TOLERANCE):
    """Two words of one printed line: their tops within `tol`, or — on a scan
    fed in slightly askew, where "Model" sat 13px below "Qty" on the same
    heading (FR 262703031, 5 Oct 2026) — their boxes overlapping for most of
    their height."""
    if abs(a["top"] - b["top"]) <= tol:
        return True
    overlap = min(a["bottom"], b["bottom"]) - max(a["top"], b["top"])
    shorter = min(a["bottom"] - a["top"], b["bottom"] - b["top"])
    return shorter > 0 and overlap >= 0.6 * shorter


def _item_area_words(words, header_bottom, edges, tol=LINE_TOLERANCE):
    """Words below the header and above the end of the item box.

    Two independent signals, because neither is reliable alone: the rule drawn
    across the bottom of the box, and the text that follows it. Some invoices
    print no "Total Amount in words" line at all, and a supplier could draw
    rules between rows. Taking whichever ends the box higher keeps the terms
    and conditions from being read as another item.
    """
    below = [w for w in words if w["top"] > header_bottom + 0.5]

    candidates = []
    box_bottom = _item_box_bottom(edges, header_bottom)
    if box_bottom is not None:
        candidates.append(box_bottom)
    for line_top, line_words in _group_lines(below, tol):
        joined = _squashed(" ".join(w["text"] for w in line_words))
        if any(marker in joined for marker in ITEM_AREA_END_SQUASHED):
            candidates.append(line_top)
            break

    if candidates:
        end_top = min(candidates)
        below = [w for w in below if w["top"] < end_top - 0.5]
    return below


def _item_box_bottom(edges, header_bottom):
    """Where the item box closes, from the full-width rules below the header.

    The first such rule is the one drawn under the column headings; the item
    box closes at the next one. With only one rule present, that rule is the
    close.
    """
    horizontals = [e for e in edges
                   if e.get("orientation") == "h" and e["top"] > header_bottom + 2]
    if not horizontals:
        return None
    widest = max(e["x1"] - e["x0"] for e in horizontals)
    tops = sorted(e["top"] for e in horizontals if (e["x1"] - e["x0"]) >= widest * 0.8)

    merged = []
    for top in tops:
        if not merged or top - merged[-1] > LINE_TOLERANCE:
            merged.append(top)
    if not merged:
        return None
    return merged[1] if len(merged) > 1 else merged[0]


def _column_bounds(edges, header_bottom, fallback, header_words=None):
    """x boundaries of the item table's columns.

    Read from the vertical rules below the header where there are any. A page
    recognised by OCR has none at all — the ruling lines are pixels, not
    objects — so the fallback splits midway between the column headings
    instead, which is where the rules would have been drawn anyway.
    """
    xs = sorted(
        {round(e["x0"], 1) for e in edges
         if e.get("orientation") == "v" and e.get("bottom", 0) > header_bottom + 2}
    )
    merged = []
    for x in xs:
        if not merged or x - merged[-1] > EDGE_TOLERANCE:
            merged.append(x)
    name_word, qty_word, sl_word = fallback
    left = round(sl_word["x0"] - 2 if sl_word else name_word["x0"] - 2, 1)
    if len(merged) >= 3:
        # Some invoices draw no rule down the table's left side. pdfminer.six
        # 20231228 reported zero-length "vertical" scraps of the horizontal rules
        # there, which stood in for one; 20260107 does not. Without a left bound
        # the S.no column falls into the first column and its number joins the
        # item name.
        if left < merged[0] - EDGE_TOLERANCE:
            merged.insert(0, left)
        return merged

    if header_words and len(header_words) >= 3:
        ordered = sorted(header_words, key=lambda w: w["x0"])
        edges_out = [ordered[0]["x0"] - 4]
        for left, right in zip(ordered, ordered[1:]):
            edges_out.append((left["x1"] + right["x0"]) / 2)
        edges_out.append(ordered[-1]["x1"] + 40)
        return sorted(round(x, 1) for x in edges_out)

    guessed = [left]
    if sl_word:
        guessed.append((sl_word["x1"] + name_word["x0"]) / 2)
    guessed.extend([
        (name_word["x1"] + qty_word["x0"]) / 2,
        qty_word["x0"] - 2,
        qty_word["x1"] + 2,
    ])
    return sorted(set(round(x, 1) for x in guessed))


def _group_lines(words, tol=LINE_TOLERANCE):
    """Group words into visual lines. Yields (top, words).

    Grouped by the vertical centre of each word, not its top edge. Words of
    different heights sitting on one printed line do not share a top — a tall
    word hangs above a row of digits — and comparing tops split one item row in
    two: "PROPELLERSILVER" went one way and its quantity, unit price and amount
    went the other, leaving an item with a name and no numbers.

    The line's centre is re-averaged as words join it, so a row cannot drift
    away from itself one word at a time.
    """
    lines = []
    for w in sorted(words, key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"])):
        middle = (w["top"] + w["bottom"]) / 2
        for line in lines:
            if abs(line["middle"] - middle) <= tol:
                line["words"].append(w)
                line["middle"] = sum((x["top"] + x["bottom"]) / 2
                                     for x in line["words"]) / len(line["words"])
                line["top"] = min(line["top"], w["top"])
                break
        else:
            lines.append({"middle": middle, "top": w["top"], "words": [w]})
    for line in lines:
        line["words"].sort(key=lambda w: w["x0"])
        yield line["top"], line["words"]


def _column_index(word, bounds):
    """Which column a word falls in, by its horizontal midpoint."""
    mid = (word["x0"] + word["x1"]) / 2
    for i in range(len(bounds) - 1):
        if bounds[i] <= mid < bounds[i + 1]:
            return i
    if mid < bounds[0]:
        return 0
    return len(bounds) - 2


def _assemble_items(body_words, bounds, name_idx=None, code_idx=None, extras=None):
    """Turn positioned words into items, joining wrapped name lines.

    Neither column position is hard-coded: `name_idx` comes from the heading
    text (see _name_column_index) and the quantity column is found by looking
    at which column the bare numbers actually land in. Both used to be fixed
    positions, which broke the moment a supplier added a column.
    """
    rows = []
    tops = []
    for _top, line_words in _group_lines(body_words, _tolerance(body_words)):
        cells = {}
        for w in line_words:
            idx = _column_index(w, bounds)
            cells.setdefault(idx, []).append(w["text"])
        rows.append({i: " ".join(parts).strip() for i, parts in cells.items()})
        tops.append(_top)

    if not rows:
        return []

    if name_idx is None:
        name_idx = 1 if len(bounds) > 2 else 0
    qty_idx = _detect_qty_column(rows, name_idx)
    extras = extras or {}
    centred = _rows_around_quantities(rows, tops, name_idx, qty_idx, extras)
    if centred is not None:
        rows = centred

    items = []
    for cells in rows:
        name = cells.get(name_idx, "").strip()
        # A row with a quantity but no name would otherwise reach the operator
        # blank, and a pass cannot be issued without an item name. The code is
        # a poor label but it is one the warehouse can match against the
        # invoice, which beats an empty line.
        if not name and code_idx is not None:
            name = cells.get(code_idx, "").strip()
        qty = _clean_quantity(cells.get(qty_idx, "")) if qty_idx is not None else ""
        if not name and not qty:
            continue
        # A recognised page throws up the occasional row with a quantity and no
        # name — a stray mark read as a digit. It reached the queue as an
        # uncategorised item called nothing at all: "2 item(s) not categorised:
        # , ORBIT".
        if not name:
            continue
        if qty and _is_quantity(qty):
            items.append(_item(len(items) + 1, name, qty, cells, extras))
        elif items and _starts_next_row(cells, extras, items):
            # Its own serial number, so a new item whose quantity recognition
            # lost — a lone thin "1" in the Qty column is the digit most often
            # dropped. Read as a wrapped name instead, SHUBH HOME's row 7 became
            # "MOTORLOGAN MOTORPLUTO" x 2, and the Pluto motor vanished from
            # the customer's mail. A wrapped line never carries a serial number.
            item = _item(len(items) + 1, name, "", cells, extras)
            item["quantity"] = _quantity_from_amounts(item)
            items.append(item)
        elif items and name:
            # No quantity on this line: it is the rest of the name above. Only
            # the name continues — the amounts belong to the row that carried
            # the quantity, and a wrapped line has none of its own.
            items[-1]["item_name"] = f"{items[-1]['item_name']} {name}".strip()
            _fill_blank_extras(items[-1], cells, extras)
        elif name:
            # The first row with its quantity lost — VILLAGE MODES' only line
            # dropped both its serial and its "1". Its amounts may settle it.
            item = _item(len(items) + 1, name, "", cells, extras)
            item["quantity"] = _quantity_from_amounts(item)
            items.append(item)
    for item in items:
        item.pop("_serial", None)
    return items


def _rows_around_quantities(rows, tops, name_idx, qty_idx, extras):
    """A table whose rows start above their quantity, as one line per item.

    Most invoices print a row's quantity on its first line, and the lines
    under it are the rest of its name. ACME LLP's LP series (VEDATHMA
    PROPERTIES, LP 262700670/671, 10 Dec 2026) prints long names over five
    lines with the quantity half-way down, and read the usual way the two lines
    above it became an item with no quantity while the next row's first lines
    were glued to the one before — "CUSTOMIZATION CHARGES" ended up on the fan.

    Such a table is told by its first line: a name and nothing of a row's own
    (no quantity, HSN or amount). Each line with a quantity is then one item,
    and the lines between two of them are split at a serial number where one
    was read, otherwise at the widest gap — the space between two rows is wider
    than between the lines of one. Returns merged rows, or None for a table
    laid out the usual way.
    """
    if qty_idx is None:
        return None
    anchors = [i for i, cells in enumerate(rows)
               if _is_quantity(_clean_quantity(cells.get(qty_idx, "")))]
    if not anchors or anchors[0] == 0:
        return None
    own = [extras.get("hsn"), extras.get("unit_price"), extras.get("line_total")]
    for cells in rows[:anchors[0]]:
        if not cells.get(name_idx) or any(k is not None and cells.get(k) for k in own):
            return None

    sl_idx = extras.get("sl")

    def has_serial(cells):
        digits = re.sub(r"\D", "", cells.get(sl_idx, "")) if sl_idx is not None else ""
        return bool(digits) and len(digits) <= 3

    starts = [0]
    for a, b in zip(anchors, anchors[1:]):
        between = list(range(a + 1, b + 1))
        serial = next((i for i in between if has_serial(rows[i])), None)
        if serial is not None:
            starts.append(serial)
        else:
            starts.append(max(between, key=lambda i: tops[i] - tops[i - 1]))
    starts.append(len(rows))

    single = {k for k in (qty_idx, sl_idx, *own) if k is not None}
    merged = []
    for (start, end), anchor in zip(zip(starts, starts[1:]), anchors):
        group = rows[start:end]
        cells = {}
        for line in group:
            for idx, text in line.items():
                if idx in single or not text:
                    continue
                cells[idx] = f"{cells[idx]} {text}".strip() if idx in cells else text
        for idx in single:
            value = rows[anchor].get(idx) or next((line[idx] for line in group if line.get(idx)), "")
            if value:
                cells[idx] = value
        merged.append(cells)
    return merged


def _starts_next_row(cells, extras, items):
    """Is this line an item of its own, whose quantity was not read?

    A wrapped name — "CEILING)" under "TWINZ-SINGLE(WALLMOUNT/" — is a name
    and nothing else. A line carrying anything of a row's own is a row:

      * a serial number after the last one (13 after 12), not "this page's
        row count + 1" — a second page starts at 12, so that test could never
        pass there, and SHUBH HOME's KAMAL 52 MATTE WHITE (row 13, quantity
        read "1-") was glued onto HUGGER above it and vanished (15 Oct 2026);
      * its own HSN code, or its own unit price or line total — when the row
        above already has those: otherwise they are that row's, printed a
        line lower, and this is still its wrapped name.
    """
    sl_idx = extras.get("sl")
    if sl_idx is not None:
        serial = re.sub(r"\D", "", cells.get(sl_idx, ""))
        if serial and len(serial) <= 3:
            last = items[-1].get("_serial") if items else None
            if int(serial) == len(items) + 1 or (last is not None and int(serial) == last + 1):
                return True
    above = items[-1] if items else {}
    if _hsn(cells, extras.get("hsn")) and above.get("hsn"):
        return True
    price, total = _amounts(cells, extras)
    return bool((price or total) and (above.get("unit_price") or above.get("line_total")))


def _quantity_from_amounts(item):
    """The quantity a row's own amounts imply, or "" if they do not settle it.

    Line total over unit price, accepted only when it divides to a whole
    number: a quantity that has to be rounded into existence is a guess, and
    a guess is worse than a gap the operator can see.
    """
    try:
        price = Decimal(str(item.get("unit_price") or "").replace(",", ""))
        total = Decimal(str(item.get("line_total") or "").replace(",", ""))
    except Exception:
        return ""
    if price <= 0 or total <= 0:
        return ""
    quantity = total / price
    if quantity != quantity.to_integral_value() or not 0 < quantity < 100000:
        return ""
    return str(int(quantity))


def _item(sl_no, name, qty, cells, extras):
    """One item row, plus whatever extra columns this invoice happens to have."""
    item = {"sl_no": sl_no, "item_name": name, "quantity": qty}
    sl_idx = extras.get("sl")
    serial = re.sub(r"\D", "", cells.get(sl_idx, "")) if sl_idx is not None else ""
    if serial and len(serial) <= 3:
        item["_serial"] = int(serial)          # the printed S.no, for the row after it
    desc_idx = extras.get("description")
    item["description"] = cells.get(desc_idx, "").strip() if desc_idx is not None else ""
    item["unit_price"], item["line_total"] = _amounts(cells, extras)
    item["hsn"] = _hsn(cells, extras.get("hsn"))
    return item


def _hsn(cells, hsn_idx):
    """The line's HSN/SAC code as digits, or "".

    Read from its own column where the heading was found, and otherwise looked
    for anywhere on the row. Recognition reads 0 as O and 1 as I or l often
    enough in a column of nothing but digits that those are put back first —
    in that one column only, where no letter can legitimately appear.
    """
    if hsn_idx is not None:
        raw = cells.get(hsn_idx, "")
        fixed = raw.translate(str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"}))
        digits = re.sub(r"\D", "", fixed)
        if 4 <= len(digits) <= 8:
            return digits
    for text in cells.values():
        found = HSN_IN_ROW_RE.search(text.replace(" ", ""))
        if found:
            return found.group(1)
    return ""


def _amounts(cells, extras):
    """(unit price, line amount) for a row, as Decimal-safe strings.

    Both may be "". The two columns are not always two columns: where the
    supplier draws no rule between Unit Price and Total, the heading reads
    "unit price total" and both amounts land in one cell as "8471.19
    33884.76". Reading that cell whole yielded nothing at all, which is how a
    twelve-item invoice came through with every price blank.

    So the amounts are taken as tokens rather than as cells. A merged cell with
    two of them is unit price then line amount, in printed order. A merged cell
    with only one is genuinely ambiguous — at qty 1 the two are equal — and the
    line amount is the one that matters, so that is where it goes.
    """
    price_idx = extras.get("unit_price")
    total_idx = extras.get("line_total")

    if price_idx is not None and price_idx == total_idx:
        found = _money_tokens(cells.get(price_idx, ""))
        if len(found) >= 2:
            return found[0], found[-1]
        if len(found) == 1:
            return "", found[0]
        return "", ""

    out = []
    for idx in (price_idx, total_idx):
        if idx is None:
            out.append("")
            continue
        raw = cells.get(idx, "")
        found = _money_tokens(raw)
        out.append(_money(raw) or (found[-1] if found else ""))
    return out[0], out[1]


def _fill_blank_extras(item, cells, extras):
    """A wrapped row sometimes carries the description while the row above it
    carried the quantity. Take it, but never overwrite a value already read."""
    desc_idx = extras.get("description")
    if desc_idx is not None and not item.get("description"):
        item["description"] = cells.get(desc_idx, "").strip()
    for key in ("unit_price", "line_total"):
        idx = extras.get(key)
        if idx is not None and not item.get(key):
            item[key] = _money(cells.get(idx, ""))


def _detect_qty_column(rows, name_idx):
    """The quantity column is the one right of the name that most often holds a
    small bare number. Picking it from the data avoids hard-coding the position,
    which shifts between suppliers."""
    counts = {}
    for cells in rows:
        for idx, value in cells.items():
            if idx <= name_idx:
                continue
            if _is_quantity(_clean_quantity(value)):
                counts[idx] = counts.get(idx, 0) + 1
    if not counts:
        return None
    best = max(counts.values())
    return min(idx for idx, n in counts.items() if n == best)


MONEY_RE = re.compile(r"-?[\d,]+(?:\.\d{1,2})?")

# Amounts inside a cell that holds more than one. Two decimal places are
# required on purpose: it is what keeps the quantity (4) and the HSN code
# (84145120) sharing the row from being read as money.
MONEY_TOKEN_RE = re.compile(r"-?\d[\d,]*\.\d{2}(?!\d)")


def _money_tokens(value):
    """Every amount in a cell, in printed order, as Decimal-safe strings."""
    return [t.replace(",", "") for t in MONEY_TOKEN_RE.findall(str(value))]


def _money(value):
    """A printed amount as a plain Decimal-safe string: "8,796.00" -> "8796.00".

    Returns "" for anything that is not an amount, so a caller can test it as a
    boolean. Never returns a float -- the string goes straight into Decimal.
    """
    text = str(value).strip().replace("Rs.", "").replace("Rs", "").strip()
    if not MONEY_RE.fullmatch(text):
        return ""
    return text.replace(",", "")


QUANTITY_RE = re.compile(r"\d{1,4}")


# What OCR leaves around a quantity: "1-", "1.", "1," and the 1 read as l or I.
QUANTITY_JUNK = ".,-–—'`\"|:;_~"
QUANTITY_LOOKALIKES = str.maketrans({"l": "1", "I": "1", "|": "1", "O": "0", "o": "0"})


def _clean_quantity(value):
    """A quantity cell with OCR's stray marks taken off: "1-" -> "1" (KAMAL 52
    on SHUBH HOME, 15 Oct 2026), "l" -> "1". Anything that is not then a bare
    count comes back as it was, so a price or an HSN is never mistaken for one."""
    text = (value or "").strip().strip(QUANTITY_JUNK).strip()
    if re.fullmatch(r"[0-9lI|Oo]{1,4}", text):
        text = text.translate(QUANTITY_LOOKALIKES)
    return text if QUANTITY_RE.fullmatch(text) else (value or "").strip()


def _is_quantity(value):
    """A bare count like 1 or 12.

    Deliberately integers only, at most four digits. That rejects everything
    else that shares the row: prices carry decimals (9147.46), and the HSN code
    is eight digits (84145120). A supplier writing a fractional quantity falls
    through to manual entry, which is the right way to fail here.
    """
    text = value.strip()
    return bool(QUANTITY_RE.fullmatch(text)) and int(text) > 0
