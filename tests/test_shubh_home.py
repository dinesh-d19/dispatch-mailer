"""LP262700362, SHUBH HOME FURNISHINGS — the invoice the Word template's
example was written from, read end to end."""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "parsing"))

import pytest

import db
import email_parser
import invoice_parser
import mailer
import names
import scan_reader

pytestmark = pytest.mark.skipif(not scan_reader.available(), reason="OCR is not installed")


@pytest.fixture(scope="module")
def parsed(request):
    path = os.path.join(os.path.dirname(__file__), "sample_invoices", "courier_sm_shubh_home.pdf")
    if not os.path.exists(path):
        pytest.skip("sample not present")
    return invoice_parser.parse_invoice(path, ocr=scan_reader.read_pages,
                                        read_top=scan_reader.read_top_strip,
                                        read_zoom=scan_reader.read_zoom)


def test_the_docket_is_read(parsed):
    assert parsed["courier_name"] == "SM Express Logistics"
    assert parsed["lr_number"] == "71644940"
    # "No of Pcs" is circled as 6 on the docket. The template's example says 10,
    # which is the number of item lines on the invoice.
    assert str(parsed["box_count"]) == "6"


def test_row_seven_is_its_own_item(parsed):
    """Recognition drops the thin "1" in row 7's Qty column. Taken for a wrapped
    name, MOTOR PLUTO was glued to MOTOR LOGAN and vanished from the mail."""
    by_name = {names.respace_item(i["item_name"]): i for i in parsed["items"]}
    assert str(by_name["MOTOR LOGAN"]["quantity"]) == "2"
    assert "MOTOR PLUTO" in by_name
    assert not any("PLUTO" in n and "LOGAN" in n for n in by_name)


def test_every_line_has_its_hsn(parsed):
    codes = [i["hsn"] for i in parsed["items"]]
    assert codes.count("84149030") == 9
    assert "84149090" in codes and "995419" in codes


def test_the_names_come_out_as_the_office_writes_them(parsed):
    spaced = [names.respace_item(i["item_name"]) for i in parsed["items"]]
    assert spaced[:10] == [
        "REMOTE PROPELLER DC MOTOR", "REMOTE LCD 2+2.5UF", "MOTOR HUMANOID",
        "ORBIT MAIN MOTOR", "HAWK DISPLAY PCB", "MOTOR LOGAN", "MOTOR PLUTO",
        "MOTOR CHERRY", "REMOTE AVALON", "LED STRIP"]


# --- a quantity recognition lost ---------------------------------------------------

def test_a_lost_quantity_holds_the_dispatch_and_names_the_line(store, parsed):
    dispatch_id = db.create_dispatch(store, parsed, "x.pdf")
    db.apply_ocr(store, dispatch_id, parsed)
    holds = json.loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])
    lost = [i for i in parsed["items"] if not i["quantity"]]
    if lost:
        assert any("quantity could not be read for MOTOR PLUTO" in h for h in holds)


def test_the_quantity_is_recovered_from_the_amounts_when_they_are_clean():
    import invoice_parser as ip
    assert ip._quantity_from_amounts({"unit_price": "0.01", "line_total": "0.01"}) == "1"
    assert ip._quantity_from_amounts({"unit_price": "1525.42", "line_total": "3050.84"}) == "2"
    # Not a whole number: a guess, so none is made.
    assert ip._quantity_from_amounts({"unit_price": "3", "line_total": "10"}) == ""
    assert ip._quantity_from_amounts({"unit_price": "", "line_total": "10"}) == ""
