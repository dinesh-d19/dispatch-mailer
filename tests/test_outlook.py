"""Mail goes out from Outlook, opened there by the MailStream helper.

Open in Outlook asks for a one-time ticket and hands the browser a mailstream:
link carrying it. The helper on the office PC fetches the mails with the
ticket, opens each in classic Outlook — the table as the body, every file
attached — and says so; only then is the mail logged and its files deleted.
Nothing is downloaded by the browser.
"""

import os
import time
from urllib.parse import parse_qs, urlsplit

import pytest

import app as webapp
import db
from tests.test_ephemeral_files import _attach, queued  # noqa: F401 — the fixture


def client():
    return webapp.app.test_client()


def handoff(*ids):
    reply = client().post("/outlook/handoff", data={"id": [str(i) for i in ids]})
    return reply


def ticket_of(reply):
    return parse_qs(urlsplit(reply.json["link"]).query)["ticket"][0]


def test_open_in_outlook_gives_a_mailstream_link_and_changes_nothing(store, queued):
    did, invoice, _ = queued
    reply = handoff(did)
    assert reply.status_code == 200 and reply.json["ok"] and reply.json["ids"] == [did]
    link = urlsplit(reply.json["link"])
    assert link.scheme == "mailstream" and link.path == "open"
    query = parse_qs(link.query)
    assert query["server"] == ["http://localhost"] and len(query["ticket"][0]) >= 40
    assert db.get_dispatch(store, did)["status"] == "ready" and os.path.exists(invoice)
    assert db.mail_log(store, did) == []


def test_the_helper_gets_the_table_and_the_files(store, queued):
    did, invoice, _ = queued
    client().post(f"/dispatch/{did}/recipients?next=pane",
                  data={"to": "buyer@example.com", "cc": "acc@example.com", "bcc": "boss@example-fans.com"})
    _attach(did, "DeliveryReceipt.pdf")
    ticket = ticket_of(handoff(did))
    helper = webapp.app.test_client()                          # no session: the ticket is its key
    data = helper.get(f"/helper/draft/{ticket}").json
    draft = data["drafts"][0]
    assert draft["to"] == "buyer@example.com" and draft["cc"] == "ops@example.com; acc@example.com"
    assert draft["bcc"] == "boss@example-fans.com" and draft["subject"]
    html = draft["html"]
    assert html.startswith("<!DOCTYPE html>") and "<table" in html and "Total Items" in html
    assert "border:1px solid #e5e7eb;padding:8px;" in html and "=tems" not in html
    names = [f["name"] for f in draft["files"]]
    assert names[0].startswith("Invoice") and names[-1] == "DeliveryReceipt.pdf"
    first = helper.get(draft["files"][0]["url"])
    assert first.status_code == 200 and first.data == open(invoice, "rb").read()
    assert 'attachment; filename="Invoice' in first.headers["Content-Disposition"]


def test_a_ticket_is_fetched_once(store, queued):
    did, _, _ = queued
    ticket = ticket_of(handoff(did))
    assert client().get(f"/helper/draft/{ticket}").status_code == 200
    again = client().get(f"/helper/draft/{ticket}")
    assert again.status_code == 404 and "already used" in again.json["error"]


def test_an_old_ticket_is_refused(store, queued, monkeypatch):
    did, _, _ = queued
    ticket = ticket_of(handoff(did))
    real = time.time
    monkeypatch.setattr(webapp.time, "time", lambda: real() + webapp.HANDOFF_SECONDS + 1)
    assert client().get(f"/helper/draft/{ticket}").status_code == 404


def test_a_made_up_ticket_gets_nothing(store, queued):
    did, _, _ = queued
    assert client().get("/helper/draft/not-a-ticket-at-all-xxxxxxxxxxxx").status_code == 404
    assert client().get(f"/helper/draft/nope/file/{did}/0").status_code == 404
    assert client().post("/helper/draft/nope/opened", data={"dispatch_id": did}).status_code == 404


def test_files_and_confirmation_need_a_fetched_ticket_for_that_mail(store, queued):
    did, _, _ = queued
    ticket = ticket_of(handoff(did))
    assert client().get(f"/helper/draft/{ticket}/file/{did}/0").status_code == 404   # not fetched yet
    client().get(f"/helper/draft/{ticket}")
    assert client().get(f"/helper/draft/{ticket}/file/{did + 999}/0").status_code == 404
    assert client().get(f"/helper/draft/{ticket}/file/{did}/99").status_code == 404


def test_once_outlook_has_it_it_is_logged_and_the_files_go(store, queued):
    did, invoice, lr = queued
    ticket = ticket_of(handoff(did))
    client().get(f"/helper/draft/{ticket}")
    status = client().get(f"/outlook/handoff/{ticket}/status").json
    assert status["fetched"] and status["confirmed"] == []
    done = client().post(f"/helper/draft/{ticket}/opened", data={"dispatch_id": did})
    assert done.json == {"ok": True}
    log = db.mail_log(store, did)[0]
    assert log["status"] == "opened_in_outlook" and log["graph_message_id"] == "via:helper"
    assert log["body"] == "" and "Invoice" in log["attachment_names"]
    d = db.get_dispatch(store, did)
    assert d["status"] == "sent" and d["files_purged_at"]
    assert not os.path.exists(invoice) and not os.path.exists(lr)
    assert client().get(f"/outlook/handoff/{ticket}/status").json["confirmed"] == [did]


def test_several_mails_on_one_ticket(store, queued, blank_file):
    did, _, _ = queued
    manual = int(urlsplit(client().post("/dispatch/new").headers["Location"]).query.split("open=")[1].split("&")[0])
    client().post(f"/dispatch/{manual}/recipients?next=pane", data={"to": "m@example.com", "cc": "", "bcc": ""})
    reply = handoff(did, manual)
    assert reply.json["ids"] == [did, manual]
    drafts = client().get(f"/helper/draft/{ticket_of(reply)}").json["drafts"]
    assert [d["dispatch_id"] for d in drafts] == [did, manual]


def test_a_held_mail_is_refused_with_the_reason(store, queued):
    did, invoice, _ = queued
    with store:
        store.execute("UPDATE dispatches SET lr_number = '' WHERE id = ?", (did,))
    db.refresh(store, did)
    reply = handoff(did)
    assert reply.status_code == 409 and "not ready" in reply.json["errors"][0]
    assert os.path.exists(invoice) and db.mail_log(store, did) == []


def test_it_cannot_be_opened_twice(store, queued):
    did, _, _ = queued
    ticket = ticket_of(handoff(did))
    client().get(f"/helper/draft/{ticket}")
    client().post(f"/helper/draft/{ticket}/opened", data={"dispatch_id": did})
    again = handoff(did)
    assert again.status_code == 409 and "already been opened in Outlook" in again.json["errors"][0]
    assert client().post(f"/helper/draft/{ticket}/opened", data={"dispatch_id": did}).status_code == 409
    assert len(db.mail_log(store, did)) == 1


def test_it_shows_as_in_outlook_not_as_sent(store, queued):
    did, _, _ = queued
    ticket = ticket_of(handoff(did))
    client().get(f"/helper/draft/{ticket}")
    client().post(f"/helper/draft/{ticket}/opened", data={"dispatch_id": did})
    pane = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    assert "IN OUTLOOK" in pane and "Opened in Outlook" in pane and ">SENT<" not in pane


def test_nothing_is_downloaded_any_more(store, queued):
    did, _, _ = queued
    assert client().post(f"/dispatch/{did}/outlook.eml").status_code == 404
    page = client().get("/").get_data(as_text=True)
    pane = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    assert f"outlookOpen([{did}], this)" in pane and "Open in Outlook (" in page
    assert "mail-chooser" not in page


def test_the_installer_carries_the_helper_and_only_this_servers_names(store, monkeypatch):
    monkeypatch.setattr(webapp, "ALLOWED_HOSTS", {"gatepass.example.ts.net", "192.168.1.45"})
    reply = client().get("/helper/install.cmd")
    text = reply.get_data(as_text=True)
    assert 'filename="Install MailStream helper.cmd"' in reply.headers["Content-Disposition"]
    assert text.startswith("@echo off\r\n") and "\r\n" in text and "\n" not in text.replace("\r\n", "")
    assert text.count("#==MAILSTREAM-PS==#") == 2                     # the command line, then the marker
    assert "$Allowed = @('192.168.1.45', 'gatepass.example.ts.net')" in text
    assert "New-Object -ComObject Outlook.Application" in text and "HKCU:\\Software\\Classes\\mailstream" in text
    assert "__HELPER_PS1__" not in text and "__ALLOWED_HOSTS__" not in text and "__LAUNCHER_VBS__" not in text
    assert all(ord(c) < 128 for c in text)                           # Windows PowerShell reads it as ANSI


def test_the_helper_page_says_how(store):
    page = client().get("/helper").get_data(as_text=True)
    assert "/helper/install.cmd" in page and "Always allow" in page and "Classic Outlook" in page


def test_the_mail_log_accepts_opened_in_outlook_on_an_old_database(tmp_path, monkeypatch):
    """A live database made before today has the old CHECK: it is rebuilt,
    every row kept, still append-only."""
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(open(db.SCHEMA_PATH).read()
                      .replace("'dry_run', 'opened_in_outlook'", "'dry_run'")
                      .replace(",\n    bcc_addrs TEXT NOT NULL DEFAULT ''\n);", "\n);"))
    old.execute("INSERT INTO dispatches (invoice_no, status) VALUES ('FR 1', 'sent')")
    old.execute("ALTER TABLE mail_log ADD COLUMN bcc_addrs TEXT NOT NULL DEFAULT ''")
    old.execute("INSERT INTO mail_log (dispatch_id, invoice_no, status, graph_message_id) VALUES (1, 'FR 1', 'sent', '<a>')")
    old.commit()
    old.close()
    monkeypatch.setattr(db, "DB_PATH", str(path))
    monkeypatch.setattr(db, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(db, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(db, "OUTBOX_DIR", str(tmp_path / "outbox"))
    db.init_db()
    conn = db.connect()
    assert [tuple(r) for r in conn.execute("SELECT invoice_no, status, graph_message_id FROM mail_log")] == [
        ("FR 1", "sent", "<a>")]
    db.log_mail(conn, 1, "FR 1", "a@x.com", "", "s", "", "", "opened_in_outlook")
    import pytest
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE mail_log SET subject = 'x'")
