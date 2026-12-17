"""Sending through Microsoft Graph, as the office mailbox.

The app signs in as itself — an Azure app registration with `Mail.Send`
application permission — rather than as a person. That is what lets one click
send fifty mails without anybody being prompted, and what makes the mail come
from the office address rather than from whoever happened to be logged in.

Three things are worth knowing about this transport:

  * **It is the only thing that reaches a customer.** Everything else in this
    app can be undone. So it is deliberately the last piece to be wired up,
    and it stays unreachable until every credential is filled in — see
    `configured`. A half-filled settings screen sends nothing.
  * **Attachments go inline.** Graph accepts attachments inside the sendMail
    request up to a few megabytes; past that it needs an upload session
    against a draft, which is a different and much longer dance. A scanned
    bundle runs 150-700 KB, so inline is right — but the limit is checked and
    named rather than discovered as a 413 halfway through a batch.
  * **sendMail returns no message id.** It answers 202 with an empty body. So
    what is logged is the Graph request id from the response headers, which is
    what Microsoft support asks for, and `saveToSentItems` puts a real copy in
    the mailbox's Sent Items where the office can find it in Outlook.
"""

import base64
import mimetypes
import os

import msal
import requests

import mailtext

GRAPH = "https://graph.microsoft.com/v1.0"
AUTHORITY = "https://login.microsoftonline.com/{tenant}"
SCOPE = ["https://graph.microsoft.com/.default"]

# Graph's own ceiling on a sendMail request is 4 MB of JSON, and base64 costs
# a third on top of the file size. 3 MB of actual files leaves room for the
# body and the encoding overhead without arithmetic at the edge.
INLINE_ATTACHMENT_LIMIT = 3 * 1024 * 1024

# The credentials live in the environment, never in the database. The settings
# screen has promised that in writing since before this transport existed, and
# it is the right promise: a client secret in the settings table would be in
# every backup of the queue and one careless template away from a page.
ENV_KEYS = ("DISPATCH_GRAPH_TENANT_ID", "DISPATCH_GRAPH_CLIENT_ID",
            "DISPATCH_GRAPH_CLIENT_SECRET")

# Read into the environment at startup if present, so the office does not have
# to export three variables by hand every time the app restarts. Kept out of
# the database and readable only by the user running the app.
ENV_FILE = "graph.env"

# One MSAL client per credential set. MSAL keeps its own token cache inside the
# client and hands back the cached token until it is nearly expired, so making
# a new client for every mail would fetch a new token for every mail.
_clients = {}


class GraphError(Exception):
    """Graph refused, and this is what it said."""


def load_env_file(path):
    """Read KEY=value lines into the environment, if the file is there.

    Anything already exported wins, so a real environment variable is never
    overwritten by the file — that is what makes this safe to leave in place
    on a machine where the credentials come from somewhere else.
    """
    if not os.path.exists(path):
        return []
    loaded = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and value and not os.environ.get(key):
                os.environ[key] = value
                loaded.append(key)
    return loaded


def credentials():
    """The three values from the environment, whatever is there."""
    return {key: (os.environ.get(key) or "").strip() for key in ENV_KEYS}


# What each gap is called when the office is told about it, rather than the
# variable name, which means nothing to somebody looking at a settings screen.
GAP_NAMES = {
    "DISPATCH_GRAPH_TENANT_ID": "the tenant ID",
    "DISPATCH_GRAPH_CLIENT_ID": "the client ID",
    "DISPATCH_GRAPH_CLIENT_SECRET": "the client secret",
    "sender_mailbox": "the sending mailbox",
}


def missing(settings):
    """What is still needed before a mail can go out. Empty means ready."""
    gaps = [key for key, value in credentials().items() if not value]
    if not (settings.get("sender_mailbox") or "").strip():
        gaps.append("sender_mailbox")
    return gaps


def missing_in_words(settings):
    return [GAP_NAMES.get(key, key) for key in missing(settings)]


def configured(settings):
    return not missing(settings)


def transport_for(settings):
    """A callable `send_batch` can hand one mail to, or None if not set up.

    Returning None rather than raising is what keeps the decision in one
    place: `send_batch` already treats "no transport" as "do not send".
    """
    if not configured(settings):
        return None
    return lambda mail: send(mail, settings)


def _client(settings=None):
    creds = credentials()
    key = (creds["DISPATCH_GRAPH_TENANT_ID"], creds["DISPATCH_GRAPH_CLIENT_ID"])
    if key not in _clients:
        _clients[key] = msal.ConfidentialClientApplication(
            client_id=key[1],
            authority=AUTHORITY.format(tenant=key[0]),
            client_credential=creds["DISPATCH_GRAPH_CLIENT_SECRET"],
        )
    return _clients[key]


def token(settings=None):
    """An access token for the app itself.

    MSAL returns a cached one while it is still good, so this is cheap to call
    per mail and there is no expiry arithmetic here to get wrong.
    """
    result = _client().acquire_token_for_client(scopes=SCOPE)
    if "access_token" not in result:
        # The two that actually happen: a secret that has expired (they last a
        # year or two and then simply stop), and consent never granted, which
        # looks like a permissions error rather than a login one.
        raise GraphError(_auth_error(result))
    return result["access_token"]


def _auth_error(result):
    code = result.get("error", "unknown_error")
    description = (result.get("error_description") or "").splitlines()
    detail = description[0] if description else ""
    if code == "invalid_client":
        return ("Microsoft rejected the client secret — it is wrong, or it has "
                f"expired and needs reissuing in Azure. ({detail})")
    if code == "unauthorized_client":
        return ("This app registration is not allowed to send mail. Somebody "
                "with admin rights has to grant the Mail.Send application "
                f"permission and click 'Grant admin consent'. ({detail})")
    return f"Microsoft would not sign the app in: {code}. {detail}"


def attachments_for(mail):
    """The files, base64'd the way Graph wants them.

    Raises rather than silently dropping one: a dispatch mail without its
    invoice is worse than a mail that did not go, because nobody finds out.
    """
    out, total = [], 0
    for attachment in mail.get("attachments", []):
        path = attachment["path"]
        if not os.path.exists(path):
            raise GraphError(f"{attachment['name']} is missing from storage "
                             f"({path}) — re-upload the scan and send again")
        with open(path, "rb") as handle:
            content = handle.read()
        total += len(content)
        out.append({
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": attachment["name"],
            "contentType": mimetypes.guess_type(attachment["name"])[0] or "application/octet-stream",
            "contentBytes": base64.b64encode(content).decode("ascii"),
        })

    if total > INLINE_ATTACHMENT_LIMIT:
        raise GraphError(
            f"the attachments come to {total / 1024 / 1024:.1f} MB, over the "
            f"{INLINE_ATTACHMENT_LIMIT / 1024 / 1024:.0f} MB a single mail can "
            "carry. Re-scan the bundle at a lower resolution and send again"
        )
    return out


def message_for(mail):
    """The Graph message body for one dispatch mail."""
    return {
        "message": {
            "subject": mail["subject"],
            # HTML, because the office's template is a table: label on the
            # left, value on the right, as in Acme_Dispatch_Invoice.docx.
            # The body is kept as editable text and laid out here, at the last
            # moment, so what is edited and what is sent cannot drift apart.
            "body": {"contentType": "HTML",
                     "content": mailtext.to_html(mail["body"], mail.get("table_labels", ()))},
            "toRecipients": [{"emailAddress": {"address": a}} for a in mail["to"]],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in mail["cc"]],
            "bccRecipients": [{"emailAddress": {"address": a}} for a in mail.get("bcc", [])],
            "attachments": attachments_for(mail),
        },
        # So the office can find what went out in Outlook itself, not only in
        # this app's log.
        "saveToSentItems": True,
    }


def send(mail, settings, session=None):
    """Send one mail. Returns the Graph request id, or raises GraphError."""
    sender = (mail.get("sender") or settings.get("sender_mailbox") or "").strip()
    if not sender:
        raise GraphError("no sending mailbox is set on the settings screen")

    http = session or requests
    response = http.post(
        f"{GRAPH}/users/{sender}/sendMail",
        headers={"Authorization": f"Bearer {token(settings)}",
                 "Content-Type": "application/json"},
        json=message_for(mail),
        timeout=60,
    )

    if response.status_code not in (200, 202):
        raise GraphError(_send_error(response, sender))
    return response.headers.get("request-id", "")


def _send_error(response, sender):
    """Graph's refusal, in words the office can act on."""
    try:
        error = response.json().get("error", {})
        code = error.get("code", "")
        message = error.get("message", "")
    except ValueError:
        code, message = "", (response.text or "")[:200]

    if response.status_code == 403:
        return ("Microsoft refused: this app is not permitted to send as "
                f"{sender}. Check the Mail.Send permission has admin consent, "
                f"and that the mailbox address is right. ({code} {message})")
    if response.status_code == 404:
        return (f"Microsoft does not know the mailbox {sender}. Check the "
                f"sending address on the settings screen. ({code})")
    if response.status_code == 429:
        return ("Microsoft is rate-limiting this mailbox. Wait a few minutes "
                "and send the rest — the ones already sent are logged and "
                "will not go twice.")
    return f"Microsoft refused the mail ({response.status_code} {code}): {message}"
