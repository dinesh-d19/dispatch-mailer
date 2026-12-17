"""The pieces around the Word-template mail that are not the wording itself."""

import os

import db
import email_parser
import mailer
import names


# --- names ---------------------------------------------------------------------

def test_item_names_get_their_spaces_back():
    for raw, spaced in [("REMOTEPROPELLERDCMOTOR", "REMOTE PROPELLER DC MOTOR"),
                        ("REMOTELCD2+2.5UF", "REMOTE LCD 2+2.5UF"),
                        ("PHOENIX52WALNUT", "PHOENIX 52 WALNUT"),
                        ("RACE(AC)MATTEWHITE", "RACE (AC) MATTE WHITE"),
                        ("HUGGER52-MUDBROWN", "HUGGER 52 - MUD BROWN")]:
        assert names.respace_item(raw) == spaced


def test_a_new_model_name_is_kept_whole():
    """Not chopped into pieces that happen to be words."""
    assert names.respace_item("MOTORZEPHYRA") == "MOTOR ZEPHYRA"
    assert names.respace_item("MICAH") == "MICAH"


def test_a_learned_model_is_split_on_next_time():
    assert names.respace_item("REMOTEZEPHYRA") == "REMOTE ZEPHYRA"   # already fine
    assert names.respace_item("ZEPHYRAREMOTE", learned=["ZEPHYRA"]) == "ZEPHYRA REMOTE"


def test_a_company_word_for_furnishings():
    assert names.respace("SHUBHHOMEFURNISHINGS") == "SHUBH HOME FURNISHINGS"


def test_a_suppliers_glued_name_is_not_learned(store):
    """MOTORLOGAN on a text invoice is a typo, not a word; learning it would stop
    that split being made ever again."""
    added = db.learn_item_words(store, ["MOTORLOGAN", "ZEPHYRA DELUXE"])
    assert "MOTORLOGAN" not in added
    assert {"ZEPHYRA", "DELUXE"} <= set(added)


# --- the mail read back into the row ---------------------------------------------

def test_the_table_layout_is_read_back_into_the_row():
    body = ("Dear M/S X,\n\nTotal Cartons\n6\n\nCourier\nSM Express Logistics\n\n"
            "LR No./ Date\n71644940/13-08-2026\n\n"
            "Freight Charges To Be Courier Partner\nRs. 1542.54/-\n\nRegards,\nVinay Sarode\n")
    got = email_parser.parse(body)["usable"]
    assert got == {"courier_name": "SM Express Logistics", "lr_number": "71644940",
                   "dispatch_date": "2026-08-13", "box_count": "6",
                   "freight_amount": "1542.54"}


def test_an_lr_number_with_a_slash_survives_the_read_back():
    body = "Courier\nProfessional\n\nLR No./ Date\nNTPT/287569/16-09-2026\n"
    got = email_parser.parse(body)["fields"]
    assert got["lr_number"] == "NTPT/287569"
    assert got["courier_name"] == "The Professional Couriers"


# --- the outbox -------------------------------------------------------------------

def test_the_outbox_keeps_the_mail_and_the_table_side_by_side(store, tmp_path):
    """The attachments loop reused `path`, so the table went next to the
    uploaded PDF and the log recorded the PDF as the outbox file."""
    pdf = tmp_path / "invoice-upload.pdf"
    pdf.write_bytes(b"%PDF")
    mail = {"to": ["x@y.com"], "cc": [], "subject": "Acme Dispatch Information",
            "body": "Dear M/S X,\n\nCourier\nSM Express Logistics\n\nRegards,\nVinay Sarode\n",
            "attachments": [{"path": str(pdf), "name": "Invoice.pdf"}], "sender": ""}
    written = mailer._write_outbox(mail, "LP262700362")

    assert os.path.dirname(written) == db.OUTBOX_DIR
    assert os.path.exists(written[:-4] + ".html")
    assert not os.path.exists(str(pdf)[:-4] + ".html")
    assert "<table" in open(written[:-4] + ".html").read()


# --- settings ---------------------------------------------------------------------

def test_professional_joins_blue_dart_without_a_freight_row(store):
    db.set_setting(store, "couriers_without_charge", "Blue Dart")
    db._migrate_freight_exemptions(store)
    assert "The Professional Couriers" in db.get_settings(store)["couriers_without_charge"]


def test_an_edited_exemption_list_is_left_alone(store):
    db.set_setting(store, "couriers_without_charge", "Blue Dart, PK Travels")
    db._migrate_freight_exemptions(store)
    assert db.get_settings(store)["couriers_without_charge"] == "Blue Dart, PK Travels"
