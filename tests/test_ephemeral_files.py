"""Files are kept only while a dispatch waits to go.

The database holds paths, never files. An invoice and whatever is attached to
its mail sit in storage/uploads while the dispatch is in the queue; once the
mail has gone and is filed in Sent they are deleted, and a dispatch removed
from the queue takes its files with it. The mail log keeps who, what and when
— not the mail's text, and never a file."""

import io
import os
import shutil

import pytest

import app as webapp
import db
import mailer
from tests.test_send import _ready_dispatch


def client():
    return webapp.app.test_client()


def _in_uploads(src, name):
    os.makedirs(db.UPLOAD_DIR, exist_ok=True)
    path = os.path.join(db.UPLOAD_DIR, name)
    shutil.copyfile(src, path)
    return path


@pytest.fixture
def queued(store, sample, blank_file):
    """A ready dispatch whose invoice and LR copy are stored uploads."""
    did = _ready_dispatch(store, sample, blank_file)
    d = db.get_dispatch(store, did)
    invoice = _in_uploads(d["invoice_pdf_path"], "invoice-1.pdf")
    lr = _in_uploads(blank_file("lr.pdf"), "lr-1.pdf")
    with store:
        store.execute("UPDATE dispatches SET invoice_pdf_path = ?, invoice_scan_path = ?, lr_copy_path = ? "
                      "WHERE id = ?", (invoice, invoice, lr, did))
    db.refresh(store, did)
    assert db.get_dispatch(store, did)["status"] == "ready"
    return did, invoice, lr


def test_a_sent_mail_takes_its_files_with_it(store, queued):
    did, invoice, lr = queued
    result = mailer.send_batch(store, [did], dry_run=False, transport=lambda mail: "<id-1@yahoo>")
    assert result["sent"] == 1
    assert not os.path.exists(invoice) and not os.path.exists(lr)
    d = db.get_dispatch(store, did)
    assert d["status"] == "sent" and d["files_purged_at"]
    assert not (d["invoice_pdf_path"] or d["invoice_scan_path"] or d["lr_copy_path"])


def test_the_log_keeps_who_what_and_when_but_not_the_mail(store, queued):
    did, _, _ = queued
    mailer.send_batch(store, [did], dry_run=False, transport=lambda mail: "<id-1@yahoo>")
    logged = db.mail_log(store, did)[0]
    assert logged["status"] == "sent" and logged["graph_message_id"] == "<id-1@yahoo>"
    assert logged["to_addrs"] == "customer@example.com" and logged["subject"] and logged["invoice_no"]
    assert logged["body"] == ""                                  # the Sent folder has the mail
    assert "Invoice" in logged["attachment_names"]               # names only, never the bytes


def test_without_a_sent_copy_the_files_are_kept(store, queued):
    """Delivered, but Yahoo would not file it in Sent: the PDF would otherwise
    exist nowhere this side of the customer."""
    did, invoice, lr = queued

    def transport(mail):
        mail["filed_in_sent"] = False
        return "<id-2@yahoo>"

    mailer.send_batch(store, [did], dry_run=False, transport=transport)
    d = db.get_dispatch(store, did)
    assert d["status"] == "sent" and not d["files_purged_at"]
    assert os.path.exists(invoice) and os.path.exists(lr)


def test_a_failed_send_keeps_the_files_for_the_retry(store, queued):
    did, invoice, lr = queued

    def transport(mail):
        raise RuntimeError("Yahoo did not answer")

    mailer.send_batch(store, [did], dry_run=False, transport=transport)
    assert os.path.exists(invoice) and os.path.exists(lr)
    assert db.get_dispatch(store, did)["invoice_pdf_path"] == invoice


def test_a_dry_run_keeps_the_files(store, queued):
    did, invoice, lr = queued
    mailer.send_batch(store, [did], dry_run=True)
    assert os.path.exists(invoice) and os.path.exists(lr)


def test_removing_a_dispatch_deletes_its_files(store, queued):
    did, invoice, lr = queued
    db.remove_dispatch(store, did)
    assert not os.path.exists(invoice) and not os.path.exists(lr)


def test_only_files_the_app_stored_are_ever_deleted(store, queued, blank_file):
    """A path outside storage/uploads — the sample invoices, anything else on
    the machine — is never touched."""
    did, _, _ = queued
    outside = blank_file("elsewhere.pdf")
    with store:
        store.execute("UPDATE dispatches SET lr_copy_path = ? WHERE id = ?", (outside, did))
    db.remove_dispatch(store, did)
    assert os.path.exists(outside)


def test_a_file_two_dispatches_share_stays_until_neither_uses_it(store, queued, blank_file):
    did, invoice, _ = queued
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, status, invoice_pdf_path) VALUES ('X 2', 'draft', ?)",
                      (invoice,))
    db.remove_dispatch(store, did)
    assert os.path.exists(invoice)


def test_a_refused_upload_keeps_no_file(store, monkeypatch):
    def unreadable(path):
        raise ValueError("damaged PDF")

    monkeypatch.setattr(webapp.invoice_parser, "parse_invoice", unreadable)
    response = client().post("/upload", data={"invoices": (io.BytesIO(b"not a pdf at all"), "junk.pdf")},
                             content_type="multipart/form-data")
    assert response.status_code == 302
    left = [f for _, _, fs in os.walk(db.UPLOAD_DIR) for f in fs] if os.path.exists(db.UPLOAD_DIR) else []
    assert left == []


def test_a_duplicate_upload_keeps_no_file(store, sample):
    path = sample("acme-exports_bi_series.pdf")
    for _ in range(2):
        with open(path, "rb") as handle:
            client().post("/upload", data={"invoices": (io.BytesIO(handle.read()), "a.pdf")},
                          content_type="multipart/form-data")
    kept = [f for _, _, fs in os.walk(db.UPLOAD_DIR) for f in fs]
    assert len(kept) == 1                                        # the first one's, in use


def test_replacing_the_lr_copy_deletes_the_old_one(store, queued):
    did, _, lr = queued
    client().post(f"/dispatch/{did}/attach?kind=lr",
                  data={"file": (io.BytesIO(b"%PDF-1.4\n" + b"y" * 2048), "new-lr.pdf")},
                  content_type="multipart/form-data")
    assert not os.path.exists(lr)
    assert os.path.exists(db.get_dispatch(store, did)["lr_copy_path"])


def test_orphans_are_found_and_only_old_ones_purged(store, queued):
    did, invoice, lr = queued
    stray = os.path.join(db.UPLOAD_DIR, "left-behind.pdf")
    with open(stray, "wb") as handle:
        handle.write(b"%PDF-1.4\n")
    assert db.orphan_uploads(store) == [stray]
    assert db.purge_orphan_uploads(store) == 0                   # too new: may be an upload in flight
    os.utime(stray, (0, 0))
    assert db.purge_orphan_uploads(store) == 1
    assert not os.path.exists(stray) and os.path.exists(invoice) and os.path.exists(lr)


def test_a_link_to_a_deleted_file_says_where_the_copy_is(store, queued):
    did, _, _ = queued
    db.set_setting(store, "sender_mailbox", "dinesh@example-fans.com")
    mailer.send_batch(store, [did], dry_run=False, transport=lambda mail: "<id-3@yahoo>")
    response = client().get(f"/file/{did}/invoice")
    page = response.get_data(as_text=True)
    assert response.status_code == 410
    assert "deleted after the mail was sent" in page and "dinesh@example-fans.com" in page
    pane = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    assert "Preview Invoice PDF" not in pane and "Files deleted after sending" in pane


def test_the_app_is_called_mailstream_logistics(store):
    assert "<title>MailStream Logistics</title>" in client().get("/").get_data(as_text=True)
    assert "<title>MailStream Logistics - Settings</title>" in client().get("/settings").get_data(as_text=True)
    assert "<title>MailStream Logistics - Mail log</title>" in client().get("/log").get_data(as_text=True)


# --- a secondary file beside the invoice ------------------------------------------

def _attach(did, name="DeliveryReceipt.pdf", body=b"%PDF-1.4\n" + b"z" * 4096):
    return client().post(f"/dispatch/{did}/files?next=pane", data={"files": (io.BytesIO(body), name)},
                         content_type="multipart/form-data")


def test_a_secondary_file_goes_with_the_invoice(store, queued):
    did, invoice, _ = queued
    page = _attach(did).get_data(as_text=True)
    assert "Primary Document - Extracted" in page and "DeliveryReceipt.pdf" in page
    assert "3 Files Attached (" in page and "Attach Secondary File" in page
    names = [a["name"] for a in mailer.all_attachments(store, db.get_dispatch(store, did))]
    assert names[-1] == "DeliveryReceipt.pdf" and names[0].startswith("Invoice")


def test_it_can_be_taken_off_before_sending(store, queued):
    did, _, _ = queued
    _attach(did)
    f = db.dispatch_files(store, did)[0]
    client().post(f"/dispatch/{did}/files/{f['id']}/delete?next=pane")
    assert db.dispatch_files(store, did) == [] and not os.path.exists(f["path"])


def test_any_sort_of_file_is_taken(store, queued):
    did, _, _ = queued
    for name in ("warranty.docx", "rates.xlsx", "notes.txt", "photo.heic"):
        _attach(did, name, b"some bytes")
    assert [f["name"] for f in db.dispatch_files(store, did)] == [
        "warranty.docx", "rates.xlsx", "notes.txt", "photo.heic"]
    assert db.get_dispatch(store, did)["status"] == "ready"      # its type holds nothing back


def test_a_file_over_the_limit_is_refused_and_not_kept(store, queued):
    did, _, _ = queued
    db.set_setting(store, "max_attachment_mb", "1")
    page = _attach(did, "huge.zip", b"x" * (1024 * 1024 + 1)).get_data(as_text=True)
    assert "Not attached — over 1 MB: huge.zip" in page
    assert db.dispatch_files(store, did) == []
    assert [f for f in os.listdir(db.UPLOAD_DIR) if f.startswith("attach-")] == []
    assert f'id="editform-{did}" hidden' in page                  # not the edit form's error


def test_the_limit_is_twenty_megabytes(store):
    assert db.get_settings(store)["max_attachment_mb"] == "20"


def test_files_too_big_for_one_mail_together_hold_it(store, queued, monkeypatch):
    did, _, _ = queued
    monkeypatch.setattr(db, "MAIL_SIZE_LIMIT_MB", 0.001)      # 1 KB, for the test
    _attach(did, "a.txt", b"x" * 2048)
    assert "one mail can carry at most" in db.get_dispatch(store, did)["hold_reasons"]


def test_an_unknown_type_goes_as_a_plain_file_not_a_pdf(store, queued, tmp_path):
    import smtp_mail
    did, _, _ = queued
    _attach(did, "data.qqzz", b"payload")
    mail = mailer.build(store, did)
    message = smtp_mail.build_message(mail, db.get_settings(store))
    parts = {p.get_filename(): p.get_content_type() for p in message.iter_attachments()}
    assert parts["data.qqzz"] == "application/octet-stream"


def test_a_bad_secondary_file_holds_the_mail(store, queued):
    did, _, _ = queued
    _attach(did, "empty.pdf", b"")
    reasons = db.get_dispatch(store, did)["hold_reasons"]
    assert "empty file" in reasons and db.get_dispatch(store, did)["status"] == "draft"


def test_both_files_go_after_sending_and_only_their_names_are_logged(store, queued):
    did, invoice, lr = queued
    _attach(did)
    extra = db.dispatch_files(store, did)[0]["path"]
    mailer.send_batch(store, [did], dry_run=False, transport=lambda mail: "<id-4@yahoo>")
    assert not any(os.path.exists(p) for p in (invoice, lr, extra))
    logged = db.mail_log(store, did)[0]
    assert logged["attachment_names"].endswith(", DeliveryReceipt.pdf")
    pane = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    assert "3 Files Sent" in pane and "Attach Secondary File" not in pane


def test_removing_the_dispatch_takes_the_secondary_file_too(store, queued):
    did, _, _ = queued
    _attach(did)
    extra = db.dispatch_files(store, did)[0]["path"]
    db.remove_dispatch(store, did)
    assert not os.path.exists(extra)


def test_settings_has_no_mail_wording_or_attachments_box(store):
    page = client().get("/settings").get_data(as_text=True)
    assert "Mail wording" not in page and 'name="mail_body"' not in page and 'name="mail_subject"' not in page
    assert 'name="max_attachment_mb"' not in page and 'name="allowed_attachment_types"' not in page
    assert 'name="dry_run"' not in page and "Save settings" in page
    for gone in ("Takes effect as soon as it is clicked", "hosted by Yahoo Small Business Mail",
                 "Fifty in a burst looks", "Signs in to Yahoo to check"):
        assert gone not in page


def test_saving_settings_leaves_the_wording_and_limit_alone(store):
    before = db.get_settings(store)
    client().post("/settings", data={"sender_name": "Acme"})
    after = db.get_settings(store)
    assert after["mail_body"] == before["mail_body"] and after["mail_subject"] == before["mail_subject"]
    assert after["max_attachment_mb"] == "20"


# --- a send that failed is said to have failed ---------------------------------------

def test_a_failed_send_shows_as_failed_with_the_reason(store, queued):
    did, invoice, _ = queued

    def refused(mail):
        raise RuntimeError("Yahoo refused the sign-in for qa@example.test.")

    mailer.send_batch(store, [did], dry_run=False, transport=refused)
    pane = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    status = pane.split('id="pane-status"')[1].split("</span>")[0]
    assert "SEND FAILED" in status and "READY" not in status
    assert 'class="failbar"' in pane and "Yahoo refused the sign-in for qa@example.test." in pane
    item = client().get("/?status=all").get_data(as_text=True).split(f'id="item-{did}"')[0].rsplit("<a", 1)[1]
    assert "is-sendfailed" in item
    assert os.path.exists(invoice)                                 # kept for the retry


def test_a_retry_that_goes_clears_the_failure(store, queued):
    did, invoice, _ = queued

    def refused(mail):
        raise RuntimeError("timed out")

    mailer.send_batch(store, [did], dry_run=False, transport=refused)
    mailer.send_batch(store, [did], dry_run=False, transport=lambda mail: "<id-9@yahoo>")
    pane = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    assert "SEND FAILED" not in pane and 'class="failbar"' not in pane and ">SENT<" in pane
    assert not os.path.exists(invoice)
    assert [r["status"] for r in db.mail_log(store, did)] == ["sent", "failed"]
    assert db.mail_log(store, did)[0]["attempt"] == 2


# --- Clear all, behind the held count ------------------------------------------------

def test_clear_all_sits_behind_the_held_count(store, queued):
    page = client().get("/").get_data(as_text=True)
    head = page.split('class="held-wrap"')[1].split('class="dlist"')[0]
    assert 'class="clear-all"' in head and "Clear all" in head and 'class="held-count"' in head
    assert "Clear all 1 dispatch waiting" in head


def test_clear_all_empties_the_queue_and_keeps_what_went(store, queued, blank_file):
    did, invoice, lr = queued
    extra = _in_uploads(blank_file("x.pdf"), "invoice-2.pdf")
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, status, invoice_pdf_path) VALUES ('X 2', 'draft', ?)", (extra,))
        store.execute("INSERT INTO dispatches (invoice_no, status) VALUES ('X 3', 'sent')")
    response = client().post("/queue/clear", follow_redirects=True)
    assert "Cleared 2 dispatches from the queue." in response.get_data(as_text=True)
    left = [(r["invoice_no"], r["status"]) for r in store.execute("SELECT invoice_no, status FROM dispatches")]
    assert left == [("X 3", "sent")]
    assert not any(os.path.exists(p) for p in (invoice, lr, extra))
    assert 'class="clear-all"' not in client().get("/").get_data(as_text=True)   # nothing left to clear


def test_clear_all_keeps_a_dispatch_whose_mail_already_went(store, queued):
    did, invoice, _ = queued
    db.log_mail(store, did, "FR", "a@x.com", "", "s", "", "", "sent", graph_message_id="<1>")
    response = client().post("/queue/clear", follow_redirects=True).get_data(as_text=True)
    assert "1 dispatch kept" in response and db.get_dispatch(store, did) is not None
    assert os.path.exists(invoice)
