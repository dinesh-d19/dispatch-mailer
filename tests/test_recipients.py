"""Several To and CC addresses, the greeting's fallback, and the mail's own
words typed straight into the preview."""

import html
import re

import pytest

import db
import mailer
import mailtext


def client():
    import app as webapp
    return webapp.app.test_client()


@pytest.fixture
def dispatch(store, blank_file):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email, cc_emails) "
                      "VALUES ('VILLAGE MODES', 'villagemodes', 'v@example.com', 'acc@example.com')")
        store.execute(
            "INSERT INTO dispatches (invoice_no, invoice_date, dispatch_date, customer_id, customer_name, "
            "status, courier_name, lr_number, box_count, weight_kg, invoice_total, invoice_pdf_path, "
            "lr_copy_path) VALUES ('BI 1', '2026-08-26', '2026-08-26', 1, 'VILLAGE MODES', 'draft', "
            "'PK Travels', '71703564', 1, '10', '1000.00', ?, ?)", (blank_file("i.pdf"), blank_file("l.pdf")))
        did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
        store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, "
                      "category_source) VALUES (?, 1, 'CLIFF BLACK', 1, 'fan', 'hsn')", (did,))
    db.refresh(store, did)
    return did


def built(store, did):
    return mailer.build(store, did)


# --- recipients ---------------------------------------------------------------------

def test_the_customers_addresses_by_default(store, dispatch):
    mail = built(store, dispatch)
    assert mail["to"] == ["v@example.com"] and mail["cc"] == ["ops@example.com", "acc@example.com"]


def test_several_addresses_for_one_mail(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "v@example.com, ravi@example.com", "cc": "sales@example-fans.com; acc@example.com"})
    mail = built(store, dispatch)
    assert mail["to"] == ["v@example.com", "ravi@example.com"]
    assert mail["cc"] == ["ops@example.com", "sales@example-fans.com", "acc@example.com"]
    customer = store.execute("SELECT email, cc_emails FROM customers WHERE id = 1").fetchone()
    assert tuple(customer) == ("v@example.com", "acc@example.com")          # only this mail


def test_no_cc_on_this_one_is_not_the_customers_cc(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={"to": "v@example.com", "cc": ""})
    assert built(store, dispatch)["cc"] == ["ops@example.com"]       # the default CC stays


def test_the_customers_own_again_is_no_override(store, dispatch):
    c = client()
    c.post(f"/dispatch/{dispatch}/recipients?next=pane", data={"to": "x@example.com", "cc": ""})
    c.post(f"/dispatch/{dispatch}/recipients?next=pane", data={"to": "v@example.com", "cc": "acc@example.com"})
    d = db.get_dispatch(store, dispatch)
    assert d["mail_to"] is None and d["mail_cc"] is None


def test_something_not_an_address_is_not_saved(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "v@example.com, not-an-address", "cc": ""})
    assert built(store, dispatch)["to"] == ["v@example.com"]


def test_remember_makes_them_the_customers(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "a@example.com, b@example.com", "cc": "c@example.com", "remember": "1"})
    customer = store.execute("SELECT email, cc_emails FROM customers WHERE id = 1").fetchone()
    assert tuple(customer) == ("a@example.com, b@example.com", "c@example.com")
    d = db.get_dispatch(store, dispatch)
    assert d["mail_to"] is None                                        # follows the customer
    assert built(store, dispatch)["to"] == ["a@example.com", "b@example.com"]


def test_an_address_on_the_mail_clears_the_no_email_hold(store, dispatch):
    with store:
        store.execute("UPDATE customers SET email = '' WHERE id = 1")
    db.refresh(store, dispatch)
    assert any("no email address" in h for h in db.hold_reasons(
        store, db.get_dispatch(store, dispatch), db.get_items(store, dispatch),
        store.execute("SELECT * FROM customers WHERE id = 1").fetchone(), db.get_settings(store)))
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={"to": "v@example.com", "cc": ""})
    assert built(store, dispatch)["problem"] is None


def test_the_pane_shows_them_as_chips(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert 'data-value="v@example.com"' in page and 'data-value="acc@example.com"' in page
    assert 'name="to" value="v@example.com"' in page


# --- the greeting -------------------------------------------------------------------

@pytest.mark.parametrize("contact, title, company, expected", [
    ("Ravi Kumar", "Mr.", "VILLAGE MODES", "Mr. Ravi"),
    ("Ravi Kumar", "", "VILLAGE MODES", "Ravi Kumar"),
    ("", "", "VILLAGE MODES", "M/S VILLAGE MODES"),
    ("  ", "", "", "Sir or Madam"),
])
def test_who_the_mail_opens_to(contact, title, company, expected):
    customer = {"contact_name": contact, "contact_title": title, "name": company}
    assert mailtext.partner_name(customer, {"customer_name": company}) == expected


def test_no_customer_at_all_is_sir_or_madam():
    assert mailtext.salutation(None) == "Sir or Madam"


# --- the mail's own words, typed straight into the preview -----------------------------

def post(store, did, **form):
    client().post(f"/dispatch/{did}/freetext?next=pane", data=form)


def opening_now(did):
    page = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    return html.unescape(re.search(r'name="opening"[^>]*>(.*?)</textarea>', page, re.S).group(1))


def test_the_text_above_the_table_is_one_box_to_type_in(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert 'name="opening"' in page and 'name="closing"' in page
    assert 'name="greeting"' not in page and 'name="intro"' not in page
    assert opening_now(dispatch) == ("Dear Sir / Madam,\n\nYour consignment has been dispatched "
                                     "from Bangalore. Details are as follows.")


def test_a_greeting_changed_there_goes_out_and_the_rest_still_follows(store, dispatch):
    post(store, dispatch, opening="Dear Ravi ji,\n\nYour consignment has been dispatched from "
                                  "Bangalore. Details are as follows.")
    assert built(store, dispatch)["body"].startswith("Dear Ravi ji,\n\nYour consignment")
    override = db.get_dispatch(store, dispatch)["mail_body_override"]
    assert "{{ dispatch_location }}" in override and "{{ signature }}" in override


def test_line_breaks_and_extra_spacing_are_kept(store, dispatch):
    typed = "Dear Ravi ji,\nGood morning.\n\n\n\nYour goods are on their way."
    post(store, dispatch, opening=typed)
    assert opening_now(dispatch) == typed                     # back in the box as typed
    html_out = mailtext.to_html(built(store, dispatch)["body"])
    assert "Dear Ravi ji,<br>\nGood morning." in html_out
    assert html_out.count(mailtext.SPACER) == 3                # two past the break, one before Regards


def test_the_closing_is_typed_below_the_table(store, dispatch):
    post(store, dispatch, closing="Thanks & Regards,\nVinay Sarode\nAcme Fans")
    body = built(store, dispatch)["body"]
    assert "Thanks & Regards,\nVinay Sarode\nAcme Fans\n\n" in body
    assert "Total Items" in body                               # the table is untouched


def test_typing_the_original_back_restores_the_template(store, dispatch):
    original = opening_now(dispatch)
    post(store, dispatch, opening="Dear Ravi ji,")
    post(store, dispatch, opening=original)
    assert db.get_dispatch(store, dispatch)["mail_body_override"] == ""


def test_saving_it_unchanged_changes_nothing(store, dispatch):
    post(store, dispatch, opening=opening_now(dispatch))
    assert db.get_dispatch(store, dispatch)["mail_body_override"] == ""


def test_the_note_keeps_its_own_box(store, dispatch):
    db.update_dispatch(store, dispatch, repair_note="1 No Humanoid Fan returned after repair")
    db.refresh(store, dispatch)
    assert "Humanoid" not in opening_now(dispatch)            # not in the free text ...
    post(store, dispatch, opening="Dear Ravi ji,")
    body = built(store, dispatch)["body"]
    assert "Note:\n1 No Humanoid Fan returned after repair" in body     # ... and still in the mail


def test_the_subject_is_typed_in_the_pane(store, dispatch):
    c = client()
    c.post(f"/dispatch/{dispatch}/subject?next=pane", data={"subject": "Dispatch of your fans"})
    assert built(store, dispatch)["subject"] == "Dispatch of your fans"
    c.post(f"/dispatch/{dispatch}/subject?next=pane", data={"subject": "Acme Dispatch Information"})
    assert db.get_dispatch(store, dispatch)["mail_subject_override"] == ""


def test_back_to_the_template(store, dispatch):
    post(store, dispatch, opening="Dear Ravi ji,")
    client().post(f"/dispatch/{dispatch}/mailreset?next=pane")
    assert db.get_dispatch(store, dispatch)["mail_body_override"] == ""


def test_there_is_no_separate_mail_editor(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert "Edit the mail" not in page
    assert client().post(f"/dispatch/{dispatch}/mail", data={"mail_body": "x"}).status_code in (404, 405)


# --- BCC ------------------------------------------------------------------------------

def test_bcc_is_carried_on_the_mail(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "v@example.com", "cc": "acc@example.com", "bcc": "boss@example-fans.com, audit@example-fans.com"})
    mail = built(store, dispatch)
    assert mail["bcc"] == ["boss@example-fans.com", "audit@example-fans.com"]
    assert mail["to"] == ["v@example.com"] and mail["cc"] == ["ops@example.com", "acc@example.com"]


def test_bcc_is_delivered_but_not_shown(store, dispatch):
    """smtplib delivers to Bcc and leaves the header out of what it transmits;
    Graph takes it as bccRecipients. No network: the SMTP object is never
    connected, and its sendmail is caught."""
    import smtplib
    import graph
    import smtp_mail
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "v@example.com", "cc": "", "bcc": "boss@example-fans.com"})
    mail = built(store, dispatch)
    message = smtp_mail.build_message(mail, {"sender_mailbox": "dinesh@example-fans.com"})

    caught = {}
    server = smtplib.SMTP()                       # no host: nothing is connected
    server.ehlo_or_helo_if_needed = lambda: None
    server.has_extn = lambda name: False
    server.sendmail = lambda frm, to, msg, *a, **k: caught.update(to=to, msg=msg) or {}
    server.send_message(message)
    assert "boss@example-fans.com" in caught["to"] and "v@example.com" in caught["to"]
    transmitted = caught["msg"].decode() if isinstance(caught["msg"], bytes) else caught["msg"]
    assert "boss@example-fans.com" not in transmitted

    payload = graph.message_for({**mail, "attachments": []})
    assert payload["message"]["bccRecipients"] == [{"emailAddress": {"address": "boss@example-fans.com"}}]


def test_bcc_is_in_the_log(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "v@example.com", "cc": "", "bcc": "boss@example-fans.com"})
    db.set_setting(store, "dry_run", "1")
    mailer.send_batch(store, [dispatch], dry_run=True)
    row = store.execute("SELECT bcc_addrs, status FROM mail_log WHERE dispatch_id = ?", (dispatch,)).fetchone()
    assert tuple(row) == ("boss@example-fans.com", "dry_run")


def test_remember_keeps_the_bcc_for_the_customer(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "v@example.com", "cc": "", "bcc": "boss@example-fans.com", "remember": "1"})
    assert store.execute("SELECT bcc_emails FROM customers WHERE id = 1").fetchone()[0] == "boss@example-fans.com"
    assert db.get_dispatch(store, dispatch)["mail_bcc"] is None
    assert built(store, dispatch)["bcc"] == ["boss@example-fans.com"]


def test_the_pane_has_a_bcc_box(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert 'id="bcc-input-' in page and 'name="bcc"' in page


# --- Preview Mail ------------------------------------------------------------------------

def test_the_preview_shows_the_mail_as_it_will_go(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "v@example.com", "cc": "acc@example.com", "bcc": "boss@example-fans.com"})
    page = client().get(f"/dispatch/{dispatch}/mailpreview").get_data(as_text=True)
    assert "v@example.com" in page and "acc@example.com" in page and "boss@example-fans.com" in page
    assert built(store, dispatch)["subject"] in page
    assert "Dear Sir / Madam," in page and "Total Items" in page       # the body, as sent
    assert "Invoice BI 1.pdf" in page                                         # the files with it
    assert "Open in Outlook" in page and "Not ready to send yet" not in page


def test_empty_cc_and_bcc_rows_are_left_out(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={"to": "v@example.com", "cc": "", "bcc": ""})
    page = client().get(f"/dispatch/{dispatch}/mailpreview").get_data(as_text=True)
    assert "<dt>CC</dt>" not in page and "<dt>BCC</dt>" not in page


def test_a_held_mail_previews_but_cannot_be_sent_from_there(store, dispatch):
    db.update_dispatch(store, dispatch, lr_number="")
    db.refresh(store, dispatch)
    page = client().get(f"/dispatch/{dispatch}/mailpreview").get_data(as_text=True)
    assert "Not ready to send yet" in page and "LR number" in page
    send = page.split('class="btn btn-go btn-outlook"')[1].split(">")[0]
    assert "disabled" in send


def test_the_pane_has_a_preview_button_beside_send(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    acts = page.split('class="draft-acts"')[1]
    assert acts.index("Preview Mail") > acts.index('class="btn btn-go btn-outlook"')


def test_every_mail_ends_with_the_delivery_notice(store, dispatch):
    body = built(store, dispatch)["body"]
    assert body.endswith(mailtext.NOTICE_TITLE + "\n" + mailtext.NOTICE_TEXT)
    assert "Acme Team" not in body
    html_out = mailtext.to_html(body)
    assert "background:#fffbeb" in html_out and "<b>\U0001F69A Important Delivery Notice:</b>" in html_out
    pane = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert 'class="mail-notice"' in pane
    preview = client().get(f"/dispatch/{dispatch}/mailpreview").get_data(as_text=True)
    assert "Important Delivery Notice" in preview and "fan-mark-black.png" not in preview


def test_the_header_keeps_only_what_is_used(store, dispatch):
    page = client().get("/").get_data(as_text=True)
    for gone in ('id="mode-switch"', "Date all blank", 'id="console-state"'):
        assert gone not in page
    top = page.split('class="console-top"')[1].split('class="ftabs"')[0]
    assert "Freight Calculator" in top and "Create New Mail" in top
    pills = page.split('class="ftabs"')[1].split("</div>")[0]
    assert 'id="dropzone"' in pills and pills.index("qt-sent") < pills.index('id="dropzone"')
    # Three views only, in workflow order; Held and All were dropped (8 Dec 2026).
    assert pills.index("qt-open") < pills.index("qt-ready") < pills.index("qt-sent")
    for gone in ("qt-draft", "qt-all", ">Held<", ">All<"):
        assert gone not in pills
    foot = page.split('id="appfooter"')[1].split("</div>")[0]
    for gone in ("Live.", "Select all ready", ">Clear<", "&#128274;"):
        assert gone not in foot
    assert "Open in Outlook" in foot and "Send Selected" not in foot


def test_the_sign_off_is_regards_and_the_name_and_nothing_more(store, dispatch):
    body = built(store, dispatch)["body"]
    assert "Regards,\nVinay Sarode\n\n" + mailtext.NOTICE_TITLE in body
    import graph
    import smtp_mail
    mail = built(store, dispatch)
    message = smtp_mail.build_message(mail, {"sender_mailbox": "dinesh@example-fans.com"})
    assert not [p for p in message.walk() if p.get_content_type() == "image/png"]      # no picture in it
    assert not [a for a in graph.message_for({**mail, "attachments": []})["message"]["attachments"]
                if a.get("isInline")]
    pane = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert 'class="mail-team"' not in pane and "fan-mark-black.png" not in pane


def test_the_items_are_headed_model_and_category(store, dispatch):
    pane = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    # Category, model, quantity — the office's order (7 Dec 2026); no HSN line.
    assert "<span>Category</span><span>Model</span><span>Qty</span>" in pane
    assert "Model / description" not in pane and "itemhsn" not in pane
