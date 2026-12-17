"""The send path, with a fake transport.

Nothing here reaches Microsoft. `send_batch` takes its transport as an
argument precisely so that a test can hand it a function that counts calls,
raises on demand, and never opens a socket.
"""

import json
import os
import sqlite3

import pytest

import db
import invoice_parser
import mailer
import mailtext


def _ready_dispatch(conn, sample, blank_file, name="acme-exports_bi_series.pdf"):
    path = sample(name)
    dispatch_id = db.create_dispatch(conn, invoice_parser.parse_invoice(path), path)
    dispatch = db.get_dispatch(conn, dispatch_id)
    db.save_customer(conn, dispatch["customer_id"], "customer@example.com",
                     cc_emails="accounts@example.com")
    db.set_setting(conn, "courier_rates", json.dumps({"configured": True, "method": "slabs", "gst_percent": "0", "minimum_charge": "0",
         "slabs": [{"upto_kg": "25", "rate": "400"}, {"upto_kg": "500", "rate": "700"}],
         "per_kg_above_top_slab": "12"}))
    db.set_setting(conn, "sender_mailbox", "dispatch@acme.com")
    db.update_dispatch(conn, dispatch_id, lr_number="BLR/4471", weight_kg="36.34",
                       box_count=2, courier_name="PK Travels",
                       dispatch_date="20/08/2026", lr_copy_path=blank_file("lr.pdf"))
    return dispatch_id


def _apply_freight(conn, dispatch_id):
    """As the Freight Calculator's Apply does: 82 kg at ₹20 on ₹1,07,965."""
    import app as webapp
    webapp.app.test_client().post(f"/dispatch/{dispatch_id}/freight?next=pane", data={
        "courier": "SM Express", "weight": "82", "rate": "20", "invoice": "107965"})


# --- building ---------------------------------------------------------------

def test_a_built_mail_carries_both_attachments(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mail = mailer.build(store, dispatch_id)
    assert mail["problem"] is None
    assert mail["to"] == ["customer@example.com"]
    assert mail["cc"] == ["ops@example.com", "accounts@example.com"]
    assert len(mail["attachments"]) == 2


def test_the_body_carries_every_number_the_brief_asks_for(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    body = mailer.build(store, dispatch_id)["body"]
    assert "BLR/4471" in body            # LR number
    assert "BLR/4471\n03-08-2026" in body # LR No. / Date: the number, the invoice's date below
    assert "Freight Charges" not in body # PK Travels: no freight row unless one is applied
    assert "2 Nos Fans" in body          # what was sent, by kind
    assert "Total Cartons" in body
    # The house style quotes neither the invoice total nor the model names of
    # fans — the customer has the invoice, and fans are counted rather than
    # listed. See tests/test_house_mails.py for the mails this matches.


def test_a_held_row_is_refused_at_the_last_gate(store, sample, blank_file):
    """The queue checked this already. It is checked again because a row can go
    stale between the page being drawn and the button being pressed."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, lr_number="")
    mail = mailer.build(store, dispatch_id)
    assert mail["problem"] and "LR number" in mail["problem"]


# --- sending ----------------------------------------------------------------

def test_dry_run_writes_to_the_outbox_and_sends_nothing(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)

    def transport(mail):
        raise AssertionError("dry run must never reach a transport")

    result = mailer.send_batch(store, [dispatch_id], dry_run=True, transport=transport)
    assert result["sent"] == 1
    assert os.listdir(db.OUTBOX_DIR)

    logged = db.mail_log(store, dispatch_id)[0]
    assert logged["status"] == "dry_run"
    # Still sendable: nothing actually went out.
    assert db.get_dispatch(store, dispatch_id)["status"] == "ready"


def test_live_sending_without_a_transport_refuses(store, sample, blank_file):
    """Rather than silently doing nothing and marking the row sent."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    with pytest.raises(mailer.NotConfigured):
        mailer.send_batch(store, [dispatch_id], dry_run=False, transport=None)


def test_a_sent_mail_is_logged_and_the_row_is_marked(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    result = mailer.send_batch(store, [dispatch_id], dry_run=False,
                               transport=lambda mail: "graph-message-id-1")
    assert result["sent"] == 1
    dispatch = db.get_dispatch(store, dispatch_id)
    assert dispatch["status"] == "sent"
    assert dispatch["sent_at"]
    logged = db.mail_log(store, dispatch_id)[0]
    assert logged["status"] == "sent"
    assert logged["graph_message_id"] == "graph-message-id-1"
    assert logged["body"] == ""                # the Sent folder is the record of the mail


def test_one_failure_does_not_abort_the_batch(store, sample, blank_file):
    """Fifty mails where the eleventh address is bad must still deliver the
    other forty-nine."""
    first = _ready_dispatch(store, sample, blank_file, "acme-exports_bi_series.pdf")
    second = _ready_dispatch(store, sample, blank_file, "acme-exports_sample.pdf")
    third = _ready_dispatch(store, sample, blank_file, "acme-exports_two_page.pdf")

    calls = []

    def transport(mail):
        calls.append(mail["subject"])
        if len(calls) == 2:
            raise RuntimeError("recipient rejected")
        return f"id-{len(calls)}"

    result = mailer.send_batch(store, [first, second, third], dry_run=False,
                               transport=transport)
    assert len(calls) == 3
    assert result["sent"] == 2
    assert result["failed"] == 1
    assert db.get_dispatch(store, second)["status"] == "failed"
    assert db.get_dispatch(store, third)["status"] == "sent"

    failed_log = db.mail_log(store, second)[0]
    assert failed_log["status"] == "failed"
    assert "recipient rejected" in failed_log["error"]


def test_a_sent_invoice_is_held_against_being_sent_twice(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mailer.send_batch(store, [dispatch_id], dry_run=False, transport=lambda m: "id-1")

    again = mailer.send_batch(store, [dispatch_id], dry_run=False,
                              transport=lambda m: "id-2")
    assert again["sent"] == 0
    assert again["skipped"] == 1
    assert "already sent" in again["errors"][0]


def test_a_sent_invoice_number_cannot_be_edited_away(store, sample, blank_file):
    """The duplicate guard is built on the invoice number, so once a mail has
    gone out that number is frozen — otherwise renaming the row would let the
    same invoice be queued and mailed a second time."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mailer.send_batch(store, [dispatch_id], dry_run=False, transport=lambda m: "id-1")

    with pytest.raises(sqlite3.IntegrityError):
        store.execute("UPDATE dispatches SET invoice_no = 'ARCHIVED' WHERE id = ?",
                      (dispatch_id,))


def test_typing_a_number_already_in_the_queue_is_refused_politely(store, sample, blank_file):
    """How an unreadable scan of an invoice already in the queue gets caught.
    It is a normal mistake and must arrive as a sentence on the row, not as an
    IntegrityError."""
    first = _ready_dispatch(store, sample, blank_file)
    invoice_no = db.get_dispatch(store, first)["invoice_no"]

    scan = sample("mangaldeep_scan.pdf")
    second = db.create_dispatch(store, invoice_parser.parse_invoice(scan), scan)

    with pytest.raises(db.DuplicateInvoice) as caught:
        db.update_dispatch(store, second, invoice_no=invoice_no)
    assert caught.value.dispatch_id == first


def test_the_mail_log_cannot_be_rewritten(store, sample, blank_file):
    """It is evidence. The trigger holds even against a database browser.

    A real send, not a dry run: a rehearsal reached nobody, so its entry is
    allowed to go when its dispatch is removed. Everything that actually left
    the building stays.
    """
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mailer.send_batch(store, [dispatch_id], dry_run=False, transport=lambda m: "id-1")
    row = db.mail_log(store, dispatch_id)[0]
    assert row["status"] == "sent"

    with pytest.raises(sqlite3.IntegrityError):
        store.execute("UPDATE mail_log SET body = 'x' WHERE id = ?", (row["id"],))
    with pytest.raises(sqlite3.IntegrityError):
        store.execute("DELETE FROM mail_log WHERE id = ?", (row["id"],))


def test_a_dry_run_entry_cannot_be_rewritten_either(store, sample, blank_file):
    """Only deleting it is relaxed, and only alongside its dispatch. The body
    of what was rendered is never edited."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mailer.send_batch(store, [dispatch_id], dry_run=True)
    row = db.mail_log(store, dispatch_id)[0]

    with pytest.raises(sqlite3.IntegrityError):
        store.execute("UPDATE mail_log SET body = 'x' WHERE id = ?", (row["id"],))


def test_a_resend_is_a_second_attempt_not_a_second_row(store, sample, blank_file):
    """'The customer says they never got it.'"""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mailer.send_batch(store, [dispatch_id], dry_run=True)
    mailer.send_batch(store, [dispatch_id], dry_run=True)
    attempts = [m["attempt"] for m in db.mail_log(store, dispatch_id)]
    assert sorted(attempts) == [1, 2]


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------

def test_a_scanned_bundle_is_attached_as_the_signed_copy(store, sample):
    """What the office uploads IS the signed invoice — a PDF with no text layer
    on its invoice pages is the scan, not the billing software's own copy.
    Filed the other way round, every real dispatch wore a "using system copy"
    note that said the opposite of the truth."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    dispatch = db.get_dispatch(store, dispatch_id)

    assert dispatch["invoice_scan_path"] == path
    assert dispatch["using_system_copy"] == 0
    assert db.attachment_invoice(dispatch) == path


def test_a_text_invoice_is_the_system_copy_until_a_scan_arrives(store, sample):
    path = sample("acme-exports_sample.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    dispatch = db.get_dispatch(store, dispatch_id)

    assert dispatch["invoice_scan_path"] is None
    assert dispatch["using_system_copy"] == 1


def test_attachments_are_named_for_the_customer_not_for_us(store, sample, blank_file):
    """The stored name is internal and carries our upload timestamp."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mail = mailer.build(store, dispatch_id)
    names = [a["name"] for a in mail["attachments"]]
    assert names == ["Invoice BI 262700155.pdf", "LR BLR/4471.pdf"]
    assert all(not n.startswith("invoice-") for n in names)


def test_one_bundle_filed_as_both_documents_is_attached_once(store, sample):
    """The uploaded bundle is the signed invoice with the waybill behind it.
    Filed as the LR copy too, the customer would get the same PDF twice."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    customer_id = db.get_dispatch(store, dispatch_id)["customer_id"]
    db.save_customer(store, customer_id, "customer@example.com", name="M V Patel and Co")
    db.set_setting(store, "courier_rates", json.dumps({"configured": True, "method": "slabs",
        "slabs": [{"upto_kg": "500", "rate": "700"}], "gst_percent": "0",
        "minimum_charge": "0"}))
    # A Delhivery bundle: they quote their own freight rather than being
    # charged by our rate table, so the mail needs one before it can be built.
    db.update_dispatch(store, dispatch_id, lr_copy_path=path,
                       invoice_date="18/08/2026", freight_amount="2130")
    store.execute(
        "INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, "
        "category_source) VALUES (?, 1, 'KAMAL 52 ANTIQUE BRASS', 10, 'fan', 'manual')",
        (dispatch_id,))
    store.commit()
    db.refresh(store, dispatch_id)

    mail = mailer.build(store, dispatch_id)
    assert mail["problem"] is None
    assert len(mail["attachments"]) == 1
    assert mail["attachments"][0]["name"] == "Invoice FR 262702382.pdf"


def test_a_blank_invoice_date_never_reaches_a_customer(store, sample):
    """"invoice FR 262702382 dated  has been dispatched"."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    holds = json.loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])
    assert any("invoice date could not be read" in h for h in holds)

    db.update_dispatch(store, dispatch_id, invoice_date="18/08/2026")
    holds = json.loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])
    assert not any("invoice date" in h for h in holds)


def test_the_waybill_pickup_date_is_never_used_as_the_invoice_date(store, sample):
    """Two different facts. The waybill knows when the lorry left, not when the
    invoice was raised."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    dispatch = db.get_dispatch(store, dispatch_id)
    assert dispatch["dispatch_date"] == "2026-08-18"
    assert dispatch["invoice_date"] == ""


def test_the_courier_is_named_in_the_mail(store, sample, blank_file):
    """The customer is told which carrier has their goods, so they know who to
    chase."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, courier_name="Blue Dart")
    body = mailer.build(store, dispatch_id)["body"]
    assert "Blue Dart" in body


def test_a_dispatch_with_no_courier_is_held(store, sample, blank_file):
    """Every mail names one, so a blank would read "Courier :" and nothing."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, courier_name="")
    holds = json.loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])
    assert any("courier could not be identified" in h for h in holds)


def test_a_handwritten_lr_says_which_courier_to_read_it_from(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    store.execute("UPDATE dispatches SET lr_number='', lr_is_handwritten=1, "
                  "courier_name='Blue Dart' WHERE id=?", (dispatch_id,))
    store.commit()
    db.refresh(store, dispatch_id)
    holds = json.loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])
    assert any("Blue Dart LR number is handwritten" in h for h in holds)


def test_an_ocr_date_is_stored_iso_not_as_the_invoice_printed_it(store, sample):
    """Stored raw, it reached a customer as "dated 18-08-2026"."""
    path = sample("courier_the_light_story.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    db.apply_ocr(store, dispatch_id, {"invoice_date": "17-08-2026", "notes": []})
    assert db.get_dispatch(store, dispatch_id)["invoice_date"] == "2026-08-17"


def test_the_box_count_is_in_the_mail(store, sample, blank_file):
    """The customer is told how many boxes to expect."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, box_count=12)
    body = mailer.build(store, dispatch_id)["body"]
    assert "Total Cartons\n12" in body


def test_an_unknown_box_count_holds_the_row(store, sample, blank_file):
    """Blank, the mail would print "Boxes :" and nothing — the same rule as
    the LR number and the invoice total."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, box_count=0)
    holds = json.loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])
    assert any("number of boxes is not known" in h for h in holds)


# ---------------------------------------------------------------------------
# Editing one mail
# ---------------------------------------------------------------------------

def test_an_edited_mail_is_what_goes_out(store, sample, blank_file):
    """No amount of parsing gets every item name right — one of these reads
    FANROD26MM_(ININCHES) — and a mail is read by a customer."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.set_mail_override(store, dispatch_id, "Our own subject",
                         "Dear customer,\n\nOur own wording.\n")

    mail = mailer.build(store, dispatch_id)
    assert mail["subject"] == "Our own subject"
    # Trimmed at the ends: an edit that leaves a blank line at the top should
    # not open the mail with one.
    assert mail["body"] == mailtext.with_footer("Dear customer,\n\nOur own wording.")


def test_placeholders_left_in_an_edited_mail_stay_live(store, sample, blank_file):
    """So a wording change does not freeze the LR number along with it."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.set_mail_override(store, dispatch_id, "Invoice {{ invoice_no }}",
                         "LR {{ lr_number }} on {{ dispatch_date }}.")

    mail = mailer.build(store, dispatch_id)
    assert mail["subject"] == "Invoice BI 262700155"
    assert mail["body"] == mailtext.with_footer("LR BLR/4471 on 20/08/2026.")


def test_editing_one_mail_changes_no_other(store, sample, blank_file):
    """One awkward item name must not rewrite the wording of every mail
    after it."""
    first = _ready_dispatch(store, sample, blank_file, "acme-exports_bi_series.pdf")
    second = _ready_dispatch(store, sample, blank_file, "acme-exports_sample.pdf")
    original = mailer.build(store, second)["body"]

    db.set_mail_override(store, first, "x", "Only this one.")
    assert mailer.build(store, first)["body"] == mailtext.with_footer("Only this one.")
    assert mailer.build(store, second)["body"] == original


def test_clearing_an_edit_puts_it_back_on_the_template(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    before = mailer.build(store, dispatch_id)["body"]

    db.set_mail_override(store, dispatch_id, "x", "Edited.")
    db.set_mail_override(store, dispatch_id, "", "")
    assert mailer.build(store, dispatch_id)["body"] == before


def test_the_queue_says_when_a_mail_has_been_edited(store, sample, blank_file):
    """An edit no longer follows the row's fields, and the only other place it
    shows is a page nobody opens before sending."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    row = [r for r in db.queue(store) if r["id"] == dispatch_id][0]
    assert row["mail_edited"] is False

    db.set_mail_override(store, dispatch_id, "", "Edited.")
    row = [r for r in db.queue(store) if r["id"] == dispatch_id][0]
    assert row["mail_edited"] is True


def test_an_edited_mail_is_logged_as_sent(store, sample, blank_file):
    """The log holds the subject that actually went; the text itself is in the
    mailbox's Sent folder, not in the database."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.set_mail_override(store, dispatch_id, "Subject", "The body that went.")
    mailer.send_batch(store, [dispatch_id], dry_run=False, transport=lambda m: "id-1")

    logged = db.mail_log(store, dispatch_id)[0]
    assert logged["subject"] == "Subject"
    assert logged["body"] == ""


def test_windows_line_endings_never_reach_a_mail(store, sample, blank_file):
    """A browser posts textarea content with CRLF whatever was typed into it,
    and a carriage return is a stray character in somebody's inbox."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.set_mail_override(store, dispatch_id, "S", "one\r\ntwo\r\nthree")

    assert mailer.build(store, dispatch_id)["body"] == mailtext.with_footer("one\ntwo\nthree")


# ---------------------------------------------------------------------------
# Wording per courier
# ---------------------------------------------------------------------------

def test_every_courier_has_wording_of_its_own():
    settings = db.get_settings.__globals__["DEFAULT_SETTINGS"]
    for name in db.COURIER_WORDING:
        key = db.template_key("mail_body", name)
        assert db._courier_defaults()[key]


def test_a_couriers_wording_names_that_courier(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    _apply_freight(store, dispatch_id)        # SM Express's comes from the calculator
    for courier in ("Delhivery", "SM Express Logistics", "Blue Dart"):
        # Delhivery quote their own freight rather than being charged by our
        # rate table, so without one there is nothing to put in the mail.
        db.update_dispatch(store, dispatch_id, courier_name=courier,
                           freight_amount="2130")
        body = mailer.build(store, dispatch_id)["body"]
        # Each carrier is named as the office names it in a mail, which is not
        # always what its own paperwork says.
        assert f"Logistics Partner\n{mailtext.courier_mail_name(courier)}\n" in body


def test_the_article_is_not_doubled(store, sample, blank_file):
    """"the The Professional Couriers Lr No." """
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, courier_name="The Professional Couriers")
    body = mailer.build(store, dispatch_id)["body"]

    assert "the The Professional" not in body
    # The office calls them simply Professional in a mail.
    assert "Logistics Partner\nProfessional\n" in body


def test_blue_dart_wording_omits_what_they_are_not_billed_for(store, sample, blank_file):
    """Cartons yes; neither a freight row nor an invoice total — no freight is
    worked out for Blue Dart, so the row drops out of the Word template."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, courier_name="Blue Dart")
    body = mailer.build(store, dispatch_id)["body"]

    assert "Total Cartons" in body
    assert "Freight Charges" not in body
    assert "Invoice total" not in body
    assert "Logistics Partner\nBlue Dart\n" in body


def test_sm_express_quotes_cartons_and_the_calculators_charge(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, courier_name="SM Express Logistics", box_count=3)
    assert not mailer.build(store, dispatch_id)["problem"]      # a blank freight holds nothing
    _apply_freight(store, dispatch_id)
    body = mailer.build(store, dispatch_id)["body"]

    assert "Total Cartons\n3" in body
    assert "Freight Charges (To Be Paid To Logistics Partner)\n₹ 2190/-" in body


def test_other_couriers_quote_no_freight_unless_one_is_typed(store, sample, blank_file):
    """The calculator works SM Express out only; another courier's freight is
    a row added by hand and typed."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, courier_name="PK Travels", box_count=3)
    assert "Freight Charges" not in mailer.build(store, dispatch_id)["body"]
    _apply_freight(store, dispatch_id)
    assert "Freight Charges" not in mailer.build(store, dispatch_id)["body"]


# ---------------------------------------------------------------------------
# The mail writing back to its own row
# ---------------------------------------------------------------------------

def _edited(courier, lr, dated, cartons=None, freight=None):
    body = [f"the {courier} Lr No. {lr} Dated {dated}."]
    if cartons:
        body += ["", "Total Cartons", f"{cartons} Package"]
    if freight:
        body += ["", f"Freight Charges To Be Paid {courier}", f"Amount : {freight}/-"]
    return "\n".join(body)


def test_an_as_stated_courier_charges_what_it_quoted(store, sample, blank_file):
    """Delhivery's freight is entered as given, with no rate table applied."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, courier_name="Delhivery",
                       freight_amount="2130")
    assert db.get_dispatch(store, dispatch_id)["courier_charge"] == "2130"


def test_no_freight_holds_nothing_back(store, sample, blank_file):
    """Freight is typed or applied when the office has it; a mail without it
    is not held (30 Sep 2026)."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    db.update_dispatch(store, dispatch_id, courier_name="Delhivery",
                       freight_amount="")
    holds = json.loads(db.get_dispatch(store, dispatch_id)["hold_reasons"])
    assert not any("freight" in r for r in holds)


def test_the_same_fields_are_editable_from_the_pane(store, sample, blank_file):
    """Reading the mail is where a missing LR number is actually noticed, so it
    is typed right there, in the queue's pane."""
    import app

    dispatch_id = _ready_dispatch(store, sample, blank_file)
    with app.app.test_request_context(
            f"/dispatch/{dispatch_id}/typed?next=pane",
            method="POST",
            data={"lr_number": "16446491051", "dispatch_date": "2026-08-17",
                  "box_count": "2"}):
        response = app.save_typed(dispatch_id)
        assert getattr(response, "status_code", 200) == 200

    dispatch = db.get_dispatch(store, dispatch_id)
    assert dispatch["lr_number"] == "16446491051"
    assert dispatch["dispatch_date"] == "2026-08-17"
    assert dispatch["box_count"] == 2


# --- one click, live --------------------------------------------------------
#
# The whole point of the transport: a checked row, one press, and the mail is
# with the customer with the scanned bundle on it. Everything before this point
# in the app can be undone; this cannot.

def test_one_click_delivers_the_mail_and_the_scan(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    sent = []

    result = mailer.send_batch(store, [dispatch_id], dry_run=False,
                               transport=lambda mail: sent.append(mail) or "req-1")

    assert result["sent"] == 1
    assert len(sent) == 1
    assert sent[0]["to"]
    assert sent[0]["attachments"], "the scanned bundle has to go with it"
    row = db.get_dispatch(store, dispatch_id)
    assert row["status"] == "sent"
    assert row["sent_at"]


def test_a_live_send_is_logged_with_the_graph_id(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mailer.send_batch(store, [dispatch_id], dry_run=False,
                      transport=lambda mail: "req-42")

    logged = store.execute(
        "SELECT status, graph_message_id FROM mail_log WHERE dispatch_id = ?",
        (dispatch_id,)).fetchone()
    assert logged["status"] == "sent"
    assert logged["graph_message_id"] == "req-42"


def test_the_same_dispatch_cannot_be_mailed_twice(store, sample, blank_file):
    """Pressing send again on a day's queue must not mail everybody again."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    mailer.send_batch(store, [dispatch_id], dry_run=False,
                      transport=lambda mail: "req-1")
    again = mailer.send_batch(store, [dispatch_id], dry_run=False,
                              transport=lambda mail: "req-2")

    assert again["sent"] == 0
    assert again["skipped"] == 1
    assert store.execute(
        "SELECT COUNT(*) FROM mail_log WHERE dispatch_id = ? AND status = 'sent'",
        (dispatch_id,)).fetchone()[0] == 1


def test_one_bad_address_does_not_cost_the_rest_of_the_batch(store, sample, blank_file):
    dispatch_id = _ready_dispatch(store, sample, blank_file)

    def refuse(mail):
        raise RuntimeError("ErrorInvalidRecipients")

    result = mailer.send_batch(store, [dispatch_id], dry_run=False, transport=refuse)

    assert result["failed"] == 1
    assert db.get_dispatch(store, dispatch_id)["status"] == "failed"
    logged = store.execute(
        "SELECT status, error FROM mail_log WHERE dispatch_id = ?",
        (dispatch_id,)).fetchone()
    assert logged["status"] == "failed"
    assert "ErrorInvalidRecipients" in logged["error"]


def test_dry_run_still_sends_nothing_even_with_a_transport(store, sample, blank_file):
    """Belt and braces: the flag wins over the wiring."""
    dispatch_id = _ready_dispatch(store, sample, blank_file)
    sent = []

    mailer.send_batch(store, [dispatch_id], dry_run=True,
                      transport=lambda mail: sent.append(mail))

    assert sent == []
    assert db.get_dispatch(store, dispatch_id)["status"] != "sent"
