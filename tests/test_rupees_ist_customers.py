"""5 Oct 2026: freight written "₹ 1542/-" and rounded to the rupee, one blank
line under the mail's table, the HSN 34052000 service charge left out, every
clock in IST, and deleting a customer from the Customer Master."""

import json
import re
import sqlite3
import time
from decimal import Decimal

import pytest

import categorise
import db
import fmt
import freight
import invoice_parser
import mailer
import mailtext


def client():
    import app as webapp
    return webapp.app.test_client()


# --- freight: ₹ and /-, rounded ----------------------------------------------------

@pytest.mark.parametrize("typed, written", [
    ("1542", "₹ 1542/-"),
    ("1542.54", "₹ 1543/-"),
    ("1542.50", "₹ 1543/-"),                 # a half goes up, as Math.round
    ("1542.49", "₹ 1542/-"),
    ("1,542", "₹ 1542/-"),
    ("Rs. 2190.00/-", "₹ 2190/-"),           # written the old way
    ("₹1542", "₹ 1542/-"),
    ("₹ 1542/-", "₹ 1542/-"),
    ("0.00", "₹ 0/-"),
    ("N/A", "N/A"),                          # words stay as typed
    ("Direct", "Direct"),
    ("", ""),
])
def test_a_typed_freight_is_written_in_rupees(typed, written):
    assert mailtext.freight_text(typed) == written


def test_the_calculator_rounds_its_total():
    assert freight.mail_value(Decimal("2189.50")) == "₹ 2190/-"
    assert freight.mail_value(Decimal("2189.49")) == "₹ 2189/-"
    assert mailtext.freight_rs("5733.00") == "₹ 5733/-"
    assert mailtext.freight_rs("") == "" and mailtext.freight_rs("0") == ""


def test_a_calculator_value_from_before_reads_the_new_way():
    rows = mailtext.resolve_rows([{"key": "freight", "label": mailtext.FREIGHT_LABEL,
                                   "value": "Rs. 2190.00/-"}], {})
    assert rows[0]["value"] == "₹ 2190/-"


def _manual_mail(store):
    client().post("/dispatch/new")
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    client().post(f"/dispatch/{did}/recipients?next=pane", data={"to": "buyer@x.com", "cc": "", "bcc": ""})
    rows = json.loads(db.get_dispatch(store, did)["mail_table"])
    return did, next(i for i, r in enumerate(rows) if r.get("key") == "freight")


def test_typing_a_bare_number_into_the_freight_cell(store):
    did, index = _manual_mail(store)
    client().post(f"/dispatch/{did}/mailtable/{index}?next=pane", data={"value": "1542"})
    rows = json.loads(db.get_dispatch(store, did)["mail_table"])
    assert rows[index]["value"] == "₹ 1542/-"
    assert "₹ 1542/-" in mailer.build(store, did)["body"]


def test_freight_words_go_out_as_typed(store):
    did, index = _manual_mail(store)
    client().post(f"/dispatch/{did}/mailtable/{index}?next=pane", data={"value": "N/A"})
    mail = mailer.build(store, did)
    assert "N/A" in mail["body"] and "₹" not in mail["body"]


# --- one blank line under the table ------------------------------------------------

def test_one_blank_line_between_the_table_and_the_closing():
    text = ("Dear Sir / Madam,\n\nTotal Cartons\n6\n\nLogistics Partner\nSM Express Logistics\n\n"
            "Please refer to the attached Invoice and SM Express Logistics Document for your reference.\n")
    html = mailtext.to_html(text)
    after = html.split("</table>", 1)[1]
    assert re.match(r'\n<p style="[^"]*margin:0;">&nbsp;</p>\n<p style="[^"]*">Please refer', after)
    assert html.count("&nbsp;") == 1
    assert "margin:6pt 0 0;" in html                       # no margin of its own below the table


# --- HSN 34052000 is a charge, not an item -----------------------------------------

def test_the_service_charge_hsn():
    assert categorise.is_service_charge("34052000") and categorise.is_service_charge("3405 2000")
    assert not categorise.is_service_charge("84145990") and not categorise.is_service_charge("")
    assert categorise.categorise("CUSTOMISATION CHARGES", "", {}, hsn="34052000") == ("service", "hsn")


def test_a_service_charge_line_is_never_stored(store, sample):
    path = sample("acme-exports_bi_series.pdf")
    parsed = invoice_parser.parse_invoice(path)
    kept = len(parsed["items"])
    parsed["items"].append({"sl_no": 99, "item_name": "CUSTOMISATION CHARGES", "quantity": "1",
                            "hsn": "34052000", "unit_price": "500", "line_total": "500"})
    did = db.create_dispatch(store, parsed, path)
    names = [i["item_name"] for i in db.get_items(store, did)]
    assert len(names) == kept and "CUSTOMISATION CHARGES" not in names


def test_one_stored_before_stays_out_of_the_mail():
    items = [{"item_name": "MOTOR VIENNA 48", "quantity": 1, "category": "motor", "hsn": "84149030"},
             {"item_name": "CUSTOMISATION", "quantity": 2, "category": None, "hsn": "34052000"}]
    dispatch = {"customer_name": "X", "dispatch_location": "Bangalore", "invoice_total": "1",
                "courier_charge": "", "box_count": 1, "invoice_no": "A", "invoice_date": "2026-10-05",
                "dispatch_date": "", "lr_number": "", "courier_name": "", "weight_kg": "",
                "freight_amount": "", "repair_note": ""}
    values = mailtext.values_for(dispatch, items, None)
    assert values["item_lines"] == "1 No Motor Vienna 48"


# --- IST ---------------------------------------------------------------------------

def test_the_clock_is_ist_whatever_the_server_says():
    assert time.strftime("%z") == "+0530"
    local, utc = sqlite3.connect(":memory:").execute(
        "SELECT datetime('now', 'localtime'), datetime('now')").fetchone()
    shift = (time.mktime(time.strptime(local, "%Y-%m-%d %H:%M:%S"))
             - time.mktime(time.strptime(utc, "%Y-%m-%d %H:%M:%S")))
    assert abs(shift - 5.5 * 3600) <= 1


def test_timestamps_read_dd_mm_yyyy_hh_mm():
    assert fmt.stamp_out("2026-10-05 14:03:22") == "05/10/2026 14:03"
    assert fmt.stamp_out("") == "" and fmt.stamp_out(None) == ""


def test_the_mail_log_shows_them_so(store):
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, status) VALUES ('BI 7', 'draft')")
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    db.log_mail(store, did, "BI 7", "to@x.com", "", "Subject", "Body", "", "sent")
    stamp = store.execute("SELECT created_at FROM mail_log").fetchone()[0]        # append-only: as written
    day, clock = stamp.split(" ")
    assert day == time.strftime("%Y-%m-%d") and clock[:5] in (time.strftime("%H:%M"),
                                                              time.strftime("%H:%M", time.localtime(time.time() - 60)))
    page = client().get("/log").get_data(as_text=True)
    # Grouped by day (8 Dec 2026): the date heads the group, the row has the time.
    assert f"<b>Today</b> <span>{fmt.date_out(day)}</span>" in page
    assert f'<td class="ml-when">{clock[:5]}</td>' in page


# --- deleting a customer -----------------------------------------------------------

@pytest.fixture
def customer(store):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) "
                      "VALUES ('EXIM SEATINGS', 'eximseatings', 'e@x.com')")
    cid = store.execute("SELECT MAX(id) FROM customers").fetchone()[0]
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, customer_id, customer_name, status) "
                      "VALUES ('LP 1', ?, 'EXIM SEATINGS', 'draft')", (cid,))
        store.execute("INSERT INTO dispatches (invoice_no, customer_id, customer_name, status) "
                      "VALUES ('LP 2', ?, 'EXIM SEATINGS', 'sent')", (cid,))
    return cid


def test_each_row_has_a_bin_and_the_question(store, customer):
    page = client().get("/customers").get_data(as_text=True)
    assert f'action="/customers/{customer}/delete' in page
    assert 'data-name="EXIM SEATINGS"' in page and 'aria-label="Delete EXIM SEATINGS"' in page
    assert "'Are you sure you want to delete ' + button.dataset.name + '?'" in page


def test_deleting_removes_it_and_keeps_its_dispatches(store, customer):
    browser = client()
    response = browser.post(f"/customers/{customer}/delete")
    assert response.status_code == 302
    assert store.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0
    rows = store.execute("SELECT invoice_no, customer_id, customer_name, status FROM dispatches "
                         "ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("LP 1", None, "EXIM SEATINGS", "draft"),
                                        ("LP 2", None, "EXIM SEATINGS", "sent")]
    assert "EXIM SEATINGS deleted." in browser.get("/customers").get_data(as_text=True)


def test_deleting_one_already_gone_says_so(store):
    browser = client()
    browser.post("/customers/999/delete")
    assert "That customer was already gone." in browser.get("/customers").get_data(as_text=True)
