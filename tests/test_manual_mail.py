"""A mail written on the queue by hand, with no invoice behind it."""

import io
import json

import db
import mailer


def client():
    import app as webapp
    return webapp.app.test_client()


def create(store):
    response = client().post("/dispatch/new")
    assert response.status_code == 302
    return store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]


def holds(store, did):
    return json.loads(db.get_dispatch(store, did)["hold_reasons"])


def test_create_new_mail_opens_a_blank_one(store):
    response = client().post("/dispatch/new")
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    assert f"open={did}" in response.headers["Location"]
    d = db.get_dispatch(store, did)
    assert d["manual"] == 1 and d["status"] == "draft" and d["dispatch_date"]
    labels = [r["label"] for r in json.loads(d["mail_table"])]
    assert labels == ["Total Items", "Total Cartons", "Logistics Partner", "LR No./ Date",
                      "Freight Charges (To Be Paid To Logistics Partner)"]
    assert holds(store, did) == ["add at least one To address"]        # nothing about an invoice


def test_the_queue_has_the_button(store):
    page = client().get("/").get_data(as_text=True)
    assert "Create New Mail" in page and 'action="/dispatch/new"' in page


def test_a_customer_from_the_master_fills_the_addresses(store):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email, cc_emails) "
                      "VALUES ('BAGYAS ENTERPRISES', 'bagyasenterprises', 'a@x.com', 'c@x.com')")
    did = create(store)
    client().post(f"/dispatch/{did}/manual?next=pane", data={"customer_name": "bagyas enterprises"})
    d = db.get_dispatch(store, did)
    assert d["customer_id"] and d["customer_name"] == "BAGYAS ENTERPRISES"
    mail = mailer.build(store, did)
    assert mail["problem"] is None and mail["to"] == ["a@x.com"] and mail["cc"] == ["ops@example.com", "c@x.com"]
    assert mail["body"].startswith("Dear Sir / Madam,")


def test_a_new_name_stays_on_the_mail_and_off_the_master(store):
    did = create(store)
    client().post(f"/dispatch/{did}/manual?next=pane", data={"customer_name": "Walk-in Buyer", "invoice_no": "ORD 77"})
    client().post(f"/dispatch/{did}/recipients?next=pane", data={"to": "buyer@x.com", "cc": "", "bcc": ""})
    assert store.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0
    mail = mailer.build(store, did)
    assert mail["problem"] is None and mail["to"] == ["buyer@x.com"]
    assert db.get_dispatch(store, did)["invoice_no"] == "ORD 77"


def test_the_table_is_typed_rows_added_and_removed(store):
    did = create(store)
    client().post(f"/dispatch/{did}/recipients?next=pane", data={"to": "buyer@x.com", "cc": "", "bcc": ""})
    c = client()
    c.post(f"/dispatch/{did}/mailtable/0?next=pane", data={"value": "4 Nos Fans"})
    c.post(f"/dispatch/{did}/mailtable/4?next=pane", data={"value": "Rs. 900/-"})      # freight: typed here
    c.post(f"/dispatch/{did}/mailtable/add?next=pane")
    rows = json.loads(db.get_dispatch(store, did)["mail_table"])
    c.post(f"/dispatch/{did}/mailtable/{len(rows) - 1}?next=pane", data={"label": "Remarks", "value": "Handle with care"})
    c.post(f"/dispatch/{did}/mailtable/1/delete?next=pane")                            # no Total Cartons
    body = mailer.build(store, did)["body"]
    assert "Total Items\n4 Nos Fans" in body and "₹ 900/-" in body
    assert "Remarks\nHandle with care" in body and "Total Cartons" not in body


def test_files_are_attached_and_can_be_taken_off(store):
    did = create(store)
    client().post(f"/dispatch/{did}/recipients?next=pane", data={"to": "buyer@x.com", "cc": "", "bcc": ""})
    client().post(f"/dispatch/{did}/files?next=pane", content_type="multipart/form-data", data={
        "files": [(io.BytesIO(b"%PDF-1.4 test"), "Waybill 12.pdf"), (io.BytesIO(b"\x89PNG"), "photo.png"),
                  (io.BytesIO(b"x"), "notes.docx")]})
    names = [a["name"] for a in mailer.build(store, did)["attachments"]]
    assert names == ["Waybill 12.pdf", "photo.png", "notes.docx"]        # any sort of file
    fid = db.dispatch_files(store, did)[0]["id"]
    assert client().get(f"/dispatch/{did}/files/{fid}").status_code == 200
    client().post(f"/dispatch/{did}/files/{fid}/delete?next=pane")
    assert [a["name"] for a in mailer.build(store, did)["attachments"]] == ["photo.png", "notes.docx"]


def test_the_pane_shows_the_manual_card_not_the_scan(store):
    did = create(store)
    page = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    assert "Manual mail" in page and 'name="customer_name"' in page and 'name="files"' in page
    assert "Read from the documents" not in page and "Re-read" not in page and "Edit details" not in page
    assert "+ Add table row" in page and 'id="bcc-input-' in page


def test_a_manual_mail_is_removed_with_its_files(store):
    did = create(store)
    client().post(f"/dispatch/{did}/files?next=pane", content_type="multipart/form-data",
                  data={"files": [(io.BytesIO(b"%PDF"), "a.pdf")]})
    db.delete_draft(store, did)
    assert store.execute("SELECT COUNT(*) FROM dispatch_files").fetchone()[0] == 0
