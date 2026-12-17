"""Acme Dispatch Mailer — routes.

The queue is the app. Everything else (settings, the customers, the mail log)
exists to get rows on the queue from red to green.

Screens
    /                the queue: today's dispatches, tick and send
    /customers       the customer book, and the stubs waiting for an email
    /settings        sender mailbox and the destination cities
    /log             the mail log, append-only
    /dispatch/<id>   an old link to one dispatch: the queue, with it open

Inline edits (LR number, dispatch date, a missing email) post over htmx and
return just the row that changed, so typing into row 40 does not scroll row 1
back into view.
"""

import email.policy
import json
import re
import os
import sys
import secrets
import threading
import time
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

from flask import (Flask, abort, flash, g, has_request_context, redirect,
                   render_template, request, send_file, session, url_for)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "parsing"))

import categorise
import db
import graph
import send_worker
import smtp_mail
import fmt
import couriers
import email_parser
import freight
import invoice_parser
import mailer
import ocr_worker
import scan_reader
import mailtext
import sso

app = Flask(__name__)


# The stylesheet and scripts, gzipped (26 Oct 2026). The office link goes from
# Tailscale Funnel straight to this app, with nothing in between to compress,
# and every page load sent the 216 KB stylesheet as it is. Each file is
# compressed once and kept, keyed by its modification time.
_GZIPPED = {}
_GZIP_TYPES = ("text/css", "application/javascript", "text/javascript")


def asset(filename):
    """A static file's URL carrying its modification time — "style.css?v=…" —
    so a browser can keep it for good and still gets a new one the moment it
    changes. Every page load used to ask again for every script and the
    stylesheet: five round trips, each of them seconds on the public link
    (26 Oct 2026)."""
    try:
        version = int(os.path.getmtime(os.path.join(app.static_folder, filename)))
    except OSError:
        version = 0
    return url_for("static", filename=filename, v=version)


@app.after_request
def _cache_static(response):
    """Versioned files (asset()) are kept a year without asking again; any
    other static file — the logo the stylesheet points at — for a day."""
    if request.endpoint == "static" and response.status_code in (200, 304):
        response.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if request.args.get("v")
                                             else "public, max-age=86400")
    return response


@app.after_request
def _gzip_static(response):
    import gzip as _gzip
    if (request.endpoint != "static" or response.status_code != 200
            or response.mimetype not in _GZIP_TYPES
            or "gzip" not in (request.headers.get("Accept-Encoding") or "")
            or response.headers.get("Content-Encoding")):
        return response
    path = os.path.join(app.static_folder, request.view_args.get("filename", ""))
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return response
    cached = _GZIPPED.get(path)
    if cached is None or cached[0] != stamp:
        response.direct_passthrough = False
        cached = (stamp, _gzip.compress(response.get_data(), 6))
        _GZIPPED[path] = cached
    response.direct_passthrough = False
    response.set_data(cached[1])
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Length"] = str(len(cached[1]))
    response.vary.add("Accept-Encoding")
    return response


def _secret_key():
    """The session-signing key. DISPATCH_SECRET_KEY wins; otherwise
    storage/secret_key, made on first start and readable by this user only, so
    sessions survive a restart and the key is never a value in the source."""
    from_env = (os.environ.get("DISPATCH_SECRET_KEY") or "").strip()
    if from_env:
        return from_env
    path = os.path.join(db.STORAGE_DIR, "secret_key")
    if not os.path.exists(path):
        os.makedirs(db.STORAGE_DIR, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_hex(32))
    with open(path, encoding="utf-8") as handle:
        return handle.read().strip()


app.secret_key = _secret_key()
app.config["MAX_CONTENT_LENGTH"] = 60 * 1024 * 1024  # a batch of invoice PDFs
app.config.update(
    # Its own name: on one machine Gatepass's "session" cookie would otherwise
    # be overwritten by this one, and the other way about.
    SESSION_COOKIE_NAME="mailstream_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("MAILSTREAM_HTTPS") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)

# Where accounts live. Signing in, switching app and signing out all happen there.
#
# The office reaches the server three ways — the LAN address, its .local name,
# and the Tailscale name — and Gatepass is at the same name on 443 as MailStream
# is on 10000. So the way back to Gatepass is the name this request came in on:
# someone on https://192.168.1.45:10000 goes back to https://192.168.1.45, not
# out through the internet to the Tailscale name. Only names listed in
# MAILSTREAM_ALLOWED_HOSTS are followed — a Host header is whatever the client
# says it is, and a sign-in must never be sent somewhere else on its say-so.
# MAILSTREAM_GATEPASS_URL set to a URL (not "auto") fixes it instead.
GATEPASS_URL = (os.environ.get("MAILSTREAM_GATEPASS_URL") or "auto").rstrip("/")
GATEPASS_DEFAULT = "https://gatepass.example.ts.net"
ALLOWED_HOSTS = {h.strip().lower() for h in (os.environ.get("MAILSTREAM_ALLOWED_HOSTS") or "").split(",")
                 if h.strip()}


def _gatepass_base():
    if GATEPASS_URL != "auto":
        return GATEPASS_URL
    if has_request_context():
        host = (request.host or "").rsplit(":", 1)[0].lower() if not (request.host or "").endswith("]") \
            else (request.host or "").lower()
        if host in ALLOWED_HOSTS:
            return f"https://{host}"
    return GATEPASS_DEFAULT


def gatepass(path, **query):
    return _gatepass_base() + path + (("?" + urlencode(query)) if query else "")


# ---------------------------------------------------------------------------
# Signing in — through Gatepass, never here
# ---------------------------------------------------------------------------

# Pages that must answer without a session: the door itself, and its files.
OPEN_ENDPOINTS = {"static", "sso_sign_in", "helper_draft", "helper_file", "helper_opened"}


@app.before_request
def _require_sign_in():
    """Every page needs somebody signed in through Gatepass.

    Not signed in (or the session ran out): back to Gatepass's login. An htmx
    request is answered 401 with HX-Redirect, so the whole page goes there
    rather than a login form landing inside the pane.
    """
    if app.config.get("LOGIN_DISABLED"):
        g.user = {"user_id": "test", "name": "Test User", "email": "test@example.com"}
        return None
    if request.endpoint in OPEN_ENDPOINTS:
        return None
    user = session.get("user")
    if user:
        g.user = user
        return None
    login = gatepass("/login", next="/")
    if request.headers.get("HX-Request") == "true":
        response = app.response_class("", status=401)
        response.headers["HX-Redirect"] = login
        return response
    if request.method != "GET" or request.path.startswith("/dispatch/"):
        return ("Signed out — sign in again through Gatepass.", 401)
    return redirect(login)


@app.before_request
def _block_cross_site_writes():
    """Refuse a state-changing request that came from another site — the same
    rule Gatepass keeps. A browser always sends Origin on a cross-site POST and
    cannot leave it out, so a mismatch is proof of forgery; a missing one is a
    same-site form from an old browser, or a command-line client."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if source and urlsplit(source).netloc != request.host:
        abort(403, "cross-site request blocked")
    return None


@app.context_processor
def _signed_in_user():
    user = g.get("user") or {}
    name = (user.get("name") or user.get("email") or "").strip()
    words = [w for w in name.replace(".", " ").split() if w[:1].isalnum()]
    initials = ((words[0][0] + (words[-1][0] if len(words) > 1 else words[0][1:2]))
                if words else "?").upper()
    return {"current_user": user or None, "user_initials": initials,
            "gatepass_chooser": gatepass("/select-app")}


@app.route("/auth/sso")
def sso_sign_in():
    """Gatepass sends the browser here with a signed token. A good one starts a
    session here; anything else says why, with the way back to Gatepass."""
    try:
        claims = sso.verify(request.args.get("token", ""), sso.load_secret(db.STORAGE_DIR))
    except sso.InvalidToken as exc:
        return render_template("_signin_failed.html", reason=str(exc),
                               login=gatepass("/login", next="/"),
                               chooser=gatepass("/select-app")), 403
    session.clear()
    session.permanent = True
    session["user"] = {"user_id": str(claims["user_id"]),
                       "name": str(claims.get("name") or "")[:120],
                       "email": str(claims.get("email") or "")[:200]}
    return redirect(url_for("queue"))


@app.route("/auth/logout", methods=["POST"])
def sso_sign_out():
    """Ends the session here, then Gatepass's, and lands on its login — on a
    shared office PC, Logout has to mean signed out of both."""
    session.clear()
    return redirect(gatepass("/logout/sso"))


def short_reason(reason):
    """What the box beside a missing field is called in "things before this can
    go". The full sentence is what the dispatch is held on, and what a failed
    send reports; beside a box to type in, the field's name says enough."""
    if "LR number is handwritten" in reason or reason == "LR number missing":
        return "LR number"
    if "courier could not be identified" in reason:
        return "Logistics Partner"
    if reason == "dispatch date missing":
        return "Dispatch Date"
    if "check the dispatch date" in reason:
        return "Dispatch Date — " + reason.split("—", 1)[1].strip()
    if "no email address on file" in reason:
        return "Email address"
    if "check the customer's name" in reason:
        name = re.search(r"\u201c(.*?)\u201d", reason)
        return f"Customer's name — \u201c{name.group(1)}\u201d enter the correct one." if name else "Customer's name"
    return reason


def reason_field(reason):
    """The box on the pane a hold points at, as (field, badge, chip label) — or
    None for a hold no single box settles (a duplicate invoice, a file)."""
    if "no email address on file" in reason or reason == "add at least one To address":
        return "to", "Required to send", "Email address"
    if "check the customer's name" in reason:
        return "customer_name", "Check the spelling", "Customer's name"
    if "invoice number could not be read" in reason:
        if "already in the queue" in reason:
            return "invoice_no", "Possible duplicate", "Possible duplicate"
        return "invoice_no", "Required to send", "Invoice number"
    if "invoice date could not be read" in reason:
        return "invoice_date", "Required to send", "Invoice date"
    if "invoice total could not be read" in reason:
        return "invoice_total", "Required to send", "Invoice total"
    if reason == "dispatch date missing":
        return "dispatch_date", "Required to send", "Dispatch date"
    if "check the dispatch date" in reason:
        return "dispatch_date", "Check the year", "Dispatch date"
    if "LR number is handwritten" in reason:
        return "lr_number", "Handwritten — type it in", "LR number"
    if reason == "LR number missing":
        return "lr_number", "Required to send", "LR number"
    if "courier could not be identified" in reason:
        return "courier_name", "Required to send", "Logistics Partner"
    if "number of boxes is not known" in reason:
        return "box_count", "Required to send", "Cartons"
    if "freight is not in the mail yet" in reason:
        return "freight", "Required to send", "Freight"
    if "not categorised" in reason:
        return "category", "Pick a category", "Item category"
    if "quantity could not be read" in reason:
        return "quantity", "Type the quantity", "Item quantity"
    return None


def missing_fields(reasons):
    """{field: badge} for every box on the pane that a hold points at."""
    found = {}
    for reason in reasons or ():
        hit = reason_field(reason)
        if hit and hit[0] not in found:
            found[hit[0]] = hit[1]
    return found


app.jinja_env.filters["short_reason"] = short_reason
app.jinja_env.globals.update(reason_field=reason_field, missing_fields=missing_fields)
app.jinja_env.globals.update(
    is_sending=send_worker.is_sending,
    money=fmt.money,
    date_out=fmt.date_out,
    stamp_out=fmt.stamp_out,
    asset=asset,
    doc_mismatch=db.document_mismatch,
    date_short=fmt.date_short,
    CATEGORY_LABELS=categorise.CATEGORY_LABELS,
    CATEGORY_PLURALS=categorise.CATEGORY_PLURALS,
    CATEGORIES=categorise.CATEGORIES,
    COURIER_NAMES=[c["name"] for c in couriers.COURIERS],
    learned_couriers=lambda: couriers.LEARNED,
    plural=fmt.plural,
)


_started = False


@app.before_request
def _ensure_db():
    global _started
    if not os.path.exists(db.DB_PATH):
        db.init_db()
    if not _started:
        _started = True
        # Under gunicorn nothing runs app.py's __main__, so the schema and its
        # migrations are brought up to date here, once, on the first request.
        db.init_db()
        conn = db.connect()
        db._load_learned(db.learned_couriers(conn))
        # Any stored file no dispatch uses any more — a crash half-way through
        # an upload — goes. An hour's grace, for an upload still arriving.
        db.purge_orphan_uploads(conn)
        conn.close()
        # Anything left mid-read by a restart, picked back up.
        ocr_worker.requeue_unfinished()


def _conn():
    return db.connect()


def _is_htmx():
    return request.headers.get("HX-Request") == "true"


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------

@app.route("/")
def queue():
    conn = _conn()
    status = request.args.get("status", "open")
    search = (request.args.get("q") or "").strip()
    summary = _queue_summary(conn, status, search)
    rows, settings, counts = summary["rows"], summary["settings"], summary["counts"]
    tab_counts = db.status_counts(conn, search or None)
    # Sent mail beyond the most recent SENT_SHOWN is not drawn; say how many.
    older_sent = 0
    if status in ("sent", "all"):
        older_sent = max(0, tab_counts["sent"] - sum(1 for r in rows if r["row"]["status"] == "sent"))
    clearable = len(_clearable(conn))
    conn.close()
    # Which dispatch the right-hand pane is showing. The first one by default,
    # so the page is never a pane of nothing when there is work to do.
    selected = request.args.get("open", type=int)
    if selected not in [r["id"] for r in rows]:
        selected = rows[0]["id"] if rows else None
    return render_template(
        "queue.html", rows=rows, counts=counts, status=status, search=search,
        selected=selected,
        settings=settings,
        tab_counts=tab_counts, clearable=clearable, older_sent=older_sent,
        ocr_pending=ocr_worker.pending(), ocr_ready=scan_reader.available(),
        today=time.strftime("%Y-%m-%d"),
    )


@app.route("/upload", methods=["POST"])
def upload():
    """A batch of invoice PDFs in, a batch of dispatch records out.

    Every file is reported on individually. One unreadable PDF in a batch of
    fifty must not cost the other forty-nine, and a file that was refused has
    to say why or it will simply be uploaded again tomorrow.
    """
    files = [f for f in request.files.getlist("invoices") if f and f.filename]
    if not files:
        flash("No files were chosen.", "warn")
        return redirect(url_for("queue"))

    conn = _conn()
    created = duplicates = refused = scanned = 0
    for storage in files:
        name = os.path.basename(storage.filename)
        saved = _save_upload(storage, "invoice")
        try:
            parsed = invoice_parser.parse_invoice(saved)
        except Exception as exc:                      # a corrupt PDF, not our bug
            flash(f"{name}: could not be read ({exc}).", "error")
            refused += 1
            db.delete_uploads(conn, [saved])          # nothing kept of a refused file
            continue
        try:
            # The file is named after its invoice: where the reading has no
            # number in the supplier's form — a scan, before it is read, has
            # none of its own — the file name's is taken.
            parsed["invoice_no"], named = db.prefer_named_invoice_no(parsed.get("invoice_no"), name)
            if named and not parsed.get("is_scanned_invoice"):
                parsed.setdefault("notes", []).append(named)
            # The mail carries the file under the name it was uploaded with.
            parsed["upload_name"] = db.upload_name(storage.filename)
            dispatch_id = db.create_dispatch(conn, parsed, saved)
            created += 1
            # A scan has nothing readable on it yet. Mark it and hand it to the
            # worker; the row will fill itself in behind this response.
            if parsed.get("is_scanned_invoice") and scan_reader.available():
                db.set_ocr_state(conn, dispatch_id, "pending")
                ocr_worker.enqueue(dispatch_id)
                scanned += 1
        except db.DuplicateInvoice as exc:
            duplicates += 1
            db.delete_uploads(conn, [saved])
            # Say where it is, not merely that it exists. A cancelled row is
            # invisible on the default tab, so "already in the queue" reads as
            # a flat contradiction of an empty screen.
            existing = db.get_dispatch(conn, exc.dispatch_id)
            where = existing["status"] if existing else "in the queue"
            if where == "cancelled":
                flash(f"{name}: invoice {exc.invoice_no} is already here but was "
                      f"cancelled — open the Cancelled tab and reopen it.", "warn")
            else:
                flash(f"{name}: invoice {exc.invoice_no} is already in the queue "
                      f"({where}).", "warn")
        except db.NotADispatch as exc:
            refused += 1
            db.delete_uploads(conn, [saved])
            flash(f"{name}: {exc}", "warn")

    conn.close()
    if created:
        message = f"{fmt.plural(created, 'invoice')} added to the queue."
        if scanned:
            message += (f" {fmt.plural(scanned, 'scan')} being read in the "
                        f"background — those rows fill themselves in.")
        flash(message, "ok")
    if created and not scanned and not scan_reader.available():
        flash("OCR is not installed, so scanned invoices have to be typed in.", "warn")
    if not created and not duplicates and not refused:
        flash("Nothing was added.", "warn")
    if request.headers.get("X-Upload-Async") == "1":
        # The drop zone's background upload: it opens the queue itself, and
        # the messages above are still waiting in the session for that page.
        return {"redirect": url_for("queue")}
    return redirect(url_for("queue"))


def _save_upload(storage, kind):
    """Files are stored under storage/uploads/YYYY-MM/ with a unique name.

    Kept out of the database on purpose — the attachment paths in `dispatches`
    point here, and a month a directory keeps a year of dispatches from landing
    in one folder that nothing can list.
    """
    import time
    import uuid

    month = time.strftime("%Y-%m")
    folder = os.path.join(db.UPLOAD_DIR, month)
    os.makedirs(folder, exist_ok=True)
    ext = os.path.splitext(storage.filename)[1].lower()[:8] or ".pdf"
    safe = f"{kind}-{time.strftime('%d%H%M%S')}-{uuid.uuid4().hex[:8]}{ext}"
    path = os.path.join(folder, safe)
    storage.save(path)
    return path


@app.route("/bulk/dispatch-date", methods=["POST"])
def bulk_date():
    """Stamp one date onto every open row that has none."""
    iso = fmt.date_in(request.form.get("dispatch_date") or "")
    if not iso:
        flash("That is not a date.", "error")
        return redirect(url_for("queue"))
    conn = _conn()
    touched = db.set_dispatch_date_where_blank(conn, iso)
    conn.close()
    if touched:
        flash(f"{fmt.plural(touched, 'row')} dated {fmt.date_out(iso)}.", "ok")
    else:
        flash("Every row already has a dispatch date.", "warn")
    return redirect(url_for("queue"))


# ---------------------------------------------------------------------------
# Inline edits — each returns the one row that changed
# ---------------------------------------------------------------------------

@app.route("/dispatch/<int:dispatch_id>/row")
def row(dispatch_id):
    """One row on its own, for a scan that is still being read to poll for."""
    conn = _conn()
    return _row_response(conn, dispatch_id, saved=False)


@app.route("/dispatch/<int:dispatch_id>/item")
def list_item(dispatch_id):
    """One entry in the queue's list, for a scan still being read to poll for.

    The entry asks again every few seconds while its scan is being read, and
    stops asking the moment the answer comes back read — the returned entry
    simply carries no poll. When it lands, it tells the page so, and the pane
    showing that dispatch (if it is the one open) redraws itself too.
    """
    conn = _conn()
    row = db.queue_row(conn, dispatch_id)
    matching = [row] if row else []
    conn.close()
    if not matching:
        # Gone — removed, or joined to the other invoice of its consignment,
        # which the list then shows with both.
        response = app.make_response(("", 200))
        response.headers["HX-Trigger"] = "queue-changed"
        return response
    response = app.make_response(render_template(
        "_ditem.html", r=matching[0],
        selected=request.args.get("selected", type=int),
        status=request.args.get("status", "open"),
        search=request.args.get("q", "")))
    if matching[0]["ocr_state"] != "pending" and not send_worker.is_sending(dispatch_id):
        # Read: the pane showing it redraws, and the list puts it in its place.
        response.headers["HX-Trigger"] = f"dispatch-read-{dispatch_id}, queue-changed"
    return response


@app.route("/queue/reading")
def reading_states():
    """Which of the listed entries are still being read or sent — one cheap
    question for the whole list instead of one request per entry.

    Each entry used to poll for itself every three seconds. On 9 Dec 2026
    eighteen invoices were dropped at once and the list asked 1,073 times in
    the six minutes they took, every ask a full render, on the same two cores
    the reading needs. Now the page asks this, and fetches an entry only once
    it has changed.
    """
    ids = [int(i) for i in (request.args.get("ids") or "").split(",") if i.strip().isdigit()][:500]
    if not ids:
        return {"busy": []}
    conn = _conn()
    marks = ",".join("?" * len(ids))
    pending = {r["id"] for r in conn.execute(
        f"SELECT id FROM dispatches WHERE id IN ({marks}) AND ocr_state = 'pending'", ids)}
    conn.close()
    return {"busy": [i for i in ids if i in pending or send_worker.is_sending(i)]}


@app.route("/dispatch/<int:dispatch_id>/save", methods=["POST"])
def save_field(dispatch_id):
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    # Only the fields that were actually posted. Each input saves on its own,
    # so filling both in from request.form would blank whichever did not fire.
    fields = {
        name: (request.form.get(name) or "").strip()
        for name in ("lr_number", "dispatch_date")
        if name in request.form
    }
    if fields:
        db.update_dispatch(conn, dispatch_id, **fields)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/typed", methods=["POST"])
def save_typed(dispatch_id):
    """The fields that only exist because a scan could not be read: the invoice
    number and the invoice total."""
    conn = _conn()
    fields = {}
    # Everything the consignment form on the dispatch page can carry, as well
    # as the single-field forms on the queue row. One endpoint for both, so a
    # field editable in one place is editable in the other by construction.
    for name in ("lr_number", "dispatch_date"):
        if name in request.form:
            fields[name] = (request.form.get(name) or "").strip()
    if "invoice_no" in request.form:
        fields["invoice_no"] = (request.form.get("invoice_no") or "").strip()
    if "invoice_total" in request.form:
        fields["invoice_total"] = (request.form.get("invoice_total") or "").strip()
    if "weight_kg" in request.form:
        fields["weight_kg"] = (request.form.get("weight_kg") or "").strip()
    if "invoice_date" in request.form:
        fields["invoice_date"] = (request.form.get("invoice_date") or "").strip()
    if "courier_name" in request.form:
        chosen = (request.form.get("courier_name") or "").strip()
        fields["courier_name"] = chosen
        # Naming a carrier once teaches it: the next docket from them is
        # recognised without anybody being asked again.
        db.learn_courier(conn, chosen)
    if "freight_amount" in request.form:
        fields["freight_amount"] = (request.form.get("freight_amount") or "").strip()
    if "repair_note" in request.form:
        # Kept as typed, line breaks and all. Empty clears it, and with it the
        # Note from the mail.
        fields["repair_note"] = (request.form.get("repair_note") or "").strip()
    if "box_count" in request.form:
        typed_boxes = (request.form.get("box_count") or "").strip()
        if typed_boxes.isdigit():
            fields["box_count"] = int(typed_boxes)
    try:
        db.update_dispatch(conn, dispatch_id, **fields)
    except db.DuplicateInvoice as exc:
        return _row_response(conn, dispatch_id, error=str(exc))
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/attach", methods=["POST"])
def attach(dispatch_id):
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    kind = request.args.get("kind") or request.form.get("kind")
    storage = request.files.get("file")
    if storage and storage.filename and kind in ("scan", "lr"):
        path = _save_upload(storage, kind)
        field = "invoice_scan_path" if kind == "scan" else "lr_copy_path"
        replaced = dispatch[field]
        db.update_dispatch(conn, dispatch_id, **{
            field: path,
            ("invoice_scan_name" if kind == "scan" else "lr_copy_name"): db.upload_name(storage.filename)})
        if kind == "lr":
            # The courier's document that disagreed with the invoice is
            # replaced: nothing is left to disagree (16 Oct 2026).
            with conn:
                conn.execute("UPDATE dispatches SET doc_mismatch = '', doc_mismatch_ok = 0 WHERE id = ?",
                             (dispatch_id,))
            db.refresh(conn, dispatch_id)
        db.delete_uploads(conn, [replaced])           # the file it replaces goes
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/documents-ok", methods=["POST"])
def documents_ok(dispatch_id):
    """The mismatch banner's button: the invoice and the courier's document have
    been looked at and go together. Releases the hold; nothing else changes."""
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    db.confirm_documents(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/customer-email", methods=["POST"])
def customer_email(dispatch_id):
    """The inline form on a red row: fill the email in, the stub becomes a real
    customer, and every other row for that customer goes green too."""
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None or not dispatch["customer_id"]:
        conn.close()
        abort(404)
    email = (request.form.get("email") or "").strip()
    name = (request.form.get("name") or "").strip()
    if email or name:
        # One form, both fields: a waybill-derived customer needs its spelling
        # checked as well as an address, and making that two trips through the
        # queue for the same row is how one of them gets forgotten.
        existing = conn.execute(
            "SELECT * FROM customers WHERE id = ?", (dispatch["customer_id"],)
        ).fetchone()
        db.save_customer(
            conn, dispatch["customer_id"],
            email=email or existing["email"],
            cc_emails=existing["cc_emails"],
            name=name or None,
        )
        for other in conn.execute(
            "SELECT id FROM dispatches WHERE customer_id = ? AND status IN ('draft','ready')",
            (dispatch["customer_id"],),
        ).fetchall():
            db.refresh(conn, other["id"])
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/reread", methods=["POST"])
def reread(dispatch_id):
    """Read this dispatch's documents again with the current parser."""
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    db.reread(conn, dispatch_id)
    conn.close()
    if scan_reader.available():
        ocr_worker.enqueue(dispatch_id)
    return _row_response(_conn(), dispatch_id, saved=False)


@app.route("/dispatch/<int:dispatch_id>/remove", methods=["POST"])
def remove(dispatch_id):
    """Take a row out of the queue for good.

    Answers with nothing at all, which is what makes the row vanish: htmx
    swaps the empty response in over it. There is no cancelled state to land
    in — the invoice number is freed and the PDF can simply be uploaded again.
    """
    conn = _conn()
    try:
        db.remove_dispatch(conn, dispatch_id)
    except db.CannotRemove as exc:
        return _row_response(conn, dispatch_id, error=str(exc))
    conn.close()
    # From the queue's pane there is no row to blank out — the dispatch has to
    # leave the list as well, so the queue is drawn again without it.
    if request.args.get("next") == "queue":
        return redirect(url_for("queue"))
    return "", 200


def _clearable(conn):
    """Every dispatch still waiting in the queue — held or ready, not sent,
    nothing on its way out."""
    return [row["id"] for row in conn.execute(
        "SELECT id FROM dispatches WHERE status IN ('draft', 'ready') ORDER BY id")
        if not send_worker.is_sending(row["id"])]


@app.route("/queue/clear", methods=["POST"])
def clear_queue():
    """Empty the queue: every dispatch still waiting goes, with its files, as
    if each had been removed by hand. Sent mails stay, and so does anything
    the mail log holds a real attempt for (remove_dispatch refuses those)."""
    conn = _conn()
    cleared = kept = 0
    for dispatch_id in _clearable(conn):
        try:
            db.remove_dispatch(conn, dispatch_id)
            cleared += 1
        except db.CannotRemove:
            kept += 1
    conn.close()
    if cleared:
        flash(f"Cleared {fmt.plural(cleared, 'dispatch', 'dispatches')} from the queue.", "ok")
    else:
        flash("Nothing to clear.", "warn")
    if kept:
        flash(f"{fmt.plural(kept, 'dispatch', 'dispatches')} kept — a mail already went out for "
              f"{'it' if kept == 1 else 'them'}.", "warn")
    return redirect(url_for("queue"))


def _row_response(conn, dispatch_id, error=None, saved=True):
    """The one row that changed — or back to the dispatch page.

    The same forms clear a hold from either place. On the queue the row
    replaces itself; from the dispatch page there is no row on screen to
    replace, so the answer is that page again with the field now filled in.
    """

    # From the queue's right-hand pane: the answer is that pane again, with the
    # gap now closed. The list beside it is left alone — closing a gap on
    # dispatch forty must not redraw the list and lose the reader's place.
    if request.args.get("next") == "pane":
        context = _detail_context(conn, dispatch_id)
        if context is None:
            conn.close()
            return "", 200
        response = _pane_response(conn, context, error=error)
        conn.close()
        return response

    row = db.queue_row(conn, dispatch_id)
    rows = [row] if row else []
    conn.close()
    if not rows:
        return "", 200
    return render_template("_row.html", r=rows[0], saved=saved and not error, error=error)


# ---------------------------------------------------------------------------
# One dispatch, and the mail it would send
# ---------------------------------------------------------------------------

@app.route("/dispatch/<int:dispatch_id>")
def dispatch_link(dispatch_id):
    """An old link to a dispatch's own page: that page is gone, and everything
    it had is on the queue — so the queue, with this dispatch open."""
    return redirect(url_for("queue", open=dispatch_id))


@app.route("/dispatch/<int:dispatch_id>/pane")
def pane(dispatch_id):
    """The same dispatch as the right-hand pane of the queue.

    One context builder feeds both, because the pane is where the mail is
    actually read before it goes — a preview that drifts from the page, or
    from what `mailer.build` will send, is worse than no preview.
    """
    conn = _conn()
    context = _detail_context(conn, dispatch_id)
    if context is None:
        conn.close()
        if request.headers.get("HX-Request"):
            # The pane asking after a dispatch that has just been joined to the
            # other invoice of its consignment (or removed): say so, in place.
            return ('<section class="pane" id="detail-pane"><div class="dempty">'
                    'This dispatch is no longer on its own — it was joined to the other invoice '
                    'on the same LR, or removed. Pick it on the left.</div></section>')
        abort(404)
    response = _pane_response(conn, context)
    conn.close()
    return response


def _queue_summary(conn, status="open", search=""):
    """The rows under the current filter, and how many of them can go.

    Shared by the queue page and every pane response, so the ready count at the
    top, the Send all ready button at the foot and the list cannot disagree.
    """
    rows = db.queue(conn, status=None if status == "all" else status,
                    search=search or None, sent_limit=db.SENT_SHOWN)
    settings = db.get_settings(conn)
    return {
        "rows": rows,
        "settings": settings,
        "counts": {
            "total": len(rows),
            "ready": sum(1 for r in rows if r["sendable"]),
            "held": sum(1 for r in rows
                        if r["hold_reasons"] and r["row"]["status"] != "sent"),
            "sent": sum(1 for r in rows if r["row"]["status"] == "sent"),
        },
    }


def _pane_response(conn, context, error=None):
    """The pane, with the queue's ready count and send bar redrawn beside it."""
    args = _list_args()
    # The send bar only needs to know the list is not empty: asked as such, not
    # by building the whole list under the current tab — on Sent or All that
    # was every mail ever sent, with every click on the pane (26 Oct 2026).
    status = args["status"]
    has_rows = db.queue_has_rows(conn, None if status == "all" else status, args["search"] or None)
    response = app.make_response(render_template(
        "_dpane.html", error=error, **context, **args,
        footer_rows=[True] if has_rows else [], footer_counts={}))
    if request.method == "POST":
        # A save can move a dispatch between Held and Ready: the tab counts
        # and the list's heading follow (queue.js), without a refresh.
        response.headers["HX-Trigger"] = "queue-counts"
    return response


def _list_args():
    """The list filter the pane was opened from, so links out of it keep it."""
    return {"status": request.args.get("status", "open"),
            "search": request.args.get("q", "")}


def _detail_context(conn, dispatch_id):
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        return None
    items = db.get_items(conn, dispatch_id)
    settings = db.get_settings(conn)
    customer = None
    if dispatch["customer_id"]:
        customer = conn.execute(
            "SELECT * FROM customers WHERE id = ?", (dispatch["customer_id"],)
        ).fetchone()
    # Built from the same pieces as the send path — the wording, the table's
    # rows, the same composing — so the preview cannot drift from what goes.
    built = mailer.build(conn, dispatch_id)
    values = mailtext.values_for(dispatch, items, customer,
                                signature=settings.get('mail_signature', ''))
    rows = mailer.mail_rows(dispatch, settings, values)
    raw_body = mailer._wording(dispatch, settings, "mail_body")
    composed = mailtext.render(mailtext.compose(raw_body, rows), values)
    before, table, after = mailtext.split_table(raw_body)
    labels = [r["label"] for r in rows if r["value"]]
    preview = {
        "subject": built.get("subject")
                   or mailtext.render(mailer._wording(dispatch, settings, "mail_subject"), values),
        "body": built.get("body") or mailtext.with_footer(composed),
        "edited": bool((dispatch["mail_body_override"] or "").strip()
                       or (dispatch["mail_subject_override"] or "").strip()),
        # The pane's editable table: its rows — empty ones included, as boxes
        # to fill. None when the mail has no table.
        "rows": rows if table else None,
        "html": mailtext.to_html(built.get("body") or mailtext.with_footer(composed), labels),
    }
    # The mail's own words, typed freely where they are read: everything above
    # the table (bar the Note, which has its own box) and everything below it.
    parts = mailtext.free_parts(raw_body)
    if parts:
        opening, note, _, closing = parts
        preview["opening"] = mailtext.text_to_typed(
            mailtext.render(mailtext.join_blocks(opening), values))
        preview["note_html"] = (mailtext.to_html(mailtext.render(mailtext.join_blocks(note), values))
                                if note else "")
        preview["closing"] = mailtext.text_to_typed(
            mailtext.render(mailtext.join_blocks(closing), values))
    to, cc = db.recipients(dispatch, customer)
    recipients = {"to": to, "cc": cc, "bcc": db.bcc_for(dispatch, customer),
                  # Shown as fixed chips in CC: on every mail, changed on Settings.
                  "default_cc": [a for a in db.default_cc(settings) if a.lower() not in {c.lower() for c in cc}],
                  "own": db.recipients_own(dispatch),
                  "customer_to": db.split_emails(customer["email"]) if customer else [],
                  "customer_cc": db.split_emails(customer["cc_emails"]) if customer else []}
    row = db.queue_row(conn, dispatch_id)
    matching = [row] if row else []
    if not matching:
        return None
    return {"d": dispatch, "items": items, "r": matching[0], "customer": customer,
            "files": db.dispatch_files(conn, dispatch_id),
            "mail_files": _mail_files(conn, dispatch),
            "sent_files": _sent_file_names(dispatch_id) if dispatch["files_purged_at"] else [],
            "customer_names": ([c["name"] for c in db.list_customers(conn)] if dispatch["manual"] else []),
            "preview": preview, "recipients": recipients, "log": db.mail_log(conn, dispatch_id),
            "settings": settings}


@app.route("/dispatch/<int:dispatch_id>/recipients", methods=["POST"])
def save_recipients(dispatch_id):
    """To and CC for this mail — several of each — typed on the pane.

    For this dispatch only, unless "use these for the customer" is ticked: then
    they become the customer's own, and this dispatch (and every other one for
    them that has not gone) follows the customer again.
    """
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    if dispatch["status"] == "sent":
        return _row_response(conn, dispatch_id)
    to = [a for a in db.split_emails(request.form.get("to")) if db.EMAIL_RE.match(a)]
    cc = [a for a in db.split_emails(request.form.get("cc")) if db.EMAIL_RE.match(a)]
    bcc = [a for a in db.split_emails(request.form.get("bcc")) if db.EMAIL_RE.match(a)]
    customer = (conn.execute("SELECT * FROM customers WHERE id = ?", (dispatch["customer_id"],)).fetchone()
                if dispatch["customer_id"] else None)
    if request.form.get("remember") and customer is not None:
        db.save_customer(conn, customer["id"], ", ".join(to), cc_emails=", ".join(cc))
        with conn:
            conn.execute("UPDATE customers SET bcc_emails = ? WHERE id = ?", (", ".join(bcc), customer["id"]))
        db.set_recipients(conn, dispatch_id, None, None, None)
        for row in conn.execute("SELECT id FROM dispatches WHERE customer_id = ? AND status IN ('draft', 'ready')",
                                (customer["id"],)).fetchall():
            db.refresh(conn, row["id"])
    else:
        # The same as the customer's is no override at all: it keeps following
        # them, and a later change on the Customers page reaches this mail.
        theirs = db.recipients(None, customer)
        their_bcc = db.bcc_for(None, customer)
        db.set_recipients(conn, dispatch_id,
                          None if to == theirs[0] else to, None if cc == theirs[1] else cc,
                          None if bcc == their_bcc else bcc)
    return _row_response(conn, dispatch_id)


# ---------------------------------------------------------------------------
# A mail written by hand — no invoice behind it
# ---------------------------------------------------------------------------



@app.route("/dispatch/new", methods=["POST"])
def new_manual_dispatch():
    """A blank mail on the queue, opened for writing."""
    conn = _conn()
    dispatch_id = db.create_manual_dispatch(conn)
    conn.close()
    return redirect(url_for("queue", status="open", open=dispatch_id))


def _manual(conn, dispatch_id):
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None or not dispatch["manual"]:
        conn.close()
        abort(404)
    return dispatch


@app.route("/dispatch/<int:dispatch_id>/manual", methods=["POST"])
def save_manual(dispatch_id):
    """Who a hand-written mail is for, and its reference.

    A name found in the Customer Master links the mail to that customer, so
    their addresses fill To and CC and their contact greets them. Any other
    name is kept on this mail only — the Customer Master is not written to.
    """
    conn = _conn()
    dispatch = _manual(conn, dispatch_id)
    if dispatch["status"] == "sent":
        return _row_response(conn, dispatch_id)
    fields = {}
    if "customer_name" in request.form:
        name = " ".join(request.form["customer_name"].split())
        customer = db.find_customer(conn, name) if name else None
        fields["customer_name"] = customer["name"] if customer else name
        with conn:
            conn.execute("UPDATE dispatches SET customer_id = ? WHERE id = ?",
                         (customer["id"] if customer else None, dispatch_id))
    if "invoice_no" in request.form:
        fields["invoice_no"] = " ".join(request.form["invoice_no"].split())
    if fields:
        db.update_dispatch(conn, dispatch_id, **fields)
    db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


def _open_dispatch(conn, dispatch_id):
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    return dispatch


@app.route("/dispatch/<int:dispatch_id>/files", methods=["POST"])
def add_files(dispatch_id):
    """Files that go with the mail beside its invoice — an LR scan, a delivery
    note, a warranty card — or, on a hand-written mail, the only files.

    Kept in storage/uploads only until the mail has gone (or the dispatch is
    removed), like the invoice itself; the database holds the path and the
    name it was attached under, never the file."""
    conn = _conn()
    dispatch = _open_dispatch(conn, dispatch_id)
    limit_mb = fmt.dec(db.get_settings(conn).get("max_attachment_mb"), Decimal("20"))
    too_big = []
    if dispatch["status"] != "sent" and not send_worker.is_sending(dispatch_id):
        os.makedirs(db.UPLOAD_DIR, exist_ok=True)
        # Any sort of file: only its size is limited.
        for upload in request.files.getlist("files"):
            original = os.path.basename(upload.filename or "").strip()
            if not original:
                continue
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", original)[-80:]
            path = os.path.join(db.UPLOAD_DIR, f"attach-{dispatch_id}-{time.strftime('%Y%m%d-%H%M%S')}-{safe}")
            upload.save(path)
            if os.path.getsize(path) > limit_mb * 1024 * 1024:
                os.remove(path)                       # refused: nothing kept
                too_big.append(original)
                continue
            db.add_dispatch_file(conn, dispatch_id, path, original)
    if too_big:
        # Said beside the attachments, not as the pane's error — that one
        # belongs to the Edit details form and would open it.
        g.attach_error = f"Not attached — over {limit_mb:g} MB: {', '.join(too_big)}"
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/files/<int:file_id>/delete", methods=["POST"])
def remove_file(dispatch_id, file_id):
    conn = _conn()
    dispatch = _open_dispatch(conn, dispatch_id)
    if dispatch["status"] != "sent" and not send_worker.is_sending(dispatch_id):
        db.remove_dispatch_file(conn, dispatch_id, file_id)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/files/<int:file_id>")
def view_file(dispatch_id, file_id):
    """An attached file, by its id — never by a path in the address."""
    conn = _conn()
    row = conn.execute("SELECT path, name FROM dispatch_files WHERE id = ? AND dispatch_id = ?",
                       (file_id, dispatch_id)).fetchone()
    conn.close()
    if row is None or not os.path.exists(row["path"]):
        abort(404)
    return send_file(row["path"], download_name=row["name"])


@app.route("/dispatch/<int:dispatch_id>/mailpreview")
def mail_preview(dispatch_id):
    """The mail as it will arrive, whole: who it is from and to, the subject,
    the body exactly as sent (the same HTML the send path makes), and the files
    with it. Built from the same pieces as the send, so what is previewed is
    what goes; and what is still missing is said, with Send Now held back."""
    conn = _conn()
    context = _detail_context(conn, dispatch_id)
    if context is None:
        conn.close()
        abort(404)
    dispatch, settings = context["d"], context["settings"]
    built = mailer.build(conn, dispatch_id)
    files = mailer.all_attachments(conn, dispatch)
    conn.close()
    attachments = []
    for a in files:
        size = os.path.getsize(a["path"]) if os.path.exists(a["path"]) else 0
        attachments.append({"name": a["name"], "kb": round(size / 1024)})
    rows = context["preview"]["rows"] or []
    body = built.get("body") or context["preview"]["body"]         # footer included either way
    labels = built.get("table_labels") or [r["label"] for r in rows if r["value"]]
    return render_template(
        "_mailpreview.html", **context,
        sender_name=(settings.get("sender_name") or "Acme").strip(),
        sender=(settings.get("sender_mailbox") or "").strip(),
        subject=built.get("subject") or context["preview"]["subject"],
        body_html=mailtext.to_html(body, labels),
        attachments=attachments, problem=built.get("problem"))    # sent_files: in the context


def _mail_files(conn, dispatch):
    """What goes with the mail, in the order it is attached — the invoice the
    details were read from, a separate LR copy, then the files attached by
    hand — each with its size, its part, and where to open it."""
    primary = db.attachment_invoice(dispatch)
    primary = os.path.realpath(primary) if primary else None
    extra = {os.path.realpath(f["path"]): f for f in db.dispatch_files(conn, dispatch["id"])}
    out = []
    for a in mailer.all_attachments(conn, dispatch):
        key = os.path.realpath(a["path"])
        attached = extra.get(key)
        role = "primary" if key == primary else ("secondary" if attached else "lr")
        if attached:
            url = url_for("view_file", dispatch_id=dispatch["id"], file_id=attached["id"])
        else:
            url = url_for("file_for", dispatch_id=dispatch["id"], kind="invoice" if role == "primary" else "lr")
        out.append({"name": a["name"], "role": role, "url": url, "id": attached["id"] if attached else None,
                    "bytes": os.path.getsize(a["path"]) if os.path.exists(a["path"]) else 0})
    return out


def filesize(n):
    """1.4 MB, or 480 KB below a tenth of a megabyte."""
    n = n or 0
    if n >= 100 * 1024:
        return f"{n / 1024 / 1024:.1f} MB"
    return f"{max(1, round(n / 1024)) if n else 0} KB"


app.jinja_env.filters["filesize"] = filesize


def _sent_file_names(dispatch_id):
    """The names the last sent mail's files went under — all that is left of
    them here once they were deleted after sending."""
    conn = _conn()
    row = conn.execute("SELECT attachment_names FROM mail_log WHERE dispatch_id = ? "
                       "AND status = 'sent' ORDER BY id DESC LIMIT 1", (dispatch_id,)).fetchone()
    conn.close()
    return [n.strip() for n in (row["attachment_names"] if row else "").split(",") if n.strip()]


@app.route("/dispatch/<int:dispatch_id>/freetext", methods=["POST"])
def save_freetext(dispatch_id):
    """The text above the table ("opening") or below it ("closing"), typed
    straight into the preview. Line breaks and blank lines are kept.

    A paragraph that still reads as it did is put back as the placeholder text
    it came from, so it keeps following the customer and the dispatch; only
    what was actually changed becomes fixed words. The table is untouched — it
    is composed from its rows anyway — and so is the Note.
    """
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    if dispatch["status"] == "sent":
        return _row_response(conn, dispatch_id)
    dispatch, settings, values, _ = _table_context(conn, dispatch_id)
    parts = mailtext.free_parts(mailer._wording(dispatch, settings, "mail_body"))
    template = db.template_for(settings, "mail_body", dispatch["courier_name"])
    t_parts = mailtext.free_parts(template) or ([], [], [], [])
    if parts is None:
        return _row_response(conn, dispatch_id)
    opening, note, table, closing = parts
    changed = False
    for key, index in (("opening", 0), ("closing", 3)):
        if key not in request.form:
            continue
        current = (opening, closing)[index // 3]
        typed = mailtext.blocks(mailtext.typed_to_text(request.form[key]))
        was = mailtext.blocks(mailtext.typed_to_text(mailtext.text_to_typed(
            mailtext.render(mailtext.join_blocks(current), values))))
        if typed == was:
            continue
        kept = mailtext.keep_placeholders(typed, current + t_parts[index], values)
        if key == "opening":
            opening = kept
        else:
            closing = kept
        changed = True
    if changed:
        body = "\n\n".join(p for p in (mailtext.join_blocks(opening), mailtext.join_blocks(note),
                                          mailtext.join_blocks(table), mailtext.join_blocks(closing))
                              if p.strip())
        db.set_mail_override(conn, dispatch_id, dispatch["mail_subject_override"] or "",
                             "" if db._mail_text(body) == db._mail_text(template) else body)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/subject", methods=["POST"])
def save_subject(dispatch_id):
    """The subject line, typed in the preview. Typed back as the template has
    it, it follows the template again."""
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    if dispatch["status"] != "sent" and "subject" in request.form:
        dispatch, settings, values, _ = _table_context(conn, dispatch_id)
        typed = " ".join(request.form["subject"].split())
        template = db.template_for(settings, "mail_subject", dispatch["courier_name"])
        if typed:
            same = typed == " ".join(mailtext.render(template, values).split())
            db.set_mail_override(conn, dispatch_id, "" if same else typed,
                                 dispatch["mail_body_override"] or "")
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/mailreset", methods=["POST"])
def reset_mail(dispatch_id):
    """Every word of this mail back to the template. The table's rows, the
    addresses and the Note are left as they are."""
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    if dispatch["status"] != "sent":
        db.set_mail_override(conn, dispatch_id, "", "")
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/item/<int:item_id>", methods=["POST"])
def save_item(dispatch_id, item_id):
    """Correct one line: its name, its quantity or its category.

    Item names are what the customer reads, and a name recovered from a scan
    arrives with its spaces run together — "KAMAL52ANTIQUEBRASS". There has to
    be somewhere to fix that, and the fix has to be on the record rather than
    only in the mail, so a resend a month later says the same thing.
    """
    conn = _conn()
    name = (request.form.get("item_name") or "").strip()
    quantity = (request.form.get("quantity") or "").strip()
    category = request.form.get("category") or None

    sets, values = [], []
    if "unit" in request.form:
        sets.append("unit = ?")
        values.append((request.form.get("unit") or "").strip())
    if name:
        sets.append("item_name = ?")
        values.append(name)
        # A name somebody has typed is the spacing to learn from.
        db.learn_item_words(conn, [name])
    if quantity.isdigit():
        sets.append("quantity = ?")
        values.append(int(quantity))
    before = conn.execute("SELECT item_name, category FROM dispatch_items WHERE id = ? AND dispatch_id = ?",
                          (item_id, dispatch_id)).fetchone()
    if category in categorise.CATEGORIES:
        sets.extend(["category = ?", "category_source = 'manual'"])
        values.append(category)
    if sets:
        values.extend([item_id, dispatch_id])
        with conn:
            conn.execute(
                f"UPDATE dispatch_items SET {', '.join(sets)} "
                f"WHERE id = ? AND dispatch_id = ?", values,
            )
        # A Kind picked here is remembered for this model: the next invoice
        # that names it is filled in by itself, and any line already waiting on
        # the same name is filled now. (This is what the Uncategorised screen
        # was for; the pick is taught where it is made instead.)
        if before is not None and category in categorise.CATEGORIES and category != (before["category"] or ""):
            try:
                db.teach_category(conn, name or before["item_name"], category)
            except ValueError:
                pass
        db.refresh(conn, dispatch_id)
    if request.args.get("next") == "pane":
        return _row_response(conn, dispatch_id)
    conn.close()
    flash("Item updated.", "ok")
    return redirect(url_for("queue", open=dispatch_id))


@app.route("/dispatch/<int:dispatch_id>/items/add", methods=["POST"])
def add_item(dispatch_id):
    """A line the scan missed, typed in on the dispatch pane.

    Categorised from what was typed, the same way a read line is, unless a
    category was picked — an added line left uncategorised would hold the
    dispatch back and make the operator come back for it.
    """
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    name = (request.form.get("item_name") or "").strip()
    quantity = (request.form.get("quantity") or "").strip()
    if name:
        category = request.form.get("category") or None
        source = "manual"
        if category not in categorise.CATEGORIES:
            category, source = categorise.categorise(name, "", db.pattern_map(conn), fuzzy=True)
            source = source or ""
        next_sl = conn.execute("SELECT COALESCE(MAX(sl_no), 0) + 1 FROM dispatch_items "
                               "WHERE dispatch_id = ?", (dispatch_id,)).fetchone()[0]
        with conn:
            conn.execute(
                "INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, unit, "
                "  category, category_source) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (dispatch_id, next_sl, name, int(quantity) if quantity.isdigit() else 1,
                 (request.form.get("unit") or "").strip(), category, source))
        db.learn_item_words(conn, [name])
        db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/item/<int:item_id>/delete", methods=["POST"])
def delete_item(dispatch_id, item_id):
    """A line that should not be there — a footer read as an item, a duplicate."""
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    if dispatch["status"] != "sent":
        with conn:
            conn.execute("DELETE FROM dispatch_items WHERE id = ? AND dispatch_id = ?",
                         (item_id, dispatch_id))
        db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/edit", methods=["POST"])
def edit_dispatch(dispatch_id):
    """Every field of a dispatch at once, from the Edit form on the pane.

    Only fields that were sent are touched, and only where they changed, so an
    untouched box never overwrites something typed elsewhere in the meantime.
    """
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    if dispatch["status"] == "sent":
        return _row_response(conn, dispatch_id, error="a sent dispatch cannot be edited")

    fields = {}
    bad_date = None
    for key in ("invoice_no", "invoice_date", "dispatch_date", "lr_number",
                "weight_kg", "courier_name", "invoice_total"):
        if key in request.form:
            value = (request.form.get(key) or "").strip()
            if key == "dispatch_date" and value:
                # Shown and typed DD/MM/YY (05/10/26); kept ISO. A date that is
                # no date is said, not quietly saved as blank.
                iso = fmt.date_in(value)
                if not iso:
                    bad_date = f"“{value}” is not a dispatch date — write it DD/MM/YY, e.g. 05/10/26"
                    continue
                value = iso
            if value != str(dispatch[key] or "").strip():
                fields[key] = value
    boxes = (request.form.get("box_count") or "").strip()
    if boxes.isdigit() and int(boxes) != (dispatch["box_count"] or 0):
        fields["box_count"] = int(boxes)
    if fields.get("courier_name"):
        db.learn_courier(conn, fields["courier_name"])

    error = None
    try:
        if fields:
            db.update_dispatch(conn, dispatch_id, **fields)
    except db.DuplicateInvoice as exc:
        error = str(exc)

    name = (request.form.get("customer_name") or "").strip()
    email = (request.form.get("customer_email") or "").strip()
    if dispatch["customer_id"] and (name or email):
        existing = conn.execute("SELECT * FROM customers WHERE id = ?",
                                (dispatch["customer_id"],)).fetchone()
        # The name is saved as shown even when unchanged: pressing Save details
        # is the person reading it, which is all "check the spelling" asks.
        db.save_customer(conn, dispatch["customer_id"],
                         email=email if "customer_email" in request.form else existing["email"],
                         cc_emails=existing["cc_emails"],
                         name=name or None)
        for other in conn.execute(
                "SELECT id FROM dispatches WHERE customer_id = ? AND status IN ('draft','ready')",
                (dispatch["customer_id"],)).fetchall():
            db.refresh(conn, other["id"])
    db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id, error=error or bad_date)


# ---------------------------------------------------------------------------
# The mail's table, edited in place
# ---------------------------------------------------------------------------

def _table_context(conn, dispatch_id):
    """(dispatch, settings, values, the rows as stored or the standard ones)."""
    dispatch = db.get_dispatch(conn, dispatch_id)
    items = db.get_items(conn, dispatch_id)
    settings = db.get_settings(conn)
    customer = None
    if dispatch["customer_id"]:
        customer = conn.execute("SELECT * FROM customers WHERE id = ?",
                                (dispatch["customer_id"],)).fetchone()
    values = mailtext.values_for(dispatch, items, customer,
                                 signature=settings.get("mail_signature", ""))
    rows = (mailtext.stored_rows(dispatch["mail_table"])
            or mailtext.default_rows(db.freight_applies(dispatch["courier_name"])))
    return dispatch, settings, values, [dict(r) for r in rows]


def _save_rows(conn, dispatch_id, rows):
    db.update_dispatch(conn, dispatch_id, mail_table=json.dumps(rows))


def _write_through(conn, dispatch, key, typed, settings):
    """Put a value typed into the mail's table into the dispatch, if it can go.

    Cartons, courier, the LR number, and freight for a courier who quotes their
    own go into the dispatch, which is what clears a hold like "LR number
    missing" — the office typing the missing detail where they see it missing.
    Anything else (Total Items, a row somebody added) has nowhere to go and
    simply stays as typed in the mail.
    """
    typed = (typed or "").strip()
    fields = {}
    if not typed:
        return
    if key == "cartons" and typed.isdigit():
        fields["box_count"] = int(typed)
    elif key == "courier":
        fields["courier_name"] = email_parser._courier(typed)
        db.learn_courier(conn, fields["courier_name"])
    elif key == "lr":
        dated = re.match(r"^(.*?)\s*(?:/|\n)\s*(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})$", typed, re.S)
        fields["lr_number"] = (dated.group(1) if dated else typed).strip()
    elif key == "freight" and db._exempt(settings, "couriers_freight_as_stated",
                                          dispatch["courier_name"]):
        amount = re.search(r"\d[\d,]*(?:\.\d+)?", typed)
        if amount:
            fields["freight_amount"] = amount.group(0).replace(",", "")
    if fields:
        try:
            db.update_dispatch(conn, dispatch["id"], **fields)
        except db.DuplicateInvoice:
            pass


def _set_row_value(conn, dispatch, settings, row, typed):
    """Put a value into a row the way typing into it does.

    Into the dispatch if the dispatch can hold it, and the row stays live when
    the dispatch then says the same thing; otherwise the row keeps the value.
    """
    _write_through(conn, dispatch, row.get("key"), typed, settings)
    _, _, values, _ = _table_context(conn, dispatch["id"])
    auto = mailtext.resolve_rows([{"key": row.get("key"), "label": row["label"], "value": None}],
                                 values)[0]["auto"] if row.get("key") else ""
    row["value"] = None if (row.get("key") and _same(typed, auto)) else typed


def _clear_through(conn, dispatch, key, settings):
    """Forget the dispatch's own value behind a standard row that was emptied."""
    fields = {"cartons": {"box_count": 0}, "courier": {"courier_name": ""},
              "lr": {"lr_number": ""}}.get(key, {})
    if key == "freight" and db._exempt(settings, "couriers_freight_as_stated",
                                        dispatch["courier_name"]):
        fields = {"freight_amount": ""}
    if fields:
        db.update_dispatch(conn, dispatch["id"], **fields)


def _same(a, b):
    return " ".join((a or "").split()).casefold() == " ".join((b or "").split()).casefold()


@app.route("/dispatch/<int:dispatch_id>/mailtable/<int:index>", methods=["POST"])
def edit_mail_row(dispatch_id, index):
    """One row of the mail's table: its label, its value, or both."""
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    dispatch, settings, values, rows = _table_context(conn, dispatch_id)
    if dispatch["status"] == "sent" or not 0 <= index < len(rows):
        return _row_response(conn, dispatch_id)
    row = rows[index]
    if "label" in request.form and request.form["label"].strip():
        row["label"] = " ".join(request.form["label"].split())
        if not row.get("key"):
            row["key"] = mailtext.KEY_BY_LABEL.get(mailtext._squash(row["label"]))
        # "LR No." over "Date" in the box is the standard "LR No./ Date".
        standard = {mailtext._squash(l): l for _, l, _, _ in mailtext.STANDARD_ROWS}
        row["label"] = standard.get(mailtext._squash(row["label"]), row["label"])
    if "value" in request.form and row.get("key") == "freight" \
            and db.freight_locked(dispatch["courier_name"]) and not dispatch["manual"]:
        # SM Express freight is set from the Freight Calculator's Apply, and
        # only there. The cell is read-only on the page; this is the same rule
        # for a post that did not come from it.
        pass
    elif "value" in request.form:
        typed = request.form["value"].strip()
        if row.get("key") == "freight":
            typed = mailtext.freight_text(typed)        # "1542" is written "₹ 1542/-"
        # Typed by hand now, whatever filled it before.
        row.pop("source", None)
        row.pop("calc", None)
        if not typed and row.get("key"):
            # Clearing a standard row means "this is not known" — not "leave it
            # out of the mail". Left as a blank typed value, a cleared LR went
            # missing from the mail while the dispatch still had one, so no
            # hold ever asked for it. Now the dispatch forgets it too, the
            # usual hold comes back, and removing a row is what ✕ is for.
            _clear_through(conn, dispatch, row["key"], settings)
            # A freight row this courier does not carry as standard is shown
            # only while it holds something other than None — so one added by
            # hand, still empty, stays on screen to be filled; ✕ removes it.
            row["value"] = ("" if row["key"] == "freight"
                            and not db.freight_applies(dispatch["courier_name"]) else None)
            _save_rows(conn, dispatch_id, rows)
            db.refresh(conn, dispatch_id)
            return _row_response(conn, dispatch_id)
        _set_row_value(conn, dispatch, settings, row, typed)
    _save_rows(conn, dispatch_id, rows)
    db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/mailtable/add", methods=["POST"])
def add_mail_row(dispatch_id):
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    dispatch, settings, values, rows = _table_context(conn, dispatch_id)
    if dispatch["status"] != "sent":
        label = " ".join((request.form.get("label") or "").split())
        key = mailtext.KEY_BY_LABEL.get(mailtext._squash(label)) if label else None
        rows.append({"key": key, "label": label, "value": None if key else ""})
        _save_rows(conn, dispatch_id, rows)
        db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/mailtable/<int:index>/delete", methods=["POST"])
def delete_mail_row(dispatch_id, index):
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    dispatch, settings, values, rows = _table_context(conn, dispatch_id)
    if dispatch["status"] != "sent" and 0 <= index < len(rows):
        rows.pop(index)
        _save_rows(conn, dispatch_id, rows)
        db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/mailtable/<int:index>/auto", methods=["POST"])
def auto_mail_row(dispatch_id, index):
    """Back to the dispatch's own value — the ↺ beside a typed row."""
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    dispatch, settings, values, rows = _table_context(conn, dispatch_id)
    if dispatch["status"] != "sent" and 0 <= index < len(rows) and rows[index].get("key"):
        rows[index]["value"] = None
        rows[index].pop("source", None)
        rows[index].pop("calc", None)
        _save_rows(conn, dispatch_id, rows)
        db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


@app.route("/dispatch/<int:dispatch_id>/mailtable/reset", methods=["POST"])
def reset_mail_table(dispatch_id):
    """The standard rows again, every one filled from the dispatch."""
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        conn.close()
        abort(404)
    if dispatch["status"] != "sent":
        # Every row back to the dispatch's own — except a freight the
        # calculator applied, which nothing but the calculator changes.
        _, _, _, rows = _table_context(conn, dispatch_id)
        kept = next((r for r in rows if r.get("key") == "freight" and r.get("value")), None)
        if kept:
            fresh = [r for r in mailtext.default_rows(True) if r.get("key") != "freight"]
            at = next((i for i, (k, *_) in enumerate(mailtext.STANDARD_ROWS) if k == "freight"), len(fresh))
            fresh.insert(min(at, len(fresh)), kept)
            _save_rows(conn, dispatch_id, fresh)
        else:
            db.update_dispatch(conn, dispatch_id, mail_table="")
        db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


# ---------------------------------------------------------------------------
# The freight calculator
# ---------------------------------------------------------------------------

def _calc_inputs(form):
    courier = form.get("courier") if form.get("courier") in freight.COURIERS else "SM Express"
    return {"courier": courier, "city": (form.get("city") or "").strip(),
            "mode": "air" if form.get("mode") == "air" else "road",
            "weight": (form.get("weight") or "").strip(), "rate": (form.get("rate") or "").strip(),
            "invoice": (form.get("invoice") or "").strip()}


@app.route("/freight/drawer")
def freight_drawer():
    """The calculator, filled in from the dispatch that is open — or blank.

    The cities are read afresh every time the drawer opens, so one added or
    changed on the settings screen is there the next time it is opened.
    """
    dispatch_id = request.args.get("dispatch_id", type=int)
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id) if dispatch_id else None
    inputs = {"courier": "SM Express", "city": "", "mode": "road",
              "weight": "", "rate": "", "invoice": ""}
    notes = []
    if dispatch is not None:
        kind = freight.courier_for(dispatch["courier_name"])
        if dispatch["courier_name"] and kind not in freight.COURIERS:
            # Only SM Express is worked out here; any other courier's freight
            # is typed into the mail's table.
            notes.append(f"This dispatch goes by {dispatch['courier_name']} — type its freight "
                         "straight into the mail's table. The calculator works out SM Express only.")
        inputs["invoice"] = dispatch["invoice_total"] or ""
        inputs["weight"] = dispatch["weight_kg"] or ""
        match = freight.find_city(dispatch["ship_city"], dispatch["ship_state"],
                                  rows=db.city_tuples(conn, inputs["courier"]))
        if match:
            inputs["city"] = match[0]
            if match[1] is not None:
                inputs["rate"] = str(match[1])
        elif dispatch["ship_city"]:
            notes.append(f"Going to {dispatch['ship_city'].title()}, which is not in the list "
                         "of cities — type the rate, or add the city in Settings.")
    cities = db.freight_cities(conn)
    conn.close()
    lines, total = freight.calculate(inputs["courier"], inputs["weight"], inputs["rate"], inputs["invoice"])
    may_apply = dispatch is not None and (not dispatch["courier_name"]
                                          or freight.courier_for(dispatch["courier_name"]) in freight.COURIERS)
    return render_template("_freight.html", d=dispatch, inputs=inputs, notes=notes, may_apply=may_apply,
                           cities=[_city_option(c) for c in cities], lines=lines, total=total,
                           mail_value=freight.mail_value(total) if total is not None else "")


def _city_option(city):
    """A city as the calculator's search list uses it."""
    return {"name": city["name"], "label": city["name"].title(), "state": city["state"],
            "courier": city["courier"], "road": city["road_rate"], "air": city["air_rate"],
            "aliases": city["aliases"]}


@app.route("/freight/calculate", methods=["POST"])
def freight_calculate():
    """The working, redrawn as the figures change."""
    inputs = _calc_inputs(request.form)
    lines, total = freight.calculate(inputs["courier"], inputs["weight"], inputs["rate"], inputs["invoice"])
    return render_template("_freight_result.html", inputs=inputs, lines=lines, total=total,
                           mail_value=freight.mail_value(total) if total is not None else "")


@app.route("/dispatch/<int:dispatch_id>/freight", methods=["POST"])
def apply_freight(dispatch_id):
    """The calculator's total into the mail's freight row — added if it is not there.

    Worked out again here from the figures sent, not taken from the page: what
    goes to a customer is computed where the rest of the mail is.
    """
    conn = _conn()
    if db.get_dispatch(conn, dispatch_id) is None:
        conn.close()
        abort(404)
    dispatch, settings, values, rows = _table_context(conn, dispatch_id)
    if dispatch["courier_name"] and freight.courier_for(dispatch["courier_name"]) not in freight.COURIERS:
        return _row_response(conn, dispatch_id,
                             error=f"{dispatch['courier_name']} freight is typed into the mail's table — "
                                   "the calculator works out SM Express only")
    inputs = _calc_inputs(request.form)
    lines, total = freight.calculate(inputs["courier"], inputs["weight"], inputs["rate"], inputs["invoice"])
    if dispatch["status"] == "sent" or total is None:
        return _row_response(conn, dispatch_id,
                             error=None if total is not None else "the calculator needs weight, rate and invoice amount")
    index = next((i for i, r in enumerate(rows) if r.get("key") == "freight"), None)
    if index is None:
        rows.append({"key": "freight", "label": mailtext.FREIGHT_LABEL, "value": None})
        index = len(rows) - 1
    row = rows[index]
    # The weight typed in the drawer is the dispatch's weight from now on —
    # only now, on Apply; trying figures in the drawer changes nothing.
    db.update_dispatch(conn, dispatch_id, weight_kg=str(freight._dec(inputs["weight"])))
    _set_row_value(conn, dispatch, settings, row, freight.mail_value(total))
    row["source"] = "calculator"
    where = inputs["city"].title() if inputs["city"] else "a typed rate"
    row["calc"] = (f"{inputs['courier']}, {where}, {inputs['mode']}, "
                   f"{inputs['weight']} kg at ₹{inputs['rate']}/kg")
    _save_rows(conn, dispatch_id, rows)
    db.refresh(conn, dispatch_id)
    return _row_response(conn, dispatch_id)


@app.route("/file/<int:dispatch_id>/<kind>")
def file_for(dispatch_id, kind):
    """Serve an attachment for checking, by id and kind rather than by path.

    A path in the query string would let anyone on the LAN read any file the
    app user can read, by asking for it.
    """
    conn = _conn()
    dispatch = db.get_dispatch(conn, dispatch_id)
    conn.close()
    if dispatch is None:
        abort(404)
    path = {
        "invoice": db.attachment_invoice(dispatch),
        "system": dispatch["invoice_pdf_path"],
        "scan": dispatch["invoice_scan_path"],
        "lr": dispatch["lr_copy_path"],
    }.get(kind)
    if not path or not os.path.exists(path):
        if dispatch["files_purged_at"]:
            return _file_gone(dispatch)
        abort(404)
    return send_file(path)


def _file_gone(dispatch):
    """What a link to a file deleted after sending answers: where the copy is."""
    conn = _conn()
    sender = (db.get_settings(conn).get("sender_mailbox") or "the mailbox").strip()
    conn.close()
    return (render_template("_filegone.html", d=dispatch, sender=sender), 410)


# ---------------------------------------------------------------------------
# Uncategorised items
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------

CUSTOMER_SORTS = {
    "needs": ("Needs email first", lambda c: (not c["is_stub"], c["name"].casefold())),
    "az": ("Name A–Z", lambda c: c["name"].casefold()),
    "za": ("Name Z–A", lambda c: c["name"].casefold()),
    "recent": ("Recently added", lambda c: c["id"]),
}


def _customer_list_args():
    q = " ".join((request.values.get("q") or "").split())
    sort = request.values.get("sort") if request.values.get("sort") in CUSTOMER_SORTS else "needs"
    return q, sort


@app.route("/customers")
def customers():
    """The Customer Master: every customer, most of them added by the invoices
    themselves — an invoice naming someone new leaves them here as a stub that
    needs an email — and any added by hand. Searchable and sortable."""
    q, sort = _customer_list_args()
    conn = _conn()
    rows = db.list_customers(conn)
    conn.close()
    if q:
        needle = q.casefold()
        rows = [c for c in rows if needle in " ".join(
            (c["name"], c["email"], c["cc_emails"], c["contact_name"])).casefold()]
    rows = sorted(rows, key=CUSTOMER_SORTS[sort][1], reverse=sort in ("za", "recent"))
    return render_template("customers.html", rows=rows, q=q, sort=sort,
                           sorts=[(k, v[0]) for k, v in CUSTOMER_SORTS.items()],
                           adding=bool(request.args.get("add")))


@app.route("/customers/add", methods=["POST"])
def add_customer():
    """A customer typed in by hand, before any invoice has named them."""
    q, sort = _customer_list_args()
    name = " ".join((request.form.get("name") or "").split())
    conn = _conn()
    if not name:
        conn.close()
        flash("A customer needs a name.", "error")
        return redirect(url_for("customers", q=q or None, sort=sort, add=1))
    if db.find_customer(conn, name):
        conn.close()
        flash(f"{name} is already in the Customer Master.", "error")
        return redirect(url_for("customers", q=name, sort=sort))
    with conn:
        customer = db.ensure_customer(conn, name)
    if customer is None:
        conn.close()
        flash("That name has no letters or numbers to file it under.", "error")
        return redirect(url_for("customers", sort=sort, add=1))
    db.save_customer(conn, customer["id"],
                     email=(request.form.get("email") or "").strip(),
                     cc_emails=(request.form.get("cc_emails") or "").strip(),
                     name=name,
                     contact_name=request.form.get("contact_name") or "",
                     contact_title=request.form.get("contact_title") or "")
    conn.close()
    flash(f"{name} added.", "ok")
    return redirect(url_for("customers", sort="recent"))


@app.route("/customers/<int:customer_id>", methods=["POST"])
def save_customer_row(customer_id):
    q, sort = _customer_list_args()
    conn = _conn()
    db.save_customer(
        conn, customer_id,
        email=(request.form.get("email") or "").strip(),
        cc_emails=(request.form.get("cc_emails") or "").strip(),
        # No notes box any more: None leaves whatever notes a customer has alone.
        notes=request.form.get("notes"),
        name=request.form.get("name"),
        contact_name=request.form.get("contact_name"),
        contact_title=request.form.get("contact_title"),
    )
    for row in conn.execute(
        "SELECT id FROM dispatches WHERE customer_id = ? AND status IN ('draft','ready')",
        (customer_id,),
    ).fetchall():
        db.refresh(conn, row["id"])
    conn.close()
    flash("Customer saved.", "ok")
    return redirect(url_for("customers", q=q or None, sort=sort))


@app.route("/customers/<int:customer_id>/delete", methods=["POST"])
def delete_customer_row(customer_id):
    """The bin on a customer's row, after the page has asked."""
    q, sort = _customer_list_args()
    conn = _conn()
    name = db.delete_customer(conn, customer_id)
    conn.close()
    if name is None:
        flash("That customer was already gone.", "warn")
    else:
        flash(f"{name} deleted.", "ok")
    return redirect(url_for("customers", q=q or None, sort=sort))


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# The destination cities — the Freight Calculator's list, kept on Settings
# ---------------------------------------------------------------------------

def _cities_card(conn, editing=None, adding=False, error=None, typed=None):
    """The whole card, redrawn: every action on it answers with this."""
    cities = db.freight_cities(conn)
    conn.close()
    return render_template("_cities.html", cities=cities, editing=editing, adding=adding,
                           error=error, typed=typed or {}, couriers=freight.COURIERS,
                           cities_open=True)


@app.route("/settings/cities")
def cities_card():
    """The card, with one row open for editing, or a new row to fill."""
    return _cities_card(_conn(), editing=request.args.get("edit", type=int),
                        adding=bool(request.args.get("add")))


@app.route("/settings/cities/add", methods=["POST"])
def add_city():
    conn = _conn()
    fields, error = db.city_fields(request.form)
    error = error or db.save_freight_city(conn, fields)
    if error:
        return _cities_card(conn, adding=True, error=error, typed=fields)
    return _cities_card(conn)


@app.route("/settings/cities/<int:city_id>", methods=["POST"])
def save_city(city_id):
    conn = _conn()
    if db.get_freight_city(conn, city_id) is None:
        conn.close()
        abort(404)
    fields, error = db.city_fields(request.form)
    error = error or db.save_freight_city(conn, fields, city_id)
    if error:
        return _cities_card(conn, editing=city_id, error=error, typed=fields)
    return _cities_card(conn)


@app.route("/settings/cities/<int:city_id>/delete", methods=["POST"])
def delete_city(city_id):
    conn = _conn()
    db.delete_freight_city(conn, city_id)
    return _cities_card(conn)


@app.route("/settings/test-mail", methods=["POST"])
def test_mail():
    """Save what was typed in the Sending section, then sign in to the mailbox
    without sending anything, and say how it went.

    Only the Sending fields are saved: this button submits the whole settings
    page, and the rest of it is left exactly as it was until somebody presses
    Save.
    """
    conn = _conn()
    for key in ("sender_mailbox", "sender_name", "send_pause_seconds"):
        if key in request.form:
            db.set_setting(conn, key, request.form[key].strip())
    password = (request.form.get("smtp_password") or "").strip()
    if password:
        smtp_mail.save_credentials(os.path.join(db.STORAGE_DIR, smtp_mail.ENV_FILE),
                                   password.replace(" ", ""))
    settings = db.get_settings(conn)
    conn.close()
    ok, lines = smtp_mail.test_connection(settings)
    for line in lines:
        flash(line, "ok" if ok else "error")
    return redirect(url_for("settings") + "#sending")


@app.route("/settings", methods=["GET", "POST"])
def settings():
    conn = _conn()
    if request.method == "POST":
        for key in ("mail_subject", "mail_body", "sender_mailbox", "sender_name",
                    "send_pause_seconds", "max_attachment_mb", "allowed_attachment_types"):
            if key in request.form:
                db.set_setting(conn, key, request.form[key])
        if "default_cc" in request.form:
            wanted = db.split_emails(request.form["default_cc"])
            good = [a for a in wanted if re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}", a)]
            db.set_setting(conn, "default_cc", ", ".join(good))
            if len(good) < len(wanted):
                flash("Not an email address, left out of Always CC: "
                      + ", ".join(a for a in wanted if a not in good), "warn")
        # Write-only. Blank means "leave the saved one alone": the box is never
        # filled in from what is stored, so saving the page for some other
        # reason must not wipe it.
        password = (request.form.get("smtp_password") or "").strip()
        if password:
            smtp_mail.save_credentials(os.path.join(db.STORAGE_DIR, smtp_mail.ENV_FILE),
                                       password.replace(" ", ""))
        for row in conn.execute(
            "SELECT id FROM dispatches WHERE status IN ('draft','ready')"
        ).fetchall():
            db.refresh(conn, row["id"])
        flash("Settings saved.", "ok")
        conn.close()
        return redirect(url_for("settings"))

    current = db.get_settings(conn)
    rates = db.courier_rates(current)
    cities = db.freight_cities(conn)
    conn.close()
    return render_template(
        "settings.html", s=current, rates=rates,
        cities=cities, couriers=freight.COURIERS, editing=None, adding=False, error=None, typed={},
        graph_env={key: bool(value) for key, value in graph.credentials().items()},
        graph_missing=graph.missing(current),
        smtp_host=smtp_mail.setting("DISPATCH_SMTP_HOST"),
        smtp_has_password=bool(smtp_mail.setting("DISPATCH_SMTP_PASSWORD")),
        smtp_missing=smtp_mail.missing_in_words(current),
    )


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

def _outlook_ready(conn, dispatch_id):
    """(dispatch, mail) for a dispatch that can go to Outlook now, or a reason
    it cannot, in words for the office."""
    dispatch = db.get_dispatch(conn, dispatch_id)
    if dispatch is None:
        return None, "that dispatch is no longer in the queue"
    label = dispatch["invoice_no"] or "this mail"
    if dispatch["status"] == "sent":
        return None, f"{label} has already been opened in Outlook"
    row = db.queue_row(conn, dispatch_id)
    rows = [row] if row else []
    if not rows or not rows[0]["sendable"]:
        held = len(rows[0]["hold_reasons"]) if rows else 0
        return None, f"{label} is not ready — {fmt.plural(held, 'thing')} to fix first"
    mail = mailer.build(conn, dispatch_id)
    if mail["problem"]:
        return None, f"{label}: {mail['problem']}"
    return dispatch, mail


# ---------------------------------------------------------------------------
# Open in Outlook — through the MailStream helper on the office PC
# ---------------------------------------------------------------------------
#
# A web page cannot start Outlook, and a mailto: link carries plain text only
# — no table, no invoice. So each office PC has a small helper (installed once
# from /helper) that owns the mailstream: link type. Open in Outlook asks for a
# ticket, hands the helper a mailstream: link carrying it, and the helper
# fetches the mails with it and opens each in classic Outlook's compose window
# — the formatted table and every file attached — then says so. Only then is
# the mail logged and its files deleted here.
#
# The ticket is the helper's only key: random, for the mails it names, fetched
# within HANDOFF_SECONDS and once only, then good for the files and the
# confirmation for CONFIRM_SECONDS. Kept in this process's memory, which is why
# gunicorn runs one worker.

HANDOFF_SECONDS = 120
CONFIRM_SECONDS = 600
_handoffs = {}
_handoffs_lock = threading.Lock()


def _handoff(ticket, fetching=False):
    """The live handoff for this ticket, or None. Fetching marks it fetched;
    a ticket can be fetched once."""
    now = time.time()
    with _handoffs_lock:
        for key in [k for k, h in _handoffs.items() if now - h["made"] > HANDOFF_SECONDS + CONFIRM_SECONDS]:
            del _handoffs[key]
        found = _handoffs.get(ticket or "")
        if found is None:
            return None
        if fetching:
            if found["fetched"] or now - found["made"] > HANDOFF_SECONDS:
                return None
            found["fetched"] = now
        elif not found["fetched"] or now - found["fetched"] > CONFIRM_SECONDS:
            return None
        return found


def _https_base():
    """This server as the browser reached it, always https: behind nginx or
    Funnel the request itself arrives as plain http."""
    if os.environ.get("MAILSTREAM_HTTPS") == "1":
        return f"https://{request.host}"
    return request.host_url.rstrip("/")


@app.route("/outlook/check", methods=["POST"])
def outlook_check():
    """Asked by Open in Outlook before anything opens (6 Oct 2026): which of
    these SM Express or Delhivery mails would go with no freight. A question
    for the operator, never a refusal — Proceed anyway opens them as they are."""
    ids = [int(v) for v in request.form.getlist("id") if v.isdigit()]
    warnings = []
    conn = _conn()
    try:
        for dispatch_id in dict.fromkeys(ids):
            mail = mailer.build(conn, dispatch_id)
            if mail.get("problem") is None and mail.get("freight_missing"):
                d = mail["dispatch"]
                warnings.append({"id": dispatch_id, "invoice_no": d["invoice_no"] or "",
                                 "courier": d["courier_name"] or "",
                                 "calculator": db.freight_locked(d["courier_name"]) and not d["manual"]})
    finally:
        conn.close()
    return {"ok": True, "warnings": warnings}


@app.route("/outlook/handoff", methods=["POST"])
def outlook_handoff():
    """A ticket for the ticked mails, and the mailstream: link that carries it."""
    ids = [int(v) for v in request.form.getlist("id") if v.isdigit()]
    ready, refused, warnings = [], [], []
    conn = _conn()
    try:
        for dispatch_id in dict.fromkeys(ids):
            dispatch, mail = _outlook_ready(conn, dispatch_id)
            if dispatch is None:
                refused.append(mail)
                continue
            ready.append(dispatch_id)
            # The freight question comes back with the ticket (26 Oct 2026): one
            # round trip, not two, between the click and the helper starting —
            # a browser lets a page launch an app only for a few seconds after a
            # click, and two trips on a busy server ran past it.
            if mail.get("freight_missing"):
                warnings.append({"id": dispatch_id, "invoice_no": dispatch["invoice_no"] or "",
                                 "courier": dispatch["courier_name"] or "",
                                 "calculator": db.freight_locked(dispatch["courier_name"]) and not dispatch["manual"]})
    finally:
        conn.close()
    if not ready:
        return {"ok": False, "errors": refused or ["nothing to open"]}, 409
    ticket = secrets.token_urlsafe(32)
    with _handoffs_lock:
        _handoffs[ticket] = {"ids": ready, "made": time.time(), "fetched": None, "confirmed": set(),
                             "user": (g.get("user") or {}).get("name", "")}
    link = "mailstream:open?" + urlencode({"server": _https_base(), "ticket": ticket})
    return {"ok": True, "ticket": ticket, "link": link, "ids": ready, "errors": refused,
            "warnings": warnings}


@app.route("/outlook/handoff/<ticket>/status")
def outlook_handoff_status(ticket):
    """For the page waiting on the helper: fetched yet, and which mails are open."""
    with _handoffs_lock:
        found = _handoffs.get(ticket)
        if found is None:
            return {"ok": False}, 404
        return {"ok": True, "fetched": bool(found["fetched"]), "ids": found["ids"],
                "confirmed": sorted(found["confirmed"])}


@app.route("/helper/draft/<ticket>")
def helper_draft(ticket):
    """The helper's fetch: each mail's addresses, subject and HTML, and where to
    get its files. Once per ticket, within two minutes of it being made."""
    found = _handoff(ticket, fetching=True)
    if found is None:
        return {"ok": False, "error": "this link has expired or was already used — click Open in Outlook again"}, 404
    conn = _conn()
    drafts = []
    try:
        sender = (db.get_settings(conn).get("sender_mailbox") or "").strip()
        for dispatch_id in found["ids"]:
            dispatch, mail = _outlook_ready(conn, dispatch_id)
            if dispatch is None:
                continue
            drafts.append({
                "dispatch_id": dispatch_id,
                "to": "; ".join(mail["to"]), "cc": "; ".join(mail["cc"]),
                "bcc": "; ".join(mail.get("bcc", [])), "subject": mail["subject"], "sender": sender,
                "html": mailtext.html_document(mail["body"], mail.get("table_labels", ())),
                "files": [{"name": a["name"], "url": f"/helper/draft/{ticket}/file/{dispatch_id}/{n}"}
                          for n, a in enumerate(mail["attachments"])],
            })
    finally:
        conn.close()
    return {"ok": True, "drafts": drafts}


@app.route("/helper/draft/<ticket>/file/<int:dispatch_id>/<int:index>")
def helper_file(ticket, dispatch_id, index):
    found = _handoff(ticket)
    if found is None or dispatch_id not in found["ids"]:
        abort(404)
    conn = _conn()
    try:
        dispatch, mail = _outlook_ready(conn, dispatch_id)
    finally:
        conn.close()
    if dispatch is None or not 0 <= index < len(mail["attachments"]):
        abort(404)
    attachment = mail["attachments"][index]
    if not os.path.exists(attachment["path"]):
        abort(404)
    return send_file(attachment["path"], download_name=attachment["name"], as_attachment=True)


@app.route("/helper/draft/<ticket>/opened", methods=["POST"])
def helper_opened(ticket):
    """The helper has the mail open in Outlook: log it, mark it done, delete its
    files. What happens next happens in Outlook."""
    found = _handoff(ticket)
    dispatch_id = request.form.get("dispatch_id", type=int)
    if found is None or dispatch_id not in found["ids"]:
        return {"ok": False}, 404
    conn = _conn()
    try:
        dispatch, mail = _outlook_ready(conn, dispatch_id)
        if dispatch is None:
            return {"ok": False, "error": mail}, 409
        names = ", ".join(a["name"] for a in mail["attachments"])
        db.log_mail(conn, dispatch_id, dispatch["invoice_no"] or "", ", ".join(mail["to"]),
                    ", ".join(mail["cc"]), mail["subject"], "", names, "opened_in_outlook",
                    graph_message_id="via:helper", bcc_addrs=", ".join(mail.get("bcc", [])))
        db.mark_sent(conn, dispatch_id)
        db.refresh(conn, dispatch_id)
        db.purge_sent_files(conn, dispatch_id)
    finally:
        conn.close()
    with _handoffs_lock:
        found["confirmed"].add(dispatch_id)
    return {"ok": True}


WINDOWS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "windows")


@app.route("/helper")
def helper_page():
    """How to put the helper on an office PC — once per PC."""
    return render_template("helper.html")


@app.route("/helper/install.cmd")
def helper_installer():
    """The helper's installer for this server: a .cmd that runs the PowerShell
    after it. The server names the helper may take links from are written into
    it here, so it can never be pointed anywhere else."""
    names = sorted(ALLOWED_HOSTS) or [(request.host or "").rsplit(":", 1)[0].lower()]
    allowed = ", ".join("'" + n.replace("'", "") + "'" for n in names if n)
    def read(name):
        with open(os.path.join(WINDOWS_DIR, name), encoding="ascii") as handle:
            return handle.read()
    helper = read("open-in-outlook.ps1").replace("__ALLOWED_HOSTS__", allowed)
    install = (read("install.ps1").replace("__HELPER_PS1__", helper.rstrip("\n"))
               .replace("__LAUNCHER_VBS__", read("launcher.vbs").rstrip("\n")))
    marker = "#==MAILSTREAM-PS==#"
    head = ("@echo off\n"
            "title Installing the MailStream helper\n"
            "powershell -NoProfile -ExecutionPolicy Bypass -Command "
            f"\"$s = Get-Content -Raw -LiteralPath '%~f0'; Invoke-Expression ($s -split '{marker}', 3)[2]\"\n"
            "echo.\n"
            "pause\n"
            "exit /b\n" + marker + "\n")
    body = (head + install).replace("\r\n", "\n").replace("\n", "\r\n")     # a .cmd wants CRLF
    response = app.response_class(body, mimetype="application/octet-stream")
    response.headers["Content-Disposition"] = 'attachment; filename="Install MailStream helper.cmd"'
    return response


def _live_transport(settings):
    """The way out for a live send: the office mailbox by SMTP.

    Microsoft Graph is still here for a Microsoft 365 mailbox, and is used only
    if SMTP is not set up and Graph is.
    """
    return smtp_mail.transport_for(settings) or graph.transport_for(settings)


def _int_setting(settings, key, default):
    try:
        return max(0, int(str(settings.get(key, default)).strip()))
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# Mail log
# ---------------------------------------------------------------------------

@app.route("/log")
def log():
    conn = _conn()
    rows = db.mail_log(conn)
    sender = (db.get_settings(conn).get("sender_mailbox") or "").strip()
    conn.close()
    # Rows are grouped by day under a heading; the last two days are named.
    import datetime as _dt
    today = _dt.date.today()
    days = {fmt.date_out(today.isoformat()): "Today",
            fmt.date_out((today - _dt.timedelta(days=1)).isoformat()): "Yesterday"}
    return render_template("log.html", rows=rows, sender=sender, day_names=days)


if __name__ == "__main__":
    db.init_db()
    graph.load_env_file(os.path.join(db.STORAGE_DIR, graph.ENV_FILE))
    graph.load_env_file(os.path.join(db.STORAGE_DIR, smtp_mail.ENV_FILE))
    app.run(
        # 127.0.0.1 unless told otherwise: the app has no sign-in of its own,
        # so putting it on the office network is a decision, not a default.
        host=os.environ.get("DISPATCH_HOST", "127.0.0.1"),
        port=int(os.environ.get("DISPATCH_PORT", "8092")),
        debug=os.environ.get("DISPATCH_DEBUG") == "1",
    )
