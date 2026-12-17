"""Every statement that touches the database, and the rules that decide whether
a dispatch may be mailed.

The queue is the whole app, so the interesting thing here is `hold_reasons`:
one function, given a dispatch and everything around it, returns the list of
reasons it may not go out. A row with an empty list is green and pre-ticked; a
row with anything in it is red, held back, and prints exactly what is wrong.

Nothing else in the app is allowed to decide whether a mail may be sent.
"""

import json
import os
import re
import sqlite3
import sys
from decimal import Decimal

import categorise
import courier
import fmt
import freight
import names

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORAGE_DIR = os.environ.get("MAILSTREAM_STORAGE") or os.path.join(BASE_DIR, "storage")
UPLOAD_DIR = os.path.join(STORAGE_DIR, "uploads")
OUTBOX_DIR = os.path.join(STORAGE_DIR, "outbox")
DB_PATH = os.environ.get("DISPATCH_DB", os.path.join(STORAGE_DIR, "dispatch.db"))
SCHEMA_PATH = os.path.join(BASE_DIR, "schema.sql")

STATUSES = ("draft", "ready", "sent", "failed", "cancelled")


# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------

def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL so a long upload cannot block the queue screen from rendering.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def init_db():
    for path in (STORAGE_DIR, UPLOAD_DIR, OUTBOX_DIR):
        os.makedirs(path, exist_ok=True)
    conn = connect()
    with conn:
        conn.executescript(open(SCHEMA_PATH, encoding="utf-8").read())
        _seed_products(conn)
        _seed_settings(conn)
    _migrate(conn)
    conn.close()


def _migrate(conn):
    """Bring an existing database up to date.

    Runs every start and does nothing on a database already in step. It exists
    because this app is in daily use while it is still being built: the office
    is typing real customer email addresses into it, so changes have to reach
    the live file without anybody dropping it and starting again.
    """
    _migrate_add_columns(conn)
    _migrate_mail_log_statuses(conn)
    _migrate_triggers(conn)
    _migrate_courier_rates(conn)
    _migrate_customer_prefixes(conn)
    _migrate_customer_names(conn)
    _migrate_courier_templates(conn)
    _migrate_items_hsn(conn)
    _migrate_item_columns(conn)
    _migrate_products_categories(conn)
    _migrate_freight_exemptions(conn)
    _seed_freight_cities(conn)
    _migrate_row_names(conn)
    _load_learned(learned_couriers(conn))
    _migrate_mail_template(conn)
    _recount_guessed_cartons(conn)
    _recheck_name_mismatches(conn)


def _recheck_name_mismatches(conn):
    """Once (17 Oct 2026): a dispatch held only because the waybill spelt the
    customer differently — "Shubham" for "MR ShubhamWakchaure" — is released
    when the better comparison says they are one customer. A held invoice
    number is never released here."""
    if get_settings(conn).get("mismatch_names_rechecked") == "1":
        return
    for row in conn.execute("SELECT id, doc_mismatch FROM dispatches WHERE doc_mismatch != '' "
                            "AND status IN ('draft', 'ready')").fetchall():
        try:
            found = json.loads(row["doc_mismatch"]) or {}
        except json.JSONDecodeError:
            continue
        if "invoice" in found or "customer" not in found:
            continue
        ours, theirs = found["customer"]
        if names.same_customer(ours, theirs):
            with conn:
                conn.execute("UPDATE dispatches SET doc_mismatch = '', doc_mismatch_ok = 0 WHERE id = ?",
                             (row["id"],))
            refresh(conn, row["id"])
    set_setting(conn, "mismatch_names_rechecked", "1")


def _recount_guessed_cartons(conn):
    """Once, when the carton flag first arrives (5 Oct 2026): every open row
    whose count was a guess is worked out again from its items, so a count left
    over from before — a joined consignment's first invoice alone — is right on
    the next page load, not only after the row is next touched."""
    if get_settings(conn).get("cartons_recounted") == "1":
        return
    for row in conn.execute("SELECT id FROM dispatches WHERE box_count_estimated = 1 "
                            "AND status IN ('draft', 'ready')").fetchall():
        refresh(conn, row["id"])
    set_setting(conn, "cartons_recounted", "1")


# Triggers whose definition has changed since a live database was created.
# CREATE TRIGGER IF NOT EXISTS leaves the old one exactly as it was, so the
# only way to change one is to drop it and let the schema script put the new
# one back.
CHANGED_TRIGGERS = ("trg_mail_log_no_delete", "trg_dispatches_no_delete_sent")


def _migrate_triggers(conn):
    definitions = {
        row["name"]: row["sql"] or ""
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
        )
    }
    stale = [name for name in CHANGED_TRIGGERS
             if name in definitions and "dry_run" not in definitions[name]
             and name == "trg_mail_log_no_delete"]
    stale += [name for name in CHANGED_TRIGGERS
              if name in definitions and "cancel instead" in definitions[name]]
    if not stale:
        return
    with conn:
        for name in stale:
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        conn.executescript(open(SCHEMA_PATH, encoding="utf-8").read())


MAIL_LOG_COLUMNS = ("id", "dispatch_id", "invoice_no", "to_addrs", "cc_addrs", "subject", "body",
                    "attachment_names", "graph_message_id", "status", "error", "attempt",
                    "created_at", "bcc_addrs")


def _migrate_mail_log_statuses(conn):
    """Let the mail log hold 'opened_in_outlook' (30 Sep 2026).

    The allowed statuses are a CHECK in the table itself, which SQLite cannot
    alter: the table is built again beside the old one, every row copied
    across as it was, and the old one dropped. Its indexes and append-only
    triggers go with it and are put back from schema.sql straight after.
    """
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'mail_log'").fetchone()
    # The quoted value in the CHECK, not the word: a comment may mention it.
    if sql is None or "'opened_in_outlook'" in sql["sql"]:
        return
    columns = ", ".join(MAIL_LOG_COLUMNS)
    before = conn.execute("SELECT COUNT(*) FROM mail_log").fetchone()[0]
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with conn:
            conn.execute("""
                CREATE TABLE mail_log_rebuilt (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dispatch_id INTEGER NOT NULL REFERENCES dispatches(id),
                    invoice_no TEXT NOT NULL DEFAULT '',
                    to_addrs TEXT NOT NULL DEFAULT '',
                    cc_addrs TEXT NOT NULL DEFAULT '',
                    subject TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    attachment_names TEXT NOT NULL DEFAULT '',
                    graph_message_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'dry_run', 'opened_in_outlook')),
                    error TEXT NOT NULL DEFAULT '',
                    attempt INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    bcc_addrs TEXT NOT NULL DEFAULT ''
                )""")
            conn.execute(f"INSERT INTO mail_log_rebuilt ({columns}) SELECT {columns} FROM mail_log")
            after = conn.execute("SELECT COUNT(*) FROM mail_log_rebuilt").fetchone()[0]
            if after != before:
                raise RuntimeError(f"mail log rebuild copied {after} of {before} rows")
            conn.execute("DROP TABLE mail_log")
            conn.execute("ALTER TABLE mail_log_rebuilt RENAME TO mail_log")
        # The indexes and triggers, back from the schema (IF NOT EXISTS).
        conn.executescript(open(SCHEMA_PATH, encoding="utf-8").read())
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_add_columns(conn):
    """Columns added after the live database was created.

    CREATE TABLE IF NOT EXISTS leaves an existing table exactly as it was, so a
    new column in schema.sql never reaches a database that already exists. The
    office is using this one daily; it cannot be dropped and rebuilt.
    """
    have = {row["name"] for row in conn.execute("PRAGMA table_info(dispatches)")}
    added = [
        ("waybill_fields", "TEXT NOT NULL DEFAULT '[]'"),
        ("courier_name", "TEXT NOT NULL DEFAULT ''"),
        ("courier_guess", "TEXT NOT NULL DEFAULT ''"),
        ("lr_is_handwritten", "INTEGER NOT NULL DEFAULT 0"),
        ("lr_guess", "TEXT NOT NULL DEFAULT ''"),
        ("lr_guess_trusted", "INTEGER NOT NULL DEFAULT 0"),
        ("dispatch_location", "TEXT NOT NULL DEFAULT ''"),
        ("mail_subject_override", "TEXT NOT NULL DEFAULT ''"),
        ("mail_body_override", "TEXT NOT NULL DEFAULT ''"),
        ("freight_amount", "TEXT NOT NULL DEFAULT ''"),
        ("ocr_state", "TEXT NOT NULL DEFAULT 'none'"),
        ("weight_kg", "TEXT NOT NULL DEFAULT ''"),
        ("box_count", "INTEGER NOT NULL DEFAULT 0"),
        ("from_waybill", "INTEGER NOT NULL DEFAULT 0"),
        # Written by hand for a repaired or replaced fan; empty for most.
        ("repair_note", "TEXT NOT NULL DEFAULT ''"),
        # The mail's table as edited on the pane, as JSON rows. Empty means the
        # standard rows, each filled from the dispatch — see mailtext.resolve_rows.
        ("mail_table", "TEXT NOT NULL DEFAULT ''"),
        # Where it is going, off the invoice's Ship To — "Jaipur", "302021",
        # "Rajasthan". For the freight calculator to find the city's rate.
        ("ship_city", "TEXT NOT NULL DEFAULT ''"),
        ("ship_pin", "TEXT NOT NULL DEFAULT ''"),
        ("ship_state", "TEXT NOT NULL DEFAULT ''"),
        # Recipients for this one mail, comma separated. NULL follows the
        # customer's own addresses; '' for CC is "no CC on this one".
        ("mail_to", "TEXT"),
        ("mail_cc", "TEXT"),
        ("mail_bcc", "TEXT"),
        # 1 for a mail written on the queue by hand, with no invoice behind it.
        ("manual", "INTEGER NOT NULL DEFAULT 0"),
        # The line that stood under the sign-off, 29 Sep 2026; no longer used.
        ("team_line", "TEXT"),
        # When the invoice and attachment files were deleted after the mail
        # went: from then on the Sent folder holds the only copy.
        ("files_purged_at", "TEXT"),
        # Each file's name as it was uploaded — "LP262700381 - EXIM SEATINGS.pdf"
        # — which is the name it carries on the mail (1 Oct 2026). Empty for a
        # file uploaded before then; that one goes as "Invoice LP 262700381.pdf".
        ("invoice_pdf_name", "TEXT NOT NULL DEFAULT ''"),
        ("invoice_scan_name", "TEXT NOT NULL DEFAULT ''"),
        ("lr_copy_name", "TEXT NOT NULL DEFAULT ''"),
        # The other invoices of the same consignment, joined to this mail
        # (5 Oct 2026): "BI 262700288", comma separated. See merge_consignment.
        ("extra_invoice_nos", "TEXT NOT NULL DEFAULT ''"),
        # 1 while the carton count is the invoice's quantities added up rather
        # than a count off the courier's paperwork or typed by a person: it is
        # then worked out again from the items whenever they change (5 Oct 2026).
        ("box_count_estimated", "INTEGER NOT NULL DEFAULT 0"),
        # The courier's TOTAL INVOICE VALUE where its waybill covers several
        # invoices: every invoice of the lorry together. Checks the total of a
        # joined mail, and stands in for an invoice total that could not be
        # read (10 Oct 2026).
        ("consignment_total", "TEXT NOT NULL DEFAULT ''"),
        # The tax invoice and the courier's document in one PDF disagree
        # (16 Oct 2026): JSON {"invoice": [ours, theirs], "customer": [...]},
        # '' when they agree. Holds the dispatch until doc_mismatch_ok is set
        # by somebody who has looked, or the LR copy is replaced.
        ("doc_mismatch", "TEXT NOT NULL DEFAULT ''"),
        ("doc_mismatch_ok", "INTEGER NOT NULL DEFAULT 0"),
        # The other invoice numbers the courier's own document lists for this
        # LR (29 Oct 2026): "FR 262703485", comma separated. Two dispatches
        # under one LR that the courier says travel together are joined
        # whatever their names were read as. See merge_consignment.
        ("lorry_invoice_nos", "TEXT NOT NULL DEFAULT ''"),
    ]
    with conn:
        for name, definition in added:
            if name not in have:
                conn.execute(f"ALTER TABLE dispatches ADD COLUMN {name} {definition}")
                if name == "box_count_estimated":
                    # Rows from before: the parse note is what said so.
                    conn.execute("UPDATE dispatches SET box_count_estimated = 1 "
                                 "WHERE parse_notes LIKE '%quantities added up%' "
                                 "AND status IN ('draft', 'ready')")

    have = {row["name"] for row in conn.execute("PRAGMA table_info(customers)")}
    for name, definition in (("name_unchecked", "INTEGER NOT NULL DEFAULT 0"),
                             ("contact_name", "TEXT NOT NULL DEFAULT ''"),
                             ("contact_title", "TEXT NOT NULL DEFAULT ''"),
                             ("bcc_emails", "TEXT NOT NULL DEFAULT ''")):
        if name not in have:
            with conn:
                conn.execute(f"ALTER TABLE customers ADD COLUMN {name} {definition}")

    # Who was sent a blind copy, kept with the rest of what went.
    have = {row["name"] for row in conn.execute("PRAGMA table_info(mail_log)")}
    if "bcc_addrs" not in have:
        with conn:
            conn.execute("ALTER TABLE mail_log ADD COLUMN bcc_addrs TEXT NOT NULL DEFAULT ''")


def _migrate_courier_rates(conn):
    """An unconfigured rate table becomes the interim formula.

    A table somebody has already configured is left exactly as it is — the
    whole point of it being a setting is that this code does not get to
    overrule it.
    """
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'courier_rates'"
    ).fetchone()
    if row is None:
        return
    try:
        current = json.loads(row["value"])
    except json.JSONDecodeError:
        current = {}
    if current.get("configured") and current.get("method"):
        return
    set_setting(conn, "courier_rates", DEFAULT_SETTINGS["courier_rates"])


def _migrate_mail_template(conn):
    """Keep an existing template in step with new placeholders.

    Inserted rather than overwritten, because by now somebody may have started
    on the house wording and replacing it wholesale would throw that away. A
    template that already names the courier is left alone.
    """
    row = conn.execute("SELECT value FROM settings WHERE key = 'mail_body'").fetchone()
    if row is None:
        return
    body = row["value"]
    if "Consignment details" not in body:
        return
    updated = body
    if "{{ courier_name }}" not in updated:
        updated = updated.replace(
            "Consignment details\n",
            "Consignment details\n  Courier        : {{ courier_name }}\n",
            1,
        )
    if "{{ box_count }}" not in updated and "{{ lr_number }}" in updated:
        updated = re.sub(
            r"( *LR number *: \{\{ lr_number \}\}\n)",
            r"\1  Boxes          : {{ box_count }}\n",
            updated, count=1,
        )
    if updated != body:
        set_setting(conn, "mail_body", updated)


def _migrate_courier_templates(conn):
    """Give every courier wording of its own, and keep it current.

    The hard part is telling wording this app shipped from wording somebody has
    edited, once both look plausible. So whatever is seeded is remembered
    alongside it under `<key>.shipped`: if the live value still equals what was
    shipped, nobody has touched it and it can be replaced; if it differs by so
    much as a character, it is theirs and is left alone for ever.

    That makes changing the house wording safe to do again — the alternative,
    recognising old versions by some phrase they happen to contain, works once
    and then quietly stops.
    """
    for key, default in _courier_defaults().items():
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        shipped = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (f"{key}.shipped",)
        ).fetchone()

        if row is None:
            set_setting(conn, key, default)
            set_setting(conn, f"{key}.shipped", default)
            continue

        untouched = shipped is not None and row["value"] == shipped["value"]
        # No marker yet: this is the first run since markers existed. Treat a
        # value that still carries no salutation as ours, since that is wording
        # from before the house style was known.
        if shipped is None and "{{ salutation }}" not in row["value"]:
            untouched = True

        if untouched and row["value"] != default:
            set_setting(conn, key, default)
            set_setting(conn, f"{key}.shipped", default)
        elif shipped is None:
            # First sight of a value we did not write. Record it as the marker
            # so it is recognised as theirs from now on.
            set_setting(conn, f"{key}.shipped", row["value"])

        # The marker is only ever moved when the value moves with it. Bumping
        # it on its own — which this did — makes the two disagree for ever
        # after, and the wording is then treated as hand-edited and never
        # updated again. One courier's mail sat two versions behind because
        # of it.


def _migrate_items_hsn(conn):
    """Give item lines an HSN column, and let a category be recorded as HSN's.

    A new column alone would be one ALTER TABLE, but `category_source` carries a
    CHECK listing where a category may come from, and SQLite cannot change a
    CHECK in place. Recording an HSN decision under some other source's name
    would defeat the column's whole purpose — finding a bad rule later — so the
    table is rebuilt, the way SQLite's own documentation lays out: new table,
    copy, swap, indexes back. All in one transaction, and the row count is
    checked before it commits, because this is the office's live data.
    """
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'dispatch_items'"
    ).fetchone()
    if sql is None or "'hsn'" in sql["sql"]:
        return

    # Python's sqlite3 opens a transaction implicitly on the first write and
    # leaves it open; BEGIN inside one fails. Close anything pending first.
    if conn.in_transaction:
        conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        before = conn.execute("SELECT COUNT(*) FROM dispatch_items").fetchone()[0]
        conn.execute("""
            CREATE TABLE dispatch_items_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dispatch_id INTEGER NOT NULL REFERENCES dispatches(id) ON DELETE CASCADE,
                sl_no INTEGER NOT NULL,
                item_name TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                quantity INTEGER NOT NULL DEFAULT 0,
                unit_price TEXT NOT NULL DEFAULT '',
                line_total TEXT NOT NULL DEFAULT '',
                hsn TEXT NOT NULL DEFAULT '',
                category TEXT
                    CHECK (category IS NULL OR category IN ('fan', 'motor', 'rod', 'remote', 'canopy', 'other_spare', 'service')),
                category_source TEXT NOT NULL DEFAULT ''
                    CHECK (category_source IN ('', 'hsn', 'description', 'product_exact', 'product_pattern', 'manual'))
            )""")
        conn.execute("""
            INSERT INTO dispatch_items_new
                (id, dispatch_id, sl_no, item_name, description, quantity,
                 unit_price, line_total, category, category_source)
            SELECT id, dispatch_id, sl_no, item_name, description, quantity,
                   unit_price, line_total, category, category_source
            FROM dispatch_items""")
        after = conn.execute("SELECT COUNT(*) FROM dispatch_items_new").fetchone()[0]
        if after != before:
            raise RuntimeError(f"item rebuild copied {after} of {before} rows")
        conn.execute("DROP TABLE dispatch_items")
        conn.execute("ALTER TABLE dispatch_items_new RENAME TO dispatch_items")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_dispatch_items_dispatch "
                     "ON dispatch_items(dispatch_id, sl_no)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_dispatch_items_uncategorised "
                     "ON dispatch_items(category) WHERE category IS NULL")
        problems = conn.execute("PRAGMA foreign_key_check(dispatch_items)").fetchall()
        if problems:
            raise RuntimeError(f"item rebuild left {len(problems)} orphaned rows")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_item_columns(conn):
    """Columns added to item lines after the table existed.

    After _migrate_items_hsn on purpose: that rebuild copies the columns it
    knows by name, so anything added before it would be dropped again.
    """
    have = {row["name"] for row in conn.execute("PRAGMA table_info(dispatch_items)")}
    with conn:
        if "unit" not in have:
            # Blank means the usual: "No" for one, "Nos" for more. Set by hand
            # on the dispatch pane for anything counted otherwise — a "Set".
            conn.execute("ALTER TABLE dispatch_items ADD COLUMN unit TEXT NOT NULL DEFAULT ''")


def _migrate_products_categories(conn):
    """Let the products table hold every category the code knows.

    The live table was created before `motor` was a category, and a CHECK
    cannot be changed in place, so it is rebuilt — same procedure and same
    safeguards as the item table. The seeds are then run again at once:
    seeding happens before migrations on start-up, so without this the motor
    patterns would only arrive on the restart after this one.
    """
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'products'"
    ).fetchone()
    if sql is None:
        return
    allowed = re.search(r"category IN \(([^)]*)\)", sql["sql"])
    have = set(re.findall(r"'([a-z_]+)'", allowed.group(1))) if allowed else set()
    if set(categorise.CATEGORIES) <= have:
        return

    # Python's sqlite3 opens a transaction implicitly on the first write and
    # leaves it open; BEGIN inside one fails. Close anything pending first.
    if conn.in_transaction:
        conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        before = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        cats = ", ".join(f"'{c}'" for c in categorise.CATEGORIES)
        conn.execute(f"""
            CREATE TABLE products_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pattern TEXT NOT NULL,
                match_key TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL CHECK (category IN ({cats})),
                source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('seed', 'manual')),
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )""")
        conn.execute("""
            INSERT INTO products_new (id, pattern, match_key, category, source, created_at)
            SELECT id, pattern, match_key, category, source, created_at FROM products""")
        after = conn.execute("SELECT COUNT(*) FROM products_new").fetchone()[0]
        if after != before:
            raise RuntimeError(f"products rebuild copied {after} of {before} rows")
        conn.execute("DROP TABLE products")
        conn.execute("ALTER TABLE products_new RENAME TO products")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_products_category ON products(category)")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    with conn:
        _seed_products(conn)


def _migrate_freight_exemptions(conn):
    """Add The Professional Couriers to the no-freight list, if it was untouched.

    Only a value still exactly as this app first shipped it is changed; a list
    somebody has edited on the settings screen is theirs.
    """
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'couriers_without_charge'"
    ).fetchone()
    if row is not None and row["value"].strip() == "Blue Dart":
        set_setting(conn, "couriers_without_charge",
                    DEFAULT_SETTINGS["couriers_without_charge"])


def _migrate_row_names(conn):
    """"Courier" is "Logistics Partner" and the freight row is "Freight Charges
    (To Be Paid To Logistics Partner)" now: said so in the saved templates, and
    in the edited mails of dispatches not yet sent. A line is changed only where
    it is the whole label; the old names are still read either way."""
    lines_re = {"Courier": "Logistics Partner",
                "Freight Charges To Be Courier Partner": "Freight Charges (To Be Paid To Logistics Partner)"}
    def renamed(text):
        return "\n".join(lines_re.get(line.strip(), line) for line in (text or "").split("\n"))
    with conn:
        for row in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'mail_body%'").fetchall():
            new = renamed(row["value"])
            if new != row["value"]:
                conn.execute("UPDATE settings SET value = ? WHERE key = ?", (new, row["key"]))
        for row in conn.execute("SELECT id, mail_body_override FROM dispatches "
                                "WHERE status IN ('draft', 'ready') AND mail_body_override != ''").fetchall():
            new = renamed(row["mail_body_override"])
            if new != row["mail_body_override"]:
                conn.execute("UPDATE dispatches SET mail_body_override = ? WHERE id = ?", (new, row["id"]))


def _seed_freight_cities(conn):
    """Fill the destination cities from the office's rate sheet — once.

    Only the first time: after that the table is the office's, and a city they
    deleted must not come back at the next restart. A settings flag records
    that the seeding happened.
    """
    if get_settings(conn).get("freight_cities_seeded") == "1":
        return
    with conn:
        for name, road, air, aliases in freight.SM_RATES:
            conn.execute(
                "INSERT INTO freight_cities (name, courier, road_rate, air_rate, aliases) "
                "VALUES (?, 'SM Express', ?, ?, ?) ON CONFLICT DO NOTHING",
                (name, str(road) if road is not None else "",
                 str(air) if air is not None else "", ",".join(aliases)))
    set_setting(conn, "freight_cities_seeded", "1")


# --- the destination cities --------------------------------------------------------

def freight_cities(conn, courier=None):
    """Every destination city, by courier and name, as dicts."""
    sql = "SELECT * FROM freight_cities"
    args = ()
    if courier:
        sql += " WHERE courier = ?"
        args = (courier,)
    rows = conn.execute(sql + " ORDER BY courier, name COLLATE NOCASE", args).fetchall()
    return [dict(r) for r in rows]


def city_tuples(conn, courier):
    """One courier's cities in the shape freight.find_city reads:
    (NAME, road, air, aliases) — the shape of freight.SM_RATES."""
    return tuple((c["name"], fmt.dec(c["road_rate"]), fmt.dec(c["air_rate"]),
                  tuple(a for a in c["aliases"].split(",") if a))
                 for c in freight_cities(conn, courier))


def get_freight_city(conn, city_id):
    row = conn.execute("SELECT * FROM freight_cities WHERE id = ?", (city_id,)).fetchone()
    return dict(row) if row else None


def city_fields(form):
    """What was typed for a city, tidied, and what is wrong with it (or None)."""
    name = " ".join((form.get("name") or "").split()).upper()
    state = " ".join((form.get("state") or "").split())
    courier = (form.get("courier") or "").strip()
    fields = {"name": name, "state": state, "courier": courier}
    if not name:
        return fields, "the city needs a name"
    if courier not in freight.COURIERS:
        return fields, "choose SM Express or Delhivery"
    for key, label in (("road_rate", "road"), ("air_rate", "air")):
        text = (form.get(key) or "").replace(",", "").replace("₹", "").strip()
        if not text:
            fields[key] = ""
            continue
        value = fmt.dec(text)
        if value is None or value < 0 or value > 100000:
            fields[key] = text
            return fields, f"the {label} rate should be an amount in rupees per kg, like 16 or 22.5"
        # 16 rather than 16.00, 22.5 rather than 22.50 — as the sheet writes them.
        fields[key] = str(int(value)) if value == value.to_integral() else str(value.normalize())
    return fields, None


def save_freight_city(conn, fields, city_id=None):
    """Add a city, or change one. Returns an error in words, or None."""
    clash = conn.execute(
        "SELECT id FROM freight_cities WHERE courier = ? AND name = ? COLLATE NOCASE AND id IS NOT ?",
        (fields["courier"], fields["name"], city_id)).fetchone()
    if clash:
        return f"{fields['name'].title()} is already in the list for {fields['courier']}"
    with conn:
        if city_id is None:
            conn.execute(
                "INSERT INTO freight_cities (name, state, courier, road_rate, air_rate) "
                "VALUES (:name, :state, :courier, :road_rate, :air_rate)", fields)
        else:
            conn.execute(
                "UPDATE freight_cities SET name = :name, state = :state, courier = :courier, "
                "  road_rate = :road_rate, air_rate = :air_rate, "
                "  updated_at = datetime('now', 'localtime') WHERE id = :id",
                {**fields, "id": city_id})
    return None


def delete_freight_city(conn, city_id):
    with conn:
        conn.execute("DELETE FROM freight_cities WHERE id = ?", (city_id,))


def _migrate_customer_names(conn):
    """Respace names already in the book.

    Same rule as the prefix migration: a row whose new key would collide with
    another customer is left alone rather than merged.
    """
    for row in conn.execute("SELECT id, name FROM customers").fetchall():
        clean = names.respace(row["name"])
        if clean == row["name"]:
            continue
        key = categorise.match_key(_strip_prefix(clean))
        clash = conn.execute(
            "SELECT id FROM customers WHERE match_key = ? AND id != ?", (key, row["id"])
        ).fetchone()
        if clash:
            continue
        with conn:
            conn.execute("UPDATE customers SET name = ?, match_key = ? WHERE id = ?",
                         (clean, key, row["id"]))


def _migrate_customer_prefixes(conn):
    """Strip honorifics from names already in the book.

    Rows written before the prefix rule understood "M/S." with no space after
    it still read "M/S.MVPATEL&CO". A row whose stripped key would collide with
    another customer is left alone rather than merged: two customers becoming
    one silently is a worse outcome than one keeping an ugly name.
    """
    for row in conn.execute("SELECT id, name, match_key FROM customers").fetchall():
        clean = _strip_prefix(row["name"])
        if clean == row["name"]:
            continue
        key = categorise.match_key(clean)
        clash = conn.execute(
            "SELECT id FROM customers WHERE match_key = ? AND id != ?", (key, row["id"])
        ).fetchone()
        if clash:
            continue
        with conn:
            conn.execute(
                "UPDATE customers SET name = ?, match_key = ? WHERE id = ?",
                (clean, key, row["id"]),
            )


def _seed_products(conn):
    """Put the shipped patterns in, leaving any already there alone.

    ON CONFLICT rather than INSERT OR IGNORE, and the difference is the whole
    point. OR IGNORE also swallows a CHECK failure, and that is how the motor
    patterns went missing: the live products table predates the motor category,
    its CHECK refused them, and they were dropped without a word on every start
    for weeks. Every motor on every invoice was held as uncategorised. Only a
    true duplicate is skipped now; anything refused for another reason is said.
    """
    refused = []
    for pattern, category in categorise.seeds():
        try:
            conn.execute(
                "INSERT INTO products (pattern, match_key, category, source) "
                "VALUES (?, ?, ?, 'seed') ON CONFLICT(match_key) DO NOTHING",
                (pattern, categorise.match_key(pattern), category),
            )
        except sqlite3.IntegrityError as exc:
            refused.append(f"{pattern!r} ({category}): {exc}")
    if refused:
        print("dispatch-mailer: product patterns the database refused — "
              "its schema is behind the code:\n  " + "\n  ".join(refused),
              file=sys.stderr)
    return refused


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
# No rate and no line of template text lives in Python. These are the values a
# fresh database starts with; the settings screen overwrites them.

DEFAULT_SUBJECT = "Dispatch of your order — Invoice {{ invoice_no }}"

# Placeholder wording. It is NOT the house style and must be replaced before
# go-live: see the note the settings screen prints above it.
DEFAULT_BODY = """Dear {{ customer_name }},

Your order against invoice {{ invoice_no }} dated {{ invoice_date }} has been
dispatched on {{ dispatch_date }}.

Consignment details
  Courier        : {{ courier_name }}
  LR number      : {{ lr_number }}
  Boxes          : {{ box_count }}
  Fans           : {{ fan_count }}
  Spares         : {{ spares_breakdown }}

Items
{{ item_list }}

  Invoice total  : {{ invoice_total }}
  Courier charge : {{ courier_charge }}

The invoice copy and the LR copy are attached. Please check the goods on
receipt and let us know if anything is amiss.

Regards,
Acme
"""

# Blue Dart wording, in the house style the office already uses for them. It
# quotes the waybill and its date and nothing else — no courier charge, no
# carton count — because Blue Dart is not billed per consignment here.
# The house style, one wording per courier. They differ only where the courier
# does: Blue Dart is not billed per consignment here and is not quoted a carton
# count, so their mail says neither. Each is seeded as its own setting so it
# can be tuned on its own — changing how Delhivery dispatches read should not
# touch what goes out with Blue Dart.
# From Acme_Dispatch_Invoice.docx, the office's own template.
HOUSE_SUBJECT = "Acme Dispatch Information"


def house_body(cartons=True, charge=True, total=False):
    """The office's dispatch mail, as laid out in Acme_Dispatch_Invoice.docx.

    Written here as plain text so it can be edited in a box; it goes out as the
    Word template's two-column table (mailtext.to_html). Every labelled block
    whose value is blank is dropped whole, which is what makes one wording
    serve every courier: Blue Dart and The Professional Couriers have no
    freight worked out, so their freight row is simply not there, and a
    dispatch with no repair note has no Note.

    The arguments are kept only so older callers still work; the wording no
    longer varies by courier.
    """
    return (
        # Sir / Madam by default (1 Oct 2026); the greeting is typed over in
        # the mail itself where the person is known.
        "Dear Sir / Madam,\n"
        "\n"
        "Your consignment has been dispatched from {{ dispatch_location }}. "
        "Details are as follows.\n"
        "\n"
        "Note:\n"
        "{{ repair_note }}\n"
        "\n"
        "Total Items\n"
        "{{ item_lines }}\n"
        "\n"
        "Total Cartons\n"
        "{{ cartons_count }}\n"
        "\n"
        "Logistics Partner\n"
        "{{ courier_mail_name }}\n"
        "\n"
        "LR No./ Date\n"
        "{{ lr_no_date }}\n"
        "\n"
        "Freight Charges (To Be Paid To Logistics Partner)\n"
        "{{ freight_rs }}\n"
        "\n"
        "Please refer to the attached Invoice and {{ courier_mail_name }} Document for your reference.\n"
        "\n"
        # Two blank lines before the sign-off: the second is a line holding
        # only mailtext.SPACER, which is how an extra blank line is kept.
        "\u200b\n"
        "Regards,\n"
        "{{ signature }}\n"
    )


# What each courier's wording leaves out.
COURIER_WORDING = {
    "Delhivery": {},
    "The Professional Couriers": {},
    "SM Express Logistics": {},
    "PK Travels": {},
    "Sai Krishna Transport Company": {},
    # Their structure, given line for line: it carries Total Cartons (which
    # defaults to one package, because nobody counts them for Blue Dart), and
    # neither a courier charge nor an invoice total.
    "Blue Dart": {"charge": False, "total": False},
}

BLUE_DART_SUBJECT = HOUSE_SUBJECT
BLUE_DART_BODY = house_body(**COURIER_WORDING["Blue Dart"])


def template_key(base, courier_name):
    """The settings key holding this courier's wording, e.g. mail_body.blue-dart.

    A courier with no wording of its own falls back to the general template, so
    adding one is a matter of saving a setting rather than changing any code.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", (courier_name or "").lower()).strip("-")
    return f"{base}.{slug}" if slug else base


def template_for(settings, base, courier_name):
    return settings.get(template_key(base, courier_name)) or settings.get(base, "")


DEFAULT_SETTINGS = {
    # The courier rate table. `configured` false is what makes every row hold
    # back with "courier rate table not set up" until the formula is entered.
    # The interim formula, in use until the real slab table arrives:
    #   20/kg on the waybill weight, + 0.2% of the invoice total as insurance,
    #   + 18% GST on the sum.
    # Every figure here is editable on the settings screen; switching `method`
    # to "slabs" moves over to the band table below it.
    "courier_rates": json.dumps(
        {
            "configured": True,
            "method": "interim",
            "per_kg": "20",
            "insurance_percent": "0.2",
            "gst_percent": "18",
            "minimum_charge": "",
            "slabs": [{"upto_kg": "", "rate": ""}],
            "per_kg_above_top_slab": "",
        },
        indent=2,
    ),
    "mail_subject": DEFAULT_SUBJECT,
    "mail_body": DEFAULT_BODY,
    # One per courier, seeded below by _courier_defaults().
    # Blue Dart is not billed per consignment here and sends no docket, so a
    # carton count is neither read nor wanted. Comma separated; the settings
    # screen edits it.
    # Where consignments leave from, when the invoice does not say. The mail
    # opens "dispatched from Bangalore".
    "default_dispatch_location": "Bangalore",
    # GST state code -> the branch in that state. The supplier's GSTIN is on
    # every invoice and its first two digits are the state, which is the only
    # reliable thing on the page that says where it was raised.
    "dispatch_locations_by_state": json.dumps(
        {"29": "Bangalore", "27": "Mumbai", "33": "Chennai", "36": "Hyderabad"},
        indent=2,
    ),
    # Carriers whose freight is whatever they tell us, entered as stated with
    # no rate table applied to it.
    # Carriers an operator has confirmed on a docket. New ones arrive
    # constantly; naming one here once means it is recognised from then on,
    # without anybody changing code.
    "learned_couriers": "[]",
    # Words learned for putting the spaces back into scanned item names — see
    # names.respace_item. Grows from text-layer invoices and hand corrections.
    "item_words": "[]",
    "couriers_freight_as_stated": "Delhivery",
    # No freight is worked out for these, so the mail has no freight row for
    # them either. Blue Dart are not billed per consignment; Professional were
    # added when the office's Word template left their freight line out.
    "couriers_without_charge": "Blue Dart, The Professional Couriers",
    "couriers_without_box_count": "Blue Dart",
    # Who the mails are signed by. A setting, not a constant: the person who
    # sends them is not the person who wrote this.
    "mail_signature": "Vinay Sarode",
    "sender_mailbox": "",
    # The name the customer sees beside the address: "Acme <…>".
    "sender_name": "Acme",
    # Seconds between mails in a live batch. Fifty in two seconds looks like a
    # spammer to Yahoo and to every customer's mail server.
    "send_pause_seconds": "4",
    # Copied on every mail, whoever it is for (1 Oct 2026). Shown on each mail
    # as a fixed CC; other CCs are added beside it. Edited on Settings.
    "default_cc": "ops@example.com",
    # No longer read: every send is live (30 Sep 2026).
    "dry_run": "0",
    "max_attachment_mb": "20",
    "allowed_attachment_types": "pdf,jpg,jpeg,png",
}


def _courier_defaults():
    """{settings key: wording} for every courier we know.

    The plain `mail_subject`/`mail_body` keys are in here too, because they are
    what a courier with no wording of its own falls back to — and new couriers
    arrive constantly. Left on the old generic wording, Chittoor Transport and
    Kallada Logistics would both have written to customers in a format the
    office does not use, and, because the row is read back out of the mail by
    the same labels the house wording uses, nothing typed into those mails
    would have reached the row either.
    """
    out = {"mail_subject": HOUSE_SUBJECT, "mail_body": house_body()}
    for name, leaves_out in COURIER_WORDING.items():
        out[template_key("mail_subject", name)] = HOUSE_SUBJECT
        out[template_key("mail_body", name)] = house_body(**leaves_out)
    return out


def _seed_settings(conn):
    for key, value in {**DEFAULT_SETTINGS, **_courier_defaults()}.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value)
        )


def get_settings(conn):
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    settings = {**DEFAULT_SETTINGS, **_courier_defaults()}
    settings.update({r["key"]: r["value"] for r in rows})
    return settings


def set_setting(conn, key, value):
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) "
            "VALUES (?, ?, datetime('now', 'localtime')) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = datetime('now', 'localtime')",
            (key, value),
        )


def learn_courier(conn, name):
    """Remember a carrier an operator has just named on a docket."""
    name = (name or "").strip()
    if not name:
        return
    settings = get_settings(conn)
    try:
        known = json.loads(settings.get("learned_couriers") or "[]")
    except json.JSONDecodeError:
        known = []
    if any(n.lower() == name.lower() for n in known):
        return
    if any(n.lower() == name.lower() for n in _builtin_courier_names()):
        return
    known.append(name)
    set_setting(conn, "learned_couriers", json.dumps(known))
    _load_learned(known)


def item_words(conn):
    try:
        return json.loads(get_settings(conn).get("item_words") or "[]")
    except json.JSONDecodeError:
        return []


def learn_item_words(conn, item_names):
    """Remember the words in item names whose spacing can be trusted.

    From a text-layer invoice, where the spacing is the supplier's own, and
    from a name somebody corrected by hand. A word that is itself two known
    words run together — a supplier's own MOTORLOGAN — is not learned: taking
    it as one word would stop that split from ever being made again.
    """
    known = set(item_words(conn))
    vocab = {w.upper() for w in names.ITEM_WORDS} | known
    added = []
    for name in item_names:
        for word in re.findall(r"[A-Za-z]{3,}", name or ""):
            word = word.upper()
            if word in vocab:
                continue
            if names._cover(word, vocab, min_len=3):
                continue
            vocab.add(word)
            known.add(word)
            added.append(word)
    if added:
        set_setting(conn, "item_words", json.dumps(sorted(known)))
    return added


def _spaced(conn, items, from_scan):
    """Items with their names spaced, learning from the ones that already are.

    Every line an invoice is read into goes through here, from text or from a
    scan — so this is also where a service charge (HSN 34052000, the
    customisation charge) is left out: it is not an item and is never stored.
    """
    items = [i for i in items if not categorise.is_service_charge(i.get("hsn"))]
    if not from_scan:
        learn_item_words(conn, [i.get("item_name", "") for i in items])
        return items
    learned = item_words(conn)
    return [{**i, "item_name": names.respace_item(i.get("item_name", ""), learned)}
            for i in items]


def learned_couriers(conn):
    try:
        return json.loads(get_settings(conn).get("learned_couriers") or "[]")
    except json.JSONDecodeError:
        return []


def _builtin_courier_names():
    try:
        import couriers
        return [c["name"] for c in couriers.COURIERS]
    except Exception:
        return []


def _load_learned(names):
    """Hand the learned names to the parser, which has no database."""
    try:
        import couriers
        for name in names:
            couriers.remember(name)
    except Exception:
        pass


def courier_rates(settings):
    try:
        return json.loads(settings.get("courier_rates") or "{}")
    except json.JSONDecodeError:
        return {}


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------

def find_customer(conn, name):
    """The customer this name refers to, or None.

    Two passes. The first is the exact normalised key. The second exists
    because the courier waybill prints the recipient with every space stripped
    out — "M/S.MVPATEL&CO" for the invoice's "M/S M V PATEL and CO" — so a
    bundle would otherwise open a second, duplicate customer for somebody
    already in the book.

    Squashing removes the spaces from both sides and spells "&" as "and", which
    makes those two the same string. It is a fallback, never the stored key:
    two genuinely different customers whose names differ only by spacing would
    collide, and the exact match is tried first so that stays hypothetical.
    """
    clean = _strip_prefix(name)
    key = categorise.match_key(clean)
    if not key:
        return None

    exact = conn.execute(
        "SELECT * FROM customers WHERE match_key = ?", (key,)
    ).fetchone()
    if exact:
        return exact

    wanted = _squash_key(clean)
    if not wanted:
        return None
    for row in conn.execute("SELECT * FROM customers").fetchall():
        if _squash_key(row["name"]) == wanted:
            return row
    return None


_SQUASH_PREFIXES = ("mrs", "messrs", "ms", "mr")


def _squash_key(name):
    """'M/S M V PATEL and CO' and 'M/S.MVPATEL&CO' both -> 'mvpatelandco'.

    The honorific is stripped after squashing rather than before, because the
    waybill writes it closed up ("M/S.MVPATEL&CO") and _strip_prefix is looking
    for a space that is not there.

    Stripping a leading "mr" would also bite two letters off a name like
    MRIDULA — but it bites the same two off both sides of the comparison, so
    they still match each other. Only a customer genuinely named IDULA could
    collide, and the exact key is always tried first.
    """
    text = (name or "").lower().replace("&", " and ")
    squashed = "".join(ch for ch in text if ch.isalnum())
    for prefix in _SQUASH_PREFIXES:
        if squashed.startswith(prefix) and len(squashed) > len(prefix) + 2:
            return squashed[len(prefix):]
    return squashed


# "M/S MANGALDEEP", "M/S. M V PATEL and CO", "M/S.MVPATEL&CO" — a space, a dot,
# both or neither. The waybill in particular writes it closed up, which is how
# "M/S.MVPATEL&CO" survived as a customer's name and would have been read out
# in a salutation.
# Two alternatives, because they need different rules about what may follow.
# "M/S" carries a slash and nothing else begins that way, so it can be stripped
# even when it runs straight into the name — "M/SLAESPADA", which is how the
# waybill writes it. "MR" and "MS" have no such marker and must be followed by
# a word boundary, or MACJ SURAT loses its first two letters.
NAME_PREFIX_RE = re.compile(
    # A stray "e:" left from the "Name:" label may come first; "MIS" is how a
    # scan reads "M/S" (5 Oct 2026). "MIS" only as a word, so MISHRA stays.
    r"^\s*(?:[A-Za-z]{1,2}\s*[:\uff1a]\s*(?=M))?(?:M\s*/\s*S[.\s]*|(?:MESSRS|MRS|MR|MS|MIS)\b[.\s]*)",
    re.IGNORECASE
)


def _strip_prefix(name):
    """The customer's name without the honorific.

    Not decoration: the prefix is not part of who the customer is, it is not
    part of the matching key, and it is not something to put in front of their
    name in a mail. Stripped only when something is left afterwards, so a
    customer genuinely called "MS" keeps their name.
    """
    text = (name or "").strip()
    stripped = NAME_PREFIX_RE.sub("", text).strip()
    return stripped if stripped else text


def _name_words(conn):
    """The words of the names in the Customer Master that somebody has read —
    a name still waiting to be checked may be the very thing that is wrong."""
    words = set()
    for row in conn.execute("SELECT name FROM customers WHERE name_unchecked = 0"):
        for w in re.findall(r"[A-Za-z]+", row["name"] or ""):
            if len(w) >= 3:
                words.add(w.upper())
    return words


def ensure_customer(conn, name, gstin="", name_unchecked=False):
    """Find the customer, or leave a stub behind for someone to complete.

    A stub is not a failure: it is how the customer table fills itself up. The
    dispatch goes red with "no email address on file" and the queue offers the
    inline form that turns the stub into a real row.
    """
    existing = find_customer(conn, name)
    if existing:
        return existing
    # Put the spaces back before the name is stored, so what the operator is
    # asked to confirm is "PREMIO ENTERPRISES" rather than "PREMIOENTERPRISES".
    # It is still only a suggestion — the row stays held until a person has
    # read it — but confirming beats retyping on every row of the queue.
    clean = names.respace(_strip_prefix(name), learned=_name_words(conn))
    key = categorise.match_key(clean)
    if not key:
        return None
    # Looked up, and returned, by the key it is stored under. The name as read
    # ("EXIMSEATINGS") and the name respaced ("EXIM SEATINGS") have different
    # keys: the stub went in under the second and was looked for under the
    # first, so the next reading of the same scan found nothing, inserted again
    # and hit UNIQUE — "the scan could not be read: an internal error", and the
    # whole reading of LP 262700587 was thrown away (4 Nov 2026).
    existing = find_customer(conn, clean)
    if existing:
        return existing
    conn.execute(
        "INSERT OR IGNORE INTO customers (name, match_key, gstin, is_stub, name_unchecked) "
        "VALUES (?, ?, ?, 1, ?)",
        (clean, key, gstin or "", 1 if name_unchecked else 0),
    )
    return conn.execute("SELECT * FROM customers WHERE match_key = ?", (key,)).fetchone()


def save_customer(conn, customer_id, email, cc_emails="", notes=None, name=None,
                  contact_name=None, contact_title=None):
    fields = ["email = ?", "cc_emails = ?", "is_stub = ?",
              "updated_at = datetime('now', 'localtime')"]
    values = [email.strip(), cc_emails.strip(), 0 if email.strip() else 1]
    if contact_name is not None:
        fields.insert(0, "contact_name = ?")
        values.insert(0, contact_name.strip())
    if contact_title is not None:
        fields.insert(0, "contact_title = ?")
        values.insert(0, contact_title.strip())
    if notes is not None:
        fields.insert(0, "notes = ?")
        values.insert(0, notes)
    if name:
        fields.insert(0, "name = ?")
        values.insert(0, name.strip())
        # Somebody has now looked at it, which is the whole point of the flag.
        fields.insert(0, "name_unchecked = 0")
    values.append(customer_id)
    with conn:
        conn.execute(f"UPDATE customers SET {', '.join(fields)} WHERE id = ?", values)


def delete_customer(conn, customer_id):
    """Remove a customer from the book for good (5 Oct 2026). Returns its name,
    or None when there was no such customer.

    Its dispatches stay. They keep the customer's name as it was read off the
    invoice and lose only the link, so a sent mail's record is untouched and an
    open one asks for an address again before it can go.
    """
    row = conn.execute("SELECT name FROM customers WHERE id = ?", (customer_id,)).fetchone()
    if row is None:
        return None
    with conn:
        open_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM dispatches WHERE customer_id = ? AND status IN ('draft','ready')",
            (customer_id,))]
        conn.execute("UPDATE dispatches SET customer_id = NULL WHERE customer_id = ?", (customer_id,))
        conn.execute("DELETE FROM customers WHERE id = ?", (customer_id,))
    for dispatch_id in open_ids:
        refresh(conn, dispatch_id)
    return row["name"]


def list_customers(conn, stubs_only=False):
    sql = "SELECT * FROM customers"
    if stubs_only:
        sql += " WHERE is_stub = 1"
    return conn.execute(sql + " ORDER BY is_stub DESC, name").fetchall()


# ---------------------------------------------------------------------------
# Products / categorisation
# ---------------------------------------------------------------------------

def pattern_map(conn):
    rows = conn.execute("SELECT match_key, category FROM products").fetchall()
    return {r["match_key"]: r["category"] for r in rows}


def teach_category(conn, pattern, category):
    """Assign a category once and remember it.

    Also re-runs across every line already sitting uncategorised, so teaching a
    rule clears the backlog it was taught for instead of only the row in front
    of you.
    """
    if category not in categorise.CATEGORIES:
        raise ValueError(f"unknown category {category!r}")
    key = categorise.match_key(pattern)
    if not key:
        raise ValueError("a pattern cannot be blank")
    with conn:
        conn.execute(
            "INSERT INTO products (pattern, match_key, category, source) "
            "VALUES (?, ?, ?, 'manual') "
            "ON CONFLICT(match_key) DO UPDATE SET category = excluded.category, "
            "source = 'manual'",
            (pattern.strip(), key, category),
        )
    return recategorise_uncategorised(conn)


def recategorise_uncategorised(conn):
    """Re-run the categoriser over every unmatched line. Returns how many
    lines it managed to fill in."""
    patterns = pattern_map(conn)
    rows = conn.execute(
        "SELECT id, dispatch_id, item_name, description, hsn FROM dispatch_items "
        "WHERE category IS NULL"
    ).fetchall()
    touched = 0
    dispatch_ids = set()
    with conn:
        for row in rows:
            cat, source = categorise.categorise(
                row["item_name"], row["description"], patterns, hsn=row["hsn"]
            )
            if cat:
                conn.execute(
                    "UPDATE dispatch_items SET category = ?, category_source = ? WHERE id = ?",
                    (cat, source, row["id"]),
                )
                touched += 1
                dispatch_ids.add(row["dispatch_id"])
    for dispatch_id in dispatch_ids:
        refresh(conn, dispatch_id)
    return touched


def uncategorised_items(conn):
    """One row per distinct unmatched description, newest first, with a count
    of how many lines are waiting on it. Teaching happens per description, not
    per line — the same rod appears on thirty invoices."""
    return conn.execute(
        "SELECT item_name, description, COUNT(*) AS lines, "
        "       COUNT(DISTINCT dispatch_id) AS dispatches, MAX(id) AS newest "
        "FROM dispatch_items WHERE category IS NULL "
        "GROUP BY item_name, description ORDER BY newest DESC"
    ).fetchall()


def set_item_category(conn, item_id, category):
    """Override one line without teaching a rule for it."""
    if category not in categorise.CATEGORIES:
        raise ValueError(f"unknown category {category!r}")
    with conn:
        conn.execute(
            "UPDATE dispatch_items SET category = ?, category_source = 'manual' WHERE id = ?",
            (category, item_id),
        )
    row = conn.execute(
        "SELECT dispatch_id FROM dispatch_items WHERE id = ?", (item_id,)
    ).fetchone()
    if row:
        refresh(conn, row["dispatch_id"])


# ---------------------------------------------------------------------------
# Dispatches
# ---------------------------------------------------------------------------

class DuplicateInvoice(Exception):
    """This invoice number is already in the queue."""

    def __init__(self, dispatch_id, invoice_no):
        super().__init__(f"invoice {invoice_no} is already in the queue")
        self.dispatch_id = dispatch_id
        self.invoice_no = invoice_no


class NotADispatch(Exception):
    """The uploaded PDF is not a customer invoice."""


def create_dispatch(conn, parsed, pdf_path):
    """Turn one parse result into a dispatch record.

    Refuses two documents outright rather than letting them into the queue as
    junk that someone has to recognise and cancel:
      * a stock transfer memo — it moves goods between our own branches, so
        there is no customer and no invoice total to quote
      * an invoice already in the queue — the first duplicate defence
    """
    if parsed.get("is_stock_transfer"):
        raise NotADispatch(
            "this is a stock transfer memo, not a customer invoice — it moves "
            "goods between branches, so there is nobody to mail"
        )

    invoice_no = (parsed.get("invoice_no") or "").strip()
    if invoice_no:
        existing = invoice_taken(conn, invoice_no)
        if existing:
            raise DuplicateInvoice(existing, invoice_no)

    customer = ensure_customer(
        conn, parsed.get("customer_name", ""),
        name_unchecked=parsed.get("customer_name_source") == "waybill",
    )
    patterns = pattern_map(conn)

    with conn:
        cur = conn.execute(
            "INSERT INTO dispatches (invoice_no, customer_id, customer_name, "
            "  supplier_name, invoice_date, invoice_date_raw, invoice_total, "
            "  lr_number, courier_name, courier_guess, dispatch_location, "
            "  lr_is_handwritten, "
            "  lr_guess, lr_guess_trusted, "
            "  dispatch_date, weight_kg, box_count, from_waybill, "
            "  waybill_fields, invoice_pdf_path, invoice_scan_path, parse_notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                invoice_no,
                customer["id"] if customer else None,
                _strip_prefix((parsed.get("customer_name") or "").strip()),
                (parsed.get("supplier_name") or "").strip(),
                fmt.date_in(parsed.get("invoice_date", "")),
                (parsed.get("invoice_date") or "").strip(),
                parsed.get("invoice_total") or "",
                (parsed.get("lr_number") or "").strip(),
                (parsed.get("courier_name") or "").strip(),
                (parsed.get("courier_guess") or "").strip(),
                dispatch_location(get_settings(conn), parsed.get("supplier_gstin")),
                1 if parsed.get("lr_is_handwritten") else 0,
                (parsed.get("lr_guess") or "").strip(),
                1 if parsed.get("lr_guess_trusted") else 0,
                fmt.date_in(parsed.get("dispatch_date_from_waybill", "")),
                (parsed.get("weight_kg") or "").strip(),
                _int(parsed.get("box_count")),
                1 if parsed.get("has_waybill") else 0,
                json.dumps(parsed.get("waybill_filled") or []),
                pdf_path,
                # A PDF with no text layer on its invoice pages IS the signed
                # scan — it is what somebody put on the glass. Filing it as the
                # billing-software copy put an amber "using system copy" note on
                # every real dispatch and told the operator the opposite of the
                # truth. The billing-software PDF is the one that has text.
                pdf_path if parsed.get("is_scanned_invoice") else None,
                "\n".join(parsed.get("notes") or []),
            ),
        )
        dispatch_id = cur.lastrowid
        for item in _spaced(conn, parsed.get("items") or [], bool(parsed.get("read_by_ocr"))):
            cat, source = categorise.categorise(
                item.get("item_name", ""), item.get("description", ""), patterns,
                hsn=item.get("hsn", ""),
            )
            conn.execute(
                "INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, description, "
                "  quantity, unit_price, line_total, hsn, category, category_source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dispatch_id,
                    item.get("sl_no", 0),
                    item.get("item_name", ""),
                    item.get("description", ""),
                    _int(item.get("quantity")),
                    item.get("unit_price", "") or "",
                    item.get("line_total", "") or "",
                    item.get("hsn", "") or "",
                    cat,
                    source,
                ),
            )
    if parsed.get("upload_name"):
        with conn:
            conn.execute("UPDATE dispatches SET invoice_pdf_name = ? WHERE id = ?",
                         (parsed["upload_name"], dispatch_id))
    if parsed.get("box_count_estimated"):
        with conn:
            conn.execute("UPDATE dispatches SET box_count_estimated = 1 WHERE id = ?", (dispatch_id,))
    if parsed.get("consignment_total"):
        with conn:
            conn.execute("UPDATE dispatches SET consignment_total = ? WHERE id = ?",
                         (parsed["consignment_total"], dispatch_id))
    if parsed.get("other_invoice_nos"):
        with conn:
            conn.execute("UPDATE dispatches SET lorry_invoice_nos = ? WHERE id = ?",
                         (", ".join(parsed["other_invoice_nos"]), dispatch_id))
    if parsed.get("document_mismatch"):
        with conn:
            conn.execute("UPDATE dispatches SET doc_mismatch = ? WHERE id = ?",
                         (json.dumps(parsed["document_mismatch"]), dispatch_id))
    # The INSERT above has already committed. If working out the hold reasons
    # then fails, the row is left behind half-built — no invoice number, no
    # courier, holding a file nobody can act on. One did exactly that when a
    # local variable shadowed the courier module. Undo it rather than leave the
    # operator to find it.
    try:
        refresh(conn, dispatch_id)
    except Exception:
        with conn:
            conn.execute("DELETE FROM dispatch_items WHERE dispatch_id = ?", (dispatch_id,))
            conn.execute("DELETE FROM dispatches WHERE id = ?", (dispatch_id,))
        raise
    store_destination(conn, dispatch_id, parsed)
    if not parsed.get("is_scanned_invoice"):
        # A text PDF is read already: it may be the other half of a
        # consignment. (A scan is joined when its reading finishes.)
        return _try_merge(conn, dispatch_id)
    return dispatch_id


EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}$")


def split_emails(text):
    """Addresses from a box: separated by commas, semicolons, spaces or lines."""
    return [a for a in re.split(r"[,;\s]+", text or "") if a]


def _field(row, key):
    return row[key] if row is not None and key in row.keys() else None


def recipients(dispatch, customer):
    """(to, cc) for this dispatch's mail.

    The dispatch's own, where somebody set them on the pane; otherwise the
    customer's — whose email box may hold several addresses, all of them To.
    """
    to, cc = _field(dispatch, "mail_to"), _field(dispatch, "mail_cc")
    if to is None:
        to = (customer["email"] if customer is not None else "") or ""
    if cc is None:
        cc = (customer["cc_emails"] if customer is not None else "") or ""
    return split_emails(to), split_emails(cc)


def default_cc(settings):
    """The CC addresses every mail carries, from Settings."""
    return split_emails((settings or {}).get("default_cc") or "")


def with_default_cc(cc, settings):
    """The default CC first, then the mail's own — each address once."""
    out, seen = [], set()
    for address in default_cc(settings) + list(cc):
        if address.lower() not in seen:
            seen.add(address.lower())
            out.append(address)
    return out


def bcc_for(dispatch, customer):
    """Blind copies for this dispatch's mail: its own, else the customer's."""
    bcc = _field(dispatch, "mail_bcc")
    if bcc is None:
        bcc = (_field(customer, "bcc_emails") or "") if customer is not None else ""
    return split_emails(bcc)


def recipients_own(dispatch):
    """Has this dispatch addresses of its own, rather than the customer's?"""
    return any(_field(dispatch, k) is not None for k in ("mail_to", "mail_cc", "mail_bcc"))


def set_recipients(conn, dispatch_id, to, cc, bcc=None):
    """Addresses for this one mail — None for any of them follows the customer."""
    join = lambda addrs: None if addrs is None else ", ".join(addrs)
    with conn:
        conn.execute("UPDATE dispatches SET mail_to = ?, mail_cc = ?, mail_bcc = ?, "
                     "updated_at = datetime('now', 'localtime') WHERE id = ?",
                     (join(to), join(cc), join(bcc), dispatch_id))
    return refresh(conn, dispatch_id)


def set_mail_override(conn, dispatch_id, subject, body):
    """Keep an edited mail against this dispatch, or clear it.

    Blank clears, which puts the dispatch back on its courier's template. That
    is the way out of an edit somebody regrets, and it is why the two are
    stored separately from the templates rather than by overwriting them: one
    awkward item name should not change the wording of every mail after it.
    """
    with conn:
        conn.execute(
            "UPDATE dispatches SET mail_subject_override = ?, mail_body_override = ?, "
            "updated_at = datetime('now', 'localtime') WHERE id = ?",
            (_mail_text(subject), _mail_text(body), dispatch_id),
        )
    return refresh(conn, dispatch_id)


def _mail_text(value):
    """Text out of a textarea, ready to be a mail.

    A browser posts textarea content with CRLF line endings whatever was typed
    into it, and a carriage return in a mail body is a stray character in
    somebody's inbox. Stripped at the ends too, so an edit that leaves a blank
    line at the top does not open the mail with one.
    """
    return (value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def reread(conn, dispatch_id):
    """Read a dispatch's documents again, from scratch.

    The parser keeps learning — a footer it had not seen, a column it was
    anchoring on wrongly — and until now none of that reached a row already in
    the queue. One dispatch sat with an item called "GRANDMASTERMATTEWHITE70
    INCHES AccountName:AcmeLLP Bank:AxisBankLtd., Branch:..." long after the
    parse that produced it had been fixed, because nothing re-ran it.

    The items go and are read again. Fields somebody typed are left alone —
    re-reading is for correcting the machine, not for undoing a person.
    """
    dispatch = get_dispatch(conn, dispatch_id)
    if dispatch is None:
        return None

    # Cleared unconditionally: nothing here is ever typed by a person, so a
    # re-read that could not replace them would leave a wrong courier in place
    # for ever. One dispatch stayed labelled Blue Dart through a re-read that
    # had just read SHREE LAXMI CARGO off its docket.
    always = {"courier_name": "", "lr_guess": "", "lr_guess_trusted": 0,
              "lr_is_handwritten": 0}

    # Cleared only where the machine put them there in the first place. A
    # re-read corrects the parser; it does not undo somebody's typing.
    try:
        derived = set(json.loads(dispatch["waybill_fields"] or "[]"))
    except json.JSONDecodeError:
        derived = set()
    for key, column in (("lr_number", "lr_number"), ("weight_kg", "weight_kg"),
                        ("invoice_total", "invoice_total"),
                        ("dispatch_date_from_waybill", "dispatch_date")):
        if key in derived:
            always[column] = ""
    if dispatch["box_count"] and _was_estimated(dispatch):
        always["box_count"] = 0
        always["box_count_estimated"] = 0

    sets = ", ".join(f"{c} = ?" for c in always)
    with conn:
        conn.execute("DELETE FROM dispatch_items WHERE dispatch_id = ?", (dispatch_id,))
        conn.execute(
            f"UPDATE dispatches SET {sets}, ocr_state = 'pending', "
            f"updated_at = datetime('now', 'localtime') WHERE id = ?",
            list(always.values()) + [dispatch_id],
        )
    return refresh(conn, dispatch_id)


def _typed_items(dispatch):
    """The Total Items row as typed into the mail's table, if it was."""
    try:
        rows = json.loads(dispatch["mail_table"] or "[]")
    except (json.JSONDecodeError, IndexError, KeyError):
        return ""
    for row in rows:
        if row.get("key") == "items" and (row.get("value") or "").strip():
            return row["value"].strip()
    return ""


def _was_estimated(dispatch):
    """Did this carton count come from the invoice rather than a docket?"""
    return bool(dispatch["box_count_estimated"]) or "quantities added up" in (dispatch["parse_notes"] or "")


def physical_quantity(items):
    """How many things are in the lorry, by the invoice: every line's quantity
    added up — not how many lines there are — leaving out what nobody unpacks
    (an installation, a customisation charge)."""
    total = 0
    for item in items:
        if item["category"] == "service" or categorise.hsn_kind(_text(item, "hsn")) == "service":
            continue
        # A line whose quantity was not read is still at least one thing in the
        # lorry: counted as 1 until somebody types it (the row is held for it).
        # So is a length: 688 inches of fan rod is not 688 things.
        if categorise.length_unit(_text(item, "item_name")):
            total += 1
            continue
        total += max(int(item["quantity"] or 0), 1)
    return total


def _text(row, key):
    try:
        return row[key] or ""
    except (KeyError, IndexError):
        return ""


ESTIMATE_NOTE_RE = re.compile(r"— \d+ is the invoice's own quantities added up")


def _restate_estimate(conn, dispatch, items):
    """A guessed carton count, worked out again from the items as they stand:
    after a quantity is corrected, a line added, or a second invoice joined."""
    total = physical_quantity(items)
    notes = ESTIMATE_NOTE_RE.sub(f"— {total} is the invoice's own quantities added up",
                                 dispatch["parse_notes"] or "")
    if total == (dispatch["box_count"] or 0) and notes == (dispatch["parse_notes"] or ""):
        return dispatch
    with conn:
        conn.execute("UPDATE dispatches SET box_count = ?, parse_notes = ? WHERE id = ?",
                     (total, notes, dispatch["id"]))
    return get_dispatch(conn, dispatch["id"])


def set_ocr_state(conn, dispatch_id, state):
    with conn:
        conn.execute(
            "UPDATE dispatches SET ocr_state = ?, updated_at = datetime('now', 'localtime') "
            "WHERE id = ?", (state, dispatch_id),
        )
    refresh(conn, dispatch_id)


# The supplier's invoice numbers: two series letters and nine digits.
INVOICE_NUMBER_RE = re.compile(r"\b([A-Z]{2})\s?(\d{9})\b")


def _supplier_form(invoice_no):
    return bool(INVOICE_NUMBER_RE.fullmatch(_invoice_key(invoice_no)[:2] + " " + _invoice_key(invoice_no)[2:])
                if len(_invoice_key(invoice_no)) == 11 else False)


def _invoice_key(invoice_no):
    return re.sub(r"\s+", "", invoice_no or "").upper()


def invoice_taken(conn, invoice_no, not_id=None):
    """The dispatch already carrying this invoice number, or None — as its own
    number or as one joined to it; spaces do not count ("FR262703033")."""
    key = _invoice_key(invoice_no)
    if not key:
        return None
    for row in conn.execute("SELECT id, invoice_no, extra_invoice_nos FROM dispatches"):
        if row["id"] == not_id:
            continue
        numbers = [row["invoice_no"]] + (row["extra_invoice_nos"] or "").split(",")
        if key in {_invoice_key(n) for n in numbers if n.strip()}:
            return row["id"]
    return None


def prefer_named_invoice_no(read, upload_name):
    """The invoice number to keep: what was read, unless the upload's file name
    carries a better one. Returns (number, note or "").

    The office names every file after its invoice — "FR262703034 - ARIHANT.pdf"
    — so where the reading found no number in the supplier's form ("Invoice
    Date: 03-10-2026" once, or "262703033" with its series letters lost), the
    file name's is taken, and the operator is told.
    """
    read = (read or "").strip()
    match = INVOICE_NUMBER_RE.search(upload_name or "")
    if not match:
        return read, ""
    named = f"{match.group(1)} {match.group(2)}"
    if INVOICE_NUMBER_RE.fullmatch(read.upper()) or INVOICE_NUMBER_RE.fullmatch(read.upper().replace(" ", "")):
        return read, ""
    if read and re.sub(r"\D", "", read) not in ("", match.group(2)) and re.search(r"\d{9}", read):
        return read, ""                      # a different, plausible number: theirs to check
    note = (f"the invoice number was read as “{read}”; taking {named} from the file name"
            if read else f"no invoice number could be read; taking {named} from the file name")
    return named, note


def _lr_key(lr_number):
    return re.sub(r"[^0-9A-Za-z]", "", lr_number or "").upper()


def merge_consignment(conn, dispatch_id):
    """Join this dispatch to another of the same consignment. Returns the id
    that carries the mail afterwards (this one, or the one it joined).

    One lorry, one mail (5 Oct 2026): the office often bills one consignment on
    two invoices — FR 262703033 and BI 262700288 to LA ESPADA, both under LR
    320639054 — and uploads each. Two open dispatches with the same LR number,
    for the same customer, are one consignment: the older keeps the mail, and
    the newer's items, invoice total, invoice number and PDF are added to it.

    Only open (draft or ready) rows, neither still being read nor written by
    hand nor already on the mail log, are ever joined.
    """
    me = get_dispatch(conn, dispatch_id)
    if me is None or not _joinable(conn, me):
        return dispatch_id
    key = _lr_key(me["lr_number"])
    if len(key) < 6:
        return dispatch_id
    for other in conn.execute(
            "SELECT * FROM dispatches WHERE id != ? AND lr_number != '' "
            "AND status IN ('draft', 'ready') ORDER BY id", (dispatch_id,)).fetchall():
        if _lr_key(other["lr_number"]) != key or not _joinable(conn, other):
            continue
        if not (_courier_joins(me, other) or _same_customer(me, other)):
            continue
        keep, drop = (other, me) if other["id"] < me["id"] else (me, other)
        _fold(conn, keep, drop)
        return keep["id"]
    return dispatch_id


def _drop_unused_stub(conn, customer_id):
    """A customer stub nobody uses and nobody completed — made from a name that
    turned out not to be this dispatch's — is removed again."""
    row = conn.execute("SELECT is_stub, email FROM customers WHERE id = ?", (customer_id,)).fetchone()
    if row is None or not row["is_stub"] or (row["email"] or "").strip():
        return
    if conn.execute("SELECT 1 FROM dispatches WHERE customer_id = ? LIMIT 1", (customer_id,)).fetchone():
        return
    with conn:
        conn.execute("DELETE FROM customers WHERE id = ?", (customer_id,))


def document_mismatch(dispatch):
    """{"invoice": [ours, theirs], "customer": [...]} while the invoice and the
    courier's document disagree and nobody has confirmed them; {} otherwise."""
    raw = _field(dispatch, "doc_mismatch") or ""
    if not raw.strip() or _field(dispatch, "doc_mismatch_ok"):
        return {}
    try:
        return json.loads(raw) or {}
    except json.JSONDecodeError:
        return {}


DOC_MISMATCH_HOLD = ("the tax invoice and the courier's LR copy do not match — check the documents, "
                     "then confirm they belong together or replace the LR copy")


def confirm_documents(conn, dispatch_id):
    """Somebody has looked: the invoice and the courier's document go together."""
    with conn:
        conn.execute("UPDATE dispatches SET doc_mismatch_ok = 1 WHERE id = ?", (dispatch_id,))
    refresh(conn, dispatch_id)


def _joined_total(keep, drop):
    """The invoice total of a joined mail, and a note when the operator should
    know how it was arrived at. Returns (total, note).

    Both invoices' totals added up — the figure the freight is worked out on.
    Never one of them alone (10 Oct 2026: LI TECH's BI total was not read, and
    the mail went on with the FR's ₹23,992.50 for a ₹50,235.00 lorry, so the
    freight would have been worked out short):

      * both known: their sum, checked against the waybill's TOTAL INVOICE
        VALUE where the waybill gives one;
      * one unknown, the waybill's total known: the waybill's — it is every
        invoice of the lorry together;
      * otherwise blank, so the row is held for the total to be typed.
    """
    a, b = fmt.dec(keep["invoice_total"]), fmt.dec(drop["invoice_total"])
    lorry = fmt.dec(keep["consignment_total"] or drop["consignment_total"])
    names = " and ".join(n for n in (keep["invoice_no"], drop["invoice_no"]) if n) or "both invoices"
    if a is not None and b is not None:
        total = (a + b).quantize(fmt.TWO_PLACES)
        if lorry is not None and abs(lorry - total) > 1:
            return str(total), (f"{names} add up to {fmt.money(total)}, but the courier's waybill "
                                f"says {fmt.money(lorry)} for the consignment — check the invoice total")
        return str(total), ""
    missing = drop["invoice_no"] if b is None else keep["invoice_no"]
    if lorry is not None:
        return str(lorry.quantize(fmt.TWO_PLACES)), (
            f"the total of {missing or 'one invoice'} could not be read, so the courier's waybill "
            f"total for the consignment, {fmt.money(lorry)}, is used — check it")
    return "", (f"the total of {missing or 'one invoice'} could not be read — type the total of "
                f"{names} together")


def _try_merge(conn, dispatch_id):
    """Joining is a help, not a step the reading depends on: if it fails, the
    dispatch stays on its own and says so, with everything read kept."""
    try:
        return merge_consignment(conn, dispatch_id)
    except Exception as exc:                       # noqa: BLE001 — never lose the read
        add_parse_note(conn, dispatch_id,
                       f"could not check for another invoice on the same LR ({type(exc).__name__})")
        return dispatch_id


def _joinable(conn, dispatch):
    if dispatch["status"] not in ("draft", "ready") or dispatch["manual"]:
        return False
    if (dispatch["ocr_state"] or "") == "pending":
        return False
    return conn.execute("SELECT 1 FROM mail_log WHERE dispatch_id = ? LIMIT 1",
                        (dispatch["id"],)).fetchone() is None


def _same_customer(a, b):
    if a["customer_id"] and a["customer_id"] == b["customer_id"]:
        return True
    names_a = _squash_key(_strip_prefix(a["customer_name"] or ""))
    names_b = _squash_key(_strip_prefix(b["customer_name"] or ""))
    if not (names_a and names_b):
        return False
    # Read off two scans, one name comes out with a stray mark or a label the
    # other has not — "DIGITALGADGETS Ship To:" (29 Oct 2026). Under one LR,
    # the names agreeing as the documents check compares them is enough.
    return names_a == names_b or names.same_customer(a["customer_name"], b["customer_name"])


def _courier_joins(a, b):
    """Does the courier's document of either list the other's invoice number?
    Delhivery prints every invoice of the lorry on its waybill
    ("BI262700358/FR262703485"): with the same LR as well, that is the
    consignment, said by the one who carries it."""
    def listed(row):
        return {_invoice_key(n) for n in (_field(row, "lorry_invoice_nos") or "").split(",") if n.strip()}

    def own(row):
        return {_invoice_key(n) for n in [row["invoice_no"] or ""] + (row["extra_invoice_nos"] or "").split(",")
                if n.strip()}
    return bool(listed(a) & own(b) or listed(b) & own(a))


def _fold(conn, keep, drop):
    """Move everything of `drop` onto `keep`, then remove `drop`."""
    ours = [n.strip() for n in (keep["extra_invoice_nos"] or "").split(",") if n.strip()]
    theirs = [drop["invoice_no"] or ""] + (drop["extra_invoice_nos"] or "").split(",")
    seen = {_invoice_key(keep["invoice_no"])} | {_invoice_key(n) for n in ours}
    for number in (n.strip() for n in theirs):
        if number and _invoice_key(number) not in seen:
            seen.add(_invoice_key(number))
            ours.append(number)

    fields = {"extra_invoice_nos": ", ".join(ours)}
    total, total_note = _joined_total(keep, drop)
    fields["invoice_total"] = total
    lorry = keep["consignment_total"] or drop["consignment_total"]
    if lorry and not keep["consignment_total"]:
        fields["consignment_total"] = lorry
    if not (_field(keep, "lorry_invoice_nos") or "").strip() and (_field(drop, "lorry_invoice_nos") or "").strip():
        fields["lorry_invoice_nos"] = drop["lorry_invoice_nos"]
    # The waybill is the same one, so its figures are not added up: a blank is
    # filled from the other, nothing else changes.
    for column in ("invoice_date", "dispatch_date", "courier_name", "weight_kg",
                   "dispatch_location", "ship_city", "ship_pin", "ship_state"):
        if not str(keep[column] or "").strip() and str(drop[column] or "").strip():
            fields[column] = drop[column]
    # Cartons: a count off the paperwork (or typed) stands; where the only
    # figures are guesses, the flag stays and refresh adds up every item of
    # both invoices — 2 + 12 = 14 for NEW INDIA, not the first invoice's 2.
    if drop["box_count"] and not drop["box_count_estimated"] and \
            (not keep["box_count"] or keep["box_count_estimated"]):
        fields["box_count"] = drop["box_count"]
        fields["box_count_estimated"] = 0
    elif not keep["box_count"] and drop["box_count"]:
        fields["box_count"] = drop["box_count"]
        fields["box_count_estimated"] = drop["box_count_estimated"]
    if keep["customer_id"] is None and drop["customer_id"] is not None:
        fields["customer_id"] = drop["customer_id"]

    notes = [n for n in ((keep["parse_notes"] or "") + "\n" + (drop["parse_notes"] or "")).split("\n")
             if n.strip() and not n.startswith("this consignment covers more than one invoice")]
    joined = (f"{drop['invoice_no'] or 'another invoice'} is the same consignment (LR "
              f"{keep['lr_number']}) — its items, total and invoice PDF are on this mail too")
    fields["parse_notes"] = "\n".join(dict.fromkeys(notes + [joined] + ([total_note] if total_note else [])))

    invoice = attachment_invoice(drop)
    spare = [p for p in (drop["invoice_pdf_path"], drop["invoice_scan_path"], drop["lr_copy_path"])
             if p and p != invoice]
    with conn:
        offset = conn.execute("SELECT COALESCE(MAX(sl_no), 0) FROM dispatch_items WHERE dispatch_id = ?",
                              (keep["id"],)).fetchone()[0]
        conn.execute("UPDATE dispatch_items SET dispatch_id = ?, sl_no = sl_no + ? WHERE dispatch_id = ?",
                     (keep["id"], offset, drop["id"]))
        if invoice:
            name = (drop["invoice_scan_name"] if invoice == drop["invoice_scan_path"]
                    and invoice != drop["invoice_pdf_path"] else drop["invoice_pdf_name"])
            if not name:
                extension = os.path.splitext(invoice)[1].lower() or ".pdf"
                name = f"Invoice {drop['invoice_no']}{extension}" if drop["invoice_no"] else f"Invoice{extension}"
            conn.execute("INSERT INTO dispatch_files (dispatch_id, path, name) VALUES (?, ?, ?)",
                         (keep["id"], invoice, name))
        conn.execute("UPDATE dispatch_files SET dispatch_id = ? WHERE dispatch_id = ?",
                     (keep["id"], drop["id"]))
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE dispatches SET {sets}, updated_at = datetime('now', 'localtime') WHERE id = ?",
                     list(fields.values()) + [keep["id"]])
        conn.execute("DELETE FROM dispatches WHERE id = ?", (drop["id"],))
    # The same consignment's LR copy, or the billing software's copy of a
    # scanned invoice: nothing goes on the mail twice.
    delete_uploads(conn, spare)
    refresh(conn, keep["id"])


def add_parse_note(conn, dispatch_id, note):
    """Append one line to what the operator is told about how a scan was read."""
    row = get_dispatch(conn, dispatch_id)
    if row is None:
        return
    notes = [n for n in (row["parse_notes"] or "").split("\n") if n.strip()]
    if note not in notes:
        notes.append(note)
    with conn:
        conn.execute("UPDATE dispatches SET parse_notes = ? WHERE id = ?",
                     ("\n".join(notes), dispatch_id))


def store_destination(conn, dispatch_id, parsed):
    """Record the Ship To city, PIN and state, where they were read and the
    dispatch has none yet. Never overwrites: somebody may have corrected it."""
    fields = {k: (parsed.get(k) or "").strip() for k in ("ship_city", "ship_pin", "ship_state")}
    if not any(fields.values()):
        return
    row = get_dispatch(conn, dispatch_id)
    if row is None or (row["ship_city"] or "").strip():
        return
    with conn:
        conn.execute("UPDATE dispatches SET ship_city = ?, ship_pin = ?, ship_state = ? "
                      "WHERE id = ?", (fields["ship_city"], fields["ship_pin"],
                                       fields["ship_state"], dispatch_id))


def apply_ocr(conn, dispatch_id, parsed):
    """Write what OCR recovered onto a dispatch that was uploaded as a scan.

    Two rules, both about not undoing somebody's work: a field a person has
    already filled in is never overwritten, and the items are only written if
    the row has none. The operator may well have been typing while the scan was
    being read — the whole point of doing it in the background is that they can.
    """
    dispatch = get_dispatch(conn, dispatch_id)
    if dispatch is None:
        return

    # Fields the waybill guessed at may be corrected by the invoice; anything
    # else in the row by now was typed by a person and is left alone.
    #
    # This is not hypothetical. The LA ESPADA waybill covers two invoices, so
    # its TOTAL INVOICE VALUE is the sum of both — ₹67,985.01 where this mail's
    # invoice is ₹37,995.00. Without this the customer is told they owe the
    # other invoice too.
    try:
        from_waybill = set(json.loads(dispatch["waybill_fields"] or "[]"))
    except json.JSONDecodeError:
        from_waybill = set()
    # Whatever this parse took from the courier's document counts too, not just
    # what the first one did. Otherwise a field the parser only learned to read
    # later can never correct what an earlier run left behind.
    from_waybill |= set(parsed.get("waybill_filled") or [])

    fields = {}
    if (parsed.get("consignment_total") or "").strip():
        fields["consignment_total"] = parsed["consignment_total"].strip()
    if parsed.get("other_invoice_nos"):
        fields["lorry_invoice_nos"] = ", ".join(parsed["other_invoice_nos"])
    if parsed.get("read_by_ocr"):
        # The invoice page has now been read, so the two documents can be
        # compared at last. A different disagreement needs looking at afresh.
        mismatch = json.dumps(parsed["document_mismatch"]) if parsed.get("document_mismatch") else ""
        if mismatch != (dispatch["doc_mismatch"] or ""):
            fields["doc_mismatch"] = mismatch
            fields["doc_mismatch_ok"] = 0
    # box_count and the docket's own date belong here as much as the rest: on a
    # scan the row is created before OCR runs, so everything is blank at that
    # point, and a field left out of this list is extracted and then dropped.
    # The Professional docket prints both, and neither reached the queue.
    for key, column in (("invoice_date", "invoice_date"),
                        ("invoice_total", "invoice_total"),
                        ("lr_number", "lr_number"),
                        ("courier_name", "courier_name"),
                        ("courier_guess", "courier_guess"),
                        ("lr_guess", "lr_guess"),
                        ("weight_kg", "weight_kg"),
                        ("box_count", "box_count"),
                        ("dispatch_date_from_waybill", "dispatch_date")):
        value = (parsed.get(key) or "").strip()
        if not value:
            continue
        # Dates go in ISO, like everything else. update_dispatch converts on
        # the way through and this does not, so an OCR'd invoice date was
        # stored exactly as the invoice printed it — and came out of the other
        # end into a customer's mail as "dated 18-08-2026" instead of
        # "18/08/2026".
        if column in ("invoice_date", "dispatch_date"):
            value = fmt.date_in(value)
            if not value:
                continue
        current = str(dispatch[column] or "").strip()
        # box_count is an integer column and a fresh row holds 0, which is not
        # a value somebody typed.
        if column == "box_count":
            current = "" if not dispatch["box_count"] else str(dispatch["box_count"])
            value = value if value.isdigit() and int(value) > 0 else ""
            if not value:
                continue
            guessed = bool(parsed.get("box_count_estimated"))
            # A count off the courier's paperwork replaces a guess; a guess
            # never replaces a count, and a typed number is never touched.
            if not current or (dispatch["box_count_estimated"] and (not guessed or value != current)):
                fields["box_count"] = int(value)
                fields["box_count_estimated"] = 1 if guessed else 0
            elif key in from_waybill and value != current and not guessed:
                fields["box_count"] = int(value)
                fields["box_count_estimated"] = 0
            continue
        if not current or (key in from_waybill and value != current):
            fields[column] = value

    invoice_no, named_note = prefer_named_invoice_no(parsed.get("invoice_no"),
                                                     dispatch["invoice_pdf_name"])
    if named_note:
        parsed.setdefault("notes", []).append(named_note)
    current_no = (dispatch["invoice_no"] or "").strip()
    # A number in the supplier's form, read off the invoice page, replaces one
    # that is not (a bare "262703033" off a courier's slip) — never a number
    # somebody typed in that form.
    better = (current_no and invoice_no and not _supplier_form(current_no)
              and _supplier_form(invoice_no))
    # The tax invoice takes precedence (16 Oct 2026): a number the courier's
    # waybill supplied at upload, before the scanned invoice could be read, is
    # replaced by the one on the invoice itself — the waybill may be another
    # lorry's (BI 262700317 stood in for FR 262703204).
    from_invoice = invoice_no and "invoice_no" not in set(parsed.get("waybill_filled") or [])
    if from_invoice and "invoice_no" in from_waybill and current_no \
            and _invoice_key(current_no) != _invoice_key(invoice_no):
        better = True
    if invoice_no and (not current_no or better):
        clash = invoice_taken(conn, invoice_no, not_id=dispatch_id)
        if clash is None:
            fields["invoice_no"] = invoice_no
        else:
            parsed.setdefault("notes", []).append(
                f"the scan reads as invoice {invoice_no}, which is already in "
                f"the queue — check whether this is a duplicate"
            )

    # Facts about the documents, not values anybody typed, so OCR always wins:
    # before it ran, a fully scanned bundle had no readable courier page at
    # all. Without these a Blue Dart row kept asking for an LR copy that does
    # not exist and reported "LR number missing" instead of saying it is
    # handwritten on the invoice.
    if parsed.get("read_by_ocr"):
        fields["lr_is_handwritten"] = 1 if parsed.get("lr_is_handwritten") else 0
        if not (dispatch["dispatch_location"] or "").strip():
            located = dispatch_location(get_settings(conn), parsed.get("supplier_gstin"))
            if located:
                fields["dispatch_location"] = located
        fields["lr_guess_trusted"] = 1 if parsed.get("lr_guess_trusted") else 0
        if parsed.get("has_waybill"):
            fields["from_waybill"] = 1

    if fields:
        with conn:
            sets = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(
                f"UPDATE dispatches SET {sets}, updated_at = datetime('now', 'localtime') "
                f"WHERE id = ?", list(fields.values()) + [dispatch_id],
            )

    # The same for the customer: the waybill's recipient, taken at upload, gives
    # way to the invoice's Bill To once the invoice is read — and the stub it
    # left in the Customer Master goes, if nothing else uses it.
    waybill_customer = ("customer_name" in from_waybill and parsed.get("customer_name")
                        and parsed.get("customer_name_source") == "invoice"
                        and dispatch["customer_id"] is not None)
    if waybill_customer:
        current = find_customer(conn, parsed["customer_name"])
        if current is None or current["id"] != dispatch["customer_id"]:
            stale = dispatch["customer_id"]
            with conn:
                conn.execute("UPDATE dispatches SET customer_id = NULL WHERE id = ?", (dispatch_id,))
            _drop_unused_stub(conn, stale)
            dispatch = get_dispatch(conn, dispatch_id)
    if dispatch["customer_id"] is None and parsed.get("customer_name"):
        # Linking the customer is a help, not a step the reading depends on: a
        # failure here once threw away everything read off the scan.
        try:
            customer = ensure_customer(conn, parsed["customer_name"], name_unchecked=True)
        except sqlite3.Error as exc:
            conn.rollback()
            customer = None
            parsed.setdefault("notes", []).append(
                f"the customer could not be looked up ({type(exc).__name__}) — choose them on the pane")
        if customer:
            with conn:
                conn.execute("UPDATE dispatches SET customer_id = ?, customer_name = ? "
                             "WHERE id = ?",
                             (customer["id"], _strip_prefix(parsed["customer_name"]), dispatch_id))

    existing = get_items(conn, dispatch_id)
    if not existing and parsed.get("items"):
        patterns = pattern_map(conn)
        spaced = _spaced(conn, parsed["items"], from_scan=True)
        with conn:
            for item in spaced:
                # fuzzy: these lines came off a scan, so "Ceiling Fan" may well
                # have arrived as "CelingFan". See categorise._fuzzy_hit.
                cat, source = categorise.categorise(
                    item.get("item_name", ""), item.get("description", ""),
                    patterns, fuzzy=True, hsn=item.get("hsn", ""),
                )
                conn.execute(
                    "INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, description, "
                    "  quantity, unit_price, line_total, hsn, category, category_source) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (dispatch_id, item.get("sl_no", 0), item.get("item_name", ""),
                     item.get("description", ""), _int(item.get("quantity")),
                     item.get("unit_price", "") or "", item.get("line_total", "") or "",
                     item.get("hsn", "") or "", cat, source),
                )

    _drop_light_weight(conn, dispatch_id, fields.get("weight_kg"), parsed)

    notes = "\n".join(parsed.get("notes") or [])
    with conn:
        conn.execute("UPDATE dispatches SET parse_notes = ?, ocr_state = 'done', "
                     "waybill_fields = ? WHERE id = ?",
                     (notes, json.dumps(sorted(from_waybill)), dispatch_id))
    store_destination(conn, dispatch_id, parsed)
    refresh(conn, dispatch_id)
    # Read at last, it may turn out to be the other half of a consignment.
    _try_merge(conn, dispatch_id)


# Lighter than this per fan, a weight read off a handwritten SM slip is a
# misread, not a parcel. Of 502 dispatches sent by 9 Dec 2026 the median was
# 12.6 kg a fan and only five came in under 2 — among them 2 kg for six fans and
# 1 kg for one. SUMANGALI's 116 kg for nine fans was read as 16 (LP 262700664).
LIGHTEST_KG_PER_FAN = Decimal("2")
HANDWRITTEN_WEIGHT_COURIERS = ("SM Express Logistics",)


def _drop_light_weight(conn, dispatch_id, weight, parsed):
    """Blank a weight this read has just written if it is too light for the
    fans on the invoice, and say so. A blank is asked about; a wrong weight
    goes out in the customer's mail."""
    if not weight or parsed.get("courier_name") not in HANDWRITTEN_WEIGHT_COURIERS:
        return
    kg = fmt.dec(weight)
    fans, _ = counts(get_items(conn, dispatch_id))
    if kg is None or not fans or kg >= LIGHTEST_KG_PER_FAN * fans:
        return
    with conn:
        conn.execute("UPDATE dispatches SET weight_kg = '' WHERE id = ?", (dispatch_id,))
    parsed.setdefault("notes", []).append(
        f"the slip's weight read as {weight} kg, too light for {fans} fan(s) — "
        f"read it off the slip and type it in")


def dispatch_location(settings, supplier_gstin):
    """Which branch this went from, by the state on the supplier's GSTIN.

    29 is Karnataka and so Bangalore, 27 is Maharashtra and so Mumbai. The map
    is a setting because branches open. Anything unrecognised falls back to the
    default rather than leaving the mail saying "dispatched from".
    """
    default = settings.get("default_dispatch_location", "")
    code = (supplier_gstin or "")[:2]
    if not code.isdigit():
        return default
    try:
        by_state = json.loads(settings.get("dispatch_locations_by_state") or "{}")
    except json.JSONDecodeError:
        return default
    return by_state.get(code) or default


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def update_dispatch(conn, dispatch_id, **fields):
    """Set the fields the operator types: LR number, dispatch date, and the
    attachment paths. Anything else is ignored rather than trusted."""
    allowed = {
        "lr_number", "dispatch_date", "invoice_no", "invoice_date", "invoice_total",
        "invoice_scan_path", "lr_copy_path", "customer_id", "customer_name",
        "weight_kg", "box_count", "courier_name", "dispatch_location",
        "freight_amount", "repair_note", "mail_table",
        "invoice_pdf_name", "invoice_scan_name", "lr_copy_name",
    }

    # Typing a number that is already in the queue is the one edit that can
    # collide, and it is a normal mistake rather than a bug: it is how an
    # unreadable scan of an invoice already sitting in the queue gets noticed.
    # Caught here so it arrives as a sentence on the row instead of as an
    # IntegrityError from the depths of sqlite3.
    typed = (fields.get("invoice_no") or "").strip()
    if typed:
        clash = invoice_taken(conn, typed, not_id=dispatch_id)
        if clash:
            raise DuplicateInvoice(clash, typed)

    sets, values = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        if key in ("dispatch_date", "invoice_date"):
            value = fmt.date_in(value)
        sets.append(f"{key} = ?")
        values.append(value)
    if "box_count" in fields:
        # Typed by a person (or settled on purpose): a count, not a guess, and
        # no longer worked out again from the items.
        sets.append("box_count_estimated = 0")
    # A field typed here is a person's from now on: it is no longer "what the
    # waybill said", so neither a re-read nor the tax invoice's precedence may
    # replace it (16 Oct 2026).
    typed = {"invoice_no": "invoice_no", "lr_number": "lr_number", "weight_kg": "weight_kg",
             "invoice_total": "invoice_total", "dispatch_date": "dispatch_date_from_waybill",
             "box_count": "box_count", "customer_name": "customer_name"}
    marks = {typed[k] for k in fields if k in typed and k in allowed}
    if marks:
        row = get_dispatch(conn, dispatch_id)
        try:
            derived = set(json.loads((row["waybill_fields"] if row is not None else "") or "[]"))
        except json.JSONDecodeError:
            derived = set()
        if derived & marks:
            sets.append("waybill_fields = ?")
            values.append(json.dumps(sorted(derived - marks)))
    if not sets:
        return
    sets.append("updated_at = datetime('now', 'localtime')")
    values.append(dispatch_id)
    with conn:
        conn.execute(f"UPDATE dispatches SET {', '.join(sets)} WHERE id = ?", values)
    refresh(conn, dispatch_id)


def get_dispatch(conn, dispatch_id):
    return conn.execute("SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)).fetchone()


def get_items(conn, dispatch_id):
    return conn.execute(
        "SELECT * FROM dispatch_items WHERE dispatch_id = ? ORDER BY sl_no", (dispatch_id,)
    ).fetchall()


def cancel_dispatch(conn, dispatch_id):
    with conn:
        conn.execute(
            "UPDATE dispatches SET status = 'cancelled', "
            "updated_at = datetime('now', 'localtime') WHERE id = ? AND status != 'sent'",
            (dispatch_id,),
        )


class CannotRemove(Exception):
    """This dispatch has to stay."""


def remove_dispatch(conn, dispatch_id):
    """Take a dispatch out of the queue for good.

    Not a status change. A row nobody intends to send is a row in the way, and
    keeping it in a cancelled state meant the invoice number stayed claimed —
    so the same PDF could not simply be uploaded again. Removing frees the
    number, which is the whole point: if it is wanted back, upload it.

    Two things are refused. A dispatch that has been mailed stays, because the
    mail log is the proof of what went out and it points here. So does one
    whose mail failed on the way out, for the same reason. A dry run never
    reached anybody, so it goes with the row.
    """
    dispatch = get_dispatch(conn, dispatch_id)
    if dispatch is None:
        return
    if dispatch["status"] == "sent":
        raise CannotRemove(
            "this dispatch has already been mailed — it stays in the register"
        )
    real = conn.execute(
        "SELECT COUNT(*) AS n FROM mail_log WHERE dispatch_id = ? "
        "AND status != 'dry_run'", (dispatch_id,),
    ).fetchone()["n"]
    if real:
        raise CannotRemove(
            "a mail has already gone out for this invoice — it stays in the register"
        )

    paths = dispatch_paths(conn, dispatch)
    with conn:
        conn.execute("DELETE FROM mail_log WHERE dispatch_id = ?", (dispatch_id,))
        conn.execute("DELETE FROM dispatch_items WHERE dispatch_id = ?", (dispatch_id,))
        conn.execute("DELETE FROM dispatch_files WHERE dispatch_id = ?", (dispatch_id,))
        conn.execute("DELETE FROM dispatches WHERE id = ?", (dispatch_id,))
    # Removed means gone: the invoice and whatever was attached leave the disk
    # with the row, rather than lying in storage/uploads for ever.
    delete_uploads(conn, paths)


def reopen_dispatch(conn, dispatch_id):
    """Put a cancelled dispatch back in the queue.

    Cancelling has to be undoable. It is one click on a busy screen, it hides
    the row from the default view, and it keeps hold of the invoice number — so
    re-uploading the same invoice is refused as a duplicate and the operator is
    left with a document they cannot get back in. A dispatch that has actually
    been mailed is not reopened; there is nothing to undo.
    """
    with conn:
        conn.execute(
            "UPDATE dispatches SET status = 'draft', "
            "updated_at = datetime('now', 'localtime') "
            "WHERE id = ? AND status = 'cancelled'",
            (dispatch_id,),
        )
    return refresh(conn, dispatch_id)


def delete_draft(conn, dispatch_id):
    """An unsent draft is scratch space. A sent one is refused by the database."""
    dispatch = get_dispatch(conn, dispatch_id)
    paths = dispatch_paths(conn, dispatch) if dispatch is not None else []
    with conn:
        conn.execute("DELETE FROM dispatch_items WHERE dispatch_id = ?", (dispatch_id,))
        conn.execute("DELETE FROM dispatch_files WHERE dispatch_id = ?", (dispatch_id,))
        conn.execute("DELETE FROM dispatches WHERE id = ?", (dispatch_id,))
    delete_uploads(conn, paths)


# ---------------------------------------------------------------------------
# The files: kept on disk only while a dispatch is waiting to go
# ---------------------------------------------------------------------------
#
# No file is ever in the database — only its path. An invoice (and anything
# attached to its mail) sits in storage/uploads while its dispatch is in the
# queue, because that is where it is read, checked and attached from, and a
# queue has to survive a restart. The moment the mail has gone and a copy is
# filed in the mailbox's Sent folder, the files are deleted: the Sent folder
# is the record of what went, attachments and all. A dispatch removed from
# the queue takes its files with it, and an upload that was refused never
# keeps its file at all.

PATH_COLUMNS = ("invoice_pdf_path", "invoice_scan_path", "lr_copy_path")


def dispatch_paths(conn, dispatch):
    """Every file on disk that belongs to this dispatch."""
    paths = [dispatch[c] for c in PATH_COLUMNS if dispatch[c]]
    paths += [row["path"] for row in conn.execute(
        "SELECT path FROM dispatch_files WHERE dispatch_id = ?", (dispatch["id"],))]
    return list(dict.fromkeys(paths))


def _in_uploads(path):
    """Only files the app stored itself are ever deleted — never a path that
    points anywhere else on the machine."""
    root = os.path.realpath(UPLOAD_DIR) + os.sep
    return bool(path) and os.path.realpath(path).startswith(root)


def _referenced(conn):
    """The real paths of every file some dispatch still points at."""
    found = set()
    for row in conn.execute("SELECT invoice_pdf_path, invoice_scan_path, lr_copy_path FROM dispatches"):
        found.update(os.path.realpath(p) for p in row if p)
    found.update(os.path.realpath(row["path"]) for row in conn.execute("SELECT path FROM dispatch_files"))
    return found


def delete_uploads(conn, paths):
    """Delete these stored files, unless another dispatch still uses one.
    Returns how many went."""
    still_used = _referenced(conn)
    gone = 0
    for path in dict.fromkeys(p for p in paths if p):
        if not _in_uploads(path) or os.path.realpath(path) in still_used:
            continue
        try:
            os.remove(path)
            gone += 1
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"dispatch-mailer: could not delete {path}: {exc}")
    return gone


def purge_sent_files(conn, dispatch_id):
    """After the mail has gone: delete its invoice and attachments, and forget
    their paths. Only for a sent dispatch — anything else still needs them."""
    dispatch = get_dispatch(conn, dispatch_id)
    if dispatch is None or dispatch["status"] != "sent":
        return 0
    paths = dispatch_paths(conn, dispatch)
    with conn:
        conn.execute(
            "UPDATE dispatches SET invoice_pdf_path = NULL, invoice_scan_path = NULL, "
            "lr_copy_path = NULL, invoice_pdf_name = '', invoice_scan_name = '', lr_copy_name = '', "
            "files_purged_at = datetime('now', 'localtime') WHERE id = ?",
            (dispatch_id,))
        conn.execute("DELETE FROM dispatch_files WHERE dispatch_id = ?", (dispatch_id,))
    return delete_uploads(conn, paths)


def orphan_uploads(conn):
    """Stored files no dispatch points at any more — left behind before these
    rules existed, or by a crash half-way through an upload."""
    still_used = _referenced(conn)
    out = []
    for folder, _, names in os.walk(UPLOAD_DIR):
        for name in names:
            path = os.path.join(folder, name)
            if os.path.realpath(path) not in still_used:
                out.append(path)
    return sorted(out)


def purge_orphan_uploads(conn, min_age_seconds=3600):
    """Delete the orphans older than `min_age_seconds` — younger ones may be an
    upload still on its way into the database."""
    import time
    now = time.time()
    old = [p for p in orphan_uploads(conn)
           if now - os.path.getmtime(p) >= min_age_seconds]
    return delete_uploads(conn, old)


# ---------------------------------------------------------------------------
# The rules: what makes a row red
# ---------------------------------------------------------------------------

def counts(items):
    """(fan count, {category: count}) by quantity, not by line.

    Quantity, because three of the same fan is one line and three fans. The
    mail says how many fans are in the lorry, not how many rows were typed.
    """
    fans = 0
    spares = {}
    for item in items:
        qty = item["quantity"] or 0
        if item["category"] == "fan":
            fans += qty
        elif item["category"] in categorise.SPARE_CATEGORIES:
            spares[item["category"]] = spares.get(item["category"], 0) + qty
    return fans, spares


def hold_reasons(conn, dispatch, items, customer, settings):
    """Every reason this dispatch may not be mailed, in plain English.

    Empty list means green and pre-ticked. The wording goes straight onto the
    row, so each one says what to do, not merely what is wrong.
    """
    reasons = []

    # Nothing is wrong with a row whose scan is still being read; it simply is
    # not finished. Listing seven missing fields underneath it would be true
    # and useless, and they will fill themselves in within the minute.
    if dispatch["ocr_state"] == "pending":
        return ["reading the scan…"]

    if _field(dispatch, "manual"):
        return _manual_hold_reasons(conn, dispatch, customer, settings)

    if dispatch["status"] == "sent":
        reasons.append("already sent — use Resend if the customer did not receive it")
    if dispatch["status"] == "cancelled":
        reasons.append("cancelled")

    if not (dispatch["invoice_no"] or "").strip():
        # A scan whose number is already on another dispatch is left without
        # one (the number is unique). Say so: "type it in" sent the office off
        # to type the very number the queue then refused as a duplicate.
        dup = re.search(r"the scan reads as invoice (.+?), which is already in the queue",
                        _field(dispatch, "parse_notes") or "")
        if dup:
            reasons.append(f"invoice number could not be read — the scan reads as {dup.group(1)}, "
                           f"which is already in the queue: remove this copy if it is a duplicate")
        else:
            reasons.append("invoice number could not be read — type it in")
    elif dispatch["status"] not in ("sent", "cancelled") and _already_mailed(
        conn, dispatch["invoice_no"], dispatch["id"]
    ):
        reasons.append(
            f"a mail for invoice {dispatch['invoice_no']} has already gone out"
        )

    if customer is None:
        reasons.append("customer could not be read from the invoice — pick one")
    elif not recipients(dispatch, customer)[0]:
        reasons.append(f"no email address on file for {customer['name']}")
    if customer is not None and customer["name_unchecked"]:
        # The name is read off a scan or a waybill, and either way the spaces
        # inside it are guesswork. Say "check", not "fix": most of the time the
        # respaced version is already right and one glance settles it.
        reasons.append(
            f"check the customer's name reads right — \u201c{customer['name']}\u201d "
            f"— it was recovered from the scan and it is what the mail says"
        )

    if not items:
        # Unless somebody has written the items into the mail's table by hand:
        # the customer is then told what is in the parcel, which is the point.
        if not _typed_items(dispatch):
            reasons.append("no items were read from the invoice — add them, or "
                           "type them into Total Items in the mail")
    else:
        unmatched = [i for i in items if not i["category"]]
        if unmatched:
            names = ", ".join(sorted({i["item_name"] for i in unmatched})[:3])
            reasons.append(f"{len(unmatched)} item(s) not categorised: {names}")
        # A line whose quantity recognition lost. It would otherwise go to the
        # customer as "0 Nos MOTOR PLUTO", or drop out of the counts unseen.
        uncounted = [i for i in items if not (i["quantity"] or 0)]
        if uncounted:
            names = ", ".join(i["item_name"] for i in uncounted[:3])
            reasons.append(f"the quantity could not be read for {names} — type it in")

    if not (dispatch["lr_number"] or "").strip():
        if dispatch["lr_is_handwritten"]:
            # Not named `courier`: that is the module this function calls two
            # lines further down, and shadowing it turned every upload into a
            # 500 with an UnboundLocalError.
            # "the Blue Dart LR number", or "the LR number" before a courier is
            # known — never "the the courier LR number".
            carrier = (dispatch["courier_name"] or "").strip()
            reasons.append(
                f"the {carrier + ' ' if carrier else ''}LR number is handwritten — read it off the "
                f"scan and type it in"
            )
        else:
            reasons.append("LR number missing")

    if not (dispatch["courier_name"] or "").strip():
        guess = (dispatch["courier_guess"] or "").strip()
        if guess:
            reasons.append(
                f"the courier could not be identified — please select or enter the courier name "
                f"(this docket looks like {guess})"
            )
        else:
            reasons.append("the courier could not be identified — please select or enter the courier name")

    # The mail tells the customer how many boxes to expect, so a blank would
    # print "Boxes :" and nothing. Same rule as the LR number and the total:
    # anything the mail states has to be known before it goes. Couriers whose
    # wording does not quote a carton count are exempt.
    if not dispatch["box_count"] and not _exempt(settings, "couriers_without_box_count",
                                                 dispatch["courier_name"]):
        reasons.append("the number of boxes is not known — count them and type it in")
    if document_mismatch(dispatch):
        reasons.insert(0, DOC_MISMATCH_HOLD)
    if not (dispatch["dispatch_date"] or "").strip():
        reasons.append("dispatch date missing")
    elif any(not 2000 <= int(y) <= 2099
             for y in re.findall(r"(?<!\d)(\d{4})(?!\d)", dispatch["dispatch_date"])):
        # A date picker lets the year be typed as 0001 — and one was, and the
        # row went green with it. Anything outside this century is a slip.
        reasons.append(f"check the dispatch date — {fmt.date_out(dispatch['dispatch_date'])} "
                       f"does not look right")

    if fmt.dec(dispatch["invoice_total"]) is None:
        reasons.append("invoice total could not be read — type it in")

    # The mail says "invoice FR 262702382 dated {{ invoice_date }}". Blank, that
    # reads "dated  has been dispatched" in a customer's inbox. A scanned
    # invoice has no readable date and the waybill does not carry one either —
    # its pickup date is a different fact and must never be substituted.
    if not (dispatch["invoice_date"] or "").strip():
        reasons.append("invoice date could not be read — type it in")

    reasons.extend(_attachment_reasons(dispatch, settings))
    max_bytes = int(fmt.dec(settings.get("max_attachment_mb"), Decimal("20")) * 1024 * 1024)
    # Any sort of file may go beside the invoice — only its size is checked.
    for f in dispatch_files(conn, dispatch["id"]):
        reasons.extend(_file_problems(f["path"], f"attachment \u201c{f['name']}\u201d", None, max_bytes))
    reasons.extend(_total_size_reasons(conn, dispatch))

    # Freight holds nothing back (30 Sep 2026). It is typed straight into the
    # mail's freight row, or put there by the Freight Calculator's Apply, as the
    # office prefers; a mail with the row still blank simply leaves it out.

    return reasons


def _manual_hold_reasons(conn, dispatch, customer, settings):
    """A mail written by hand has no invoice behind it: nothing to read, so
    nothing held for want of it. It needs somebody to send it to, and whatever
    files are on it must be fit to send; the rest is what was typed, and a row
    of the table left blank is left out of the mail."""
    reasons = []
    if dispatch["status"] == "sent":
        reasons.append("already sent — use Resend if the customer did not receive it")
    if dispatch["status"] == "cancelled":
        reasons.append("cancelled")
    if not recipients(dispatch, customer)[0]:
        reasons.append("add at least one To address")
    date = (dispatch["dispatch_date"] or "").strip()
    if date and any(not 2000 <= int(y) <= 2099 for y in re.findall(r"(?<!\d)(\d{4})(?!\d)", date)):
        reasons.append(f"check the dispatch date — {fmt.date_out(date)} does not look right")
    max_bytes = int(fmt.dec(settings.get("max_attachment_mb"), Decimal("20")) * 1024 * 1024)
    for f in dispatch_files(conn, dispatch["id"]):
        reasons.extend(_file_problems(f["path"], f["name"], None, max_bytes))   # any type
    reasons.extend(_total_size_reasons(conn, dispatch))
    return reasons


# What Yahoo takes in one mail, attachments and all.
MAIL_SIZE_LIMIT_MB = 25


def _total_size_reasons(conn, dispatch):
    """Each file can be up to the limit, but together they must fit in one
    mail — or Yahoo refuses it at the send, after the office thought it done."""
    import mailer
    total = sum(os.path.getsize(a["path"]) for a in mailer.all_attachments(conn, dispatch)
                if os.path.exists(a["path"]))
    if total > MAIL_SIZE_LIMIT_MB * 1024 * 1024:
        return [f"the files together are {total / 1024 / 1024:.1f} MB — one mail can carry at most "
                f"{MAIL_SIZE_LIMIT_MB} MB; take one off"]
    return []



def create_manual_dispatch(conn):
    """A blank mail on the queue, written by hand: today's date, the standard
    table rows (freight included) waiting to be filled."""
    import datetime
    import mailtext
    with conn:
        cursor = conn.execute(
            "INSERT INTO dispatches (manual, status, dispatch_date, ocr_state, mail_table) "
            "VALUES (1, 'draft', ?, 'none', ?)",
            (datetime.date.today().isoformat(),
             json.dumps(mailtext.default_rows(True))))
    dispatch_id = cursor.lastrowid
    refresh(conn, dispatch_id)
    return dispatch_id


def dispatch_files(conn, dispatch_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM dispatch_files WHERE dispatch_id = ? ORDER BY id", (dispatch_id,))]


def add_dispatch_file(conn, dispatch_id, path, name):
    with conn:
        conn.execute("INSERT INTO dispatch_files (dispatch_id, path, name) VALUES (?, ?, ?)",
                     (dispatch_id, path, name))
    refresh(conn, dispatch_id)


def remove_dispatch_file(conn, dispatch_id, file_id):
    row = conn.execute("SELECT path FROM dispatch_files WHERE id = ? AND dispatch_id = ?",
                       (file_id, dispatch_id)).fetchone()
    if row is None:
        return
    with conn:
        conn.execute("DELETE FROM dispatch_files WHERE id = ?", (file_id,))
    try:
        if row["path"].startswith(UPLOAD_DIR) and os.path.exists(row["path"]):
            os.remove(row["path"])
    except OSError:
        pass
    refresh(conn, dispatch_id)


def freight_applies(courier_name):
    """Does this courier's mail carry a freight row as standard?

    Only SM Express and Delhivery — the two in the office's rate sheet. For
    any other courier the row is left out, and appears only if the Freight
    Calculator applies a figure or somebody adds the row by hand.
    """
    return freight.courier_for(courier_name) in ("SM Express", "Delhivery")


def freight_locked(courier_name):
    """Whether the freight cell is the calculator's alone. Never, now: the
    office types freight for any courier, the calculator is a helper."""
    return False


FREIGHT_HOLD = ("freight is not in the mail yet — work it out in the Freight "
                "Calculator (top right) and click Apply")
FREIGHT_HOLD_TYPED = ("freight is not in the mail yet — type it into the mail's "
                      "freight row, or use the Freight Calculator (top right)")


def freight_in_mail(dispatch):
    """Has the calculator (or anything) put a freight figure in the mail's table?"""
    try:
        stored = dispatch["mail_table"] if "mail_table" in dispatch.keys() else None
        rows = json.loads(stored or "null")
    except ValueError:
        rows = None
    return any(isinstance(r, dict) and r.get("key") == "freight" and (r.get("value") or "").strip()
               for r in rows or [])


def _exempt(settings, key, courier_name):
    """Is this courier on the named exemption list?"""
    name = (courier_name or "").strip().lower()
    if not name:
        return False
    listed = {c.strip().lower() for c in (settings.get(key) or "").split(",") if c.strip()}
    return name in listed


def _already_mailed(conn, invoice_no, dispatch_id):
    """Has this invoice number already been mailed, under some other row?

    Belt and braces, and worth being honest about: with the partial unique
    index on invoice_no and the trigger freezing that number once a mail has
    gone out, two rows cannot currently share a number, so this should never
    fire. It is kept because it is one indexed lookup and because it is the
    check that still holds if either of those invariants is ever relaxed —
    the mail log is append-only, so the evidence of a send cannot be tidied
    away even when a dispatch row can be.
    """
    row = conn.execute(
        "SELECT 1 FROM mail_log WHERE invoice_no = ? AND status IN ('sent', 'opened_in_outlook') "
        "AND dispatch_id != ? LIMIT 1",
        (invoice_no, dispatch_id),
    ).fetchone()
    return row is not None


def _attachment_reasons(dispatch, settings):
    """Both attachments must exist, be the right sort of file, and be a sane
    size, before the row can go green."""
    reasons = []
    allowed = {
        t.strip().lower()
        for t in (settings.get("allowed_attachment_types") or "").split(",")
        if t.strip()
    }
    max_bytes = int(fmt.dec(settings.get("max_attachment_mb"), Decimal("20")) * 1024 * 1024)

    invoice_path = attachment_invoice(dispatch)
    if not invoice_path:
        reasons.append("no invoice copy attached")
    else:
        reasons.extend(_file_problems(invoice_path, "invoice copy", allowed, max_bytes))

    lr_path = dispatch["lr_copy_path"]
    if lr_path:
        reasons.extend(_file_problems(lr_path, "LR copy", allowed, max_bytes))
    elif not dispatch["from_waybill"] and not dispatch["lr_is_handwritten"]:
        # Only asked for when the uploaded document does not already contain
        # it. What the office scans is the signed invoice with the courier's
        # docket behind it, in one file — so demanding a separate LR copy for
        # those made the operator attach the same PDF a second time to satisfy
        # a rule that was already satisfied.
        #
        # A handwritten LR means there is no separate document to attach at
        # all: Blue Dart send nothing back and the number is written across the
        # invoice, which is attached already.
        reasons.append("LR copy not attached")

    return reasons


def _file_problems(path, label, allowed, max_bytes):
    if not os.path.exists(path):
        return [f"the {label} file is missing from storage"]
    ext = os.path.splitext(path)[1].lstrip(".").lower()
    if allowed and ext not in allowed:
        return [f"the {label} is a .{ext} — only {', '.join(sorted(allowed))} are accepted"]
    size = os.path.getsize(path)
    if size == 0:
        return [f"the {label} is an empty file"]
    if size > max_bytes:
        return [f"the {label} is {size / 1024 / 1024:.1f} MB, over the limit"]
    return []


def upload_name(filename):
    """The name a file was uploaded under, safe to put on a mail: the last part
    of the path only, no control characters, no quotes, at most 150 characters
    with the extension kept."""
    import re as _re
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _re.sub(r'[\x00-\x1f\x7f"]+', "", name).strip().strip(".")
    if len(name) > 150:
        stem, ext = os.path.splitext(name)
        name = stem[:150 - len(ext[:10])].rstrip() + ext[:10]
    return name


def attachment_invoice(dispatch):
    """The invoice document that goes to the customer.

    The scanned signed copy is preferred and is usually the same file that was
    uploaded, because what the office scans and uploads IS the signed invoice.
    Where the upload was the billing software's own PDF instead, that is used
    and the row carries a "using system copy" note — visible, never a blocker.
    """
    return dispatch["invoice_scan_path"] or dispatch["invoice_pdf_path"]


def refresh(conn, dispatch_id):
    """Recompute the cached counts, the courier charge, the hold reasons and
    the status. Called after anything that could change them.

    The status is derived, never typed: draft and ready are two views of the
    same row, and which one it is depends entirely on whether anything is
    holding it back. sent, failed and cancelled are set by the send path and
    are left alone here.
    """
    dispatch = get_dispatch(conn, dispatch_id)
    if dispatch is None:
        return None
    items = get_items(conn, dispatch_id)
    if dispatch["box_count_estimated"] and dispatch["status"] in ("draft", "ready"):
        dispatch = _restate_estimate(conn, dispatch, items)
    settings = get_settings(conn)
    customer = None
    if dispatch["customer_id"]:
        customer = conn.execute(
            "SELECT * FROM customers WHERE id = ?", (dispatch["customer_id"],)
        ).fetchone()

    fans, spares = counts(items)
    reasons = hold_reasons(conn, dispatch, items, customer, settings)

    # Nothing is worked out from the weight any more: the freight in the mail
    # is whatever the Freight Calculator applied, held in the mail's own table.
    # A mail already sent keeps the figure it went with.
    status = dispatch["status"]
    if status not in ("draft", "ready"):
        charge = dispatch["courier_charge"] or ""
    elif _exempt(settings, "couriers_freight_as_stated", dispatch["courier_name"]):
        # Delhivery's own quoted figure — typed into the mail's freight row, or
        # read from their mail. Not worked out from anything.
        charge = (dispatch["freight_amount"] or "").strip()
    else:
        charge = ""

    if status in ("draft", "ready"):
        status = "ready" if not reasons else "draft"

    using_system_copy = int(
        bool(dispatch["invoice_pdf_path"]) and not dispatch["invoice_scan_path"]
    )

    # The mail opens "dispatched from Bangalore". A row that predates the
    # branch being read at all had nothing there, and rendered "dispatched
    # from ." — so a blank falls back to the configured default, and stays
    # editable for the branches that are not it.
    located = (dispatch["dispatch_location"] or "").strip()
    if not located:
        located = settings.get("default_dispatch_location", "")

    with conn:
        conn.execute(
            "UPDATE dispatches SET fan_count = ?, spare_counts = ?, courier_charge = ?, "
            "  hold_reasons = ?, status = ?, using_system_copy = ?, "
            "  dispatch_location = ?, "
            "  updated_at = datetime('now', 'localtime') WHERE id = ?",
            (
                fans,
                json.dumps(spares),
                charge,
                json.dumps(reasons),
                status,
                using_system_copy,
                located,
                dispatch_id,
            ),
        )
    return get_dispatch(conn, dispatch_id)


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------

SENT_SHOWN = 250


def queue(conn, status=None, on_date=None, search=None, dispatch_id=None, sent_limit=None):
    """The rows the queue screen draws, each already carrying everything the
    template needs.

    First in, first out (5 Oct 2026): in the order they were uploaded, oldest
    at the top. A scan still being read waits below the ones that are read and
    takes its place among them the moment it is (queue.js redraws the list).
    Sent mail is the other way round, the most recent first (13 Oct 2026).
    """
    sql = ["SELECT d.*, c.email AS customer_email, c.name AS customer_book_name,",
           # How the last attempt left: 'opened_in_outlook' reads differently
           # from a mail the app sent itself.
           "(SELECT l.status FROM mail_log l WHERE l.dispatch_id = d.id AND l.status != 'dry_run'",
           " ORDER BY l.id DESC LIMIT 1) AS last_attempt",
           "FROM dispatches d LEFT JOIN customers c ON c.id = d.customer_id",
           "WHERE 1 = 1"]
    args = []
    if dispatch_id is not None:
        # One row, for a pane or a list entry asking after itself. It used to
        # build the whole queue — every mail ever sent — and keep one; with a
        # few months of history that was 150 ms a time, every three seconds per
        # scan being read, on a single-process server (26 Oct 2026).
        sql.append("AND d.id = ?")
        args.append(dispatch_id)
    if status == "open":
        sql.append("AND d.status IN ('draft', 'ready', 'failed')")
    elif status:
        sql.append("AND d.status = ?")
        args.append(status)
    if on_date:
        sql.append("AND (d.dispatch_date = ? OR (d.dispatch_date = '' AND date(d.created_at) = ?))")
        args.extend([on_date, on_date])
    if search:
        sql.append("AND (d.invoice_no LIKE ? OR d.extra_invoice_nos LIKE ? "
                   "OR d.customer_name LIKE ? OR d.lr_number LIKE ?)")
        args.extend([f"%{search}%"] * 4)
    # Waiting to go: first in, first out. Gone: the most recent first, by when
    # it was sent or opened in Outlook (13 Oct 2026) — nobody looks for last
    # month's mail at the top. On All, what is still waiting comes first.
    sql.append("ORDER BY (d.status = 'sent'), "
               "CASE WHEN d.status = 'sent' THEN 0 ELSE (d.ocr_state = 'pending') END, "
               "CASE WHEN d.status = 'sent' THEN COALESCE(NULLIF(d.sent_at, ''), d.updated_at, '') END DESC, "
               "CASE WHEN d.status = 'sent' THEN -d.id ELSE d.id END")

    rows = conn.execute(" ".join(sql), args).fetchall()
    if sent_limit is not None:
        # The most recent sent mail only (26 Oct 2026): the Sent and All tabs
        # drew every mail ever sent, and that grows by thirty a day. Older
        # ones are a search away. Dropped before the rows are built, so a long
        # history costs nothing.
        kept, sent = [], 0
        for r in rows:
            if r["status"] == "sent":
                sent += 1
                if sent > sent_limit:
                    continue
            kept.append(r)
        rows = kept
    # Read once for the whole list, not once a row: the settings and every
    # row's items (one query, not one per row).
    settings = get_settings(conn)
    items = _items_for(conn, [r["id"] for r in rows])
    return [_queue_row(conn, r, settings=settings, items=items.get(r["id"], [])) for r in rows]


def queue_has_rows(conn, status=None, search=None):
    """Whether the list under this filter has anything in it — the question
    the send bar asks with every pane, answered without building the list."""
    sql, args = ["SELECT 1 FROM dispatches d WHERE 1 = 1"], []
    if status == "open":
        sql.append("AND d.status IN ('draft', 'ready', 'failed')")
    elif status:
        sql.append("AND d.status = ?")
        args.append(status)
    if search:
        sql.append("AND (d.invoice_no LIKE ? OR d.extra_invoice_nos LIKE ? "
                   "OR d.customer_name LIKE ? OR d.lr_number LIKE ?)")
        args.extend([f"%{search}%"] * 4)
    return conn.execute(" ".join(sql) + " LIMIT 1", args).fetchone() is not None


def queue_row(conn, dispatch_id):
    """The queue's row for one dispatch, or None."""
    rows = queue(conn, dispatch_id=dispatch_id)
    return rows[0] if rows else None


def _items_for(conn, dispatch_ids):
    """{dispatch id: its items in order} for many dispatches at once."""
    found = {}
    for start in range(0, len(dispatch_ids), 500):          # SQLite's limit on parameters
        chunk = dispatch_ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        for item in conn.execute(f"SELECT * FROM dispatch_items WHERE dispatch_id IN ({marks}) "
                                 f"ORDER BY dispatch_id, sl_no", chunk):
            found.setdefault(item["dispatch_id"], []).append(item)
    return found


def status_counts(conn, search=None):
    """How many rows sit behind each filter tab.

    A plain GROUP BY rather than five calls to queue(), which would build every
    row's items and hold reasons only to count them.
    """
    sql = "SELECT status, COUNT(*) AS n FROM dispatches WHERE 1 = 1"
    args = []
    if search:
        sql += " AND (invoice_no LIKE ? OR customer_name LIKE ? OR lr_number LIKE ?)"
        args.extend([f"%{search}%"] * 3)
    by_status = {r["status"]: r["n"] for r in conn.execute(sql + " GROUP BY status", args)}
    return {
        "open": sum(by_status.get(s, 0) for s in ("draft", "ready", "failed")),
        "ready": by_status.get("ready", 0),
        "draft": by_status.get("draft", 0),
        "sent": by_status.get("sent", 0),
        "cancelled": by_status.get("cancelled", 0),   # legacy rows only
        "all": sum(by_status.values()),
    }


def set_dispatch_date_where_blank(conn, iso_date):
    """Give every open row without a date the same one.

    Fifty invoices dispatched on one day share one date, and typing it fifty
    times is the largest piece of busywork the queue can remove. Only blank
    rows are touched, so this can never overwrite a date somebody set by hand.
    """
    rows = conn.execute(
        "SELECT id FROM dispatches WHERE dispatch_date = '' "
        "AND status IN ('draft', 'ready', 'failed')"
    ).fetchall()
    for row in rows:
        update_dispatch(conn, row["id"], dispatch_date=iso_date)
    return len(rows)


def _queue_row(conn, row, settings=None, items=None):
    items = get_items(conn, row["id"]) if items is None else items
    settings = get_settings(conn) if settings is None else settings
    fans, spares = counts(items)
    try:
        reasons = json.loads(row["hold_reasons"] or "[]")
    except json.JSONDecodeError:
        reasons = []
    return {
        "row": row,
        "id": row["id"],
        "items": items,
        "fan_count": fans,
        "spare_counts": spares,
        "spares_total": sum(spares.values()),
        "uncategorised_count": sum(1 for i in items if not i["category"]),
        "hold_reasons": reasons,
        "sendable": not reasons and row["status"] in ("ready", "failed"),
        "in_outlook": row["status"] == "sent" and _field(row, "last_attempt") == "opened_in_outlook",
        "invoice_date": fmt.date_out(row["invoice_date"]),
        "dispatch_date": fmt.date_out(row["dispatch_date"]),
        "invoice_total": fmt.money(row["invoice_total"]),
        "courier_charge": fmt.money(row["courier_charge"]),
        "using_system_copy": bool(row["using_system_copy"]),
        # A handwritten LR has no separate document at all — Blue Dart send
        # nothing back and the number is written across the invoice. The row
        # stopped holding for it, but the chip stayed red, which left the queue
        # showing a problem it had already decided was not one.
        "has_lr_copy": bool(row["lr_copy_path"]) or bool(row["from_waybill"])
                       or bool(row["lr_is_handwritten"]),
        "lr_in_bundle": not row["lr_copy_path"] and bool(row["from_waybill"]),
        "lr_on_invoice": not row["lr_copy_path"] and not row["from_waybill"]
                         and bool(row["lr_is_handwritten"]),
        "ocr_state": row["ocr_state"],
        "weight_kg": row["weight_kg"],
        "box_count": row["box_count"],
        "from_waybill": bool(row["from_waybill"]),
        "courier_name": row["courier_name"],
        "courier_guess": row["courier_guess"],
        "freight_amount": row["freight_amount"],
        "freight_as_stated": _exempt(settings, "couriers_freight_as_stated",
                                     row["courier_name"]),
        "lr_is_handwritten": bool(row["lr_is_handwritten"]),
        "lr_guess": row["lr_guess"],
        "lr_guess_trusted": bool(row["lr_guess_trusted"]),
        # Things the parse noticed that are worth saying but are not holds —
        # "this scan reads as an invoice already in the queue", say. They were
        # only visible on the dispatch page, which is not where anybody is
        # looking when they wonder why a row is blank.
        # The carton-guess note is kept on the dispatch — _was_estimated reads
        # it — but not shown: the readout already says where the count came from.
        "parse_notes": [n for n in (row["parse_notes"] or "").split("\n")
                        if n.strip() and "quantities added up" not in n],
        "mail_edited": bool((row["mail_body_override"] or "").strip()
                            or (row["mail_subject_override"] or "").strip()),
    }


# ---------------------------------------------------------------------------
# Mail log — append only, enforced by trigger
# ---------------------------------------------------------------------------

def log_mail(conn, dispatch_id, invoice_no, to_addrs, cc_addrs, subject, body,
             attachment_names, status, graph_message_id="", error="", bcc_addrs=""):
    attempt = conn.execute(
        "SELECT COALESCE(MAX(attempt), 0) + 1 AS n FROM mail_log WHERE dispatch_id = ?",
        (dispatch_id,),
    ).fetchone()["n"]
    with conn:
        conn.execute(
            "INSERT INTO mail_log (dispatch_id, invoice_no, to_addrs, cc_addrs, bcc_addrs, "
            "  subject, body, attachment_names, graph_message_id, status, error, attempt) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            # Only who, what and when — never the mail's text, and never a file:
            # the Sent folder is the full record, attachments and all.
            (dispatch_id, invoice_no, to_addrs, cc_addrs, bcc_addrs, subject, "",
             attachment_names, graph_message_id, status, error, attempt),
        )
    return attempt


def mail_log(conn, dispatch_id=None, limit=200):
    sql = "SELECT * FROM mail_log"
    args = []
    if dispatch_id:
        sql += " WHERE dispatch_id = ?"
        args.append(dispatch_id)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return conn.execute(sql, args).fetchall()


def mark_sent(conn, dispatch_id):
    with conn:
        conn.execute(
            "UPDATE dispatches SET status = 'sent', sent_at = datetime('now', 'localtime'), "
            "updated_at = datetime('now', 'localtime') WHERE id = ?",
            (dispatch_id,),
        )


def mark_failed(conn, dispatch_id):
    with conn:
        conn.execute(
            "UPDATE dispatches SET status = 'failed', "
            "updated_at = datetime('now', 'localtime') WHERE id = ?",
            (dispatch_id,),
        )
