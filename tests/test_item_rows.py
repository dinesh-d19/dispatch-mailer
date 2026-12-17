"""15 Oct 2026: SHUBH HOME's KAMAL 52 MATTE WHITE (row 13, quantity read "1-")
was glued onto HUGGER above it as a wrapped name and left the mail. A line of
its own — its serial number, HSN or amounts — is now always a row, OCR's marks
are taken off a quantity, and the items are checked against the invoice's
taxable amount so a lost line is pointed out, never sent quietly."""

import pytest

import invoice_parser as ip


@pytest.mark.parametrize("raw, clean", [
    ("1-", "1"), ("1.", "1"), ("2,", "2"), ("l", "1"), ("I", "1"), (" 12 ", "12"), ("1O", "10"),
    ("13978.81", "13978.81"), ("84145120", "84145120"), ("", ""), ("Fan", "Fan"),
])
def test_marks_come_off_a_quantity_and_nothing_else(raw, clean):
    assert ip._clean_quantity(raw) == clean


EXTRAS = {"sl": 0, "hsn": 2, "unit_price": 5, "line_total": 6}


def _row(serial="", name="", hsn="", qty="", price="", total=""):
    cells = {0: serial, 1: name, 2: hsn, 4: qty, 5: price, 6: total}
    return {k: v for k, v in cells.items() if v}


def test_the_next_serial_on_a_second_page_is_a_row():
    above = ip._item(1, "HUGGER52-MATTEBLACK", "1", _row("12", "HUGGER52-MATTEBLACK", "84145120", "1"), EXTRAS)
    kamal = _row("13", "KAMAL52MATTEWHITE")
    assert ip._starts_next_row(kamal, EXTRAS, [above])


def test_a_line_with_its_own_hsn_or_amounts_is_a_row():
    above = {"hsn": "84145120", "unit_price": "13978.81", "line_total": "13978.81"}
    assert ip._starts_next_row(_row(name="KAMAL52MATTEWHITE", hsn="84145120"), EXTRAS, [above])
    assert ip._starts_next_row(_row(name="KAMAL52MATTEWHITE", price="9317.80", total="9317.80"), EXTRAS, [above])


def test_a_wrapped_name_is_still_a_wrapped_name():
    above = {"hsn": "84145120", "unit_price": "20334.75", "line_total": "40669.50", "_serial": 2}
    assert not ip._starts_next_row(_row(name="CEILING)"), EXTRAS, [above])
    # The row above has no amounts of its own: these, a line lower, are its.
    bare = {"hsn": "", "unit_price": "", "line_total": "", "_serial": 2}
    assert not ip._starts_next_row(_row(name="CEILING)", price="20334.75", total="40669.50"), EXTRAS, [bare])


def _pages(text):
    return [{"text": text}]


def test_items_that_do_not_add_up_are_pointed_out():
    result = {"notes": [], "items": [{"line_total": "13978.81"}, {"line_total": "19483.06"}]}
    ip._check_items_add_up(result, _pages("TaxableAmount Rs. 42779.67"))
    assert ("the items read add up to Rs. 33461.87, short of the invoice's taxable amount of Rs. 42779.67 "
            "(a difference of Rs. 9317.80)") in result["notes"][0]


def test_items_that_add_up_say_nothing():
    result = {"notes": [], "items": [{"line_total": "13978.81"}, {"line_total": "9317.80"}, {"line_total": "19483.06"}]}
    ip._check_items_add_up(result, _pages("Taxable Amount Rs. 42,779.67"))
    assert result["notes"] == []


def test_no_check_without_every_amount_or_a_printed_total():
    result = {"notes": [], "items": [{"line_total": "100.00"}, {"line_total": ""}]}
    ip._check_items_add_up(result, _pages("Taxable Amount Rs. 900.00"))
    ip._check_items_add_up({"notes": [], "items": [{"line_total": "1.00"}]}, _pages("no total here"))
    assert result["notes"] == []
