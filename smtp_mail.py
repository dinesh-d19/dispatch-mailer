"""Sending through the office's own mailbox, by SMTP — free, no admin.

The dispatch mailbox (example-fans.com) is hosted by Yahoo Small Business Mail;
Outlook on the logistics team's PCs is only the program they read it in. So the
app sends the way Outlook itself does: it signs in to Yahoo's outgoing server
with the mailbox address and an app password, hands the mail over, and then
files a copy in the mailbox's Sent folder over IMAP — which is what makes it
show up in Sent Items in everybody's Outlook, exactly as if it had been sent
from there.

Nothing here costs anything or needs anybody's admin rights. What it needs is
an *app password*: Yahoo does not let a program sign in with the mailbox's own
password, and generates a separate one for each program instead. It lives in
storage/mail.env, never in the database and never on a page — the same promise
the settings screen makes for every credential.

Three things are deliberately forgiving and one is not:

  * If filing the Sent copy fails, the mail has still gone. That is logged and
    the dispatch is still marked sent; marking it failed would invite somebody
    to send it again.
  * The host names default to Yahoo's, so the mailbox address and the app
    password are the only two things anybody has to type.
  * Errors are put in words — "the app password was refused" — not SMTP codes.
  * A mail with a missing attachment is never sent without it.
"""

import email.utils
import imaplib
import mimetypes
import os
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage

import mailtext

# Yahoo Small Business Mail. Both were checked from this server on 26 Sep 2026:
# SMTP answers on 465 (SSL) and 587 (STARTTLS) and offers AUTH; the business
# IMAP host is the shared one, imap.bizmail.yahoo.com does not exist.
DEFAULTS = {
    "DISPATCH_SMTP_HOST": "smtp.bizmail.yahoo.com",
    "DISPATCH_SMTP_PORT": "465",
    "DISPATCH_IMAP_HOST": "imap.mail.yahoo.com",
    "DISPATCH_SENT_FOLDER": "",          # blank: found by asking the server
}
SECRET_KEYS = ("DISPATCH_SMTP_PASSWORD",)
ENV_FILE = "mail.env"
TIMEOUT = 60

# What the office calls each gap, rather than a variable name.
GAP_NAMES = {
    "sender_mailbox": "the sending mailbox address",
    "DISPATCH_SMTP_PASSWORD": "the Yahoo app password",
}


class SendError(Exception):
    """The mail did not go, and this is why, in words the office can act on."""


# --- configuration ------------------------------------------------------------

def setting(key):
    return (os.environ.get(key) or DEFAULTS.get(key, "")).strip()


def missing(settings):
    gaps = []
    if not (settings.get("sender_mailbox") or "").strip():
        gaps.append("sender_mailbox")
    if not setting("DISPATCH_SMTP_PASSWORD"):
        gaps.append("DISPATCH_SMTP_PASSWORD")
    return gaps


def missing_in_words(settings):
    return [GAP_NAMES.get(k, k) for k in missing(settings)]


def configured(settings):
    return not missing(settings)


def transport_for(settings):
    """A callable send_batch can hand one mail to, or None if not set up."""
    if not configured(settings):
        return None
    return lambda mail: send(mail, settings)


def save_credentials(path, password):
    """Write the app password to the env file, readable by this user only.

    Whatever else the file holds — a host somebody has overridden — is kept.
    The password is also put straight into this process's environment, so the
    very next Send uses it without a restart.
    """
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            lines = [l.rstrip("\n") for l in handle
                     if not l.strip().startswith("DISPATCH_SMTP_PASSWORD=")]
    lines.append(f"DISPATCH_SMTP_PASSWORD={password}")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)
    os.environ["DISPATCH_SMTP_PASSWORD"] = password


# --- the message --------------------------------------------------------------

def build_message(mail, settings, html_only=False):
    """One MIME message: plain text and the Word template's table, with the PDFs.

    Both forms of the body go, so a mail client that shows only text still gets
    something readable, and Outlook shows the table.

    html_only: the table alone, as a whole HTML document — for the draft handed
    to Outlook. With a plain-text copy beside it, a mail app opening the draft
    could take that copy and the mail went out with no table; with only the
    HTML there is nothing else to take.
    """
    sender = (mail.get("sender") or settings.get("sender_mailbox") or "").strip()
    name = (settings.get("sender_name") or "Acme").strip()

    message = EmailMessage()
    message["From"] = email.utils.formataddr((name, sender))
    message["To"] = ", ".join(mail["to"])
    if mail.get("cc"):
        message["Cc"] = ", ".join(mail["cc"])
    # smtplib's send_message delivers to Bcc and then leaves the header out of
    # what it transmits, so the other recipients never see it. The copy filed
    # in Sent keeps it, as Outlook's own does.
    if mail.get("bcc"):
        message["Bcc"] = ", ".join(mail["bcc"])
    message["Subject"] = mail["subject"]
    message["Date"] = email.utils.formatdate(localtime=True)
    domain = sender.split("@")[-1] if "@" in sender else None
    message["Message-ID"] = email.utils.make_msgid(domain=domain)

    # 8bit, not quoted-printable. Quoted-printable wraps long lines with a
    # trailing "=", and Outlook opening a saved draft read those wraps wrongly:
    # "Items" arrived as "=tems", "</td>" as "<=td>". The HTML is written in
    # short lines (mailtext.to_html), so it never needs wrapping at all.
    if html_only:
        message.set_content(mailtext.html_document(mail["body"], mail.get("table_labels", ())),
                            subtype="html", charset="utf-8", cte="8bit")
    else:
        message.set_content(mail["body"], charset="utf-8", cte="8bit")
        message.add_alternative(mailtext.to_html(mail["body"], mail.get("table_labels", ())),
                                subtype="html", charset="utf-8", cte="8bit")

    for attachment in mail.get("attachments", []):
        path = attachment["path"]
        if not os.path.exists(path):
            raise SendError(f"{attachment['name']} is missing from storage — "
                            "re-upload the scan and send again")
        kind = mimetypes.guess_type(attachment["name"])[0] or "application/octet-stream"
        maintype, subtype = kind.split("/", 1)
        with open(path, "rb") as handle:
            message.add_attachment(handle.read(), maintype=maintype, subtype=subtype,
                                   filename=attachment["name"])
    return message


# --- sending --------------------------------------------------------------------

def _connect():
    host, port = setting("DISPATCH_SMTP_HOST"), int(setting("DISPATCH_SMTP_PORT") or 465)
    context = ssl.create_default_context()
    if port == 465:
        return smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=context)
    server = smtplib.SMTP(host, port, timeout=TIMEOUT)
    server.starttls(context=context)
    return server


def send(mail, settings):
    """Send one mail and file a copy in Sent. Returns its Message-ID."""
    sender = (mail.get("sender") or settings.get("sender_mailbox") or "").strip()
    message = build_message(mail, settings)
    try:
        server = _connect()
        try:
            server.login(sender, setting("DISPATCH_SMTP_PASSWORD"))
            refused = server.send_message(message)
        finally:
            try:
                server.quit()
            except Exception:
                pass
    except Exception as exc:
        raise SendError(explain(exc, sender)) from exc
    if refused:
        raise SendError("Yahoo refused these addresses: "
                        + ", ".join(f"{a} ({c[1].decode(errors='replace')})"
                                    for a, c in refused.items()))

    # The mail has gone. A copy in Sent is what Outlook shows the team, but a
    # failure here must not turn a delivered mail into a "failed" one.
    try:
        save_to_sent(message, sender)
        mail["filed_in_sent"] = True
    except Exception as exc:
        # Told to the send path, which then keeps the invoice PDF: without the
        # Sent copy it would be the only one this side of the customer.
        mail["filed_in_sent"] = False
        print(f"dispatch-mailer: sent {message['Message-ID']} but could not file "
              f"it in Sent: {exc}")
    return message["Message-ID"]


def explain(exc, sender=""):
    """The failure in words the logistics team can act on."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ("Yahoo refused the sign-in for " + (sender or "the mailbox") +
                ". The app password is wrong, or it has been revoked — make a new "
                "one in Yahoo's account security settings and save it on the "
                "Settings screen. (The mailbox's normal password will not work "
                "here; Yahoo only accepts an app password.)")
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "Yahoo refused the customer's address — check it on the Customers screen."
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return (f"Yahoo would not send as {sender}. The sending address on the "
                "Settings screen must be the mailbox the app password belongs to.")
    if isinstance(exc, smtplib.SMTPDataError):
        text = exc.smtp_error.decode(errors="replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        return (f"Yahoo accepted the sign-in but not the mail ({exc.smtp_code}): {text}. "
                "This is usually a sending limit — wait an hour and send the rest; "
                "the ones already sent will not go twice.")
    # A server that accepts the connection and then never says hello comes back
    # as SMTPServerDisconnected("... timed out"), not as a timeout — same fault.
    if isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in str(exc).lower():
        return "Yahoo's mail server did not answer in time. Check the internet connection and send again."
    if isinstance(exc, (socket.gaierror, ConnectionError, OSError)):
        return f"Could not reach Yahoo's mail server ({exc}). Check the internet connection."
    return f"The mail was not sent: {exc}"


# --- the Sent folder -------------------------------------------------------------

def _sent_folder(imap):
    """The mailbox's Sent folder, as the server names it."""
    named = setting("DISPATCH_SENT_FOLDER")
    if named:
        return named
    status, folders = imap.list()
    names = []
    for raw in folders or []:
        line = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
        flagged = "\\Sent" in line
        name = line.rsplit(' "/" ', 1)[-1].rsplit(" ", 1)[-1].strip().strip('"')
        if flagged:
            return name
        names.append(name)
    for guess in ("Sent", "Sent Items", "Sent Messages"):
        if guess in names:
            return guess
    return "Sent"


def save_to_sent(message, sender):
    imap = imaplib.IMAP4_SSL(setting("DISPATCH_IMAP_HOST"), 993, timeout=TIMEOUT)
    try:
        imap.login(sender, setting("DISPATCH_SMTP_PASSWORD"))
        folder = _sent_folder(imap)
        status, detail = imap.append(f'"{folder}"', "\\Seen",
                                     imaplib.Time2Internaldate(time.time()),
                                     message.as_bytes())
        if status != "OK":
            raise RuntimeError(f"{folder}: {detail}")
    finally:
        try:
            imap.logout()
        except Exception:
            pass


# --- the settings screen's test button ---------------------------------------------

def test_connection(settings):
    """Sign in to both servers without sending anything. Returns (ok, lines)."""
    sender = (settings.get("sender_mailbox") or "").strip()
    gaps = missing_in_words(settings)
    if gaps:
        return False, ["Still needed: " + ", ".join(gaps) + "."]
    lines, ok = [], True
    try:
        server = _connect()
        try:
            server.login(sender, setting("DISPATCH_SMTP_PASSWORD"))
        finally:
            try:
                server.quit()
            except Exception:
                pass
        lines.append(f"Sending: signed in to {setting('DISPATCH_SMTP_HOST')} as {sender}.")
    except Exception as exc:
        return False, [explain(exc, sender)]
    try:
        imap = imaplib.IMAP4_SSL(setting("DISPATCH_IMAP_HOST"), 993, timeout=TIMEOUT)
        try:
            imap.login(sender, setting("DISPATCH_SMTP_PASSWORD"))
            lines.append(f"Sent copies: will be filed in “{_sent_folder(imap)}”, "
                         "so they show in Sent Items in Outlook.")
        finally:
            imap.logout()
    except Exception as exc:
        ok = True   # sending works; only the Sent copy would be missing
        lines.append(f"Sending works, but copies cannot be filed in Sent ({exc}). "
                     "Mails will still go; they just will not appear in Sent Items.")
    return ok, lines
