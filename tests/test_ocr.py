"""Reading scanned invoices.

The bundles the office actually produces have no text layer on their invoice
pages, so without OCR the queue is a typing exercise. These run against the
real files.

They are skipped where the OCR engine is not installed, the same way the
sample-invoice tests skip without the PDFs: a machine that cannot OCR should
report that honestly rather than fail a suite about something else.
"""

import pytest

import categorise
import invoice_parser
import scan_reader

pytestmark = pytest.mark.skipif(
    not scan_reader.available(),
    reason="OCR is not installed (needs pdftoppm and rapidocr-onnxruntime)",
)


def test_a_scan_yields_its_header_fields(sample):
    parsed = invoice_parser.parse_invoice(
        sample("bundle_scan_with_waybill.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["read_by_ocr"] is True
    assert parsed["invoice_no"] == "FR 262702382"
    assert parsed["invoice_date"] == "18-08-2026"
    assert parsed["invoice_total"] == "109950.04"


def test_a_scan_yields_its_item_lines(sample):
    """The one thing the waybill can never supply."""
    parsed = invoice_parser.parse_invoice(
        sample("bundle_scan_with_waybill.pdf"), ocr=scan_reader.read_pages
    )
    assert len(parsed["items"]) == 1
    item = parsed["items"][0]
    assert item["quantity"] == "10"
    assert item["unit_price"] == "9317.80"
    assert item["line_total"] == "93178.00"
    assert "KAMAL" in item["item_name"].upper()


def test_the_item_area_stops_at_the_totals_block(sample):
    """OCR drops the spaces, so "Total Amount in words" stopped matching and
    the terms and conditions were appended to the item name, one wrapped line
    at a time, all the way to the foot of the page."""
    parsed = invoice_parser.parse_invoice(
        sample("bundle_scan_with_waybill.pdf"), ocr=scan_reader.read_pages
    )
    name = parsed["items"][0]["item_name"]
    assert len(name) < 40
    assert "Bank" not in name and "Terms" not in name


def test_a_bundle_with_no_readable_waybill_is_still_read(sample):
    """Every page of this one is a scan, waybill included. Before OCR it was
    seven blank fields; the invoice pages themselves carry most of them."""
    parsed = invoice_parser.parse_invoice(
        sample("bundle_all_scanned.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["invoice_no"].startswith("FR")
    assert parsed["invoice_total"] == "146975.00"
    assert len(parsed["items"]) >= 4


def test_a_total_run_together_by_ocr_is_still_found(sample):
    """"Total InvoiceAmount（Inclusiveofalltaxes) Rs 146975.00" — no space
    between Invoice and Amount, and a full-width bracket."""
    parsed = invoice_parser.parse_invoice(
        sample("bundle_all_scanned.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["invoice_total"] == "146975.00"


def test_the_invoices_own_total_beats_the_waybills(sample):
    """The LA ESPADA waybill covers two invoices, so its TOTAL INVOICE VALUE
    (67985.01) is the sum of both. The invoice page says 37995.00, which is
    what this mail is about."""
    parsed = invoice_parser.parse_invoice(
        sample("bundle_two_invoices.pdf"), ocr=scan_reader.read_pages
    )
    assert parsed["invoice_total"] == "37995.00"
    assert parsed["other_invoice_nos"] == ["BI 262700188"]


def test_a_text_invoice_never_reaches_the_ocr_engine(sample):
    """A text layer is always believed over a recognised one."""
    calls = []

    def spy(path, indexes):
        calls.append(path)
        return []

    parsed = invoice_parser.parse_invoice(sample("acme-exports_sample.pdf"), ocr=spy)
    assert calls == []
    assert parsed["read_by_ocr"] is False
    assert parsed["invoice_total"] == "8796.00"


def test_the_name_is_not_polluted_by_the_recognisers_punctuation(sample):
    """OCR reads the colon after "Name" as its own box, and a full-width one at
    that, so the captured name arrived as "： M/S MVPATELandCO"."""
    parsed = invoice_parser.parse_invoice(
        sample("bundle_scan_with_waybill.pdf"), ocr=scan_reader.read_pages
    )
    assert not parsed["customer_name"].startswith((":", "：", " "))
    assert "Name" not in parsed["customer_name"]


# --- OCR-tolerant categorising ----------------------------------------------

PATTERNS = {categorise.match_key(p): c for p, c in categorise.seeds()}


def test_a_run_together_description_still_categorises():
    """"Ceiling Fan" comes back from OCR as "CeilingFan"."""
    assert categorise.categorise("TIFFANY", "CeilingFan", PATTERNS, fuzzy=True)[0] == "fan"


def test_a_misread_description_still_categorises():
    """"CelingFan" — one letter short. No exact or substring rule finds it."""
    assert categorise.categorise("KAMAL52", "CelingFan", PATTERNS, fuzzy=True)[0] == "fan"


def test_fuzzy_matching_is_off_for_clean_text():
    """A text-layer invoice says exactly what it says."""
    assert categorise.categorise("KAMAL52", "CelingFan", PATTERNS)[0] is None


def test_fuzzy_matching_still_refuses_a_stranger():
    """It must not reach for the nearest rule when there is no good one."""
    assert categorise.categorise("SOMETHINGODD", "", PATTERNS, fuzzy=True)[0] is None
    assert categorise.categorise("GRANDMASTERMATTEBLACK", "", PATTERNS, fuzzy=True)[0] is None


# ---------------------------------------------------------------------------
# The invoice outranks the waybill
# ---------------------------------------------------------------------------

def test_ocr_corrects_a_total_the_waybill_had_guessed(store, sample):
    """The LA ESPADA waybill covers two invoices, so its TOTAL INVOICE VALUE is
    the sum of both — ₹67,985.01 where this mail's invoice is ₹37,995.00.

    The waybill is read at upload, when the scan cannot be. When OCR catches up
    it must be allowed to correct what the waybill guessed at, or the customer
    is told they owe the other invoice too.
    """
    import db

    path = sample("bundle_two_invoices.pdf")
    # Upload: waybill only, because the invoice pages are a scan. A waybill for
    # two invoices no longer offers its total at all (5 Oct 2026).
    first = invoice_parser.parse_invoice(path)
    dispatch_id = db.create_dispatch(store, first, path)
    assert db.get_dispatch(store, dispatch_id)["invoice_total"] == ""
    assert "invoice_total" not in first["waybill_filled"]

    # The worker catches up.
    read = invoice_parser.parse_invoice(path, ocr=scan_reader.read_pages)
    db.apply_ocr(store, dispatch_id, read)
    assert db.get_dispatch(store, dispatch_id)["invoice_total"] == "37995.00"


def test_ocr_never_overwrites_what_a_person_typed(store, sample):
    """The operator may well have been filling the row in while the scan was
    being read — that is the point of doing it in the background."""
    import db

    path = sample("bundle_two_invoices.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    db.update_dispatch(store, dispatch_id, invoice_date="01/01/2026")

    read = invoice_parser.parse_invoice(path, ocr=scan_reader.read_pages)
    db.apply_ocr(store, dispatch_id, read)
    assert db.get_dispatch(store, dispatch_id)["invoice_date"] == "2026-01-01"
