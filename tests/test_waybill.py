"""The courier waybill stapled behind a scanned invoice.

Every assertion here is against a real bundle from the office. The numbers are
cross-checked against the scanned invoice image where that is possible — the
M V PATEL waybill says 109950.04 and so does the invoice it is stapled to.
"""

import pdfplumber

import invoice_parser
import waybill_parser


def _waybill(path):
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            if waybill_parser.looks_like_a_waybill(text):
                return waybill_parser.parse_waybill(
                    {"text": text, "words": page.extract_words()}
                )
    return None


def test_every_field_comes_off_a_real_waybill(sample):
    parsed = _waybill(sample("bundle_scan_with_waybill.pdf"))
    assert parsed["invoice_no"] == "FR 262702382"
    assert parsed["invoice_total"] == "109950.04"     # agrees with the scan
    assert parsed["lr_number"] == "313494799"
    assert parsed["dispatch_date"] == "18/08/26"
    assert parsed["box_count"] == "10"
    assert parsed["weight_kg"] == "111.88"


def test_the_invoice_number_is_respaced_to_match_the_invoice(sample):
    """The waybill prints FR262702382, the tax invoice prints FR 262702382.
    The invoice's form wins — it is what the duplicate check keys on."""
    parsed = _waybill(sample("bundle_scan_with_waybill.pdf"))
    assert parsed["invoice_no"] == "FR 262702382"


def test_the_awb_is_told_apart_from_the_other_long_numbers(sample):
    """The page also carries an EWB number and an e-invoice reference. The AWB
    is the one printed twice."""
    parsed = _waybill(sample("bundle_scan_with_waybill.pdf"))
    assert parsed["lr_number"] == "313494799"
    assert parsed["lr_number"] not in ("152522089631", "19726010202694")


def test_a_two_invoice_consignment_is_flagged(sample):
    """One lorry, two invoices. The mail would otherwise name only one of
    them."""
    parsed = _waybill(sample("bundle_two_invoices.pdf"))
    assert parsed["invoice_no"] == "FR 262702396"
    assert parsed["other_invoice_nos"] == ["BI 262700188"]
    assert parsed["notes"] and "more than one invoice" in parsed["notes"][0]


def test_the_weight_is_read_by_position_not_by_a_label(sample):
    """It sits in a table cell under ACTUAL WEIGHT (kg) with nothing beside
    it."""
    assert _waybill(sample("bundle_two_invoices.pdf"))["weight_kg"] == "36.34"


# --- the whole bundle, through parse_invoice --------------------------------

def test_a_scanned_bundle_arrives_nearly_complete(sample):
    """Seven things to type becomes one: the items."""
    parsed = invoice_parser.parse_invoice(sample("bundle_scan_with_waybill.pdf"))
    assert parsed["invoice_no"] == "FR 262702382"
    assert parsed["invoice_total"] == "109950.04"
    assert parsed["lr_number"] == "313494799"
    assert parsed["dispatch_date_from_waybill"] == "18/08/26"
    assert parsed["weight_kg"] == "111.88"
    assert parsed["box_count"] == "10"
    assert parsed["items"] == []          # the items still need the invoice


def test_a_readable_invoice_is_never_overwritten_by_a_waybill(sample):
    """The invoice is the authority on everything it carries."""
    parsed = invoice_parser.parse_invoice(sample("acme-exports_sample.pdf"))
    assert parsed["invoice_total"] == "8796.00"
    assert parsed["has_waybill"] is False
    assert parsed["lr_number"] == ""


def test_a_bundle_whose_waybill_is_also_scanned_still_degrades(sample):
    parsed = invoice_parser.parse_invoice(sample("bundle_all_scanned.pdf"))
    assert parsed["has_waybill"] is False
    assert parsed["lr_number"] == ""
    assert "no text in it" in parsed["notes"][0]
