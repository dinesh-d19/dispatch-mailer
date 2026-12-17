"""The queue state machine: what holds a row back, and what lets it go.

This is the part that decides whether a mail reaches a customer, so each rule
gets a test that fails loudly if it stops holding.
"""

import json
import sqlite3

import pytest

import categorise
import db
import invoice_parser


def _load(conn, sample, name="acme-exports_bi_series.pdf"):
    path = sample(name)
    parsed = invoice_parser.parse_invoice(path)
    return db.create_dispatch(conn, parsed, path), parsed


def _holds(conn, dispatch_id):
    return json.loads(db.get_dispatch(conn, dispatch_id)["hold_reasons"])


def _ready(conn, dispatch_id, blank_file):
    """Clear every hold on a freshly-created dispatch."""
    dispatch = db.get_dispatch(conn, dispatch_id)
    db.save_customer(conn, dispatch["customer_id"], "customer@example.com")
    db.set_setting(conn, "courier_rates", json.dumps({"configured": True, "method": "slabs", "gst_percent": "0", "minimum_charge": "0",
         "slabs": [{"upto_kg": "25", "rate": "400"}, {"upto_kg": "500", "rate": "700"}],
         "per_kg_above_top_slab": "12"}))
    db.update_dispatch(conn, dispatch_id, lr_number="BLR/4471", weight_kg="36.34",
                       box_count=2, courier_name="PK Travels",
                       dispatch_date="20/08/2026", lr_copy_path=blank_file("lr.pdf"))
    return db.get_dispatch(conn, dispatch_id)


# --- what gets in at all ----------------------------------------------------

def test_a_transfer_memo_is_refused_at_the_door(store, sample):
    """Not held red — refused. There is no customer to mail and letting it in
    only makes somebody recognise and cancel it later."""
    path = sample("transfer_memo_doc63.pdf")
    parsed = invoice_parser.parse_invoice(path)
    with pytest.raises(db.NotADispatch):
        db.create_dispatch(store, parsed, path)


def test_the_same_invoice_cannot_be_queued_twice(store, sample):
    """The first duplicate defence: re-uploading today's folder tomorrow."""
    dispatch_id, parsed = _load(store, sample)
    with pytest.raises(db.DuplicateInvoice) as caught:
        db.create_dispatch(store, parsed, sample("acme-exports_bi_series.pdf"))
    assert caught.value.dispatch_id == dispatch_id


def test_unreadable_scans_can_both_wait_in_the_queue(store, sample):
    """Neither has an invoice number. A plain UNIQUE would refuse the second."""
    path = sample("mangaldeep_scan.pdf")
    parsed = invoice_parser.parse_invoice(path)
    first = db.create_dispatch(store, parsed, path)
    second = db.create_dispatch(store, parsed, path)
    assert first != second


# --- the hold rules ---------------------------------------------------------

def test_a_new_dispatch_is_held_and_says_why(store, sample):
    dispatch_id, _ = _load(store, sample)
    holds = _holds(store, dispatch_id)
    assert db.get_dispatch(store, dispatch_id)["status"] == "draft"
    assert any("no email address on file" in h for h in holds)
    # No courier document in this bundle, so the LR is expected to be
    # handwritten on the invoice and the hold says which courier to read it
    # from. See couriers.DEFAULT_WHEN_NO_DOCKET.
    assert any("LR number" in h for h in holds)
    assert any("dispatch date missing" in h for h in holds)
    # No courier docket makes this a Blue Dart consignment, and Blue Dart is
    # neither charged per consignment nor quoted a carton count — so neither
    # the weight nor the boxes are asked for, and no LR copy either: the
    # number is written on the invoice, which is attached.
    assert not any("consignment weight" in h for h in holds)
    assert not any("number of boxes" in h for h in holds)
    assert not any("LR copy not attached" in h for h in holds)


def test_an_unknown_weight_no_longer_holds_the_row(store, sample, blank_file):
    """Freight comes from the Freight Calculator now, where the weight is
    typed; a dispatch with no weight read is not held for it."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.update_dispatch(store, dispatch_id, weight_kg="", courier_name="PK Travels")
    assert not any("weight" in h for h in _holds(store, dispatch_id))


def test_filling_everything_in_turns_the_row_green(store, sample, blank_file):
    dispatch_id, _ = _load(store, sample)
    dispatch = _ready(store, dispatch_id, blank_file)
    assert _holds(store, dispatch_id) == []
    assert dispatch["status"] == "ready"


def test_an_uncategorised_item_holds_the_row(store, sample, blank_file):
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    item = db.get_items(store, dispatch_id)[0]
    store.execute("UPDATE dispatch_items SET category = NULL WHERE id = ?", (item["id"],))
    store.commit()
    db.refresh(store, dispatch_id)
    assert any("not categorised" in h for h in _holds(store, dispatch_id))


def test_teaching_a_category_clears_the_whole_backlog(store, sample, blank_file):
    """Teaching is per description, not per line — the same rod is on thirty
    invoices."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    store.execute("UPDATE dispatch_items SET category = NULL WHERE dispatch_id = ?",
                  (dispatch_id,))
    store.commit()
    db.refresh(store, dispatch_id)
    assert _holds(store, dispatch_id)

    filled = db.teach_category(store, "HAWK BLACK", "fan")
    filled += db.teach_category(store, "BUDDY", "fan")
    assert filled == 2
    assert _holds(store, dispatch_id) == []


def test_a_missing_lr_copy_holds_the_row(store, sample, blank_file):
    """Where there is a separate LR document to attach, that is — a courier
    that issues a printed docket."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    store.execute("UPDATE dispatches SET lr_copy_path = '', from_waybill = 0, "
                  "lr_is_handwritten = 0, courier_name = 'PK Travels' WHERE id = ?",
                  (dispatch_id,))
    store.commit()
    db.refresh(store, dispatch_id)
    assert any("LR copy not attached" in h for h in _holds(store, dispatch_id))


def test_an_oversized_attachment_holds_the_row(store, sample, blank_file):
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.set_setting(store, "max_attachment_mb", "0.001")
    db.refresh(store, dispatch_id)
    assert any("over the limit" in h for h in _holds(store, dispatch_id))


def test_a_wrong_file_type_holds_the_row(store, sample, blank_file):
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.update_dispatch(store, dispatch_id, lr_copy_path=blank_file("lr.exe"))
    assert any(".exe" in h for h in _holds(store, dispatch_id))


def test_falling_back_to_the_system_copy_is_a_note_not_a_hold(store, sample, blank_file):
    """No signed scan is normal. It earns a visible note and nothing more."""
    dispatch_id, _ = _load(store, sample)
    dispatch = _ready(store, dispatch_id, blank_file)
    assert dispatch["using_system_copy"] == 1
    assert _holds(store, dispatch_id) == []

    db.update_dispatch(store, dispatch_id, invoice_scan_path=blank_file("scan.pdf"))
    assert db.get_dispatch(store, dispatch_id)["using_system_copy"] == 0


def test_the_scan_is_preferred_over_the_system_copy(store, sample, blank_file):
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    scan = blank_file("scan.pdf")
    db.update_dispatch(store, dispatch_id, invoice_scan_path=scan)
    assert db.attachment_invoice(db.get_dispatch(store, dispatch_id)) == scan


# --- counting ---------------------------------------------------------------

def test_counts_are_by_quantity_not_by_line(store, sample, blank_file):
    """Three of one fan is one line and three fans. The mail says how many are
    in the lorry."""
    path = sample("acme-exports_two_page.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    dispatch = db.get_dispatch(store, dispatch_id)
    assert dispatch["fan_count"] == 17
    assert json.loads(dispatch["spare_counts"]) == {"remote": 8}


def test_services_are_left_out_of_the_spares_count(store, sample):
    path = sample("acme-exports_service_line.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    spares = json.loads(db.get_dispatch(store, dispatch_id)["spare_counts"])
    assert "service" not in spares
    assert spares == {"rod": 18}


# ---------------------------------------------------------------------------
# Customers named by a waybill
# ---------------------------------------------------------------------------

def test_a_waybill_name_is_held_until_somebody_reads_it(store, sample):
    """The waybill prints "M/S.MVPATEL&CO". Mailed as-is that is
    "Dear M/S.MVPATEL&CO,"."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    assert any("check the customer's name" in h for h in _holds(store, dispatch_id))


def test_correcting_the_name_once_clears_it(store, sample):
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    customer_id = db.get_dispatch(store, dispatch_id)["customer_id"]

    db.save_customer(store, customer_id, "accounts@example.com", name="M V Patel and Co")
    db.refresh(store, dispatch_id)

    holds = _holds(store, dispatch_id)
    assert not any("check the customer's name" in h for h in holds)
    assert not any("no email address" in h for h in holds)


def test_tomorrows_bundle_finds_the_customer_it_corrected(store, sample):
    """The book fills itself in. A squashed waybill name must match the
    spaced-out spelling a person typed, or every bundle opens a duplicate."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    customer_id = db.get_dispatch(store, dispatch_id)["customer_id"]
    db.save_customer(store, customer_id, "accounts@example.com", name="M V Patel and Co")

    found = db.find_customer(store, "M/S.MVPATEL&CO")
    assert found is not None
    assert found["id"] == customer_id
    assert found["email"] == "accounts@example.com"
    assert len(db.list_customers(store)) == 1


def test_a_waybill_fills_in_what_the_operator_would_have_typed(store, sample):
    """The whole point of reading the waybill: seven things to type becomes
    the items and an address."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    dispatch = db.get_dispatch(store, dispatch_id)

    assert dispatch["invoice_no"] == "FR 262702382"
    assert dispatch["invoice_total"] == "109950.04"
    assert dispatch["lr_number"] == "313494799"
    assert dispatch["dispatch_date"] == "2026-08-18"
    assert dispatch["weight_kg"] == "111.88"
    assert dispatch["box_count"] == 10
    assert dispatch["from_waybill"] == 1

    holds = _holds(store, dispatch_id)
    assert not any("LR number missing" in h for h in holds)
    assert not any("dispatch date missing" in h for h in holds)
    assert not any("invoice total could not be read" in h for h in holds)


# ---------------------------------------------------------------------------
# Removing
# ---------------------------------------------------------------------------

def test_removing_takes_the_row_out_altogether(store, sample):
    """Not a status change. A row nobody intends to send is a row in the way."""
    dispatch_id, _ = _load(store, sample)
    db.remove_dispatch(store, dispatch_id)

    assert db.get_dispatch(store, dispatch_id) is None
    assert db.status_counts(store)["all"] == 0
    assert db.get_items(store, dispatch_id) == []


def test_removing_frees_the_invoice_number(store, sample):
    """The whole point. Parked in a cancelled state it kept the number
    claimed, so the same PDF could not simply be uploaded again."""
    dispatch_id, parsed = _load(store, sample)
    db.remove_dispatch(store, dispatch_id)

    again = db.create_dispatch(store, parsed, sample("acme-exports_bi_series.pdf"))
    assert again != dispatch_id
    assert db.get_dispatch(store, again)["invoice_no"] == parsed["invoice_no"]


def test_a_sent_dispatch_is_never_removed(store, sample, blank_file):
    """The mail log is the proof of what went out and it points here."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.mark_sent(store, dispatch_id)

    with pytest.raises(db.CannotRemove):
        db.remove_dispatch(store, dispatch_id)
    assert db.get_dispatch(store, dispatch_id) is not None


def test_a_dispatch_whose_mail_went_out_is_never_removed(store, sample, blank_file):
    """Even if the row itself was somehow left unsent."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.log_mail(store, dispatch_id, "BI 262700155", "a@example.com", "",
                "subject", "body", "", "sent")

    with pytest.raises(db.CannotRemove):
        db.remove_dispatch(store, dispatch_id)


def test_a_dry_run_goes_with_the_row(store, sample, blank_file):
    """A rehearsal reached nobody, so it carries no evidence."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.log_mail(store, dispatch_id, "BI 262700155", "a@example.com", "",
                "subject", "body", "", "dry_run")

    db.remove_dispatch(store, dispatch_id)
    assert db.get_dispatch(store, dispatch_id) is None
    assert db.mail_log(store, dispatch_id) == []


def test_a_sent_mail_log_entry_still_cannot_be_deleted(store, sample, blank_file):
    """The append-only rule is relaxed for dry runs and for nothing else."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.log_mail(store, dispatch_id, "BI 262700155", "a@example.com", "",
                "subject", "body", "", "sent")
    row = db.mail_log(store, dispatch_id)[0]

    with pytest.raises(sqlite3.IntegrityError):
        store.execute("DELETE FROM mail_log WHERE id = ?", (row["id"],))


def test_a_waybill_name_is_held_until_somebody_reads_it(store, sample):
    """The waybill prints "M/S.MVPATEL&CO". Mailed as-is that is
    "Dear M/S.MVPATEL&CO,"."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    assert any("check the customer's name" in h for h in _holds(store, dispatch_id))


def test_correcting_the_name_once_clears_it(store, sample):
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    customer_id = db.get_dispatch(store, dispatch_id)["customer_id"]

    db.save_customer(store, customer_id, "accounts@example.com", name="M V Patel and Co")
    db.refresh(store, dispatch_id)

    holds = _holds(store, dispatch_id)
    assert not any("check the customer's name" in h for h in holds)
    assert not any("no email address" in h for h in holds)


def test_tomorrows_bundle_finds_the_customer_it_corrected(store, sample):
    """The book fills itself in. A squashed waybill name must match the
    spaced-out spelling a person typed, or every bundle opens a duplicate."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    customer_id = db.get_dispatch(store, dispatch_id)["customer_id"]
    db.save_customer(store, customer_id, "accounts@example.com", name="M V Patel and Co")

    found = db.find_customer(store, "M/S.MVPATEL&CO")
    assert found is not None
    assert found["id"] == customer_id
    assert found["email"] == "accounts@example.com"
    assert len(db.list_customers(store)) == 1


def test_a_waybill_fills_in_what_the_operator_would_have_typed(store, sample):
    """The whole point of reading the waybill: seven things to type becomes
    the items and an address."""
    path = sample("bundle_scan_with_waybill.pdf")
    dispatch_id = db.create_dispatch(store, invoice_parser.parse_invoice(path), path)
    dispatch = db.get_dispatch(store, dispatch_id)

    assert dispatch["invoice_no"] == "FR 262702382"
    assert dispatch["invoice_total"] == "109950.04"
    assert dispatch["lr_number"] == "313494799"
    assert dispatch["dispatch_date"] == "2026-08-18"
    assert dispatch["weight_kg"] == "111.88"
    assert dispatch["box_count"] == 10
    assert dispatch["from_waybill"] == 1

    holds = _holds(store, dispatch_id)
    assert not any("LR number missing" in h for h in holds)
    assert not any("dispatch date missing" in h for h in holds)
    assert not any("invoice total could not be read" in h for h in holds)


# ---------------------------------------------------------------------------
# Cancelling, and getting back from it
# ---------------------------------------------------------------------------

def test_a_cancelled_dispatch_can_be_reopened(store, sample):
    """Cancelling is one click on a busy screen and it hides the row from the
    default tab, so it has to be undoable. Without this the operator is left
    with a dispatch they cannot see and a PDF they cannot re-upload, because
    the cancelled row still holds the invoice number."""
    dispatch_id, _ = _load(store, sample)

    db.cancel_dispatch(store, dispatch_id)
    db.refresh(store, dispatch_id)
    assert db.get_dispatch(store, dispatch_id)["status"] == "cancelled"
    assert db.status_counts(store)["open"] == 0
    assert db.status_counts(store)["cancelled"] == 1

    db.reopen_dispatch(store, dispatch_id)
    assert db.get_dispatch(store, dispatch_id)["status"] in ("draft", "ready")
    assert db.status_counts(store)["open"] == 1


def test_reopening_restores_the_hold_reasons(store, sample):
    """Not merely the status: the row has to come back knowing what it still
    needs."""
    dispatch_id, _ = _load(store, sample)
    db.cancel_dispatch(store, dispatch_id)
    db.refresh(store, dispatch_id)
    db.reopen_dispatch(store, dispatch_id)

    holds = _holds(store, dispatch_id)
    assert any("LR number" in h for h in holds)
    assert not any("cancelled" in h for h in holds)


def test_a_sent_dispatch_is_not_reopened(store, sample, blank_file):
    """There is nothing to undo — the mail has gone."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.mark_sent(store, dispatch_id)

    db.reopen_dispatch(store, dispatch_id)
    assert db.get_dispatch(store, dispatch_id)["status"] == "sent"


def test_a_cancelled_row_still_blocks_its_invoice_number(store, sample):
    """Which is why the upload message has to say it was cancelled, rather
    than "already in the queue" over an empty screen."""
    dispatch_id, parsed = _load(store, sample)
    db.cancel_dispatch(store, dispatch_id)
    db.refresh(store, dispatch_id)

    with pytest.raises(db.DuplicateInvoice) as caught:
        db.create_dispatch(store, parsed, sample("acme-exports_bi_series.pdf"))
    assert caught.value.dispatch_id == dispatch_id
    assert db.get_dispatch(store, caught.value.dispatch_id)["status"] == "cancelled"


def test_a_row_whose_items_are_all_uncategorised_does_not_say_none_were_read(store, sample):
    """The counts are per category, so a row with items but no categories
    counted nothing and reported "no items read" — directly contradicting the
    hold underneath it naming those very items."""
    dispatch_id, _ = _load(store, sample)
    store.execute("UPDATE dispatch_items SET category = NULL WHERE dispatch_id = ?",
                  (dispatch_id,))
    store.commit()
    db.refresh(store, dispatch_id)

    row = [r for r in db.queue(store) if r["id"] == dispatch_id][0]
    assert row["fan_count"] == 0
    assert row["spare_counts"] == {}
    assert row["uncategorised_count"] == 2


def test_a_handwritten_lr_needs_no_separate_lr_copy(store, sample, blank_file):
    """Blue Dart send nothing back — the number is written across the invoice,
    which is attached already. Asking for an LR copy asks for a document that
    does not exist."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    store.execute("UPDATE dispatches SET lr_copy_path = '', from_waybill = 0, "
                  "lr_is_handwritten = 1, courier_name = 'Blue Dart' WHERE id = ?",
                  (dispatch_id,))
    store.commit()
    db.refresh(store, dispatch_id)

    holds = _holds(store, dispatch_id)
    assert not any("LR copy not attached" in h for h in holds)


def test_re_reading_replaces_the_items(store, sample):
    """The parser keeps learning, and until this existed none of it reached a
    row already in the queue: one dispatch sat with an item called
    "GRANDMASTERMATTEWHITE70 INCHES AccountName:AcmeLLP Bank:..." long after
    the parse that produced it had been fixed."""
    dispatch_id, _ = _load(store, sample)
    store.execute("UPDATE dispatch_items SET item_name = 'RUBBISH FROM AN OLD PARSE' "
                  "WHERE dispatch_id = ?", (dispatch_id,))
    store.commit()

    db.reread(store, dispatch_id)
    assert db.get_items(store, dispatch_id) == []
    assert db.get_dispatch(store, dispatch_id)["ocr_state"] == "pending"


def test_re_reading_leaves_what_a_person_typed(store, sample, blank_file):
    """It is for correcting the machine, not for undoing a person."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.reread(store, dispatch_id)

    dispatch = db.get_dispatch(store, dispatch_id)
    assert dispatch["lr_number"] == "BLR/4471"
    assert dispatch["dispatch_date"] == "2026-08-20"


def test_re_reading_corrects_a_wrong_courier(store, sample):
    """Nothing about the courier is ever typed by a person, so a re-read that
    could not replace it would leave a wrong one in place for ever. One
    dispatch stayed labelled Blue Dart through a re-read that had just read
    SHREE LAXMI CARGO off its own docket."""
    dispatch_id, _ = _load(store, sample)
    db.update_dispatch(store, dispatch_id, courier_name="Blue Dart")
    store.execute("UPDATE dispatches SET lr_guess = '999', lr_is_handwritten = 1 "
                  "WHERE id = ?", (dispatch_id,))
    store.commit()

    db.reread(store, dispatch_id)
    dispatch = db.get_dispatch(store, dispatch_id)
    assert dispatch["courier_name"] == ""
    assert dispatch["lr_guess"] == ""
    assert dispatch["lr_is_handwritten"] == 0


def test_re_reading_keeps_an_lr_somebody_typed(store, sample, blank_file):
    """It corrects the parser, not the person. A number that was typed in was
    never in waybill_fields, so it stays."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.reread(store, dispatch_id)
    assert db.get_dispatch(store, dispatch_id)["lr_number"] == "BLR/4471"


def test_a_dispatch_date_in_year_one_is_held(store, sample, blank_file):
    """A date picker let the year be typed as 0001, and the row went green.
    No year before 2020 is a date at all now (5 Oct 2026), so it is not kept,
    and the row is held for its dispatch date."""
    dispatch_id, _ = _load(store, sample)
    _ready(store, dispatch_id, blank_file)
    db.update_dispatch(store, dispatch_id, dispatch_date="0001-12-04")
    assert any("dispatch date" in h for h in _holds(store, dispatch_id))
    db.update_dispatch(store, dispatch_id, dispatch_date="2026-12-04")
    assert not any("dispatch date" in h for h in _holds(store, dispatch_id))
