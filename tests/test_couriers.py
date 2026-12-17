"""Which courier carried it.

Acme uses whichever carrier suits the destination, so a day's queue holds
paperwork from half a dozen companies in half a dozen layouts, nearly all of it
scanned. The customer is told which courier has their goods, so the name has to
come off the document.

Every test here runs against a real bundle from the office.
"""

import pytest

import couriers
import invoice_parser
import scan_reader

pytestmark = pytest.mark.skipif(
    not scan_reader.available(), reason="OCR is not installed"
)

# What each real bundle should yield: courier, LR number, and whether the LR is
# handwritten and therefore not to be read automatically.
EXPECTED = {
    "courier_the_light_story.pdf": ("Delhivery", "313434125", False),
    "courier_ss_residency.pdf": ("The Professional Couriers", "HRD364362185", False),
    "courier_premio.pdf": ("PK Travels", "749/214167", False),
    "courier_sumangali.pdf": ("SM Express Logistics", "71704111", False),
    "courier_bagyas_ent.pdf": ("Sai Krishna Transport Company", "", True),
    "courier_material_studio.pdf": ("", "", True),       # no docket: the operator names it
}


@pytest.mark.parametrize("filename", sorted(EXPECTED))
def test_the_courier_is_identified(sample, filename):
    want_courier, want_lr, want_handwritten = EXPECTED[filename]
    parsed = invoice_parser.parse_invoice(sample(filename), ocr=scan_reader.read_pages)
    assert parsed["courier_name"] == want_courier
    assert parsed["lr_number"] == want_lr
    assert parsed["lr_is_handwritten"] is want_handwritten


def test_no_docket_at_all_is_not_assumed_to_be_blue_dart(sample):
    """Blue Dart send nothing back — but so does a docket nobody recognised.
    The courier is left for the operator; the handwriting is still read."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_material_studio.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["courier_name"] == ""
    assert parsed["lr_is_handwritten"] is True
    # Offered as a starting point, never as the LR number itself.
    assert parsed["lr_number"] == ""
    assert parsed["lr_guess"]


def test_handwriting_is_never_taken_as_the_lr_number(sample):
    """Recognition of handwriting is not good enough to mail a tracking
    number: on this invoice it returns 164116491010, which is not the number
    written on it."""
    for filename in ("courier_material_studio.pdf", "courier_bagyas_ent.pdf"):
        parsed = invoice_parser.parse_invoice(sample(filename), ocr=scan_reader.read_pages)
        assert parsed["lr_number"] == ""


def test_an_eway_bill_is_not_read_as_a_docket(sample):
    """The GST e-way bill names the transporter, so it trips courier
    identification — but the long numbers on it are the e-way bill number and
    the HSN. Read as a docket, it put the ceiling-fan HSN 84145120 into a
    customer's mail as their tracking number."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_sumangali.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["lr_number"] == "71704111"
    assert parsed["lr_number"] != "84145120"


def test_the_waybill_restores_a_series_letter_ocr_dropped(sample):
    """OCR read this invoice's number as 262702361. The Delhivery waybill
    prints the same number and got it whole."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_the_light_story.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["invoice_no"].replace(" ", "") == "FR262702361"


# --- the identification rules themselves ------------------------------------

def test_an_invoice_is_not_taken_for_a_courier_document():
    assert couriers.identify("Tax Invoice cum Delivery Note  Acme Exports") is None


def test_an_eway_bill_is_recognised_as_one():
    assert couriers.is_eway_bill("Part-A Slip\nE-WayBill No: 162522114981")
    assert not couriers.is_eway_bill("AIRWAY BILL No. HRD364362185")


def test_a_handwritten_courier_never_offers_an_lr():
    skt = [c for c in couriers.COURIERS if c["name"].startswith("Sai Krishna")][0]
    assert couriers.read_lr("No. 3717  Date 18/8/26  1 Box", skt) == ""


# ---------------------------------------------------------------------------
# What the recognised parse has to carry back
# ---------------------------------------------------------------------------

def test_a_scanned_docket_still_counts_as_a_courier_document(sample):
    """Before OCR runs, nothing on a fully scanned bundle looks like a courier
    document — so the pre-OCR answer was empty and, assigned over the top of
    the recognised one, it threw away the docket that had just been found.
    Every non-Delhivery bundle then asked for an LR copy already stapled to it.
    """
    parsed = invoice_parser.parse_invoice(
        sample("courier_ss_residency.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["read_by_ocr"] is True
    assert parsed["has_waybill"] is True


def test_a_bundle_with_no_courier_document_says_so(sample):
    parsed = invoice_parser.parse_invoice(
        sample("courier_material_studio.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["has_waybill"] is False
    assert parsed["courier_name"] == ""


def test_no_item_arrives_without_a_name(sample):
    """A stray mark read as a digit produced a row with a quantity and no name,
    which reached the queue as "2 item(s) not categorised: , ORBIT"."""
    for filename in ("courier_bagyas_ent.pdf", "courier_premio.pdf"):
        parsed = invoice_parser.parse_invoice(sample(filename), ocr=scan_reader.read_pages)
        assert all(item["item_name"].strip() for item in parsed["items"])


# ---------------------------------------------------------------------------
# Fields found by where they sit, not by what is written beside them
# ---------------------------------------------------------------------------

def test_the_chargeable_weight_is_read_not_the_gross(sample):
    """An SM consignment note has three weight columns — Gross, Volumetric,
    Chargeable — and the courier bills on the last of them, which is what our
    own charge is worked out from. Scanning for the first number near the word
    "weight" finds the wrong column."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_sumangali.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["weight_kg"] == "135"


def test_the_lr_number_comes_from_below_the_barcode(sample):
    parsed = invoice_parser.parse_invoice(
        sample("courier_sumangali.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["lr_number"] == "71704111"


def test_the_professional_couriers_weight_still_reads(sample):
    """Its docket labels the column ACTUAL WEIGHT, and the value sits under
    the heading rather than beside it."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_ss_residency.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["weight_kg"] == "0.510"


def test_handwritten_boxes_and_dates_are_left_blank(sample):
    """On this docket the box count is circled by hand and the dispatch date is
    written beside the consignor signature. The recogniser reads print, not
    ink, and produces no word for either at any resolution — so they come back
    empty and are typed rather than guessed."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_sumangali.pdf"), ocr=scan_reader.read_pages
    )
    # Nothing came off the docket. A carton count may still be present, but
    # only as the invoice's quantities added up, and it says so.
    assert parsed["box_count_estimated"] or parsed["box_count"] == ""
    assert parsed["dispatch_date_from_waybill"] == ""


def test_a_delhivery_waybill_still_gives_boxes_and_weight(sample):
    """It is a generated PDF, so all of it is machine-readable."""
    parsed = invoice_parser.parse_invoice(
        sample("bundle_scan_with_waybill.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["box_count"] == "10"
    assert parsed["weight_kg"] == "111.88"


# ---------------------------------------------------------------------------
# One set of rules per courier
# ---------------------------------------------------------------------------

FIELDS = {
    # file, page -> courier, LR, chargeable weight, boxes, date on the docket
    "courier_ss_residency.pdf": ("The Professional Couriers", "HRD364362185",
                                 "0.510", "1", "18/08/26"),
    "courier_sumangali.pdf": ("SM Express Logistics", "71704111", "135", "", ""),
    # "2 Bandal of" under Qty: the count is printed (5 Dec 2026).
    "courier_premio.pdf": ("PK Travels", "749/214167", "", "2", "18-08-2026"),
    "courier_bagyas_ent.pdf": ("Sai Krishna Transport Company", "", "", "", ""),
}


@pytest.mark.parametrize("filename", sorted(FIELDS))
def test_each_courier_has_its_own_rules(sample, filename):
    """Every docket puts its fields somewhere different, so each has rules of
    its own. What a docket writes by hand is left blank rather than guessed —
    though a blank carton count is then estimated from the invoice, and says
    so."""
    courier, lr, weight, boxes, date = FIELDS[filename]
    parsed = invoice_parser.parse_invoice(sample(filename), ocr=scan_reader.read_pages)

    assert parsed["courier_name"] == courier
    assert parsed["lr_number"] == lr
    assert parsed["weight_kg"] == weight
    assert parsed["dispatch_date_from_waybill"] == date
    if boxes:
        assert parsed["box_count"] == boxes
        assert parsed["box_count_estimated"] is False
    else:
        # Nothing legible on the docket, so whatever is here is the invoice's
        # own quantities added up.
        assert parsed["box_count_estimated"] or parsed["box_count"] == ""


def test_the_professional_weight_comes_from_the_wt_box(sample):
    """0.510 is in the "Wt. KG. GMS." box on the right-hand edge, and that is
    the chargeable weight — always written there.

    Not under the ACTUAL WEIGHT heading, which is a different box further left
    and is left empty. Anchoring on that heading found the number anyway, by
    reaching across the page into the box next door — which would have picked
    up whatever happened to be there on a docket that filled both in.
    """
    parsed = invoice_parser.parse_invoice(
        sample("courier_ss_residency.pdf"), ocr=scan_reader.read_pages)
    assert parsed["weight_kg"] == "0.510"


def test_the_professional_pieces_are_the_carton_count(sample):
    parsed = invoice_parser.parse_invoice(
        sample("courier_ss_residency.pdf"), ocr=scan_reader.read_pages)
    assert parsed["box_count"] == "1"


# ---------------------------------------------------------------------------
# Looking again, closer
# ---------------------------------------------------------------------------

def test_a_faint_docket_gives_up_its_weight_on_a_second_look(sample):
    """Two Professional dockets, the same layout, different carbon copies. On
    the fainter one the recogniser returns no word at all where 0.700 and the
    piece count are printed — the headings are found, the values are not.

    So what a first pass misses is looked for again in a crop of that corner,
    rendered larger.
    """
    parsed = invoice_parser.parse_invoice(
        sample("courier_professional_faint.pdf"), ocr=scan_reader.read_pages,
        read_zoom=scan_reader.read_zoom,
    )
    assert parsed["weight_kg"] == "0.700"
    assert parsed["box_count"] == "1"


def test_without_a_second_look_the_faint_docket_yields_neither(sample):
    """Which is what makes the zoom worth its seconds."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_professional_faint.pdf"), ocr=scan_reader.read_pages)
    assert parsed["weight_kg"] == ""
    # Whatever carton count is here did not come off the docket.
    assert parsed["box_count_estimated"] or parsed["box_count"] == ""
    # The LR number is printed large enough to survive either way.
    assert parsed["lr_number"] == "HRD364081891"


def test_a_lost_leading_zero_is_restored():
    """0.700 comes back as ".700" when the zero is too thin to see, and as
    "@.700" when it is read as a symbol. Restoring a leading zero in front of
    a decimal point invents nothing — the value cannot mean anything else."""
    assert couriers._clean_number(".700") == "0.700"
    assert couriers._clean_number("@.700") == "0.700"
    assert couriers._clean_number("0.510") == "0.510"


def test_a_letter_in_a_figure_is_refused_not_dropped():
    """7O0 is 700 misread. Dropping the letter gives 70 — a wrong number
    rather than a missing one, which is the worse of the two."""
    assert couriers._clean_number("7O0") == ""
    assert couriers._clean_number("l35") == ""
    assert couriers._clean_number("1.2.3") == ""


def test_a_misread_year_is_taken_from_the_invoice(sample):
    """This docket reads 10/08/24 against an invoice dated 10-08-2026. Sent as
    the dispatch date, that is two years old and nobody notices until a
    customer does."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_professional_faint.pdf"), ocr=scan_reader.read_pages,
        read_zoom=scan_reader.read_zoom,
    )
    assert parsed["dispatch_date_from_waybill"] == "10/08/26"
    assert any("taking the year from the invoice" in n for n in parsed["notes"])


def test_a_date_nowhere_near_the_invoice_is_dropped():
    """Where day and month do not agree either, it is not a year misread and
    nothing is salvaged — a person types it."""
    result = {"invoice_date": "10-08-2026", "notes": []}
    assert invoice_parser._reconcile_docket_date("02/01/24", "10-08-2026", result) == ""
    assert any("nowhere near the invoice date" in n for n in result["notes"])


def test_a_date_close_to_the_invoice_is_left_alone():
    result = {"invoice_date": "10-08-2026", "notes": []}
    assert invoice_parser._reconcile_docket_date(
        "12/08/26", "10-08-2026", result) == "12/08/26"
    assert result["notes"] == []


def test_a_second_look_refuses_to_invent_a_number(sample):
    """A crop wide enough to catch a value written off to one side is wide
    enough to catch the box next door. One SM docket prints no weight at all
    and this returned 12 — the piece count — because something in the crop
    matched the pattern.

    A candidate has to sit below the heading inside the crop, and the heading
    has to survive the crop to measure against.
    """
    page = {"width": 1000.0, "height": 1000.0,
            "words": [{"text": "Chargeable Wt", "x0": 500, "x1": 600,
                       "top": 100, "bottom": 120}]}
    rule = {"under": ("chargeablewt",), "pattern": r"\d{1,4}", "anchor": "rightmost"}

    # Something matching the pattern, but level with the heading rather than
    # under it: the box beside it.
    beside = [{"text": "12", "x0": 10, "x1": 40, "top": 5, "bottom": 25},
              {"text": "Chargeable Wt", "x0": 60, "x1": 160, "top": 5, "bottom": 25}]
    assert couriers._under_zoomed(page, rule, lambda box: beside) == ""

    # The same number, below the heading, is the value.
    below = [{"text": "Chargeable Wt", "x0": 60, "x1": 160, "top": 5, "bottom": 25},
             {"text": "12", "x0": 70, "x1": 100, "top": 40, "bottom": 60}]
    assert couriers._under_zoomed(page, rule, lambda box: below) == "12"


def test_a_second_look_refuses_when_the_heading_is_lost(sample):
    """With no heading in the crop there is nothing to measure against and no
    way to tell a value from its neighbour."""
    page = {"width": 1000.0, "height": 1000.0,
            "words": [{"text": "Chargeable Wt", "x0": 500, "x1": 600,
                       "top": 100, "bottom": 120}]}
    rule = {"under": ("chargeablewt",), "pattern": r"\d{1,4}", "anchor": "rightmost"}
    orphan = [{"text": "12", "x0": 70, "x1": 100, "top": 40, "bottom": 60}]
    assert couriers._under_zoomed(page, rule, lambda box: orphan) == ""


# ---------------------------------------------------------------------------
# The fallback cascade, and saying which one was used
# ---------------------------------------------------------------------------

def test_the_courier_can_be_named_by_the_eway_bill():
    """Its Transporter line is generated text rather than a scan of a carbon
    copy, so where a faint docket gives up nothing this still does."""
    line = "Transporter 29ABCDE0001F1Z5-SMEXPRESSLOGISTICSPRIVATELIMITED"
    assert couriers.identify_from_transporter(line)["name"] == "SM Express Logistics"
    assert couriers.identify_from_transporter("Transporter Name : DELHIVERY LIMITED")[
        "name"] == "Delhivery"


def test_a_transporter_we_do_not_know_is_not_guessed_at():
    assert couriers.identify_from_transporter(
        "Transporter 29ABCDE0007F1Z5-SOMEONE ELSE LOGISTICS") is None
    assert couriers.identify_from_transporter("ReasonforTransportation Outward") is None


def test_the_box_count_falls_back_to_the_invoice_quantities():
    """Marked as an estimate rather than passed off as a count, because it is
    one: a fan can be two cartons and several spares can share a third, which
    is why the warehouse writes the number by hand."""
    result = {"box_count": "", "items": [{"quantity": "2"}, {"quantity": "3"}],
              "notes": []}
    invoice_parser._estimate_box_count(result)
    assert result["box_count"] == "5"
    assert result["box_count_estimated"] is True
    assert any("is a guess at the cartons, not a count" in n for n in result["notes"])


def test_a_real_carton_count_is_never_replaced_by_the_estimate():
    result = {"box_count": "1", "items": [{"quantity": "9"}], "notes": [],
              "box_count_estimated": False}
    invoice_parser._estimate_box_count(result)
    assert result["box_count"] == "1"
    assert result["box_count_estimated"] is False


def test_the_payload_says_how_each_figure_was_arrived_at(sample):
    parsed = invoice_parser.parse_invoice(
        sample("courier_ss_residency.pdf"), ocr=scan_reader.read_pages,
        read_zoom=scan_reader.read_zoom)
    payload = invoice_parser.normalised(parsed)

    assert payload["courier_name"] == "The Professional Couriers"
    assert payload["lr_number"] == "HRD364362185"
    assert payload["chargeable_weight"] == "0.510"
    assert payload["box_count"] == 1
    assert payload["extraction_path"] == "courier_docket"
    assert 0.0 <= payload["confidence_score"] <= 1.0


def test_anything_inferred_asks_for_a_person(sample):
    """A Blue Dart bundle: the number is read off handwriting and the cartons
    are the invoice's quantities added up. Neither is a fact."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_material_studio.pdf"), ocr=scan_reader.read_pages,
        read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom)
    payload = invoice_parser.normalised(parsed)

    assert not payload["courier_name"]          # blank: the operator names it
    assert payload["extraction_path"] == "direct_invoice_top_margin"
    assert payload["requires_human_review"] is True
    assert payload["confidence_score"] < 1.0


# ---------------------------------------------------------------------------
# A carrier the table has never seen
# ---------------------------------------------------------------------------

def test_an_unknown_docket_is_not_quietly_called_blue_dart():
    """Blue Dart is inferred from the *absence* of a docket. A docket from a
    carrier not in the table looked like nothing at all, so the bundle appeared
    to have none — and one real dispatch went out from SHREE LAXMI CARGO
    labelled Blue Dart, with an empty waybill number, because of it.

    A docket is now recognised as a docket whoever issued it, and an
    unrecognised carrier leaves the field empty for somebody to pick.
    """
    text = ("ACME ROADLINES PVT LTD\nConsigner: ACME EXPORTS\n"
            "Consignee: SOMEBODY\nFreight Charges Rs 500 To Pay\nPkgs 2\n")
    assert couriers.identify(text) is None
    assert couriers.looks_like_a_docket(text) is True
    assert couriers.read_page({"text": text, "words": []})["courier_name"] == ""


def test_an_invoice_is_not_mistaken_for_a_docket(sample):
    """Two markers are required because one appears on invoices too."""
    import pdfplumber
    with pdfplumber.open(sample("acme-exports_sample.pdf")) as pdf:
        text = pdf.pages[0].extract_text() or ""
    assert couriers.looks_like_a_docket(text) is False


def test_shree_laxmi_is_read(sample):
    """Its booking slip is printed from a template, so the labels survive and
    the fields are found beside them."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_shree_laxmi.pdf"), ocr=scan_reader.read_pages,
        read_zoom=scan_reader.read_zoom)

    assert parsed["courier_name"] == "Shree Laxmi Cargo"
    assert parsed["lr_number"] == "15830/G"
    assert parsed["weight_kg"] == "10"
    assert parsed["dispatch_date_from_waybill"] == "22-Aug-26"
    assert parsed["invoice_ref"] == "262702419"
    assert parsed["invoice_no"] == "FR 262702419"


def test_that_bundle_is_no_longer_blue_dart(sample):
    parsed = invoice_parser.parse_invoice(
        sample("courier_shree_laxmi.pdf"), ocr=scan_reader.read_pages,
        read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom)
    assert parsed["courier_name"] != "Blue Dart"
    assert parsed["extraction_path"] == "courier_docket"
    assert parsed["lr_is_handwritten"] is False


def test_a_month_written_in_letters_is_still_a_date():
    """"22-Aug-26" — one carrier's slip spells the month, and without this its
    date could not be checked against the invoice's at all."""
    assert invoice_parser._as_date("22-Aug-26").isoformat() == "2026-08-22"
    assert invoice_parser._as_date("1 Sep 2026").isoformat() == "2026-09-01"
    assert invoice_parser._as_date("22/08/26").isoformat() == "2026-08-22"
    assert invoice_parser._as_date("not a date") is None
