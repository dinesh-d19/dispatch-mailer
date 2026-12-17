"""SM Express consignment notes, read by zone.

Their slip is a printed grid filled in by hand, and the two behave completely
differently under a scanner. These tests pin which is which, because the useful
thing to know about this parser is what it will not tell you.
"""

import pytest

import invoice_parser
import scan_reader
import sm_express_parser

pytestmark = pytest.mark.skipif(
    not scan_reader.available(), reason="OCR is not installed"
)


def _read(sample, filename):
    return invoice_parser.parse_invoice(
        sample(filename), ocr=scan_reader.read_pages,
        read_zoom=scan_reader.read_zoom,
    )


def test_the_printed_fields_are_read(sample):
    """The consignment number under the barcode, and the invoice number
    written large beside E-WAY BILL."""
    parsed = _read(sample, "courier_sm_handwritten.pdf")
    assert parsed["courier_name"] == "SM Express Logistics"
    assert parsed["lr_number"] == "71704125"
    assert parsed["invoice_ref"] == "262700353"


def test_the_circled_figures_are_left_alone_when_illegible(sample):
    """No of Pcs and Chargeable Wt are written in biro inside a hand-drawn
    circle. On this slip the recogniser returns "2" for a chargeable weight of
    12 — a wrong weight, a wrong courier charge, and a wrong figure in a
    customer's mail. Blank asks a question; "2" does not."""
    parsed = _read(sample, "courier_sm_handwritten.pdf")
    assert parsed["weight_kg"] == ""
    # A carton count may be present, but only as the invoice's own quantities
    # added up — never as something read off the circle.
    assert parsed["box_count_estimated"] or parsed["box_count"] == ""


def test_a_legible_chargeable_weight_is_read(sample):
    """The same field on a clearer slip."""
    parsed = _read(sample, "courier_sumangali.pdf")
    assert parsed["weight_kg"] == "135"


def test_the_printed_phone_line_is_not_a_date():
    """"Ph.: 022-68420900/11/12/13" read off the whole page dispatched one
    consignment in 2013."""
    assert sm_express_parser._date("Ph.: 022-68420900/11/12/13") == ""
    assert sm_express_parser._date("20/8/26") == "20/08/26"
    assert sm_express_parser._date("Date 20/8/2026") == "20/08/26"


def test_a_slip_marked_for_another_invoice_is_flagged():
    """It is the one thing on a docket that says which invoice it belongs to.
    Where the two disagree, the slip is stapled to the wrong invoice."""
    result = {"invoice_no": "MU 262700353", "notes": []}
    invoice_parser._check_invoice_ref(result, "262700353")
    assert result["notes"] == []

    result = {"invoice_no": "MU 262700353", "notes": []}
    invoice_parser._check_invoice_ref(result, "262700999")
    assert any("check they belong together" in n for n in result["notes"])
