"""The LR off five carriers' slips that used to be typed by hand (5 Dec 2026).

Before this, 3 of these 8 bundles came out with the right LR (all PK Travels).
The answers below are what the office checked and sent for each one.
"""

import pytest

import couriers
import invoice_parser
import scan_reader

BUNDLES = {
    # file: courier, LR, cartons (None: handwritten, so estimated), slip date
    "dec_pk_premio_736.pdf": ("PK Travels", "749/224051", "2", "28-11-2026"),
    "dec_pk_premio_752.pdf": ("PK Travels", "749/224214", "1", "01-12-2026"),
    "dec_pk_premio_755.pdf": ("PK Travels", "749/224213", "1", "01-12-2026"),
    "dec_kallada_katson_748.pdf": ("KALLADA LOGISTICS", "MDW/260048", "1", "01/12/2026"),
    "dec_kallada_katson_769.pdf": ("KALLADA LOGISTICS", "MDW/260088", "2", "03/12/2026"),
    "dec_mahalingesh_mangaldeep.pdf": ("MAHALINGESH ROADLINES", "TRM/57454", "5", "02-12-2026"),
    "dec_mss_tileworld.pdf": ("M.S.S Transport", "8948176", "1", "30-11-2026"),
    "dec_ideal_hilight.pdf": ("IDEAL EXPRESS CARGO", "57697", None, ""),
}


@pytest.mark.parametrize("filename", sorted(BUNDLES))
def test_the_slip_gives_courier_lr_cartons_and_date(sample, filename):
    courier, lr, boxes, date = BUNDLES[filename]
    parsed = invoice_parser.parse_invoice(
        sample(filename), ocr=scan_reader.read_pages,
        read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom)
    assert parsed["courier_name"] == courier
    assert parsed["lr_number"] == lr
    assert parsed["lr_guess"] == ""
    assert parsed["dispatch_date_from_waybill"] == date
    if boxes:
        assert parsed["box_count"] == boxes
        assert parsed["box_count_estimated"] is False
    else:
        assert parsed["box_count_estimated"]


# --- the same rules on the OCR text alone: no samples needed -----------------

def _page(text):
    # One word, so the positional rules run; real scans always have words.
    return {"text": text, "words": [{"text": "x", "x0": 0, "x1": 1, "top": 0, "bottom": 1}], "index": 1}


def test_kallada_series_lr():
    read = couriers.read_page(_page(
        "MadiwalaKallada VyttilaGodown GSTNo:\n"
        "kalladatravelsMadiwala,hosurkalladalogistics,nhbye-pass\n"
        "LRNo MDW/260048 From Bangalore To Ernakulam\nDate 01/12/2026\n"))
    assert (read["courier_name"], read["lr_number"]) == ("KALLADA LOGISTICS", "MDW/260048")
    assert read["dispatch_date"] == "01/12/2026"


def test_kallada_kalassipalayam_series_carries_a_number():
    read = couriers.read_page(_page(
        "slnbuilding,cstreet,fortkalassipalayam, kalladalogistics,nbye-pass\n"
        "LOGISTIOS 41680006,9000000002,9000000003 560004\nLRNo KLPM001/501868 ABCDE0001F\n"))
    assert read["lr_number"] == "KLPM001/501868"
    assert read["lr_guess"] == ""


def test_mahalingesh_lr_not_the_eway_number():
    read = couriers.read_page(_page(
        "MAHALINGESH ROADLINES Bangalore Booking Off.\n"
        "Email ID:mahalingeshroadlines@gmail.com\n"
        "Date:02-12-2026 Vehicle No:-- LRNo:TRM/57454\n"
        "5 VALUE:60996 INV:3759\nEwaybillNo:192632376342\n"))
    assert (read["courier_name"], read["lr_number"]) == ("MAHALINGESH ROADLINES", "TRM/57454")
    assert read["box_count"] == "5"


def test_mss_gc_number_is_on_the_line_below_its_label():
    read = couriers.read_page(_page(
        "M.S.s Transport\nPH:9000000004\nCUSTOMER COPY\nBooking date G.C.No.\n"
        "30-11-2026 8948176\n18:14\nItems CBOX(1）BILL\nTRACKYOURPARCEL\nwww.metturtransports.com\n"))
    assert (read["courier_name"], read["lr_number"]) == ("M.S.S Transport", "8948176")
    assert (read["box_count"], read["dispatch_date"]) == ("1", "30-11-2026")


def test_ideal_receipt_number():
    read = couriers.read_page(_page(
        "PARCEL/LUGGAGERECEIPT\nexpress cargo\nGSTIN:29ABCDE0004F1Z5\nNo. 57697 Date\n"
        "ReceivedFrom:\nNo.ofPieces\nRulesRead&Accepted For IDEALEXPRESSCARGO\n"
        "No. Compensation /Misplacement / Loss or Damage\n"))
    assert (read["courier_name"], read["lr_number"]) == ("IDEAL EXPRESS CARGO", "57697")


def test_pk_travels_box_of():
    read = couriers.read_page(_page(
        "P K Travels\nEmail:pkspeedparcel@gmail.com\nDate:28-11-2026 LRNo:749/224051\n"
        "Qty Description INV:\n2 Boxof Value:0\n"))
    assert (read["lr_number"], read["box_count"]) == ("749/224051", "2")


def test_an_unknown_carrier_with_a_series_lr():
    """A carrier nobody has taught the app still gives up a labelled LR."""
    assert couriers.read_labelled_lr("LR No: ABC/123456 From Bangalore") == "ABC/123456"
    assert couriers.read_labelled_lr("L.R No. 749/224051") == "749/224051"
    assert couriers.read_labelled_lr("LRNo KLPM001/501868 ABCDE0001F") == "KLPM001/501868"
    assert couriers.read_labelled_lr("HRD364362185") == ""


def test_a_footer_is_not_a_company():
    assert couriers.discover_name("TRACKYOUR PARCEL\nwww.example.com") == ""


def test_the_eway_number_is_never_offered_as_the_lr():
    result = invoice_parser.blank_result()
    result["lr_guess"] = "192632376342"
    invoice_parser._not_the_eway_number(result, [_page("E-Way Bill No: 192632376342\nGenerated By")])
    assert result["lr_guess"] == ""
    assert "e-way bill number" in result["notes"][-1]
