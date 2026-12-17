"""Turning ticked queue rows into mails.

Two halves, deliberately separate:

  * `build` — works out what would be sent for one dispatch: recipients,
    subject, body, attachment paths. Pure, no side effects, no network.
  * `send_batch` — walks the ticked rows, calls `build`, and hands each one to
    a transport. Every attempt is written to the mail log, whatever happens.

The transport is chosen by the `dry_run` setting. Dry run writes the mail to
storage/outbox as a readable .txt and logs it as `dry_run`; it never touches
the network. It is the default, and it stays the default until somebody turns
it off on the settings screen.

A failure is per-row and never aborts the batch: fifty mails where the eleventh
customer has a bad address must still deliver the other forty-nine.
"""

import html
import os
import time

import re

import db
import freight
import mailtext


class NotConfigured(Exception):
    """Live sending was asked for before it could work."""


def build(conn, dispatch_id):
    """Everything needed to send one dispatch, or a reason it cannot be sent.

    Returns a dict with `problem` set when the row must not go out. The queue
    has checked all of this already; it is checked again here because this is
    the last gate before a customer's inbox, and a row can go stale between
    the page being drawn and the button being pressed.
    """
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        return {"problem": "the dispatch no longer exists"}

    items = db.get_items(conn, dispatch_id)
    settings = db.get_settings(conn)
    customer = None
    if dispatch["customer_id"]:
        customer = conn.execute(
            "SELECT * FROM customers WHERE id = ?", (dispatch["customer_id"],)
        ).fetchone()

    reasons = db.hold_reasons(conn, dispatch, items, customer, settings)
    if reasons:
        return {"problem": "; ".join(reasons), "dispatch": dispatch}

    values = mailtext.values_for(dispatch, items, customer,
                                 signature=settings.get("mail_signature", ""))
    rows = mail_rows(dispatch, settings, values)
    attachments = all_attachments(conn, dispatch)

    return {
        "problem": None,
        "dispatch": dispatch,
        # The dispatch's own addresses where set on the pane, else the
        # customer's; several of each allowed.
        "to": db.recipients(dispatch, customer)[0],
        # The default CC from Settings rides on every mail, then the mail's own.
        "cc": db.with_default_cc(db.recipients(dispatch, customer)[1], settings),
        # Blind copies: they receive the mail, and nobody else sees they did.
        "bcc": db.bcc_for(dispatch, customer),
        # An edited mail for this dispatch wins over the template. Wording is
        # otherwise per courier where one has its own — Blue Dart's quotes the
        # waybill and its date and leaves out the courier charge, which is not
        # billed for them — and the general template where it does not.
        #
        # Either way it goes through the same placeholder pass, so whatever is
        # left of them in an edited mail stays live.
        "subject": mailtext.render(_wording(dispatch, settings, "mail_subject"), values),
        "body": mailtext.with_footer(mailtext.render(
            mailtext.compose(_wording(dispatch, settings, "mail_body"), rows), values)),
        # So a row somebody added — a label this app did not write — is laid out
        # as a table row and not as a loose line under the table.
        "table_labels": [r["label"] for r in rows if r["value"]],
        "attachments": attachments,
        "sender": settings.get("sender_mailbox", ""),
        "freight_missing": freight_missing(dispatch, rows),
    }


# The couriers whose freight the office always quotes (6 Oct 2026). For them a
# mail with no freight is usually one somebody forgot to finish — but not
# always, so it is asked about, never held back.
FREIGHT_EXPECTED = ("SM Express", "Delhivery")


def freight_missing(dispatch, rows):
    """True when an SM Express or Delhivery mail would go with no freight: the
    row missing, left empty, or nought. Words typed there ("N/A", "Paid by
    customer") are the office's own decision and count as an answer."""
    if freight.courier_for(dispatch["courier_name"]) not in FREIGHT_EXPECTED:
        return False
    value = next((r["value"] for r in rows if r.get("key") == "freight"), "")
    value = (value or "").strip()
    if not value:
        return True
    digits = re.sub(r"[^\d.]", "", value.replace("/-", ""))
    if not re.search(r"\d", value):
        return False                                  # words: an answer
    try:
        return float(digits.strip(".") or 0) == 0
    except ValueError:
        return False


def mail_rows(dispatch, settings, values):
    """The mail's table for this dispatch, row by row, each with its value."""
    try:
        raw = dispatch["mail_table"]
    except (IndexError, KeyError):
        raw = ""
    return mailtext.resolve_rows(mailtext.stored_rows(raw), values,
                                 db.freight_applies(dispatch["courier_name"]) or bool(db._field(dispatch, "manual")),
                                 db.freight_locked(dispatch["courier_name"]) and not db._field(dispatch, "manual"))


def _wording(dispatch, settings, base, values=None):
    """The text this dispatch's mail is built from.

    A mail somebody has edited is used as they wrote it; its table rows are
    then replaced by the dispatch's own (mail_rows, mailtext.compose), so an
    item added on the pane or cartons corrected in Edit details reach it.
    """
    override = (dispatch[f"{base}_override"] or "").strip()
    if override:
        return override
    return db.template_for(settings, base, dispatch["courier_name"])


def _attachments(dispatch):
    """The files that go on the mail, named the way a customer should see them.

    Two things happen here that matter:

    * The stored filename is internal — "invoice-01120304-1a2b3c4d.pdf". Each
      file goes out under the name it was uploaded with, exactly —
      "LP262700381 - EXIM SEATINGS.pdf" (1 Oct 2026). Only a file with no
      uploaded name on record (uploaded before that) falls back to one made
      from the invoice: "Invoice LP 262700381.pdf".
    * The same file is never attached twice. What the office uploads is often
      one bundle — the signed invoice scanned with the courier's waybill behind
      it — and if that bundle is also filed as the LR copy, the customer would
      otherwise receive two identical PDFs.
    """
    out = []
    seen = set()
    invoice = db.attachment_invoice(dispatch)
    wanted = [
        (invoice, _uploaded_name(dispatch, invoice), _label("Invoice", dispatch["invoice_no"])),
        (dispatch["lr_copy_path"], _field(dispatch, "lr_copy_name"), _label("LR", dispatch["lr_number"])),
    ]
    for path, uploaded, label in wanted:
        if not path:
            continue
        key = os.path.realpath(path)
        if key in seen:
            continue
        seen.add(key)
        extension = os.path.splitext(path)[1].lower() or ".pdf"
        out.append({"path": path, "name": uploaded or f"{label}{extension}"})
    return out


def _uploaded_name(dispatch, path):
    """The uploaded name of whichever file is the invoice on the mail."""
    if path and path == dispatch["invoice_scan_path"]:
        if path != dispatch["invoice_pdf_path"]:
            return _field(dispatch, "invoice_scan_name")
    return _field(dispatch, "invoice_pdf_name")


def _field(row, key):
    """A column that an old row (or a test's dict) may not have."""
    try:
        return (row[key] or "").strip()
    except (KeyError, IndexError):
        return ""


def all_attachments(conn, dispatch):
    """The invoice and LR copy, where there are those, and then any file
    attached by hand — each once, under the name it was attached with."""
    out = _attachments(dispatch)
    seen = {os.path.realpath(a["path"]) for a in out}
    for f in db.dispatch_files(conn, dispatch["id"]):
        key = os.path.realpath(f["path"])
        if key not in seen:
            seen.add(key)
            out.append({"path": f["path"], "name": f["name"]})
    return out


def _label(prefix, reference):
    """'Invoice FR 262702382', or just 'Invoice' when there is no number."""
    reference = (reference or "").strip()
    return f"{prefix} {reference}" if reference else prefix


def send_batch(conn, dispatch_ids, dry_run=True, transport=None):
    """Send each ticked row. Returns a summary dict.

    `transport` is injected so tests never reach the real Graph API. It is
    called as transport(mail) and must return a message id or raise.
    """
    results = {"sent": 0, "failed": 0, "skipped": 0, "errors": []}

    for dispatch_id in dispatch_ids:
        mail = build(conn, dispatch_id)
        dispatch = mail.get("dispatch")
        invoice_no = dispatch["invoice_no"] if dispatch is not None else ""

        if mail["problem"]:
            results["skipped"] += 1
            results["errors"].append(f"{invoice_no or dispatch_id}: {mail['problem']}")
            continue

        names = ", ".join(a["name"] for a in mail["attachments"])

        if dry_run:
            path = _write_outbox(mail, invoice_no)
            db.log_mail(
                conn, dispatch_id, invoice_no, ", ".join(mail["to"]), ", ".join(mail["cc"]),
                mail["subject"], mail["body"], names, "dry_run", bcc_addrs=", ".join(mail.get("bcc", [])),
                graph_message_id=f"dry-run:{os.path.basename(path)}",
            )
            results["sent"] += 1
            continue

        if transport is None:
            raise NotConfigured(
                "live sending is not wired up yet — leave dry run switched on"
            )

        try:
            message_id = transport(mail)
        except Exception as exc:
            db.log_mail(
                conn, dispatch_id, invoice_no, ", ".join(mail["to"]), ", ".join(mail["cc"]),
                mail["subject"], mail["body"], names, "failed", error=str(exc),
                bcc_addrs=", ".join(mail.get("bcc", [])),
            )
            db.mark_failed(conn, dispatch_id)
            db.refresh(conn, dispatch_id)
            results["failed"] += 1
            results["errors"].append(f"{invoice_no}: {exc}")
            continue

        db.log_mail(
            conn, dispatch_id, invoice_no, ", ".join(mail["to"]), ", ".join(mail["cc"]),
            mail["subject"], mail["body"], names, "sent", graph_message_id=message_id or "",
            bcc_addrs=", ".join(mail.get("bcc", [])),
        )
        db.mark_sent(conn, dispatch_id)
        db.refresh(conn, dispatch_id)
        # Gone, and filed in Sent: the invoice and attachments are deleted from
        # here. Should the Sent copy have failed, they are kept — the Sent
        # folder is meant to be the record, and then it is not.
        if mail.get("filed_in_sent", True):
            db.purge_sent_files(conn, dispatch_id)
        results["sent"] += 1

    return results


def _write_outbox(mail, invoice_no):
    """A dry-run mail, written the way it would be read.

    Plain text with the headers on top, so the whole day's queue can be checked
    by opening a folder rather than by querying the database.
    """
    os.makedirs(db.OUTBOX_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(c if c.isalnum() else "-" for c in (invoice_no or "no-invoice"))
    path = os.path.join(db.OUTBOX_DIR, f"{stamp}-{safe}.txt")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f"From: {mail['sender'] or '(sender mailbox not set)'}\n")
        handle.write(f"To: {', '.join(mail['to'])}\n")
        if mail["cc"]:
            handle.write(f"Cc: {', '.join(mail['cc'])}\n")
        if mail.get("bcc"):
            handle.write(f"Bcc: {', '.join(mail['bcc'])}\n")
        handle.write(f"Subject: {mail['subject']}\n")
        handle.write("Attachments:\n")
        for attachment in mail["attachments"]:
            # Its own name, not `path`: reusing that one pointed the rest of this
            # function at the last attachment, so the .html went next to the
            # uploaded PDF and the log recorded the PDF as the outbox file.
            attached = attachment["path"]
            size = os.path.getsize(attached) if os.path.exists(attached) else 0
            handle.write(f"  {attachment['name']}  ({size / 1024:.0f} KB)"
                         f"  [{os.path.basename(attached)}]\n")
        handle.write("\n" + "-" * 68 + "\n\n")
        handle.write(mail["body"])
    # Beside it, the mail as the customer will actually see it — the table.
    # Open the .html in a browser to check the layout before going live.
    with open(path[:-4] + ".html", "w", encoding="utf-8") as handle:
        handle.write("<!doctype html><meta charset='utf-8'>"
                     f"<title>{html.escape(mail['subject'])}</title>"
                     f"<p style='font-family:Calibri,Arial,sans-serif'><b>Sub: "
                     f"{html.escape(mail['subject'])}</b></p>"
                     + mailtext.to_html(mail["body"], mail.get("table_labels", ())))
    return path
