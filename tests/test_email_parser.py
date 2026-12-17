"""Reading dispatch details out of a notification email.

The figures that matter most — cartons, chargeable weight, dispatch date — are
the ones written by hand on a docket and the ones OCR loses. The same figures
arrive typed in a mail, where they are certain.
"""

import email_parser


SM = """Please refer to the attachment for the Invoice and the SM Express \
Lr No. 71704126 Dated 20.08.2026.

Dispatch Abstract:
Total Item      : 15 Nos Fan
Total Cartons   : 15
Dispatch per    : SM Express Lr No. 71704126 Dated 20.08.2026
Freight Charges To Be Paid SM Express : Amount : 6772/-
"""

BLUE_DART = """Please refer to the attachment for the Invoice and the Blue Dart \
Lr No. 16446491180 Dated 18.08.2026.

Total Cartons   : 3
Freight Charges To Be Paid Blue Dart : Amount : 900/-
"""

DELHIVERY = """the Delhivery Lr No. 313652791 Dated 20.08.2026.
Total Cartons   : 1
Freight Charges To Be Paid Delhivery : Amount : 1494/-
"""


def test_the_lr_line_gives_courier_number_and_date():
    got = email_parser.parse(SM)["fields"]
    assert got["courier_name"] == "SM Express Logistics"
    assert got["lr_number"] == "71704126"
    assert got["dispatch_date"] == "2026-08-20"


def test_the_courier_name_does_not_run_backwards_into_the_sentence():
    """Matched case-insensitively, the name ran back through the sentence and
    came out as "chment for the Invoice and the SM Express". The lower-case
    "and the" in front of it is what stops it."""
    assert email_parser.parse(SM)["fields"]["courier_name"] == "SM Express Logistics"


def test_cartons_and_freight_are_read():
    got = email_parser.parse(SM)["fields"]
    assert got["box_count"] == "15"
    assert got["freight_amount"] == "6772"


def test_blue_dart_takes_only_the_number_and_the_date():
    """Their mail may well quote cartons and freight. Neither is entered:
    Blue Dart are not billed per consignment here."""
    read = email_parser.parse(BLUE_DART)
    assert read["usable"] == {
        "courier_name": "Blue Dart",
        "lr_number": "16446491180",
        "dispatch_date": "2026-08-18",
    }
    assert read["ignored"] == ["box_count", "freight_amount"]
    # Still read, so it can be shown — just not entered.
    assert read["fields"]["box_count"] == "3"


def test_delhivery_freight_is_taken_exactly_as_stated():
    read = email_parser.parse(DELHIVERY)
    assert read["freight_as_stated"] is True
    assert read["usable"]["freight_amount"] == "1494"


def test_other_couriers_freight_is_checked_not_trusted():
    assert email_parser.parse(SM)["freight_as_stated"] is False


def test_the_professional_weight_is_read_where_quoted():
    body = ("the Professional Couriers Lr No. HRD364082015 Dated 18.08.2026.\n"
            "Total Cartons\n1\nChargeable Wt : 0.510 kg\n"
            "Freight Charges To Be Paid TPC : Amount : 320/-\n")
    read = email_parser.parse(body)
    assert read["fields"]["courier_name"] == "The Professional Couriers"
    assert read["fields"]["weight_kg"] == "0.510"


def test_freight_is_taken_from_the_freight_line_only():
    """"Amount" appears beside the invoice total as well, and the two are not
    the same number."""
    body = ("the Delhivery Lr No. 313652791 Dated 20.08.2026.\n"
            "Invoice total : Amount : 150450.02\n"
            "Freight Charges To Be Paid Delhivery : Amount : 1494/-\n")
    assert email_parser.parse(body)["fields"]["freight_amount"] == "1494"


def test_dates_are_read_however_they_are_written():
    for written, iso in (("18.08.2026", "2026-08-18"), ("20/8/26", "2026-08-20"),
                         ("1-9-2026", "2026-09-01")):
        body = f"the Blue Dart Lr No. 16446491180 Dated {written}."
        assert email_parser.parse(body)["fields"]["dispatch_date"] == iso


def test_a_mail_with_no_lr_line_yields_nothing_rather_than_guessing():
    read = email_parser.parse("Thanks for your order. It will ship shortly.")
    assert read["fields"]["lr_number"] == ""
    assert read["fields"]["courier_name"] == ""


def test_windows_line_endings_and_nbsp_do_not_break_it():
    body = SM.replace("\n", "\r\n").replace(" : ", " : ")
    got = email_parser.parse(body)["fields"]
    assert got["lr_number"] == "71704126"
    assert got["box_count"] == "15"


def test_freight_is_read_when_the_amount_is_on_the_next_line():
    """Written as a table — "Freight Charges To Be Paid Delhivery" then
    "Amount : 2130/-" — the figure sits on the following line, and looking only
    at the labelled line found nothing at all."""
    body = ("the Delhivery Lr No. 313652791 Dated 20.08.2026.\n"
            "Freight Charges To Be Paid Delhivery\nAmount : 2130/-\n")
    assert email_parser.parse(body)["fields"]["freight_amount"] == "2130"


def test_an_amount_far_below_the_freight_line_is_not_taken():
    """Only the next line. Anything further down belongs to something else."""
    body = "Freight Charges To Be Paid Delhivery\n\n\nAmount : 2130/-\n"
    assert email_parser._freight(body) == ""
