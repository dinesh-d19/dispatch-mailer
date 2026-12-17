-- Acme Dispatch Mailer database schema.
--
-- Conventions carried over from the gate pass app, deliberately:
--   * Timestamps are LOCAL time, not UTC. SQLite's datetime('now') is UTC,
--     which files an evening dispatch under the previous day in India and
--     makes "today's queue" wrong after 18:30. 'localtime' keeps the queue
--     agreeing with the office clock.
--   * The mail log is append-only by TRIGGER, not by convention, so it holds
--     even against a database browser. It is the proof of what went out.
--
-- Two deviations from the gate pass app, both on purpose:
--   * Dates are stored ISO (YYYY-MM-DD) rather than as printed on the invoice.
--     The queue filters and sorts by dispatch date, which DD-MM-YYYY text
--     cannot do. Every date is formatted DD/MM/YYYY on the way to a screen or
--     a mail -- see fmt.date_in / date_out. The invoice's own printed date is
--     kept verbatim in invoice_date_raw so a bad parse is always recoverable.
--   * Money is TEXT holding a Decimal string, never REAL. Floats cannot
--     represent 8796.00 exactly and this app adds a courier charge to an
--     invoice total and puts the result in a customer's inbox.

PRAGMA foreign_keys = ON;


-- ---------------------------------------------------------------------------
-- customers
-- ---------------------------------------------------------------------------
-- Fills itself up over a few weeks. The parser reads a name off the invoice;
-- if match_key is not already here, a stub row is created, the dispatch is
-- held red, and the queue offers an inline form to add the email.
--
-- match_key is the normalised name (lowercased, "M/S" and punctuation
-- stripped, whitespace collapsed) so that "M/S MANGALDEEP", "Mangaldeep" and
-- "MANGALDEEP  ." are one customer rather than three.
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,                       -- exactly as it appears on the invoice
    match_key TEXT NOT NULL UNIQUE,           -- normalised; see customers.match_key()
    gstin TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',           -- primary recipient
    cc_emails TEXT NOT NULL DEFAULT '',       -- comma separated, may be empty
    notes TEXT NOT NULL DEFAULT '',
    -- Who to address, when there is a person rather than a company. The title
    -- is stored, never inferred: a name does not say whether someone is Mr or
    -- Ms, and guessing it wrong is worse than the neutral form. With no title
    -- the mail opens "Sir/Madam", which is what the office writes anyway.
    contact_name TEXT NOT NULL DEFAULT '',
    contact_title TEXT NOT NULL DEFAULT ''
        CHECK (contact_title IN ('', 'Mr.', 'Ms.', 'Mrs.', 'Dr.')),
    -- 1 while the row exists only because an invoice named it and nobody has
    -- filled in an email yet. Drives the "needs an email" screen.
    is_stub INTEGER NOT NULL DEFAULT 0,
    -- 1 when the name came off a courier waybill rather than an invoice. The
    -- waybill prints names with every space stripped out — "M/S.MVPATEL&CO" —
    -- which is fine as a matching key and unusable as a salutation. Until a
    -- person has checked the spelling, every dispatch for this customer is
    -- held: "Dear M/S.MVPATEL&CO," must not reach anybody.
    name_unchecked INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_customers_stub ON customers(is_stub, name);


-- ---------------------------------------------------------------------------
-- products
-- ---------------------------------------------------------------------------
-- Item description -> category. Not a SKU list: it is a learned set of
-- patterns, because the same fan is written a dozen ways across invoices.
--
-- Matching is tried in this order (see categorise.py):
--   1. the invoice's own Description column ("Ceiling Fan") -- strongest
--      signal, and it is on every line already
--   2. an exact match_key hit on this table
--   3. the longest pattern here that appears as a whole-token run inside the
--      normalised item name
-- Anything left over is uncategorised: it goes to a screen where the category
-- is assigned once, written here, and never asked about again.
--
-- 'service' is a sixth category, added beyond the five in the brief: invoices
-- carry lines like "ERECTION COMMISSIONING AND INSTALLATION SERVICES", which
-- are neither a fan nor a spare. Filed as other_spare they would have told a
-- customer they were receiving three spare parts that do not exist. Services
-- are counted separately and left out of the spares breakdown.
--
-- Fan model names carry no clue at all -- VIENNA, MICRON, HAWK, BUDDY -- so
-- keyword rules can never categorise a fan. That is exactly why rule 1 exists
-- and why this table has to learn.
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL,                    -- as typed by whoever taught it
    match_key TEXT NOT NULL UNIQUE,           -- normalised pattern
    category TEXT NOT NULL
        CHECK (category IN ('fan', 'motor', 'rod', 'remote', 'canopy', 'other_spare', 'service')),
    -- 'seed'   shipped with the app (generic spare words)
    -- 'manual' taught by an operator on the uncategorised screen
    source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('seed', 'manual')),
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_products_category ON products(category);


-- ---------------------------------------------------------------------------
-- dispatches
-- ---------------------------------------------------------------------------
-- One per invoice. invoice_no is UNIQUE: re-uploading the same invoice finds
-- the existing row instead of creating a second one, which is the first and
-- cheapest of the two duplicate-mail defences (the second is status='sent').
--
-- customer_name is snapshotted alongside customer_id. The FK is who we will
-- mail; the snapshot is what the invoice actually said, and the two can differ
-- once someone tidies a customer's name.
--
-- Counts and totals are stored, not recomputed at send time. What went in the
-- mail must stay readable a year later even if the categoriser is retrained.
CREATE TABLE IF NOT EXISTS dispatches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    -- Not UNIQUE NOT NULL, and not for want of trying. A scanned invoice has
    -- no text layer, so the number cannot be read and has to be typed; two
    -- such uploads sitting in the queue would both be '' and the second would
    -- be refused by a plain UNIQUE. The partial index below gives the same
    -- duplicate protection for every number that actually exists.
    invoice_no TEXT NOT NULL DEFAULT '',
    customer_id INTEGER REFERENCES customers(id),
    customer_name TEXT NOT NULL DEFAULT '',   -- as parsed off the invoice
    supplier_name TEXT NOT NULL DEFAULT '',

    invoice_date TEXT NOT NULL DEFAULT '',      -- ISO YYYY-MM-DD, '' if unread
    invoice_date_raw TEXT NOT NULL DEFAULT '',  -- verbatim from the PDF
    dispatch_date TEXT NOT NULL DEFAULT '',     -- ISO YYYY-MM-DD, typed by us
    lr_number TEXT NOT NULL DEFAULT '',
    -- Which carrier has the goods. Acme uses whichever suits the
    -- destination, so a day's queue carries documents from half a dozen
    -- companies and the customer is told which one to chase.
    courier_name TEXT NOT NULL DEFAULT '',
    -- The name read off a docket from a carrier we do not know. Offered to the
    -- operator rather than used: new carriers arrive constantly and a name
    -- taken off a letterhead is a suggestion, not an identification.
    courier_guess TEXT NOT NULL DEFAULT '',
    -- Which of our branches it went from. The mail says "dispatched from
    -- Bangalore", and that is not always Bangalore.
    dispatch_location TEXT NOT NULL DEFAULT '',
    -- 1 when the LR number is written by hand — on Sai Krishna's docket, and
    -- on the invoice itself for Blue Dart, which sends no docket at all.
    -- Handwriting is not recognised well enough to mail a tracking number, so
    -- these rows wait for a person.
    lr_is_handwritten INTEGER NOT NULL DEFAULT 0,
    -- What OCR made of that handwriting. A starting point for the operator to
    -- correct, never used as the LR number itself.
    lr_guess TEXT NOT NULL DEFAULT '',
    -- 1 when that guess matches the shape of a real waybill number for this
    -- account. Not permission to send it unread — it decides how loudly the
    -- queue says the reading is probably wrong.
    lr_guess_trusted INTEGER NOT NULL DEFAULT 0,

    -- Decimal strings. See the note at the top of this file.
    invoice_total TEXT NOT NULL DEFAULT '',
    courier_charge TEXT NOT NULL DEFAULT '',
    -- What the courier says the freight is, as opposed to what our own rate
    -- table works it out to be. Some carriers bill a figure we are simply
    -- told — Delhivery quote it in the dispatch mail — and for those this is
    -- the charge rather than a check on it.
    freight_amount TEXT NOT NULL DEFAULT '',

    -- Off the courier waybill, and the inputs a weight-based charge needs.
    -- Decimal string again: 111.88 kg against a slab boundary of 110 must not
    -- depend on how a float rounded.
    weight_kg TEXT NOT NULL DEFAULT '',
    box_count INTEGER NOT NULL DEFAULT 0,
    -- 1 when the fields below were filled in from the waybill rather than read
    -- off the invoice, so the queue can say where a number came from.
    from_waybill INTEGER NOT NULL DEFAULT 0,
    repair_note TEXT NOT NULL DEFAULT '',
    mail_table TEXT NOT NULL DEFAULT '',
    ship_city TEXT NOT NULL DEFAULT '',
    ship_pin TEXT NOT NULL DEFAULT '',
    ship_state TEXT NOT NULL DEFAULT '',
    -- Which of them, as a JSON list. The invoice outranks the waybill, so when
    -- the invoice is recovered later by OCR these are exactly the fields it is
    -- allowed to correct — and no others, because anything else in the row by
    -- then was typed by a person.
    waybill_fields TEXT NOT NULL DEFAULT '[]',

    -- Snapshot of the categorised counts that went into the mail body.
    fan_count INTEGER NOT NULL DEFAULT 0,
    spare_counts TEXT NOT NULL DEFAULT '{}',  -- JSON {"rod": 2, "remote": 1, ...}

    -- The billing software's PDF, always present: it is what was uploaded.
    invoice_pdf_path TEXT,
    -- The signed scan, preferred when present.
    invoice_scan_path TEXT,
    lr_copy_path TEXT,
    -- 1 when we fell back to the billing-software PDF because no scan was
    -- filed. Visible on the row as a small note, never a blocker.
    using_system_copy INTEGER NOT NULL DEFAULT 0,

    -- Where the scan-reading has got to. OCR takes a dozen seconds a page, far
    -- too long to hold an upload open, so it runs in the background and the
    -- queue row fills itself in when it lands.
    --   none     nothing to read — the PDF had a text layer
    --   pending  queued or in progress
    --   done     read; the fields below came from it
    --   failed   the engine could not read it; manual entry, as before
    ocr_state TEXT NOT NULL DEFAULT 'none'
        CHECK (ocr_state IN ('none', 'pending', 'done', 'failed')),

    -- The mail for this one dispatch, edited by hand. Empty means the mail is
    -- rendered from the template as normal; anything here is used instead.
    --
    -- Placeholders inside an edited mail are still filled, so a wording change
    -- keeps the LR number and the date live. What is typed over them, though,
    -- is literal — which is the point, and the trap: an edited mail no longer
    -- follows the fields it was rendered from. The queue says so on the row.
    mail_subject_override TEXT NOT NULL DEFAULT '',
    mail_body_override TEXT NOT NULL DEFAULT '',

    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'ready', 'sent', 'failed', 'cancelled')),
    -- Cached JSON array of hold reasons, refreshed on every save. The queue
    -- recomputes live; this copy is for filtering and for the audit trail.
    hold_reasons TEXT NOT NULL DEFAULT '[]',
    parse_notes TEXT NOT NULL DEFAULT '',

    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    sent_at TEXT
);

-- One dispatch per invoice number — the first and cheapest of the two
-- duplicate-mail defences. Partial, so any number of not-yet-read drafts can
-- sit in the queue at once.
CREATE UNIQUE INDEX IF NOT EXISTS idx_dispatches_invoice_no
    ON dispatches(invoice_no) WHERE invoice_no <> '';

-- The queue is "today's dispatches, newest first", optionally by status.
CREATE INDEX IF NOT EXISTS idx_dispatches_status_id ON dispatches(status, id DESC);
CREATE INDEX IF NOT EXISTS idx_dispatches_dispatch_date ON dispatches(dispatch_date DESC);
CREATE INDEX IF NOT EXISTS idx_dispatches_created ON dispatches(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_dispatches_customer ON dispatches(customer_id);


CREATE TABLE IF NOT EXISTS dispatch_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dispatch_id INTEGER NOT NULL REFERENCES dispatches(id) ON DELETE CASCADE,
    sl_no INTEGER NOT NULL,
    item_name TEXT NOT NULL DEFAULT '',       -- the Model column
    description TEXT NOT NULL DEFAULT '',     -- the Description column ("Ceiling Fan")
    quantity INTEGER NOT NULL DEFAULT 0,
    unit_price TEXT NOT NULL DEFAULT '',      -- Decimal string
    line_total TEXT NOT NULL DEFAULT '',      -- Decimal string
    -- The HSN/SAC code printed on the line. The supplier's own tax
    -- classification, so it settles fan-versus-part where a model name cannot.
    hsn TEXT NOT NULL DEFAULT '',
    -- "No"/"Nos" when blank; typed on the dispatch pane for anything else.
    unit TEXT NOT NULL DEFAULT '',
    -- NULL means uncategorised: this is what holds the dispatch red.
    category TEXT
        CHECK (category IS NULL OR category IN ('fan', 'motor', 'rod', 'remote', 'canopy', 'other_spare', 'service')),
    -- How we got the category, so a bad rule can be found later.
    category_source TEXT NOT NULL DEFAULT ''
        CHECK (category_source IN ('', 'hsn', 'description', 'product_exact', 'product_pattern', 'manual'))
);

CREATE INDEX IF NOT EXISTS idx_dispatch_items_dispatch ON dispatch_items(dispatch_id, sl_no);
-- The uncategorised screen groups every unmatched line across all dispatches.
CREATE INDEX IF NOT EXISTS idx_dispatch_items_uncategorised
    ON dispatch_items(category) WHERE category IS NULL;


-- ---------------------------------------------------------------------------
-- mail_log
-- ---------------------------------------------------------------------------
-- Append-only, enforced below. Every attempt lands here -- opened in Outlook,
-- sent, failed and dry-run alike -- as who, what and when: the recipients, the
-- subject, the attachment names and the message id. Never the mail's text and
-- never a file: the mailbox's Sent folder is the full record.
CREATE TABLE IF NOT EXISTS mail_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dispatch_id INTEGER NOT NULL REFERENCES dispatches(id),
    invoice_no TEXT NOT NULL DEFAULT '',      -- snapshot, survives any renumbering
    to_addrs TEXT NOT NULL DEFAULT '',
    cc_addrs TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',            -- no longer written (30 Sep 2026)
    attachment_names TEXT NOT NULL DEFAULT '',
    graph_message_id TEXT NOT NULL DEFAULT '',
    -- opened_in_outlook: handed to Outlook as a draft, sent by hand from there.
    status TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'dry_run', 'opened_in_outlook')),
    error TEXT NOT NULL DEFAULT '',
    -- Which attempt this was for the invoice. 1 is the original, 2+ a resend.
    attempt INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    bcc_addrs TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_mail_log_dispatch ON mail_log(dispatch_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_mail_log_created ON mail_log(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_mail_log_status ON mail_log(status, id DESC);


-- ---------------------------------------------------------------------------
-- settings
-- ---------------------------------------------------------------------------
-- Courier rate table, mail template, subject template, sender mailbox, size
-- limits. No rate and no template text lives in Python -- all of it is a row
-- here, editable from the settings screen.
--
-- Graph credentials are NOT here. Client id, tenant id and secret come from
-- the environment only: never committed, never in the database, never logged.
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);


-- ---------------------------------------------------------------------------
-- Rules the database enforces, not the app
-- ---------------------------------------------------------------------------

-- The mail log is append-only. It is evidence.
CREATE TRIGGER IF NOT EXISTS trg_mail_log_no_update
BEFORE UPDATE ON mail_log
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'mail log is append-only');
END;

-- A dry-run entry is a rehearsal: it never reached anybody, so it carries no
-- evidence and goes when its dispatch is removed. Anything that was actually
-- sent, or that failed on its way out, stays for ever.
CREATE TRIGGER IF NOT EXISTS trg_mail_log_no_delete
BEFORE DELETE ON mail_log
FOR EACH ROW
WHEN OLD.status != 'dry_run'
BEGIN
    SELECT RAISE(ABORT, 'mail log is append-only');
END;

-- A dispatch that has been mailed is never deleted. Everything else is
-- scratch space: an invoice uploaded by mistake is removed and, if it is
-- wanted back, uploaded again. Nothing is kept in a cancelled state, because a
-- row nobody intends to send is a row in the way.
CREATE TRIGGER IF NOT EXISTS trg_dispatches_no_delete_sent
BEFORE DELETE ON dispatches
FOR EACH ROW
WHEN OLD.status = 'sent'
BEGIN
    SELECT RAISE(ABORT, 'a sent dispatch cannot be deleted');
END;

-- Once sent, the invoice number is frozen: the mail log points at it and the
-- duplicate check is built on it.
CREATE TRIGGER IF NOT EXISTS trg_dispatches_no_invoice_edit
BEFORE UPDATE OF invoice_no ON dispatches
FOR EACH ROW
WHEN OLD.status = 'sent'
BEGIN
    SELECT RAISE(ABORT, 'the invoice number of a sent dispatch is immutable');
END;

-- The Freight Calculator's destination cities, edited on the settings screen.
-- Seeded once from the office's rate sheet (freight.SM_RATES); after that the
-- office's own edits stand, deletions included. Rates are kept as text, as
-- every amount in this database is, and read back as Decimal.
CREATE TABLE IF NOT EXISTS freight_cities (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT '',
    courier     TEXT NOT NULL DEFAULT 'SM Express',
    road_rate   TEXT NOT NULL DEFAULT '',
    air_rate    TEXT NOT NULL DEFAULT '',
    aliases     TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_freight_cities_courier_name
    ON freight_cities (courier, name COLLATE NOCASE);

-- Files attached to a dispatch by hand — on a mail written without an invoice
-- behind it, any PDF or picture the office wants the customer to have. Sent
-- with the mail, after the invoice and LR copy where there are those too.
CREATE TABLE IF NOT EXISTS dispatch_files (
    id          INTEGER PRIMARY KEY,
    dispatch_id INTEGER NOT NULL REFERENCES dispatches(id) ON DELETE CASCADE,
    path        TEXT NOT NULL,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
