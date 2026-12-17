"""11 Dec 2026: four bundles from 10 Dec, each read wrong in its own way.

None of these came from the 9 Dec changes — the code before them read all
four the same way or worse. Each is a scan the parser had not met before:

  * VEDATHMA PROPERTIES (LP 262700670/671): the e-way bill page was scanned
    with its left edge cut off, was not recognised as an e-way bill, and its
    number — printed twice on it — went out as the Delhivery LR. Its LP-series
    item table prints each quantity half-way down a five-line name, and the
    rows were cut in the wrong places.
  * BERKSHIRE AND TEA (FR 262703842): the Name label was read onto the line
    below, so the customer came out as the Ship To address; the invoice date
    was read above its label.
  * SHIVAAY LUXURY LIVING (NB 262700277): the same customer-name failure, and
    a "20" off the LR printed down the SM slip's edge went out as 20 kg.
"""

import pytest

import couriers
import invoice_parser
import scan_reader
import sm_express_parser as sm


# --- the e-way bill is never the courier's document ------------------------------------

CROPPED_EWAY = ("Part-A Slip\nnique No. 102640780819\nnteredDate 10/12/202604:46PM\n"
                "alidFrom: NotValidforMovementasPartBisnotentered[980Kms]\n"
                "aceofDispatch BengaluruUrban,KARNATAKA-560029\n"
                "ransporter 29ABCDE0008F1Z5&DELHIVERYLIMITED")


def test_an_eway_bill_with_its_edge_cut_off_is_still_an_eway_bill():
    assert couriers.is_eway_bill(CROPPED_EWAY)


def test_the_eway_number_is_never_the_lr():
    result = {"lr_number": "102640780819", "notes": []}
    invoice_parser._not_the_eway_number(result, [{"text": CROPPED_EWAY}])
    assert result["lr_number"] == ""


def test_delhiverys_own_ewbn_is_never_the_lr():
    result = {"lr_number": "102640780819", "notes": []}
    invoice_parser._not_the_eway_number(
        result, [{"text": "INVOICE NO.: LP262700670 EWBN : 102640780819"}])
    assert result["lr_number"] == ""


def test_a_twelve_digit_run_is_never_the_delhivery_awb():
    import waybill_parser
    # The e-way bill page: its number twice, the invoice number once.
    assert waybill_parser._awb("Unique No. 102640780819\n102640780819\nDocument No. LP262700670") == ""
    assert waybill_parser._awb("324298333\nSHIPMENT 324298333 EWBN : 102640780819") == "324298333"


def test_the_invoice_number_printed_twice_is_never_the_awb():
    import waybill_parser
    # Even printed ahead of the AWB, which is what used to decide the tie.
    text = ("SHIPPER'S REFERENCE NO.: 262700670\nINVOICE NO.: LP262700670\n"
            "324298333\nSHIPMENT PICKED FROM 324298333")
    assert waybill_parser._awb(text) == "324298333"


# --- an address is not a customer's name -----------------------------------------------

@pytest.mark.parametrize("text, name", [
    ("Ship To:\nBill To: :M/S Berkshire and Tea\nBerkshire and Tea Name\n"
     "Name M/S :KhatlaB-47,LalmalsawmaMemorial\nDawrpuii Kanteenkual, Address\nGSTIN/PAN:",
     "Berkshire and Tea"),
    ("Ship To:\nBill To: :M/SSHIVAAYLUXURYLIVINGLLP\n:M/S SHIVAAYLUXURYLIVINGLLP Name\n"
     "AddreSS:PL151,OPP.SAMAYPARTYPLOT,NRPRATHNAVIHAR Name AddreSS:PL151\nGSTIN/PAN:",
     "SHIVAAYLUXURYLIVINGLLP"),
])
def test_a_name_read_as_the_address_falls_back_to_the_bill_to_name(text, name):
    result = {"notes": []}
    invoice_parser._parse_customer(text, result)
    assert result["customer_name"] == name


def test_an_address_with_no_name_to_fall_back_on_is_left_blank():
    result = {"notes": []}
    invoice_parser._parse_customer(
        "Bill To:\nName :KhatlaB-47,LalmalsawmaMemorial\nGSTIN/PAN:", result)
    assert result["customer_name"] == ""
    assert any("pick the customer" in n for n in result["notes"])


@pytest.mark.parametrize("name", ["SHREE TRADERS", "M K ENTERPRISES", "3M INDIA"])
def test_an_ordinary_name_is_not_taken_for_an_address(name):
    assert not invoice_parser._looks_like_an_address(name)


# --- the invoice date ------------------------------------------------------------------

def test_the_invoice_date_read_above_its_label():
    text = ("Invoice No: FR262703842\nIRN: 10-12-2026\nInvoice Date:\n"
            "Ack.No: 112634032298218 Ack.Date: 2026-12-1017:33:00\nBill To: :M/S Berkshire")
    result = {"notes": ["could not find invoice date"]}
    invoice_parser._invoice_date_beside_label(text, result)
    assert result["invoice_date"] == "10-12-2026"
    assert result["notes"] == []


def test_two_dates_in_the_head_are_not_guessed_between():
    text = "IRN: 10-12-2026\nInvoice Date:\nDue: 20-12-2026\nBill To:"
    result = {"notes": []}
    invoice_parser._invoice_date_beside_label(text, result)
    assert "invoice_date" not in result


# --- the SM slip's weight comes from its own cell --------------------------------------

def _word(text, x0, top, width=60, height=25):
    return {"text": text, "x0": x0, "x1": x0 + width, "top": top, "bottom": top + height}


def test_a_figure_far_past_the_weight_heading_is_not_the_weight():
    words = [_word("NoofPcs", 600, 100, width=70), _word("GROSSWt", 780, 100),
             _word("VOL.Wt", 860, 100), _word("Chargeable Wt.", 943, 100, width=110),
             _word("20", 1317, 110, width=30)]
    page = {"words": words, "text": "", "width": 1654.0, "height": 2339.0}
    assert "weight_kg" not in couriers.read_positional(page, "SM Express Logistics")
    assert sm._circled_figures(words) == ("", "")


def test_a_figure_under_the_weight_heading_is_still_the_weight():
    words = [_word("NoofPcs", 600, 100, width=70), _word("GROSSWt", 780, 100),
             _word("VOL.Wt", 860, 100), _word("Chargeable Wt.", 943, 100, width=110),
             _word("135", 1060, 130, width=40)]
    page = {"words": words, "text": "", "width": 1654.0, "height": 2339.0}
    assert couriers.read_positional(page, "SM Express Logistics")["weight_kg"] == "135"


# --- the four bundles, end to end ------------------------------------------------------

BUNDLES = {
    "dec11_fr_berkshire.pdf": {
        "customer": "BERKSHIREANDTEA", "date": "10-12-2026", "lr": "324296031",
        "items": [("CHERRY", 1), ("PHOENIX", 1), ("CLIFF", 2)]},
    "dec11_lp_vedathma_670.pdf": {
        "customer": "VEDATHMAPROPERTIESPVTLTD", "date": "10-12-2026", "lr": "324298333",
        "items": [("GRANDMASTER60INCH", 22), ("CUSTOMIZATIONCHARGES", 22), ("INSTGRANDMASTER", 22)]},
    "dec11_lp_vedathma_671.pdf": {
        "customer": "VEDATHMAPROPERTIESPVTLTD", "date": "10-12-2026", "lr": "324298736",
        "items": [("FANROD", 1010), ("CUSTOMIZATIONCHARGES", 1010)]},
    # Tuesday's GIANIS RETAIL had the same cut-off e-way bill page; its LR was
    # corrected by hand before the mail went.
    "dec9_fr_gianis.pdf": {
        "customer": "GIANISRETAIL", "date": None, "lr": "324172246", "items": [("ATOM", 4)]},
    "dec11_nb_shivaay.pdf": {
        "customer": "SHIVAAYLUXURYLIVINGLLP", "date": "10-12-2026", "lr": "20840420",
        "weight": ("", "1"), "items": [("REMOTE2", 1), ("REMOTELCD", 1), ("REMOTERAZOR", 1)]},
}


@pytest.mark.skipif(not scan_reader.available(), reason="OCR is not installed")
@pytest.mark.parametrize("filename", sorted(BUNDLES))
def test_the_bundles_are_read(sample, filename):
    want = BUNDLES[filename]
    parsed = invoice_parser.parse_invoice(
        sample(filename), ocr=scan_reader.read_pages, read_top=scan_reader.read_top_strip,
        read_zoom=scan_reader.read_zoom, read_figure=scan_reader.read_figure)
    scan_reader.forget()
    assert parsed["customer_name"].replace(" ", "").upper() == want["customer"]
    if want["date"]:
        assert parsed["invoice_date"] == want["date"]
    assert parsed["lr_number"] == want["lr"]
    if "weight" in want:
        assert parsed["weight_kg"] in want["weight"]
    got = [(i["item_name"].replace(" ", "").upper(), int(i["quantity"])) for i in parsed["items"]]
    assert len(got) == len(want["items"])
    for (name, qty), (word, wanted) in zip(got, want["items"]):
        assert word in name and qty == wanted
