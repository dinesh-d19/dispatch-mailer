"""An attachment goes out under the name it was uploaded with (1 Oct 2026):
"LP262700381 - EXIM SEATINGS.pdf", not "Invoice LP 262700381.pdf"."""

import io
import os

import db
import mailer


def client():
    import app as webapp
    return webapp.app.test_client()


def upload(path, name):
    with open(path, "rb") as handle:
        client().post("/upload", data={"invoices": (io.BytesIO(handle.read()), name)},
                      content_type="multipart/form-data")


def test_the_invoice_keeps_its_uploaded_name(store, sample):
    upload(sample("acme-exports_bi_series.pdf"), "LP262700381 - EXIM SEATINGS.pdf")
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    d = db.get_dispatch(store, did)
    assert d["invoice_pdf_name"] == "LP262700381 - EXIM SEATINGS.pdf"
    assert os.path.basename(d["invoice_pdf_path"]).startswith("invoice-")     # stored under our own name
    names = [a["name"] for a in mailer.all_attachments(store, d)]
    assert names[0] == "LP262700381 - EXIM SEATINGS.pdf"


def test_a_replaced_lr_copy_and_scan_keep_theirs(store, blank_file):
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, invoice_date, customer_name, status, "
                      "lr_number, invoice_pdf_path, invoice_pdf_name) VALUES "
                      "('LP 262700381', '2026-08-24', 'EXIM SEATINGS', 'draft', '71704144', ?, "
                      "'LP262700381 - EXIM SEATINGS.pdf')", (blank_file("i.pdf"),))
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    for kind, name in (("lr", "SM waybill 71704144.pdf"), ("scan", "signed copy.PDF")):
        client().post(f"/dispatch/{did}/attach?kind={kind}",
                      data={"file": (io.BytesIO(b"%PDF-1.4\n" + b"y" * 2048), name)},
                      content_type="multipart/form-data")
    names = [a["name"] for a in mailer.all_attachments(store, db.get_dispatch(store, did))]
    assert names == ["signed copy.PDF", "SM waybill 71704144.pdf"]


def test_a_file_from_before_has_the_made_up_name(store, blank_file):
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, invoice_date, customer_name, status, "
                      "invoice_pdf_path) VALUES ('LP 262700381', '2026-08-24', 'X', 'draft', ?)",
                      (blank_file("i.pdf"),))
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    names = [a["name"] for a in mailer.all_attachments(store, db.get_dispatch(store, did))]
    assert names == ["Invoice LP 262700381.pdf"]


def test_an_uploaded_name_is_made_safe():
    assert db.upload_name("C:\\Users\\office\\LP262700381 - EXIM SEATINGS.pdf") == "LP262700381 - EXIM SEATINGS.pdf"
    assert db.upload_name('a"b\r\nc.pdf') == "abc.pdf"
    long = db.upload_name("x" * 300 + ".pdf")
    assert len(long) == 150 and long.endswith(".pdf")
