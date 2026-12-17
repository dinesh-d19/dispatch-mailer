"""Blue Dart: a handwritten waybill number and its own wording.

Blue Dart send no docket. The airway bill number is written by hand across the
top of the invoice, above the letterhead, and there is nothing else to read it
from. Every test here runs against a real invoice whose true number the office
has confirmed.
"""

import pytest

import couriers
import db
import fmt
import invoice_parser
import mailtext
import scan_reader

pytestmark = pytest.mark.skipif(
    not scan_reader.available(), reason="OCR is not installed"
)

# filename -> (what is actually written on it, whether OCR reads it correctly)
REAL = {
    "bluedart_fr262702347_newindia.pdf": ("16446491036", True),
    "bluedart_lp262700373_eximseatings.pdf": ("16446491176", True),
    "bluedart_mu262700344_allianceele.pdf": ("16446491051", False),
    "bluedart_fr262702399_newindia.pdf": ("16446491180", False),
    "courier_material_studio.pdf": ("16446491040", False),
}


def _read(sample, filename):
    return invoice_parser.parse_invoice(
        sample(filename), ocr=scan_reader.read_pages,
        read_top=scan_reader.read_top_strip,
    )


@pytest.mark.parametrize("filename", sorted(REAL))
def test_no_docket_names_blue_dart_only_on_its_own_number(sample, filename):
    """No docket is usually Blue Dart — but a new courier's docket that is not
    recognised looks the same, so no docket alone never names the courier.
    A number in Blue Dart's own series written on the invoice does (5 Nov
    2026: 82 of 408 dispatches were Blue Dart picked by hand); the number
    itself is still only offered, for somebody to confirm."""
    _actual, trusted = REAL[filename]
    parsed = _read(sample, filename)
    assert parsed["lr_is_handwritten"] is True and parsed["lr_number"] == ""
    if trusted:
        assert parsed["courier_name"] == "Blue Dart"
        assert any("a Blue Dart waybill number" in n and "Check the number" in n for n in parsed["notes"])
        assert not any("choose the courier" in n for n in parsed["notes"])
    else:
        assert parsed["courier_name"] == ""
        assert any("choose the courier" in n for n in parsed["notes"])


@pytest.mark.parametrize("filename", sorted(REAL))
def test_the_reading_is_never_used_as_the_lr_number(sample, filename):
    """It is offered for correction, never taken. Three of these five real
    invoices come back wrong, and a wrong tracking number in a customer's mail
    is worse than a blank one."""
    parsed = _read(sample, filename)
    assert parsed["lr_number"] == ""
    assert parsed["lr_guess"]


@pytest.mark.parametrize("filename", sorted(REAL))
def test_the_series_check_knows_which_readings_to_trust(sample, filename):
    """The recogniser is confident either way — 0.83 on a number that is
    unrecognisable, 0.81 on one that is exact — so its own score is worthless
    here. What separates them is whether the digits look like a waybill number
    off this account's book.

    On these five: no good reading is doubted and no bad one is trusted.
    """
    actual, should_be_trusted = REAL[filename]
    parsed = _read(sample, filename)

    assert parsed["lr_guess_trusted"] is should_be_trusted
    if should_be_trusted:
        assert parsed["lr_guess"] == actual
    else:
        assert parsed["lr_guess"] != actual


def test_the_series_check_itself():
    runs = [{"digits": "16446491036", "confidence": 0.94}]
    assert couriers.pick_handwritten_lr(runs) == ("16446491036", True)

    # Off the series, or the wrong length: still offered, flagged as doubtful.
    for bad in ("16446441051", "164116491010"):
        digits, trusted = couriers.pick_handwritten_lr([{"digits": bad, "confidence": 0.9}])
        assert digits == bad and trusted is False

    # A leading zero is an STD code, not a waybill, and is not offered at all.
    # The branch telephone number is printed across the top of every invoice in
    # the same large digits as the handwritten LR and reads far more cleanly
    # than handwriting does, so it wins whenever the handwriting is faint.
    for phone in ("08116494191", "08035004859", "08042929292"):
        assert couriers.pick_handwritten_lr(
            [{"digits": phone, "confidence": 0.9}]) == ("", False)

    assert couriers.pick_handwritten_lr([]) == ("", False)


# --- what Blue Dart does not need -------------------------------------------

def test_blue_dart_is_not_charged_or_counted(store, sample):
    """No courier charge and no carton count: neither is billed or quoted for
    them, so neither holds the row back."""
    path = sample("bluedart_fr262702347_newindia.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    db.update_dispatch(store, dispatch_id, courier_name="Blue Dart",
                       lr_number="16446491036", invoice_date="17/08/2026",
                       dispatch_date="17/08/2026")
    holds = __import__("json").loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])

    assert not any("number of boxes" in h for h in holds)
    assert not any("courier rate table" in h for h in holds)
    assert not any("consignment weight" in h for h in holds)


# --- the wording ------------------------------------------------------------

def test_blue_dart_gets_no_freight_row():
    """One wording now serves every courier (Acme_Dispatch_Invoice.docx); what
    sets Blue Dart apart is that no freight is worked out for them, so the
    freight row drops out of their mail while it stays in PK Travels'."""
    theirs = mailtext.render(db.BLUE_DART_BODY, _values(freight_rs=""))
    others = mailtext.render(db.BLUE_DART_BODY, _values(courier_mail_name="PK Travels",
                                                        freight_rs="Rs. 700/-"))
    assert "Freight Charges" not in theirs
    assert "Freight Charges (To Be Paid To Logistics Partner)\nRs. 700/-" in others
    assert "Total Cartons" in theirs


def test_the_lr_date_is_the_invoice_date_in_dots():
    assert fmt.date_dots("2026-08-18") == "18.08.2026"


def test_no_placeholder_is_left_unfilled_in_the_blue_dart_wording():
    assert mailtext.unknown_placeholders(db.BLUE_DART_BODY) == []
    assert mailtext.unknown_placeholders(db.BLUE_DART_SUBJECT) == []


# ---------------------------------------------------------------------------
# The house wording
# ---------------------------------------------------------------------------

def _values(**over):
    base = {
        "salutation": "Sir or Madam", "summary_item_count": "2 Nos Remote",
        "dispatch_location": "Bangalore", "lr_number": "16446491176",
        "lr_date": "20.08.2026", "invoice_no": "LP262700373",
        "itemized_breakdown": "1 No Feather Remote\n1 No Maple Remote",
        "total_packages": "1 Package", "courier_name": "Blue Dart",
        "courier_ref": "Blue Dart", "courier_mail_name": "Blue Dart",
        "courier_freight_name": "Blue Dart", "signature": "Vinay Sarode",
        # The Word-template layout.
        "partner_name": "Sir or Madam", "item_lines": "1 No Feather Remote\n1 No Maple Remote",
        "cartons_count": "1", "lr_no_date": "16446491176/20-08-2026",
        "freight_rs": "", "repair_note": "",
    }
    base.update(over)
    return base


def test_the_subject_is_the_house_format():
    assert mailtext.render(db.BLUE_DART_SUBJECT, _values()) == "Acme Dispatch Information"


def test_the_body_is_the_house_format():
    body = mailtext.render(db.BLUE_DART_BODY, _values())
    assert body.startswith("Dear Sir / Madam,")
    assert "dispatched from Bangalore. Details are as follows." in body
    assert "Total Items\n1 No Feather Remote\n1 No Maple Remote" in body
    assert "Logistics Partner\nBlue Dart" in body
    assert "LR No./ Date\n16446491176/20-08-2026" in body


def test_a_company_is_addressed_neutrally():
    """Which is most of the time, because the customer is a company."""
    assert mailtext.salutation(None) == "Sir or Madam"


def test_a_contact_is_addressed_by_title_and_first_name():
    customer = {"contact_name": "Ravi Kumar", "contact_title": "Mr."}
    assert mailtext.salutation(customer) == "Mr. Ravi"


def test_a_title_is_never_worked_out_from_a_name():
    """A name does not say whether somebody is Mr or Ms, and a mail that
    guesses wrong has insulted the reader in its first two words. With a name
    but no title, the name stands on its own."""
    assert mailtext.salutation({"contact_name": "Ravi Kumar",
                                "contact_title": ""}) == "Ravi Kumar"
    assert mailtext.salutation({"contact_name": "Priya Sharma",
                                "contact_title": ""}) == "Priya Sharma"


def test_the_breakdown_is_one_line_per_item_and_counts_correctly():
    items = [{"item_name": "Feather Remote", "quantity": 1, "category": "remote"},
             {"item_name": "Micron White Rods", "quantity": 2, "category": "rod"}]
    assert mailtext.itemized_breakdown(items) == (
        "1 No Feather Remote\n2 Nos Micron White Rods")


@pytest.mark.skip(reason="open question put to the office on 25 Sep 2026: what Total "
                  "Cartons says for a Blue Dart dispatch nobody has counted — 1 Package, "
                  "hold until counted, or leave the row out. Until then an estimate "
                  "(the item quantities added up) is what appears.")
def test_packages_default_to_one():
    body = mailtext.render(db.BLUE_DART_BODY, _values(cartons_count=""))
    assert "Total Cartons\n1 Package" in body


def test_the_branch_comes_from_the_suppliers_gstin():
    """29 is Karnataka and so Bangalore; 27 is Maharashtra and so Mumbai."""
    settings = dict(db.DEFAULT_SETTINGS)
    assert db.dispatch_location(settings, "29ABCDE0005F1Z5") == "Bangalore"
    assert db.dispatch_location(settings, "29ABCDE0006F1Z5") == "Mumbai"
    assert db.dispatch_location(settings, "") == "Bangalore"


def test_the_suppliers_gstin_is_read_not_the_customers(sample):
    """The customer's is labelled GSTIN/PAN and is further down the page.
    Matching it would give the branch as wherever the customer is."""
    parsed = invoice_parser.parse_invoice(sample("acme-exports_bi_series.pdf"))
    assert parsed["supplier_gstin"].startswith("29")
