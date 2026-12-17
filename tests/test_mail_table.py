"""The mail's table, edited where it is read.

The rule under all of these: type into a row and, if the dispatch can hold the
value, it goes into the dispatch and the row stays live; if it cannot, the row
keeps what was typed. Empty rows are shown to be filled but never sent.
"""

import json
import re
import html

import pytest

import db
import mailer
import mailtext


@pytest.fixture
def dispatch(store, blank_file):
    pdf, lr = blank_file("invoice.pdf"), blank_file("lr.pdf")
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) "
                      "VALUES ('VILLAGE MODES', 'villagemodes', 'v@example.com')")
        cid = store.execute("SELECT MAX(id) FROM customers").fetchone()[0]
        store.execute(
            "INSERT INTO dispatches (invoice_no, invoice_date, dispatch_date, customer_id, "
            "customer_name, status, courier_name, lr_number, box_count, weight_kg, "
            "invoice_total, invoice_pdf_path, lr_copy_path) VALUES "
            "('BI 262700203', '2026-08-26', '2026-08-26', ?, 'VILLAGE MODES', 'draft', "
            "'SM Express Logistics', '71703564', 1, '143', '12995.00', ?, ?)", (cid, pdf, lr))
        did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
        store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, hsn, "
                      "category, category_source) VALUES (?, 1, 'CLIFF BLACK', 1, '84145150', 'fan', 'hsn')",
                      (did,))
    # SM Express freight comes from the Freight Calculator; put one in, as
    # its Apply does, so the fixture starts ready.
    rows = mailtext.default_rows(True)
    for r in rows:
        if r["key"] == "freight":
            r.update(value="Rs. 2953.43/-", source="calculator", calc="SM Express, Mumbai, road, 143 kg at ₹16/kg")
    db.update_dispatch(store, did, mail_table=json.dumps(rows))
    db.refresh(store, did)
    assert json.loads(db.get_dispatch(store, did)["hold_reasons"]) == [], "the fixture should be ready"
    return did


def client():
    import app as webapp
    return webapp.app.test_client()


def rows(store, did):
    d = db.get_dispatch(store, did)
    ctx = mailer.build(store, did)
    items = db.get_items(store, did)
    values = mailtext.values_for(d, items, None, signature="Vinay Sarode")
    return mailer.mail_rows(d, db.get_settings(store), values)


def row(store, did, label):
    return next((r for r in rows(store, did) if r["label"] == label), None)


def index_of(store, did, label):
    return row(store, did, label)["index"]


def sent_table(store, did):
    """The rows as the customer's mail lays them out."""
    built = mailer.build(store, did)
    body = built.get("body") or ""
    markup = mailtext.to_html(body, built.get("table_labels", ()))
    # One row to a line, a newline after each <br> (see mailtext.to_html).
    return [(html.unescape(k.replace("<br>\n", "<br>")), html.unescape(v.replace("<br>\n", "\n").replace("<br>", "\n")))
            for k, v in re.findall(r'font-weight:bold;">(.*?)</td>\s*<td[^>]*>(.*?)</td>', markup, re.S)]


def test_the_standard_rows_follow_the_dispatch(store, dispatch):
    got = {r["label"]: r["value"] for r in rows(store, dispatch)}
    assert got["Total Items"] == "1 No Fan"
    assert got["Logistics Partner"] == "SM Express Logistics"
    assert got["LR No./ Date"] == "71703564\n26-08-2026"          # one row, two lines


def test_typed_items_stay_as_typed_and_can_be_put_back(store, dispatch):
    c = client()
    i = index_of(store, dispatch, "Total Items")
    c.post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "1 No CLIFF BLACK"})
    assert row(store, dispatch, "Total Items")["value"] == "1 No CLIFF BLACK"
    assert row(store, dispatch, "Total Items")["manual"]
    assert ("Total Items", "1 No CLIFF BLACK") in sent_table(store, dispatch)

    c.post(f"/dispatch/{dispatch}/mailtable/{i}/auto?next=pane")
    assert row(store, dispatch, "Total Items")["value"] == "1 No Fan"


def test_a_courier_typed_in_the_mail_goes_into_the_dispatch(store, dispatch):
    i = index_of(store, dispatch, "Logistics Partner")
    client().post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "professional"})
    assert db.get_dispatch(store, dispatch)["courier_name"] == "The Professional Couriers"
    r = row(store, dispatch, "Logistics Partner")
    assert r["value"] == "Professional" and not r["manual"]      # live, as the office names them


def test_an_lr_typed_in_the_mail_clears_the_lr_hold(store, dispatch):
    db.update_dispatch(store, dispatch, lr_number="")
    db.refresh(store, dispatch)
    assert any("LR" in h for h in json.loads(db.get_dispatch(store, dispatch)["hold_reasons"]))
    i = index_of(store, dispatch, "LR No./ Date")
    client().post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "71703999/26-08-2026"})
    d = db.get_dispatch(store, dispatch)
    assert d["lr_number"] == "71703999"
    assert not any("LR" in h for h in json.loads(d["hold_reasons"]))


def test_clearing_a_row_means_unknown_not_left_out(store, dispatch):
    """A cleared LR used to vanish from the mail while the dispatch kept its
    number, so no hold asked for it."""
    i = index_of(store, dispatch, "LR No./ Date")
    client().post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": ""})
    d = db.get_dispatch(store, dispatch)
    assert d["lr_number"] == ""
    assert any("LR" in h for h in json.loads(d["hold_reasons"]))
    r = row(store, dispatch, "LR No./ Date")
    assert r["value"] == "" and not r["manual"]                 # a gap to fill, not a typed blank


def test_an_added_row_goes_to_the_customer_as_a_table_row(store, dispatch):
    c = client()
    c.post(f"/dispatch/{dispatch}/mailtable/add?next=pane")
    i = len(rows(store, dispatch)) - 1
    c.post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane",
           data={"label": "Remarks", "value": "Handle with care"})
    assert ("Remarks", "Handle with care") in sent_table(store, dispatch)


def test_a_deleted_row_is_not_in_the_mail(store, dispatch):
    i = index_of(store, dispatch, "Total Cartons")
    client().post(f"/dispatch/{dispatch}/mailtable/{i}/delete?next=pane")
    assert "Total Cartons" not in [k for k, _ in sent_table(store, dispatch)]


def test_an_empty_row_is_shown_to_fill_but_never_sent(store, dispatch):
    db.update_dispatch(store, dispatch, courier_name="")
    labels = [r["label"] for r in rows(store, dispatch)]
    assert "Logistics Partner" in labels                         # never hidden on the pane
    body = mailtext.compose(mailer._wording(db.get_dispatch(store, dispatch),
                                            db.get_settings(store), "mail_body"),
                            rows(store, dispatch))
    assert "Logistics Partner\n" not in body                     # never sent blank


@pytest.mark.parametrize("courier", ["IDEAL EXPRESS CARGO", "VRL LOGISTICS", "KALLADA LOGISTICS", "Blue Dart"])
def test_other_couriers_have_no_freight_row_unless_one_is_put_there(store, dispatch, courier):
    db.update_dispatch(store, dispatch, courier_name=courier, mail_table="")
    db.refresh(store, dispatch)
    assert row(store, dispatch, "Freight Charges (To Be Paid To Logistics Partner)") is None
    assert not any("freight" in h for h in json.loads(db.get_dispatch(store, dispatch)["hold_reasons"]))
    # The calculator is for SM Express: its Apply adds nothing here. Freight for
    # these is a row added by hand and typed.
    client().post(f"/dispatch/{dispatch}/freight?next=pane", data={
        "courier": "SM Express", "weight": "82", "rate": "20", "invoice": "107965"})
    assert row(store, dispatch, "Freight Charges (To Be Paid To Logistics Partner)") is None


def test_a_freight_row_added_by_hand_stays_and_can_be_typed(store, dispatch):
    db.update_dispatch(store, dispatch, courier_name="VRL LOGISTICS", mail_table="")
    c = client()
    c.post(f"/dispatch/{dispatch}/mailtable/add?next=pane")
    i = index_of(store, dispatch, "")
    c.post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane",
           data={"label": "Freight Charges To Be Courier Partner", "value": ""})
    assert row(store, dispatch, "Freight Charges (To Be Paid To Logistics Partner)") is not None
    c.post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane",
           data={"label": "Freight Charges To Be Courier Partner", "value": "Rs. 500/-"})
    assert row(store, dispatch, "Freight Charges (To Be Paid To Logistics Partner)")["value"] == "₹ 500/-"


def test_freight_can_be_typed_for_any_courier(store, dispatch):
    i = index_of(store, dispatch, "Freight Charges (To Be Paid To Logistics Partner)")
    client().post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "Rs. 1/-"})
    assert row(store, dispatch, "Freight Charges (To Be Paid To Logistics Partner)")["value"] == "₹ 1/-"
    db.update_dispatch(store, dispatch, courier_name="Delhivery")
    client().post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "Rs. 1800/-"})
    assert row(store, dispatch, "Freight Charges (To Be Paid To Logistics Partner)")["value"] == "₹ 1800/-"


def test_the_lr_label_is_shown_stacked_but_kept_on_one_line(store, dispatch):
    lr = row(store, dispatch, "LR No./ Date")
    assert lr["shown_label"] == "LR No.\nDate"
    html = mailtext.to_html(mailer.build(store, dispatch)["body"])
    assert "LR No.<br>Date</td>" in html
    # Edited in the stacked box, it is still the standard row.
    client().post(f"/dispatch/{dispatch}/mailtable/{lr['index']}?next=pane",
                  data={"label": "LR No.\nDate", "value": lr["value"]})
    assert row(store, dispatch, "LR No./ Date")["key"] == "lr"


def test_an_unknown_courier_asks_to_be_named(store, dispatch):
    db.update_dispatch(store, dispatch, courier_name="")
    db.refresh(store, dispatch)
    holds = json.loads(db.get_dispatch(store, dispatch)["hold_reasons"])
    assert any("please select or enter the courier name" in h for h in holds)
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert 'placeholder="Please select or enter the courier name"' in page


def test_items_typed_into_the_mail_clear_the_no_items_hold(store, dispatch):
    with store:
        store.execute("DELETE FROM dispatch_items WHERE dispatch_id = ?", (dispatch,))
    db.refresh(store, dispatch)
    assert any("no items" in h for h in json.loads(db.get_dispatch(store, dispatch)["hold_reasons"]))
    i = index_of(store, dispatch, "Total Items")
    client().post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "1 No CLIFF BLACK"})
    assert not any("no items" in h for h in json.loads(db.get_dispatch(store, dispatch)["hold_reasons"]))





# --- the rows' names, and the LR row's two lines -------------------------------------

def test_the_rows_are_named_for_the_logistics_partner(store, dispatch):
    labels = [r["label"] for r in rows(store, dispatch)]
    assert "Logistics Partner" in labels and "Freight Charges (To Be Paid To Logistics Partner)" in labels
    assert "Courier" not in labels and "Freight Charges To Be Courier Partner" not in labels


def test_a_table_stored_under_the_old_names_is_shown_under_the_new(store, dispatch):
    old = json.loads(db.get_dispatch(store, dispatch)["mail_table"])      # freight applied, as saved
    for r in old:
        r["label"] = {"Logistics Partner": "Courier", "Freight Charges (To Be Paid To Logistics Partner)": "Freight Charges To Be Courier Partner"}.get(r["label"], r["label"])
    db.update_dispatch(store, dispatch, mail_table=json.dumps(old))
    body = mailer.build(store, dispatch)["body"]
    assert "Logistics Partner\nSM Express Logistics" in body and "\nCourier\n" not in body


def test_the_lr_row_is_the_number_then_the_date(store, dispatch):
    # In the customer's table: one row, the number over the date.
    assert dict(sent_table(store, dispatch))["LR No.<br>Date"] == "71703564\n26-08-2026"
    assert "LR No./ Date\n71703564\n26-08-2026" in mailer.build(store, dispatch)["body"]


def test_an_lr_typed_on_two_lines_is_read_as_number_and_date(store, dispatch):
    db.update_dispatch(store, dispatch, lr_number="")
    i = index_of(store, dispatch, "LR No./ Date")
    client().post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "71703999\n26-08-2026"})
    assert db.get_dispatch(store, dispatch)["lr_number"] == "71703999"
