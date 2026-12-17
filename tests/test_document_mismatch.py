"""16 Oct 2026: one PDF held LA ESPADA's tax invoice (FR 262703204) and, behind
it, the Delhivery waybill for another lorry — BI 262700317 to N.K. TRADERS.
The dispatch was built from the waybill's side, because at upload only the
waybill could be read and the invoice, read later, only filled blanks.

Now the tax invoice takes precedence for its own fields, the two documents are
compared, and a disagreement holds the mail behind a red banner until somebody
confirms them or replaces the LR copy."""

import io
import json

import pytest

import db
import invoice_parser as ip
import ocr_worker


def client():
    import app as webapp
    return webapp.app.test_client()


def _result(**over):
    result = {"notes": [], "waybill_filled": ["lr_number", "weight_kg", "box_count"],
              "invoice_no": "FR 262703204", "customer_name": "LAESPADA", "customer_name_source": "invoice"}
    result.update(over)
    return result


def test_another_lorrys_waybill_is_a_mismatch():
    result = _result()
    ip._check_documents_agree(result, {"invoice_no": "BI 262700317", "other_invoice_nos": [],
                                       "customer_name": "M/SN.K.TRADERS", "courier_name": "Delhivery"})
    assert result["document_mismatch"] == {"invoice": ["FR 262703204", "BI 262700317"],
                                           "customer": ["LAESPADA", "N.K.TRADERS"]}
    assert "do not match" in result["notes"][-1]


@pytest.mark.parametrize("waybill", [
    {"invoice_no": "FR262703204", "customer_name": "M/SLAESPADA"},                       # the same, run together
    {"invoice_no": "262703204", "customer_name": "LAESPADA,LAESPADA"},                   # series letters dropped
    {"invoice_no": "BI 262700288", "other_invoice_nos": ["FR 262703204"],                # a waybill for two invoices
     "customer_name": "LAESPADA"},
    {"invoice_no": "", "customer_name": ""},                                             # nothing to compare
])
def test_agreeing_documents_say_nothing(waybill):
    result = _result()
    ip._check_documents_agree(result, {**waybill, "courier_name": "Delhivery"})
    assert "document_mismatch" not in result and result["notes"] == []


def test_fields_the_waybill_itself_supplied_are_not_compared_with_it():
    result = _result(waybill_filled=["invoice_no", "customer_name"], customer_name_source="waybill")
    ip._check_documents_agree(result, {"invoice_no": "BI 262700317", "customer_name": "M/SN.K.TRADERS",
                                       "courier_name": "Delhivery"})
    assert "document_mismatch" not in result


@pytest.mark.parametrize("courier", ["SM Express Logistics", "Blue Dart", "PK Travels", ""])
def test_only_a_delhivery_waybill_is_compared(courier):
    """As the office asked: other couriers' slips are filled in by hand."""
    result = _result()
    ip._check_documents_agree(result, {"invoice_no": "BI 262700317", "customer_name": "N.K.TRADERS",
                                       "invoice_ref": "262700317", "courier_name": courier})
    assert "document_mismatch" not in result and result["notes"] == []


@pytest.mark.parametrize("a, b, same", [
    ("e:M/S NEWINDIA ELECTRIC-CITY", "NEWINDIAELECTRIC-CITY", True),
    ("M/S.MVPATEL&CO", "M/S M V PATEL and CO", True),
    ("LAESPADA", "M/SN.K.TRADERS", False),
    ("ZANETAWINDOWS LLP", "ZANETAWINDOWSLLP", True),
    # 17 Oct 2026: a person, with a title on the invoice and a short name first
    # on the waybill.
    ("MR ShubhamWakchaure", "Shubham,ShubhamWakchaure", True),
    ("MR ShubhamWakchaure", "Shubham", True),
    ("Wakchaure Shubham", "Shubham Wakchaure", True),
    ("Dr. Ravi Kumar", "Ravi Kumar", True),
    ("SMARTESSENCIAL INDIA PVT LTD", "SMARTESSENCIALINDIAPRIVATELIMITED", True),
    ("MRF TYRES", "MR F TYRES", True),                   # MRF is a name, not Mr F
    ("ARIHANT COMMERCIAL", "ZANETA WINDOWS LLP", False),
])
def test_customer_names(a, b, same):
    assert ip._same_customer_name(a, b) is same


def _delhivery(**waybill):
    return {"courier_name": "Delhivery", "other_invoice_nos": [], **waybill}


def test_a_waybill_naming_this_invoice_belongs_to_it_however_it_spells_the_customer():
    """SHUBHAM WAKCHAURE, 17 Oct 2026: the right waybill was held for the name."""
    result = _result(invoice_no="FR262703249", customer_name="MR ShubhamWakchaure")
    ip._check_documents_agree(result, _delhivery(invoice_no="FR 262703249", customer_name="Shubham",
                                                 recipient_names="Shubham,ShubhamWakchaure"))
    assert "document_mismatch" not in result and result["notes"] == []
    # Even a name that reads nothing alike: the invoice number decides.
    result = _result(invoice_no="FR262703249", customer_name="SOMEBODY ELSE ENTERPRISES")
    ip._check_documents_agree(result, _delhivery(invoice_no="FR262703249", customer_name="Shubham"))
    assert "document_mismatch" not in result


def test_without_an_invoice_number_on_the_waybill_the_name_decides():
    result = _result()
    ip._check_documents_agree(result, _delhivery(invoice_no="", customer_name="N.K.TRADERS"))
    assert result["document_mismatch"] == {"customer": ["LAESPADA", "N.K.TRADERS"]}
    agreeing = _result()
    ip._check_documents_agree(agreeing, _delhivery(invoice_no="", customer_name="M/SLAESPADA"))
    assert "document_mismatch" not in agreeing


def test_a_held_name_only_mismatch_is_released_on_upgrade(store, blank_file):
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, status, invoice_pdf_path, doc_mismatch) VALUES "
                      "('FR 262703249', 'draft', ?, ?)",
                      (blank_file("s.pdf"), json.dumps({"customer": ["MR ShubhamWakchaure", "Shubham"]})))
        store.execute("INSERT INTO dispatches (invoice_no, status, invoice_pdf_path, doc_mismatch) VALUES "
                      "('FR 262703204', 'draft', ?, ?)",
                      (blank_file("l.pdf"), json.dumps({"invoice": ["FR 262703204", "BI 262700317"],
                                                        "customer": ["LAESPADA", "N.K.TRADERS"]})))
        store.execute("DELETE FROM settings WHERE key = 'mismatch_names_rechecked'")
    db._recheck_name_mismatches(store)
    kept = {r["invoice_no"]: r["doc_mismatch"] for r in store.execute("SELECT invoice_no, doc_mismatch FROM dispatches")}
    assert kept["FR 262703249"] == ""                                  # released
    assert "BI 262700317" in kept["FR 262703204"]                     # another lorry's waybill stays held


# --- the sample, uploaded as the office does it ---------------------------------------

@pytest.fixture
def uploaded(store, sample, monkeypatch):
    import app as webapp
    monkeypatch.setattr(webapp.ocr_worker, "enqueue", lambda dispatch_id: None)
    with open(sample("oct16_mismatch.pdf"), "rb") as handle:
        client().post("/upload", data={"invoices": (handle, "SAMPLE CHECH.pdf")},
                      content_type="multipart/form-data")
    did = store.execute("SELECT id FROM dispatches").fetchone()[0]
    before = db.get_dispatch(store, did)
    assert (before["invoice_no"], before["customer_name"]) == ("BI 262700317", "N.K.TRADERS")   # the waybill's
    db.apply_ocr(store, did, ocr_worker._parse(before["invoice_pdf_path"]))
    return did


def test_the_tax_invoice_takes_precedence(store, uploaded):
    d = db.get_dispatch(store, uploaded)
    assert d["invoice_no"] == "FR 262703204"
    assert d["customer_name"] == "LAESPADA" and d["invoice_total"] == "13995.00"
    assert (d["lr_number"], d["box_count"], d["weight_kg"]) == ("321345024", 3, "15.06")   # still the slip's
    names = [r["name"] for r in store.execute("SELECT name FROM customers")]
    assert len(names) == 1 and "TRADERS" not in names[0].upper()       # the waybill's stub is gone


def test_it_is_held_behind_a_banner(store, uploaded):
    d = db.get_dispatch(store, uploaded)
    holds = json.loads(d["hold_reasons"])
    assert holds[0] == db.DOC_MISMATCH_HOLD and d["status"] == "draft"
    pane = client().get(f"/dispatch/{uploaded}/pane").get_data(as_text=True)
    assert "⚠️ Document Mismatch Warning:" in pane
    assert "(<b>FR 262703204</b> - LAESPADA)" in pane and "(<b>BI 262700317</b> - N.K.TRADERS)" in pane
    assert pane.count("⚠️ Unverified LR") >= 6                          # LR, cartons, weight — form and readout
    assert '<span class="tag mismatch">MISMATCH DETECTED</span>' in pane
    assert '<span class="tag mismatch">MISMATCH</span>' in client().get("/").get_data(as_text=True)
    reply = client().post("/outlook/handoff", data={"id": [str(uploaded)]}).get_json()
    assert reply["ok"] is False                                           # Open in Outlook refuses it


def test_confirming_releases_it(store, uploaded):
    client().post(f"/dispatch/{uploaded}/documents-ok?next=pane")
    d = db.get_dispatch(store, uploaded)
    assert db.DOC_MISMATCH_HOLD not in json.loads(d["hold_reasons"])
    pane = client().get(f"/dispatch/{uploaded}/pane").get_data(as_text=True)
    assert "Document Mismatch Warning" not in pane and "Unverified LR" not in pane


def test_replacing_the_lr_copy_releases_it(store, uploaded):
    client().post(f"/dispatch/{uploaded}/attach?kind=lr",
                  data={"file": (io.BytesIO(b"%PDF-1.4\n" + b"y" * 2048), "right LR.pdf")},
                  content_type="multipart/form-data")
    d = db.get_dispatch(store, uploaded)
    assert d["doc_mismatch"] == "" and db.DOC_MISMATCH_HOLD not in json.loads(d["hold_reasons"])


def test_reading_it_again_keeps_a_confirmation_of_the_same_mismatch(store, uploaded):
    client().post(f"/dispatch/{uploaded}/documents-ok?next=pane")
    d = db.get_dispatch(store, uploaded)
    db.apply_ocr(store, uploaded, ocr_worker._parse(d["invoice_pdf_path"]))
    assert db.get_dispatch(store, uploaded)["doc_mismatch_ok"] == 1


def test_a_typed_invoice_number_survives_a_re_read(store, sample, monkeypatch):
    import app as webapp
    monkeypatch.setattr(webapp.ocr_worker, "enqueue", lambda dispatch_id: None)
    with open(sample("oct16_mismatch.pdf"), "rb") as handle:
        client().post("/upload", data={"invoices": (handle, "SAMPLE CHECH.pdf")},
                      content_type="multipart/form-data")
    did = store.execute("SELECT id FROM dispatches").fetchone()[0]
    # Typed before the scan was read: a person's, not the waybill's.
    client().post(f"/dispatch/{did}/edit?next=pane", data={"invoice_no": "FR 262703299"})
    assert "invoice_no" not in json.loads(db.get_dispatch(store, did)["waybill_fields"])
    db.apply_ocr(store, did, ocr_worker._parse(db.get_dispatch(store, did)["invoice_pdf_path"]))
    assert db.get_dispatch(store, did)["invoice_no"] == "FR 262703299"
