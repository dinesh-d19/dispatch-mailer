"""Carriers this app has never seen.

New couriers arrive constantly — VRL Logistics and Ideal Express Cargo turned
up in a single day's post. A list of each carrier's vocabulary is out of date
the day it is written, so the app cannot depend on one:

  * a page is a courier's document by *elimination* — it is not the invoice
  * the carrier's name is read off its own letterhead
  * naming one once teaches it, and the next docket is recognised

None of that requires a code change, which is the point.
"""

import pytest

import couriers
import db
import invoice_parser
import scan_reader

pytestmark = pytest.mark.skipif(
    not scan_reader.available(), reason="OCR is not installed"
)


def test_an_unknown_carriers_docket_is_recognised_as_one(sample):
    """Ideal Express Cargo's receipt says "Parcel/Luggage Receipt", "Received
    From", "Delivery to" — not one word this app was looking for. It came
    through as Blue Dart with no waybill number."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_new_hilight_lighting.pdf"), ocr=scan_reader.read_pages,
        read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom)

    assert parsed["courier_name"] != "Blue Dart"
    assert parsed["extraction_path"] == "courier_docket"


def test_the_carriers_name_is_read_off_its_letterhead(sample):
    # IDEAL EXPRESS CARGO was the other example here; it is built in now
    # (5 Dec 2026) — see test_once_unknown_carriers_are_now_read_outright.
    for filename, expected in (("courier_new_rajdev.pdf", "VRL LOGISTICS"),):
        parsed = invoice_parser.parse_invoice(
            sample(filename), ocr=scan_reader.read_pages,
            read_zoom=scan_reader.read_zoom)
        assert parsed["courier_guess"] == expected
        # Offered, never assumed: a name off a letterhead is a suggestion.
        assert parsed["courier_name"] == ""


def test_the_row_says_what_the_docket_looks_like(store, sample):
    path = sample("courier_new_rajdev.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(
        path, ocr=scan_reader.read_pages, read_zoom=scan_reader.read_zoom), path)
    holds = __import__("json").loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])
    assert any("looks like VRL LOGISTICS" in h for h in holds)


def test_naming_a_carrier_once_teaches_it(store):
    """The whole point: no code change for the next one."""
    couriers.LEARNED.clear()
    db.learn_courier(store, "SRE CARGO CARRIERS")

    assert db.learned_couriers(store) == ["SRE CARGO CARRIERS"]
    got = couriers.identify("ForSRE CARGOCARRIERS\nParcel Receipt\n")
    assert got and got["name"] == "SRE CARGO CARRIERS"
    couriers.LEARNED.clear()


def test_a_learned_name_never_displaces_a_built_in(store):
    couriers.LEARNED.clear()
    db.learn_courier(store, "Delhivery")          # already known
    assert db.learned_couriers(store) == []
    couriers.LEARNED.clear()


# --- the rules on their own --------------------------------------------------

def test_an_invoice_page_is_never_taken_for_a_docket(sample):
    import pdfplumber
    with pdfplumber.open(sample("acme-exports_sample.pdf")) as pdf:
        text = pdf.pages[0].extract_text() or ""
    assert couriers.looks_like_an_invoice(text) is True
    assert couriers.looks_like_a_courier_page(text) is False


def test_a_blank_page_is_not_a_docket():
    """Or every smudge in a scan becomes a carrier's paperwork."""
    assert couriers.looks_like_a_courier_page("") is False
    assert couriers.looks_like_a_courier_page("  .  ") is False


def test_a_document_title_is_not_a_company_name():
    """"PARCEL/LUGGAGE RECEIPT" contains a carrier word and is a title."""
    assert couriers.discover_name("PARCEL/LUGGAGE RECEIPT\n") == ""
    assert couriers.discover_name("EXPRESS SERVICE, DOMESTIC & CARGO\n") == ""


def test_the_name_ends_at_the_carrier_word():
    """"VRL LOGISTICS LTD FSSLIC.No.:1001..." is VRL Logistics, and the licence
    number that follows is not part of it."""
    assert couriers.discover_name(
        "VRL LOGISTICS LTD FSSLIC.No.:10013043000644CIN:L60210KA1983") == "VRL LOGISTICS"
    assert couriers.discover_name("ForIDEAL EXPRESSCARGO") == "IDEAL EXPRESS CARGO"


def test_a_sentence_mentioning_transport_is_not_a_letterhead():
    assert couriers.discover_name(
        "goods will be sent by transport at the buyer's own risk") == ""


# --- a docket that is present but unreadable ---------------------------------
#
# Blue Dart is identified by the *absence* of a docket, so "no docket I could
# read" must never be allowed to pass for "no docket". Kallada Logistics and
# Chittoor Transport both arrived in one day's post, each stapled behind a GST
# e-way bill, and both went out as Blue Dart.

def test_an_unreadable_docket_is_not_mistaken_for_blue_dart(sample):
    for filename in ("courier_new_ara_interiors.pdf", "courier_new_katson.pdf"):
        parsed = invoice_parser.parse_invoice(
            sample(filename), ocr=scan_reader.read_pages,
            read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom)
        assert parsed["courier_name"] != "Blue Dart"
        assert parsed["extraction_path"] == "courier_docket"
        assert parsed["lr_is_handwritten"] is False


def test_once_unknown_carriers_are_now_read_outright(sample):
    """KALLADA LOGISTICS and IDEAL EXPRESS CARGO were offered as guesses off
    the letterhead; they are built in now (5 Dec 2026), LR and all."""
    for filename, courier, lr in (
            ("courier_new_katson.pdf", "KALLADA LOGISTICS", "KLPM001/501868"),
            ("courier_new_hilight_lighting.pdf", "IDEAL EXPRESS CARGO", "14279")):
        parsed = invoice_parser.parse_invoice(
            sample(filename), ocr=scan_reader.read_pages,
            read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom)
        assert (parsed["courier_name"], parsed["lr_number"]) == (courier, lr)
        # Kallada's branch phone, 41680006, was offered as the LR before.
        assert parsed["lr_guess"] == ""


def test_the_new_carriers_are_named_from_their_paperwork(sample):
    for filename, expected in (("courier_new_ara_interiors.pdf", "CHITTOOR TRANSPORT"),):
        parsed = invoice_parser.parse_invoice(
            sample(filename), ocr=scan_reader.read_pages,
            read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom)
        assert parsed["courier_guess"] == expected
        assert parsed["courier_name"] == ""


def test_our_own_phone_number_is_never_offered_as_a_waybill(sample):
    """The branch landline is printed across the top of every invoice in the
    same large digits as a handwritten LR, and it reads far more cleanly than
    handwriting — so it wins whenever the handwriting is faint. 08042929292
    reached an LR field once already."""
    parsed = invoice_parser.parse_invoice(
        sample("courier_new_ara_interiors.pdf"), ocr=scan_reader.read_pages,
        read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom)
    assert parsed["lr_guess"] == ""


def test_a_waybill_number_never_starts_with_a_std_code():
    assert couriers.pick_handwritten_lr([{"digits": "08035004859"}]) == ("", False)
    assert couriers.pick_handwritten_lr([{"digits": "08042929292"}]) == ("", False)
    assert couriers.pick_handwritten_lr(
        [{"digits": "16446491176"}]) == ("16446491176", True)


# --- the e-way bill's transporter line ---------------------------------------

def test_the_gstin_is_not_part_of_the_carriers_name():
    """An e-way bill runs the two together: "29ABCDE0002F1Z5-CHITTOORTRANSPORT"."""
    assert couriers.discover_name(
        "Transporter 29ABCDE0002F1Z5-CHITTOORTRANSPORT") == "CHITTOOR TRANSPORT"
    assert couriers.discover_name(
        "Transporter 29ABCDE0003F1Z5-KALLADALOGISTICS") == "KALLADA LOGISTICS"
    assert couriers.discover_name("ZC-KALLADA LOGISTICS") == "KALLADA LOGISTICS"


def test_an_eway_bills_field_label_is_not_part_of_the_name():
    assert "TRANSPORTER" not in couriers.discover_name(
        "Transporter 29ABCDE0002F1Z5-CHITTOORTRANSPORT").upper().split()


# --- a bundle with no invoice in it ------------------------------------------

def test_a_docket_on_its_own_says_the_invoice_is_missing(sample):
    """Sumangali's bundle was one page: the SM Express consignment note, with
    nothing stapled behind it. Saying the scan came out badly sends the
    operator back to redo a scan that was never wrong."""
    parsed = invoice_parser.parse_invoice(
        sample("docket_only_sumangali.pdf"), ocr=scan_reader.read_pages,
        read_zoom=scan_reader.read_zoom)

    assert parsed["courier_name"] == "SM Express Logistics"
    assert parsed["lr_number"] == "71830272"
    assert any("no invoice in this file" in n for n in parsed["notes"])
    assert not any("could not be read" in n for n in parsed["notes"])
