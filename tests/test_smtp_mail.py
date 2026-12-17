"""Sending through the office's Yahoo mailbox — against stand-in servers.

Nothing here reaches Yahoo. The SMTP and IMAP connections are replaced with
fakes that record what they are given, so these check what the app would hand
over, and what it does when Yahoo says no.
"""

import email
import os
import smtplib

import pytest

import send_worker
import smtp_mail


class FakeSMTP:
    instances = []
    refuse_login = False
    refuse_data = False

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.sent, self.logged_in = host, port, [], None
        FakeSMTP.instances.append(self)

    def login(self, user, password):
        if FakeSMTP.refuse_login:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.0 (#AUTH005) Too many bad auth attempts.")
        self.logged_in = (user, password)

    def send_message(self, message):
        if FakeSMTP.refuse_data:
            raise smtplib.SMTPDataError(554, b"Message not allowed - [PH01] Email not accepted")
        self.sent.append(message)
        return {}

    def quit(self):
        pass


class FakeIMAP:
    appended = []
    fail = False

    def __init__(self, host, port, timeout=None):
        self.host = host
        if FakeIMAP.fail:
            raise OSError("imap unreachable")

    def login(self, user, password):
        pass

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "Inbox"', b'(\\HasNoChildren \\Sent) "/" "Sent"']

    def append(self, folder, flags, when, data):
        FakeIMAP.appended.append((folder, flags, data))
        return "OK", [b"APPEND completed"]

    def logout(self):
        pass


@pytest.fixture
def yahoo(monkeypatch):
    FakeSMTP.instances, FakeSMTP.refuse_login, FakeSMTP.refuse_data = [], False, False
    FakeIMAP.appended, FakeIMAP.fail = [], False
    monkeypatch.setattr(smtp_mail.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(smtp_mail.imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setenv("DISPATCH_SMTP_PASSWORD", "abcdefghijklmnop")
    return {"sender_mailbox": "dinesh@example-fans.com", "sender_name": "Acme"}


@pytest.fixture
def mail(tmp_path):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 the signed invoice and the docket")
    return {"to": ["shubh@example.com"], "cc": [],
            "subject": "Acme Dispatch Information",
            "body": "Dear M/S SHUBH HOME FURNISHINGS,\n\nTotal Cartons\n6\n\nCourier\n"
                    "SM Express Logistics\n\nRegards,\nVinay Sarode\n",
            "attachments": [{"path": str(pdf), "name": "Invoice LP262700362.pdf"}],
            "sender": "dinesh@example-fans.com"}


# --- what goes to Yahoo -------------------------------------------------------------

def test_it_signs_in_to_yahoo_business_with_the_app_password(yahoo, mail):
    smtp_mail.send(mail, yahoo)
    server = FakeSMTP.instances[0]
    assert (server.host, server.port) == ("smtp.bizmail.yahoo.com", 465)
    assert server.logged_in == ("dinesh@example-fans.com", "abcdefghijklmnop")


def test_the_customer_gets_the_table_the_text_and_the_invoice(yahoo, mail):
    smtp_mail.send(mail, yahoo)
    message = email.message_from_bytes(FakeSMTP.instances[0].sent[0].as_bytes())
    assert message["From"] == "Acme <dinesh@example-fans.com>"
    assert message["To"] == "shubh@example.com"
    assert message["Subject"] == "Acme Dispatch Information"
    kinds = [part.get_content_type() for part in message.walk()]
    assert "text/plain" in kinds and "text/html" in kinds and "application/pdf" in kinds
    html = next(p for p in message.walk() if p.get_content_type() == "text/html").get_payload(decode=True)
    assert b"<table" in html and b">Total Cartons</td>" in html
    pdf = next(p for p in message.walk() if p.get_content_type() == "application/pdf")
    assert pdf.get_filename() == "Invoice LP262700362.pdf"
    assert pdf.get_payload(decode=True).startswith(b"%PDF")


def test_a_copy_is_filed_in_sent_so_outlook_shows_it(yahoo, mail):
    smtp_mail.send(mail, yahoo)
    folder, flags, data = FakeIMAP.appended[0]
    assert folder == '"Sent"' and flags == "\\Seen"
    assert b"Acme Dispatch Information" in data


def test_a_sent_copy_that_cannot_be_filed_does_not_fail_the_send(yahoo, mail):
    """The mail has gone. Calling it failed would invite sending it twice."""
    FakeIMAP.fail = True
    assert smtp_mail.send(mail, yahoo)          # a Message-ID, no exception
    assert FakeSMTP.instances[0].sent


def test_a_missing_scan_stops_the_mail(yahoo, mail):
    mail["attachments"][0]["path"] = "/nowhere/gone.pdf"
    with pytest.raises(smtp_mail.SendError):
        smtp_mail.send(mail, yahoo)
    assert not FakeSMTP.instances or not FakeSMTP.instances[0].sent


# --- when Yahoo says no ----------------------------------------------------------------

def test_a_refused_sign_in_says_to_make_a_new_app_password(yahoo, mail):
    FakeSMTP.refuse_login = True
    with pytest.raises(smtp_mail.SendError) as caught:
        smtp_mail.send(mail, yahoo)
    assert "app password" in str(caught.value)


def test_a_refused_mail_says_it_is_probably_a_limit(yahoo, mail):
    FakeSMTP.refuse_data = True
    with pytest.raises(smtp_mail.SendError) as caught:
        smtp_mail.send(mail, yahoo)
    assert "sending limit" in str(caught.value) and "will not go twice" in str(caught.value)


# --- set-up ---------------------------------------------------------------------------------

def test_nothing_can_send_without_the_address_and_app_password(monkeypatch):
    monkeypatch.delenv("DISPATCH_SMTP_PASSWORD", raising=False)
    assert smtp_mail.transport_for({"sender_mailbox": "dinesh@example-fans.com"}) is None
    assert smtp_mail.missing_in_words({"sender_mailbox": ""}) == [
        "the sending mailbox address", "the Yahoo app password"]


def test_the_app_password_is_kept_in_a_private_file(tmp_path, monkeypatch):
    monkeypatch.delenv("DISPATCH_SMTP_PASSWORD", raising=False)
    path = tmp_path / "mail.env"
    path.write_text("DISPATCH_SMTP_HOST=smtp.example\nDISPATCH_SMTP_PASSWORD=old\n")
    smtp_mail.save_credentials(str(path), "newpassword")
    text = path.read_text()
    assert "DISPATCH_SMTP_PASSWORD=newpassword" in text and "=old" not in text
    assert "DISPATCH_SMTP_HOST=smtp.example" in text           # the rest is kept
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert os.environ["DISPATCH_SMTP_PASSWORD"] == "newpassword"


def test_the_connection_test_sends_nothing(yahoo):
    ok, lines = smtp_mail.test_connection(yahoo)
    assert ok
    assert not FakeSMTP.instances[0].sent and not FakeIMAP.appended
    assert any("Sent" in line for line in lines)


# --- a batch, in the background ------------------------------------------------------------

def test_pressing_send_again_mid_batch_queues_nothing_twice(monkeypatch):
    """The worker is held on its first mail until the second press has
    happened, so this is about the queue and not about how fast a thread runs.
    (A dispatch pressed again *after* it has gone is refused further down, by
    mailer.build — see test_send.test_the_same_dispatch_cannot_be_mailed_twice.)"""
    import threading
    release, sent = threading.Event(), []

    def fake_send(conn, ids, dry_run, transport):
        release.wait(5)
        sent.append(ids[0])
        return {"sent": 1, "failed": 0, "skipped": 0, "errors": []}

    monkeypatch.setattr(send_worker.mailer, "send_batch", fake_send)
    monkeypatch.setattr(send_worker.db, "connect", lambda: type("C", (), {"close": lambda s: None})())
    first = send_worker.enqueue([1, 2, 3], dry_run=False, transport=object(), pause=0)
    again = send_worker.enqueue([2, 3, 4], dry_run=False, transport=object(), pause=0)
    release.set()
    assert send_worker.wait(10)

    assert (first, again) == (3, 1)             # only 4 was new
    assert sorted(sent) == [1, 2, 3, 4]
    assert send_worker.pending() == set()


def test_live_mails_are_spaced_out(monkeypatch):
    times = []
    monkeypatch.setattr(send_worker.mailer, "send_batch",
                        lambda conn, ids, dry_run, transport: times.append(__import__("time").time()) or
                        {"sent": 1, "failed": 0, "skipped": 0, "errors": []})
    monkeypatch.setattr(send_worker.db, "connect", lambda: type("C", (), {"close": lambda s: None})())
    send_worker.enqueue([11, 12], dry_run=False, transport=object(), pause=1)
    assert send_worker.wait(10)
    assert times[1] - times[0] >= 0.9


# --- the Send button, end to end ---------------------------------------------------------

# --- there is no dry run: every send is live ------------------------------------------

def test_there_is_no_dry_run_switch(store):
    import app as webapp
    client = webapp.app.test_client()
    assert client.post("/mode", data={"mode": "dry"}).status_code == 404
    page = client.get("/settings").get_data(as_text=True)
    assert 'name="dry_run"' not in page and "Dry run" not in page


def test_nothing_is_sent_through_yahoo_from_the_queue(store):
    """Mail goes out from Outlook now: the queue's old direct-send route is gone."""
    import app as webapp
    assert webapp.app.test_client().post("/send", data={"dispatch_id": "1"}).status_code in (404, 405)


def test_a_server_that_hangs_is_reported_as_not_answering():
    import smtplib
    import smtp_mail
    text = smtp_mail.explain(smtplib.SMTPServerDisconnected("Connection unexpectedly closed: timed out"))
    assert "did not answer in time" in text
