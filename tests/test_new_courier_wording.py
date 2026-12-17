"""A carrier nobody has set wording up for still writes the house mail.

`template_for` falls back to the plain `mail_body` when a courier has no
wording of its own, and new couriers arrive constantly — Chittoor Transport and
Kallada Logistics both turned up in one day's post. That fallback was the old
generic wording, which cost twice over:

  * the customer got a mail in a format this office does not use, and
  * the row is read back out of the mail by the labels the *house* wording
    uses, so nothing typed into one of those mails ever reached the row.

The second is the quiet one. Nothing failed; the edit was simply dropped.
"""

import db
import email_parser
import mailtext


def test_an_unknown_courier_gets_the_house_wording(store):
    settings = db.get_settings(store)
    body = db.template_for(settings, "mail_body", "CHITTOOR TRANSPORT")

    assert "LR No./ Date" in body
    assert "Total Cartons" in body
    assert "Freight Charges (To Be Paid To Logistics Partner)" in body
    assert "Consignment details" not in body       # the old generic wording


def test_every_courier_shares_the_offices_template(store):
    """One Word template for all; Blue Dart differs only in having no freight
    worked out, which drops its freight row when the mail is rendered."""
    settings = db.get_settings(store)
    assert "LR No./ Date" in db.template_for(settings, "mail_body", "Blue Dart")
    assert (db.template_for(settings, "mail_body", "Blue Dart")
            == db.template_for(settings, "mail_body", "SM Express Logistics"))


def test_the_mail_an_unknown_courier_writes_can_be_read_back(store):
    """The round trip: render the fallback wording, then parse it. If the two
    ever drift apart, editing the mail stops updating the row and says nothing
    about it."""
    dispatch = {
        "customer_name": "ARA INTERIORS", "invoice_no": "SN 262700297",
        "invoice_date": "2026-09-16", "dispatch_date": "2026-09-16",
        "courier_name": "CHITTOOR TRANSPORT", "lr_number": "NTPT/287569",
        "box_count": 2, "weight_kg": "24", "invoice_total": "44000.00",
        "courier_charge": "670.24", "freight_amount": "670.24",
        "fan_count": 3, "spare_counts": "",
        "dispatch_location": "Bangalore", "customer_id": None,
    }
    settings = db.get_settings(store)
    values = mailtext.values_for(dispatch, [], None,
                                 signature=settings.get("mail_signature", ""))
    body = mailtext.render(
        db.template_for(settings, "mail_body", "CHITTOOR TRANSPORT"), values)

    read = email_parser.parse(body)["usable"]
    assert read.get("lr_number") == "NTPT/287569"
    assert read.get("box_count") == "2"
    assert read.get("dispatch_date")


def test_wording_somebody_edited_is_never_replaced(store):
    """The marker is what tells our wording from theirs."""
    db.set_setting(store, "mail_body", "Dear {{ salutation }}, my own words.")
    db._migrate_courier_templates(store)
    assert db.get_settings(store)["mail_body"] == "Dear {{ salutation }}, my own words."
