"""Editing a dispatch in place: its items, its details, and a hand-edited mail
that has to keep up with both."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "parsing"))

import pytest

import db
import mailtext


# --- VILLAGE MODES: a scanned BI invoice ------------------------------------------

def test_a_scanned_bi_invoice_has_its_item_table_found(sample):
    """Recognition reads a heading as one phrase — "Model No", "Model Name" —
    and matching the whole phrase against "model" never found the table."""
    import invoice_parser
    import names
    import scan_reader
    if not scan_reader.available():
        pytest.skip("OCR is not installed")
    parsed = invoice_parser.parse_invoice(sample("bi_scan_village_modes.pdf"),
                                          ocr=scan_reader.read_pages,
                                          read_zoom=scan_reader.read_zoom)
    assert len(parsed["items"]) == 1
    item = parsed["items"][0]
    assert names.respace_item(item["item_name"]) == "CLIFF BLACK"
    assert item["hsn"] == "84145150"
    # The row lost both its serial and its "1"; its own amounts settle it.
    assert str(item["quantity"]) == "1"


def test_a_heading_is_recognised_by_its_first_word():
    import invoice_parser as ip
    assert ip._heading_word("Model Name", ip.NAME_HEADERS)
    assert ip._heading_word("Model No", ip.NAME_HEADERS)
    assert ip._heading_word("Qty", ip.QTY_HEADERS)
    assert not ip._heading_word("Modelling clay", ip.NAME_HEADERS)


# --- a hand-edited mail keeps up --------------------------------------------------

VILLAGE_EDITED = ("Dear M/S VILLAGEMODES,\n\nYour consignment has been dispatched from Bangalore. "
                  "Details are as follows.\n\nTotal Cartons\n52\n\nCourier\nSM Express Logistics\n\n"
                  "LR No.\nDate\n71703564\n26-08-2026\n\nFreight Charges To Be Courier Partner\n"
                  "Rs. 3405.47/-\n\nRegards,\nVinay Sarode")
VALUES = {"item_lines": "1 No Fan", "cartons_count": "4", "courier_mail_name": "SM Express Logistics",
          "lr_no_date": "71703564/26-08-2026", "freight_rs": "Rs. 3405.47/-"}


def test_an_edited_mail_that_lost_its_items_gets_them_back():
    synced = mailtext.sync_blocks(VILLAGE_EDITED, VALUES)
    assert "Details are as follows.\n\nTotal Items\n1 No Fan\n\nTotal Cartons" in synced


def test_its_rows_follow_the_dispatch_and_its_wording_stays():
    synced = mailtext.sync_blocks(VILLAGE_EDITED, VALUES)
    assert "Total Cartons\n4\n" in synced                  # 52 was the old figure
    assert synced.startswith("Dear M/S VILLAGEMODES,\n\nYour consignment")
    assert synced.endswith("Regards,\nVinay Sarode")


def test_a_label_split_over_two_lines_is_mended():
    """Copied out of the rendered table, "LR No./ Date" came back as two lines,
    matched nothing, and fell out of the table as loose lines."""
    synced = mailtext.sync_blocks(VILLAGE_EDITED, VALUES)
    assert "LR No./ Date\n71703564/26-08-2026" in synced
    assert "LR No.\nDate" not in synced
    assert "<td" in mailtext.to_html(VILLAGE_EDITED) and \
        ">LR No.<br>Date</td>" in mailtext.to_html(VILLAGE_EDITED)


def test_a_row_whose_value_is_gone_goes_too():
    synced = mailtext.sync_blocks(VILLAGE_EDITED, {**VALUES, "freight_rs": ""})
    assert "Freight" not in synced


def test_a_mail_written_without_the_table_is_left_entirely_alone():
    free = "Dear customer,\n\nOur own wording.\n"
    assert mailtext.sync_blocks(free, VALUES) == free


# --- the routes --------------------------------------------------------------------

@pytest.fixture
def dispatch(store):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) VALUES ('VILLAGE MODES', 'villagemodes', 'v@example.com')")
        cid = store.execute("SELECT MAX(id) FROM customers").fetchone()[0]
        store.execute("INSERT INTO dispatches (invoice_no, customer_id, customer_name, status, "
                      "courier_name, lr_number, box_count) VALUES ('BI 262700203', ?, 'VILLAGE MODES', "
                      "'draft', 'SM Express Logistics', '71703564', 1)", (cid,))
    return store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]


def _client():
    import app as webapp
    return webapp.app.test_client()


def test_a_missing_item_can_be_added_and_is_categorised(store, dispatch):
    _client().post(f"/dispatch/{dispatch}/items/add?next=pane",
                   data={"item_name": "CHERRY REMOTE", "quantity": "2", "unit": "", "category": ""})
    row = store.execute("SELECT item_name, quantity, category FROM dispatch_items "
                        "WHERE dispatch_id = ?", (dispatch,)).fetchone()
    assert (row["item_name"], row["quantity"], row["category"]) == ("CHERRY REMOTE", 2, "remote")


def test_a_wrong_line_can_be_deleted(store, dispatch):
    client = _client()
    client.post(f"/dispatch/{dispatch}/items/add?next=pane", data={"item_name": "FOOTER TEXT", "quantity": "1"})
    item_id = store.execute("SELECT id FROM dispatch_items WHERE dispatch_id = ?", (dispatch,)).fetchone()[0]
    client.post(f"/dispatch/{dispatch}/item/{item_id}/delete?next=pane")
    assert store.execute("SELECT COUNT(*) FROM dispatch_items WHERE dispatch_id = ?", (dispatch,)).fetchone()[0] == 0


def test_a_unit_typed_on_a_line_goes_into_the_mail(store, dispatch):
    client = _client()
    client.post(f"/dispatch/{dispatch}/items/add?next=pane",
                data={"item_name": "DOWNROD", "quantity": "2", "unit": "Sets", "category": "rod"})
    item = dict(store.execute("SELECT * FROM dispatch_items WHERE dispatch_id = ?", (dispatch,)).fetchone())
    assert mailtext.itemized_breakdown([item]) == "2 Sets Downrod"


def test_every_detail_can_be_edited_from_the_pane(store, dispatch):
    _client().post(f"/dispatch/{dispatch}/edit?next=pane", data={
        "customer_name": "VILLAGE MODES", "customer_email": "orders@example.com",
        "invoice_no": "BI 262700203", "invoice_date": "2026-08-26", "dispatch_date": "2026-08-27",
        "courier_name": "SM Express Logistics", "lr_number": "71703999", "box_count": "4",
        "weight_kg": "143"})
    d = db.get_dispatch(store, dispatch)
    assert (d["lr_number"], d["box_count"], d["weight_kg"], d["dispatch_date"]) == \
        ("71703999", 4, "143", "2026-08-27")
    email = store.execute("SELECT email FROM customers WHERE id = ?", (d["customer_id"],)).fetchone()[0]
    assert email == "orders@example.com"


def test_a_sent_dispatch_cannot_be_edited(store, dispatch):
    with store:
        store.execute("UPDATE dispatches SET status = 'sent', sent_at = datetime('now') WHERE id = ?", (dispatch,))
    _client().post(f"/dispatch/{dispatch}/edit?next=pane", data={"lr_number": "CHANGED"})
    assert db.get_dispatch(store, dispatch)["lr_number"] == "71703564"
