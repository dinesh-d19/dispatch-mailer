"""The transport that actually reaches a customer.

Nothing here touches the network. The HTTP session is injected, and the point
of most of these is the refusals: this is the one part of the app whose
mistakes cannot be taken back, so "it would not have sent" is the behaviour
worth pinning down.
"""

import base64
import json

import pytest

import graph


class FakeResponse:
    def __init__(self, status_code=202, payload=None, headers=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """Records the one request it is given."""

    def __init__(self, response=None):
        self.response = response or FakeResponse(headers={"request-id": "abc-123"})
        self.calls = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "json": json})
        return self.response


@pytest.fixture
def creds(monkeypatch):
    for key in graph.ENV_KEYS:
        monkeypatch.setenv(key, "x-" + key.lower())
    monkeypatch.setattr(graph, "token", lambda settings=None: "a-token")
    return {"sender_mailbox": "dispatch@acme.com"}


@pytest.fixture
def mail(tmp_path):
    pdf = tmp_path / "bundle.pdf"
    pdf.write_bytes(b"%PDF-1.4 scanned invoice and docket")
    return {
        "to": ["buyer@example.com"], "cc": [],
        "subject": "Dispatch Details — Invoice SN 262700297",
        "body": "Dear Sir/Madam,\n\nTotal Cartons\n2\n",
        "attachments": [{"path": str(pdf), "name": "Invoice SN 262700297.pdf"}],
        "sender": "dispatch@acme.com",
    }


# --- not set up is not sendable ---------------------------------------------

def test_nothing_sends_until_every_credential_is_there(monkeypatch):
    for key in graph.ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    settings = {"sender_mailbox": "dispatch@acme.com"}

    assert graph.configured(settings) is False
    assert graph.transport_for(settings) is None
    assert graph.missing(settings) == list(graph.ENV_KEYS)


def test_a_mailbox_without_credentials_is_still_not_sendable(monkeypatch):
    monkeypatch.setenv("DISPATCH_GRAPH_TENANT_ID", "t")
    monkeypatch.delenv("DISPATCH_GRAPH_CLIENT_ID", raising=False)
    monkeypatch.delenv("DISPATCH_GRAPH_CLIENT_SECRET", raising=False)
    assert graph.configured({"sender_mailbox": "x@y.com"}) is False


def test_credentials_without_a_mailbox_are_not_enough(monkeypatch):
    for key in graph.ENV_KEYS:
        monkeypatch.setenv(key, "set")
    assert graph.missing({"sender_mailbox": ""}) == ["sender_mailbox"]


# --- the env file ------------------------------------------------------------

def test_the_env_file_is_read_but_never_overrides_the_environment(tmp_path, monkeypatch):
    path = tmp_path / "graph.env"
    path.write_text("# credentials\n"
                    "DISPATCH_GRAPH_TENANT_ID=from-file\n"
                    'DISPATCH_GRAPH_CLIENT_ID="quoted-id"\n'
                    "\n"
                    "DISPATCH_GRAPH_CLIENT_SECRET=s3cret\n")
    monkeypatch.setenv("DISPATCH_GRAPH_TENANT_ID", "already-exported")
    monkeypatch.delenv("DISPATCH_GRAPH_CLIENT_ID", raising=False)
    monkeypatch.delenv("DISPATCH_GRAPH_CLIENT_SECRET", raising=False)

    graph.load_env_file(str(path))
    creds = graph.credentials()

    assert creds["DISPATCH_GRAPH_TENANT_ID"] == "already-exported"
    assert creds["DISPATCH_GRAPH_CLIENT_ID"] == "quoted-id"
    assert creds["DISPATCH_GRAPH_CLIENT_SECRET"] == "s3cret"


def test_a_missing_env_file_is_not_an_error(tmp_path):
    assert graph.load_env_file(str(tmp_path / "nope.env")) == []


# --- what actually goes to Microsoft ----------------------------------------

def test_the_scanned_bundle_goes_with_the_mail(creds, mail):
    session = FakeSession()
    graph.send(mail, creds, session=session)

    body = session.calls[0]["json"]["message"]
    files = [a for a in body["attachments"] if not a.get("isInline")]     # the fan mark rides inline
    assert len(files) == 1
    attached = files[0]
    assert attached["name"] == "Invoice SN 262700297.pdf"
    assert base64.b64decode(attached["contentBytes"]).startswith(b"%PDF")


def test_it_sends_as_the_office_mailbox(creds, mail):
    session = FakeSession()
    graph.send(mail, creds, session=session)
    assert session.calls[0]["url"].endswith("/users/dispatch@acme.com/sendMail")


def test_a_copy_is_kept_in_sent_items(creds, mail):
    """So the office can find what went out in Outlook, not only in this app."""
    session = FakeSession()
    graph.send(mail, creds, session=session)
    assert session.calls[0]["json"]["saveToSentItems"] is True


def test_the_body_goes_as_the_offices_table(creds, mail):
    """The Word template is a two-column table, so the mail is HTML."""
    mail["body"] = "Dear M/S X,\n\nTotal Cartons\n6\n\nRegards,\nVinay Sarode\n"
    session = FakeSession()
    graph.send(mail, creds, session=session)
    body = session.calls[0]["json"]["message"]["body"]
    assert body["contentType"] == "HTML"
    assert "<table" in body["content"] and ">Total Cartons</td>" in body["content"]


def test_the_graph_request_id_is_what_gets_logged(creds, mail):
    session = FakeSession(FakeResponse(202, headers={"request-id": "req-77"}))
    assert graph.send(mail, creds, session=session) == "req-77"


# --- refusals ----------------------------------------------------------------

def test_a_missing_scan_stops_the_mail(creds, mail):
    """A dispatch mail without its invoice is worse than one that did not go:
    nobody finds out."""
    mail["attachments"][0]["path"] = "/nowhere/gone.pdf"
    with pytest.raises(graph.GraphError) as caught:
        graph.send(mail, creds, session=FakeSession())
    assert "re-upload" in str(caught.value)


def test_an_oversized_bundle_is_named_not_discovered(creds, mail, tmp_path):
    big = tmp_path / "huge.pdf"
    big.write_bytes(b"%PDF" + b"0" * (graph.INLINE_ATTACHMENT_LIMIT + 1))
    mail["attachments"] = [{"path": str(big), "name": "Invoice.pdf"}]
    with pytest.raises(graph.GraphError) as caught:
        graph.send(mail, creds, session=FakeSession())
    assert "Re-scan" in str(caught.value) or "re-scan" in str(caught.value)


def test_no_sending_mailbox_is_refused_before_the_network(creds, mail):
    mail["sender"] = ""
    session = FakeSession()
    with pytest.raises(graph.GraphError):
        graph.send(mail, {"sender_mailbox": ""}, session=session)
    assert session.calls == []


@pytest.mark.parametrize("status, code, expect", [
    (403, "ErrorAccessDenied", "admin consent"),
    (404, "ResourceNotFound", "does not know the mailbox"),
    (429, "TooManyRequests", "will not go twice"),
    (500, "InternalError", "Microsoft refused the mail"),
])
def test_microsofts_refusals_are_put_in_words_the_office_can_act_on(
        creds, mail, status, code, expect):
    session = FakeSession(FakeResponse(
        status, payload={"error": {"code": code, "message": "no"}}))
    with pytest.raises(graph.GraphError) as caught:
        graph.send(mail, creds, session=session)
    assert expect in str(caught.value)


def test_an_expired_secret_says_so(monkeypatch):
    monkeypatch.setattr(graph, "_client", lambda settings=None: _Refusing(
        {"error": "invalid_client", "error_description": "AADSTS7000222: expired"}))
    with pytest.raises(graph.GraphError) as caught:
        graph.token({})
    assert "expired" in str(caught.value)


def test_consent_never_granted_says_so(monkeypatch):
    monkeypatch.setattr(graph, "_client", lambda settings=None: _Refusing(
        {"error": "unauthorized_client", "error_description": "AADSTS700016"}))
    with pytest.raises(graph.GraphError) as caught:
        graph.token({})
    assert "Grant admin consent" in str(caught.value) or "admin rights" in str(caught.value)


class _Refusing:
    def __init__(self, result):
        self.result = result

    def acquire_token_for_client(self, scopes):
        return self.result
