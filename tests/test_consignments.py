"""5 Oct 2026: two invoices of one consignment become one mail; the invoice
number read beside its label (or taken from the file name); "M/S" off customer
names; no year like 2632; first-in-first-out list; Open in Outlook unlocking as
soon as the mail can go; and no "the name reads right" button.

The end-to-end tests read the office's own five scans of 5 Oct 2026 — kept out
of git like every sample (tests/sample_invoices/README.md) and skipped without
them."""

import json

import pytest

import db
import fmt
import invoice_parser
import mailer
import ocr_worker
import waybill_parser


def client():
    import app as webapp
    return webapp.app.test_client()


# --- the invoice number --------------------------------------------------------------

@pytest.mark.parametrize("text, number", [
    # Arihant: OCR put the number on the IRN line above an empty label.
    ("IRN:c06fd2ae492f FR 262703034\nInvoice No:\nInvoice Date: 03-10-2026", "FR 262703034"),
    # LA ESPADA: the number on the line below the label.
    ("IRN:485a26d9 Invoice No:\nFR 262703033\nInvoiceDate: 03-10-2026", "FR 262703033"),
    # Beside the label, as on every text PDF: taken exactly as written.
    ("InvoiceNo: BI 262700287\nAck.No: 112632785368897", "BI 262700287"),
    ("Invoice No: LP262700381\n", "LP262700381"),
])
def test_the_number_is_found_beside_its_label(text, number):
    result = {"notes": []}
    invoice_parser._parse_invoice_no(text, result)
    assert result["invoice_no"] == number and result["notes"] == []


def test_a_date_is_never_taken_for_the_number():
    result = {"notes": []}
    invoice_parser._parse_invoice_no("Invoice No:\nInvoice Date: 03-10-2026\nAck.No: 112632785143252", result)
    assert "invoice_no" not in result and result["notes"] == ["could not find invoice number"]


@pytest.mark.parametrize("read, name, kept", [
    ("Invoice Date: 03-10-2026", "FR262703034 - ARIHANT.pdf", "FR 262703034"),
    ("", "BI262700288 - LA ESPADA.pdf", "BI 262700288"),
    ("262703033", "FR262703033 - LA ESPADA.pdf", "FR 262703033"),       # series letters lost
    ("FR 262703033", "FR262703033 - LA ESPADA.pdf", "FR 262703033"),
    ("BI 262700287", "scan.pdf", "BI 262700287"),
    ("FR 262703099", "FR262703033 - LA ESPADA.pdf", "FR 262703099"),    # what was read wins
])
def test_the_file_name_fills_in_a_number_that_was_not_read(read, name, kept):
    assert db.prefer_named_invoice_no(read, name)[0] == kept


def test_a_number_is_a_duplicate_however_it_is_spaced_or_joined(store):
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, extra_invoice_nos, status) "
                      "VALUES ('BI 262700288', 'FR 262703033', 'draft')")
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    assert db.invoice_taken(store, "BI262700288") == did
    assert db.invoice_taken(store, "FR 262703033") == did
    assert db.invoice_taken(store, "FR 262703033", not_id=did) is None
    assert db.invoice_taken(store, "FR 262703034") is None


# --- M/S off the name ----------------------------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    ("e:M/S NEWINDIA ELECTRIC-CITY", "NEWINDIA ELECTRIC-CITY"),
    (":M/SLAESPADA", "LAESPADA"),
    ("MIS LA ESPADA", "LA ESPADA"),
    ("M/s Katson Agency", "Katson Agency"),
    ("MISHRA TRADERS", "MISHRA TRADERS"),            # a name, not an honorific
])
def test_the_honorific_is_not_the_name(raw, clean):
    assert invoice_parser._clean_name(raw) == clean
    assert db._strip_prefix(raw.lstrip(":")) == clean


def test_both_readings_are_one_customer(store):
    first = db.ensure_customer(store, "e:M/S NEWINDIA ELECTRIC-CITY")
    second = db.ensure_customer(store, "NEWINDIAELECTRIC-CITY")
    assert first["id"] == second["id"]
    assert "M/S" not in first["name"]


# --- no year like 2632 ---------------------------------------------------------------

def test_the_docket_year_stops_at_two_digits():
    squashed = "DELHIUErYCreatedDate:03/10/26PickupDate:04/10/26320639054"
    assert waybill_parser.FIELD_RES["dispatch_date"].search(squashed).group(1) == "04/10/26"
    assert waybill_parser.FIELD_RES["dispatch_date"].search("PickupDate:04/10/2026320639054").group(1) == "04/10/2026"


def test_an_impossible_year_takes_the_invoices():
    result = {"notes": []}
    assert invoice_parser._reconcile_docket_date("04/10/2632", "03-10-2026", result) == "04/10/26"
    assert "taking the invoice's year: 04/10/2026" in result["notes"][0]


@pytest.mark.parametrize("written", ["04/10/2632", "04-10-2630", "2632-10-04", "01/01/2019"])
def test_no_date_outside_2020_to_next_year(written):
    assert fmt.date_in(written) == ""
    assert invoice_parser._as_date(written) is None


def test_ordinary_dates_still_read():
    assert fmt.date_in("03-10-2026") == "2026-10-03" and fmt.date_in("04/10/26") == "2026-10-04"


# --- a consignment waybill does not speak for one invoice ----------------------------

def test_a_waybill_for_two_invoices_fills_neither_number_nor_total():
    result = {"notes": [], "waybill_filled": [], "invoice_no": "", "invoice_total": "",
              "lr_number": "", "weight_kg": "", "box_count": "", "customer_name": "",
              "invoice_date": "03-10-2026"}
    waybill = {"invoice_no": "262703033", "other_invoice_nos": ["FR 262703033", "BI 262700288"],
               "invoice_total": "212400.01", "lr_number": "320639054", "courier_name": "Delhivery",
               "dispatch_date": "04/10/26"}
    invoice_parser._apply_waybill(result, waybill)
    assert result["invoice_no"] == "" and result["invoice_total"] == ""
    assert result["lr_number"] == "320639054"


# --- one consignment, one mail -------------------------------------------------------

def _dispatch(store, blank_file, invoice_no, lr, customer="LA ESPADA", total="100.00",
              items=(("CLIFF BLACK", 2),), status="draft", name=None, **extra):
    with store:
        store.execute("INSERT OR IGNORE INTO customers (name, match_key, email) VALUES (?, ?, 'c@x.com')",
                      (customer, customer.replace(" ", "").lower()))
        cid = store.execute("SELECT id FROM customers WHERE name = ?", (customer,)).fetchone()[0]
        columns = {"invoice_no": invoice_no, "lr_number": lr, "customer_id": cid, "customer_name": customer,
                   "status": status, "invoice_total": total, "courier_name": "Delhivery",
                   "invoice_date": "2026-10-03", "invoice_pdf_path": blank_file(f"{invoice_no}.pdf"),
                   "invoice_pdf_name": name or f"{invoice_no.replace(' ', '')} - {customer}.pdf", **extra}
        store.execute(f"INSERT INTO dispatches ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                      list(columns.values()))
        did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
        for n, (item, qty) in enumerate(items, 1):
            store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, "
                          "category_source) VALUES (?, ?, ?, ?, 'fan', 'hsn')", (did, n, item, qty))
    return did


def test_two_invoices_on_one_lr_become_one_mail(store, blank_file):
    first = _dispatch(store, blank_file, "BI 262700288", "320639054", total="25990.00",
                      parse_notes="this consignment covers more than one invoice (262703033, FR 262703033, BI 262700288) — check which of them this mail is for")
    second = _dispatch(store, blank_file, "FR 262703033", "320639054", total="186410.01",
                       items=(("RACE (DC) MATTE WHITE", 9), ("CLASSIC", 1)))
    assert db.merge_consignment(store, second) == first
    assert db.get_dispatch(store, second) is None
    d = db.get_dispatch(store, first)
    assert d["invoice_no"] == "BI 262700288" and d["extra_invoice_nos"] == "FR 262703033"
    assert d["invoice_total"] == "212400.01"                       # the waybill's TOTAL INVOICE VALUE
    assert [(i["item_name"], i["quantity"]) for i in db.get_items(store, first)] == \
        [("CLIFF BLACK", 2), ("RACE (DC) MATTE WHITE", 9), ("CLASSIC", 1)]
    assert "covers more than one invoice" not in d["parse_notes"]
    assert "FR 262703033 is the same consignment (LR 320639054)" in d["parse_notes"]
    names = [a["name"] for a in mailer.all_attachments(store, d)]
    assert names == ["BI262700288 - LA ESPADA.pdf", "FR262703033 - LA ESPADA.pdf"]   # both invoices go


def test_the_older_one_keeps_the_mail_whichever_is_read_last(store, blank_file):
    first = _dispatch(store, blank_file, "BI 262700287", "71704081", customer="NEW INDIA")
    second = _dispatch(store, blank_file, "FR 262703031", "71704081", customer="NEW INDIA")
    assert db.merge_consignment(store, first) == first
    assert db.get_dispatch(store, second) is None


@pytest.mark.parametrize("change", [
    {"customer": "SOMEBODY ELSE"},                 # same LR read off another customer's slip: not joined
    {"status": "sent"},
    {"manual": 1},
    {"ocr_state": "pending"},
])
def test_not_joined(store, blank_file, change):
    first = _dispatch(store, blank_file, "BI 262700288", "320639054")
    customer = change.pop("customer", "LA ESPADA")
    second = _dispatch(store, blank_file, "FR 262703033", "320639054", customer=customer, **change)
    assert db.merge_consignment(store, second) == second
    assert db.get_dispatch(store, first) is not None and db.get_dispatch(store, second) is not None


def test_a_mail_already_on_the_log_is_never_joined(store, blank_file):
    first = _dispatch(store, blank_file, "BI 262700288", "320639054")
    second = _dispatch(store, blank_file, "FR 262703033", "320639054")
    db.log_mail(store, first, "BI 262700288", "c@x.com", "", "s", "b", "", "failed")
    assert db.merge_consignment(store, second) == second


def test_the_list_and_the_pane_show_both_numbers(store, blank_file):
    first = _dispatch(store, blank_file, "BI 262700288", "320639054")
    db.merge_consignment(store, _dispatch(store, blank_file, "FR 262703033", "320639054"))
    page = client().get(f"/?open={first}").get_data(as_text=True)
    assert "BI 262700288 + FR 262703033" in page
    pane = client().get(f"/dispatch/{first}/pane").get_data(as_text=True)
    assert '<span class="dpane-joined" title="The same consignment: one mail for both invoices">+ FR 262703033</span>' in pane
    assert "FR262703033" in client().get("/?q=262703033").get_data(as_text=True).replace(" ", "")


def test_a_joined_dispatch_tells_the_page(store, blank_file):
    first = _dispatch(store, blank_file, "BI 262700288", "320639054")
    second = _dispatch(store, blank_file, "FR 262703033", "320639054")
    db.merge_consignment(store, second)
    gone = client().get(f"/dispatch/{second}/item")
    assert gone.get_data(as_text=True) == "" and gone.headers["HX-Trigger"] == "queue-changed"
    pane = client().get(f"/dispatch/{second}/pane", headers={"HX-Request": "true"})
    assert pane.status_code == 200 and 'id="detail-pane"' in pane.get_data(as_text=True)
    assert "joined to the other invoice" in pane.get_data(as_text=True)
    read = client().get(f"/dispatch/{first}/item")
    assert read.headers["HX-Trigger"] == f"dispatch-read-{first}, queue-changed"


# --- first in, first out -------------------------------------------------------------

def test_the_list_is_first_in_first_out_with_scans_being_read_last(store, blank_file):
    a = _dispatch(store, blank_file, "FR 262700001", "11111111", customer="A")
    b = _dispatch(store, blank_file, "FR 262700002", "22222222", customer="B", ocr_state="pending")
    c = _dispatch(store, blank_file, "FR 262700003", "33333333", customer="C")
    assert [r["id"] for r in db.queue(store, "open")] == [a, c, b]


# --- Open in Outlook, and no second click for the name -------------------------------

def test_saving_the_details_is_reading_the_name(store, blank_file):
    did = _dispatch(store, blank_file, "FR 262703034", "30384813", customer="Arihant Commercial")
    with store:
        store.execute("UPDATE customers SET name_unchecked = 1")
    pane = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    assert "The name reads right" not in pane
    client().post(f"/dispatch/{did}/edit?next=pane", data={"customer_name": "Arihant Commercial",
                                                          "customer_email": "c@x.com"})
    assert store.execute("SELECT name_unchecked FROM customers").fetchone()[0] == 0


def test_an_address_typed_in_redraws_the_open_in_outlook_button(store, blank_file):
    did = _dispatch(store, blank_file, "FR 262703034", "30384813", customer="Arihant Commercial")
    pane = client().get(f"/dispatch/{did}/pane").get_data(as_text=True)
    assert 'hx-select-oob="#recips-state,#gaps-slot,#pane-top,#readout-slot,#draft-acts"' in pane
    assert '<div class="draft-acts" id="draft-acts">' in pane


def test_a_save_on_the_pane_updates_the_tab_counts(store, blank_file):
    did = _dispatch(store, blank_file, "FR 262703034", "30384813", customer="Arihant Commercial")
    saved = client().post(f"/dispatch/{did}/recipients?next=pane", data={"to": "c@x.com", "cc": "", "bcc": ""})
    assert saved.headers["HX-Trigger"] == "queue-counts"
    assert "HX-Trigger" not in client().get(f"/dispatch/{did}/pane").headers
    page = client().get(f"/?open={did}").get_data(as_text=True)
    assert '<nav id="queue-tabs" class="ftabs-links qtabs"' in page and 'id="list-head"' in page


def test_the_footer_acts_on_the_open_dispatch_when_nothing_is_ticked(store, blank_file):
    did = _dispatch(store, blank_file, "FR 262703034", "30384813", customer="Arihant Commercial")
    page = client().get(f"/?open={did}").get_data(as_text=True)
    assert 'onclick="outlookOpen(queueTargets(), this)"' in page


# --- the office's own scans of 5 Oct 2026 --------------------------------------------

FILES = {
    "oct5_bi_laespada.pdf": "BI262700288 - LA ESPADA.pdf",
    "oct5_fr_laespada.pdf": "FR262703033 - LA ESPADA.pdf",
    "oct5_bi_newindia.pdf": "BI262700287 - NEW INDIA.pdf",
    "oct5_fr_newindia.pdf": "FR262703031- NEW INDIA.pdf",
    "oct5_fr_arihant.pdf": "FR262703034 - ARIHANT.pdf",
}


def _read(sample, name):
    return ocr_worker._parse(sample(name))


@pytest.mark.parametrize("name, number, customer", [
    ("oct5_bi_laespada.pdf", "BI 262700288", "LAESPADA"),
    ("oct5_fr_laespada.pdf", "FR 262703033", "LAESPADA"),
    ("oct5_bi_newindia.pdf", "BI 262700287", "NEWINDIAELECTRIC-CITY"),
    ("oct5_fr_newindia.pdf", "FR 262703031", "NEWINDIA ELECTRIC-CITY"),
    ("oct5_fr_arihant.pdf", "FR 262703034", "ArihantCommercial"),
])
def test_each_scan_reads_its_own_number_and_a_clean_name(sample, name, number, customer):
    parsed = _read(sample, name)
    assert parsed["invoice_no"] == number
    assert parsed["customer_name"] == customer
    assert parsed["invoice_date"] == "03-10-2026"


def test_the_delhivery_docket_date_is_2026(sample):
    parsed = _read(sample, "oct5_fr_laespada.pdf")
    assert parsed["dispatch_date_from_waybill"] == "04/10/26"
    assert not any("2632" in n for n in parsed["notes"])


def test_the_askew_scan_keeps_its_quantities(sample):
    items = _read(sample, "oct5_fr_newindia.pdf")["items"]
    assert [(i["item_name"], i["quantity"]) for i in items] == [
        ("ATOMWALLMOUNT", "3"), ("MAGNUMMATTEWHITE", "3"), ("RITZ52MATTEWHITE", "3"), ("PHOENIX52WALNUT", "3")]


def test_uploading_all_five_gives_three_mails(store, sample, monkeypatch):
    """Upload, then each scan read in turn, as the worker does it."""
    import app as webapp
    monkeypatch.setattr(webapp.ocr_worker, "enqueue", lambda dispatch_id: None)
    browser = client()
    for name, original in FILES.items():
        with open(sample(name), "rb") as handle:
            browser.post("/upload", data={"invoices": (handle, original)}, content_type="multipart/form-data")
    assert store.execute("SELECT COUNT(*) FROM dispatches").fetchone()[0] == 5   # none refused
    for (did,) in store.execute("SELECT id FROM dispatches ORDER BY id").fetchall():
        dispatch = db.get_dispatch(store, did)
        if dispatch is not None:
            db.apply_ocr(store, did, ocr_worker._parse(dispatch["invoice_pdf_path"]))
    rows = {r["invoice_no"]: r for r in store.execute("SELECT * FROM dispatches")}
    assert set(rows) == {"BI 262700288", "BI 262700287", "FR 262703034"}
    assert rows["BI 262700288"]["extra_invoice_nos"] == "FR 262703033"
    assert rows["BI 262700288"]["invoice_total"] == "212400.01"
    assert rows["BI 262700288"]["dispatch_date"] == "2026-10-04"
    assert rows["BI 262700287"]["extra_invoice_nos"] == "FR 262703031"
    assert rows["BI 262700287"]["invoice_total"] == "211430.03"
    # Cartons: LA ESPADA's waybill counts 20; NEW INDIA's slips count none, so
    # every item of both invoices is added up — 2 + 12, not the first's 2.
    assert (rows["BI 262700288"]["box_count"], rows["BI 262700288"]["box_count_estimated"]) == (20, 0)
    assert (rows["BI 262700287"]["box_count"], rows["BI 262700287"]["box_count_estimated"]) == (14, 1)
    items = [i["item_name"] for i in db.get_items(store, rows["BI 262700287"]["id"])]
    assert len(items) == 5                                    # DIANA and the four FR lines
    assert json.loads(rows["FR 262703034"]["hold_reasons"])  # still held for an address, as it should be


def test_the_joined_mail_carries_both_invoices_items(store, sample, monkeypatch):
    """LA ESPADA, 28 Oct 2026: FR and BI on one Delhivery lorry were joined, but
    the BI's scan read "Qty" as "Qly" and its DIANA and CLIFF BLACK never
    reached the mail."""
    import app as webapp
    monkeypatch.setattr(webapp.ocr_worker, "enqueue", lambda dispatch_id: None)
    browser = client()
    for name, original in (("oct28_bi_laespada.pdf", "BI262700352 - LA ESPADA.pdf"),
                           ("oct28_fr_laespada.pdf", "FR262703456 - LA ESPADA.pdf")):
        with open(sample(name), "rb") as handle:
            browser.post("/upload", data={"invoices": (handle, original)}, content_type="multipart/form-data")
    for (did,) in store.execute("SELECT id FROM dispatches ORDER BY id").fetchall():
        dispatch = db.get_dispatch(store, did)
        if dispatch is not None:
            db.apply_ocr(store, did, ocr_worker._parse(dispatch["invoice_pdf_path"]))
    (row,) = store.execute("SELECT * FROM dispatches").fetchall()
    assert (row["invoice_no"], row["extra_invoice_nos"]) == ("BI 262700352", "FR 262703456")
    assert row["invoice_total"] == "239410.03"
    names = [i["item_name"] for i in db.get_items(store, row["id"])]
    assert names[:2] == ["DIANA", "CLIFF BLACK"] and len(names) == 12
    import mailtext
    values = mailtext.values_for(db.get_dispatch(store, row["id"]), db.get_items(store, row["id"]), None)
    assert values["item_lines"] == "18 Nos Fans"              # the BI's 3 + 1 with the FR's 14


# --- cartons: the quantities added up, never the lines (5 Oct 2026) ------------------

def _estimate(items, box_count=""):
    import invoice_parser
    result = {"items": items, "box_count": box_count, "box_count_estimated": False, "notes": []}
    invoice_parser._estimate_box_count(result)
    return result


def test_the_guess_adds_up_quantities_not_lines():
    got = _estimate([{"quantity": "3", "hsn": "84145120"}, {"quantity": "3", "hsn": "84145120"},
                     {"quantity": "2", "hsn": "84149030"}])
    assert got["box_count"] == "8" and got["box_count_estimated"]


def test_a_line_whose_quantity_was_lost_counts_as_one_until_typed(store, blank_file):
    """ZANETA read by older code: HUDDLE 0, HUDDLE 0, CUDDLE 1, MAGNUM 2,
    SNUGGLE 1 — guessed as 4 cartons. Now at least 6, and 8 once typed."""
    assert _estimate([{"quantity": "0", "hsn": ""}, {"quantity": "", "hsn": ""},
                      {"quantity": "2", "hsn": "84145120"}])["box_count"] == "4"
    did = _guessed(store, blank_file, "MU 262700454", "71704088", [0, 0, 1, 2, 1], customer="ZANETA")
    assert db.get_dispatch(store, did)["box_count"] == 6
    held = json.loads(db.get_dispatch(store, did)["hold_reasons"])
    assert any("the quantity could not be read" in h for h in held)
    first, second = [i["id"] for i in db.get_items(store, did)][:2]
    client().post(f"/dispatch/{did}/item/{first}?next=pane", data={"quantity": "1", "item_name": "HUDDLE", "category": "fan"})
    client().post(f"/dispatch/{did}/item/{second}?next=pane", data={"quantity": "3", "item_name": "HUDDLE", "category": "fan"})
    assert db.get_dispatch(store, did)["box_count"] == 8


def test_the_guess_leaves_out_services():
    got = _estimate([{"quantity": "2", "hsn": "84145120"}, {"quantity": "1", "hsn": "998736"},
                     {"quantity": "1", "hsn": "34052000"}])
    assert got["box_count"] == "2"


@pytest.mark.parametrize("stated", ["0", "00"])
def test_a_count_of_nought_is_no_count(stated):
    got = _estimate([{"quantity": "4", "hsn": "84145120"}], box_count=stated)
    assert got["box_count"] == "4" and got["box_count_estimated"]


def test_a_courier_count_stands():
    got = _estimate([{"quantity": "4", "hsn": "84145120"}], box_count="2")
    assert got["box_count"] == "2" and not got["box_count_estimated"]


def test_a_docket_reading_nought_does_not_replace_the_guess():
    import invoice_parser
    result = {"notes": [], "waybill_filled": [], "invoice_no": "FR 262700001", "invoice_total": "1",
              "lr_number": "", "weight_kg": "", "box_count": "", "customer_name": "X",
              "invoice_date": "03-10-2026", "items": [{"quantity": "5", "hsn": "84145120"}]}
    invoice_parser._apply_waybill(result, {"courier_name": "SM Express Logistics", "box_count": "0",
                                           "lr_number": "71704085"})
    invoice_parser._estimate_box_count(result)
    assert result["box_count"] == "5" and result["box_count_estimated"]


def _guessed(store, blank_file, invoice_no, lr, quantities, customer="NEW INDIA"):
    did = _dispatch(store, blank_file, invoice_no, lr, customer=customer,
                    items=[(f"FAN {n}", q) for n, q in enumerate(quantities)])
    with store:
        store.execute("UPDATE dispatches SET box_count = ?, box_count_estimated = 1 WHERE id = ?",
                      (sum(quantities), did))
    db.refresh(store, did)
    return did


def test_a_guess_follows_the_items(store, blank_file):
    did = _guessed(store, blank_file, "FR 262700001", "11111111", [3, 3])
    assert db.get_dispatch(store, did)["box_count"] == 6
    item = db.get_items(store, did)[0]["id"]
    client().post(f"/dispatch/{did}/item/{item}?next=pane",
                  data={"quantity": "5", "item_name": "FAN 0", "category": "fan"})
    assert db.get_dispatch(store, did)["box_count"] == 8                 # a quantity corrected
    client().post(f"/dispatch/{did}/items/add?next=pane",
                  data={"quantity": "2", "item_name": "REMOTE CUDDLE", "category": "remote"})
    assert db.get_dispatch(store, did)["box_count"] == 10                # a line added
    client().post(f"/dispatch/{did}/items/add?next=pane",
                  data={"quantity": "1", "item_name": "INSTALLATION", "category": "service"})
    d = db.get_dispatch(store, did)
    assert d["box_count"] == 10 and d["box_count_estimated"]             # a service is not a carton


def test_a_typed_count_is_never_worked_out_again(store, blank_file):
    did = _guessed(store, blank_file, "FR 262700001", "11111111", [3, 3])
    client().post(f"/dispatch/{did}/edit?next=pane", data={"box_count": "4"})
    with store:
        store.execute("UPDATE dispatch_items SET quantity = 9")
    db.refresh(store, did)
    d = db.get_dispatch(store, did)
    assert d["box_count"] == 4 and not d["box_count_estimated"]


def test_joined_guesses_add_up_every_item(store, blank_file):
    """NEW INDIA: BI's 2 and FR's 12 are one lorry of 14, not the first invoice's 2."""
    first = _guessed(store, blank_file, "BI 262700287", "71704081", [2])
    second = _guessed(store, blank_file, "FR 262703031", "71704081", [3, 3, 3, 3])
    db.merge_consignment(store, second)
    d = db.get_dispatch(store, first)
    assert d["box_count"] == 14 and d["box_count_estimated"]


def test_a_courier_count_wins_over_a_guess_when_joined(store, blank_file):
    first = _guessed(store, blank_file, "BI 262700288", "320639054", [2], customer="LA ESPADA")
    second = _dispatch(store, blank_file, "FR 262703033", "320639054", items=(("RACE", 9),))
    with store:
        store.execute("UPDATE dispatches SET box_count = 20, box_count_estimated = 0 WHERE id = ?", (second,))
    db.merge_consignment(store, second)
    d = db.get_dispatch(store, first)
    assert d["box_count"] == 20 and not d["box_count_estimated"]


def test_the_note_says_the_new_guess(store, blank_file):
    did = _guessed(store, blank_file, "FR 262700001", "11111111", [3, 3])
    with store:
        store.execute("UPDATE dispatches SET parse_notes = ? WHERE id = ?",
                      ("no carton count on the courier's paperwork — 6 is the invoice's own quantities "
                       "added up, which is a guess at the cartons, not a count", did))
    client().post(f"/dispatch/{did}/items/add?next=pane", data={"quantity": "4", "item_name": "X", "category": "fan"})
    assert "— 10 is the invoice's own quantities added up" in db.get_dispatch(store, did)["parse_notes"]


def test_rows_from_before_are_recognised_as_guesses(store, blank_file):
    did = _dispatch(store, blank_file, "FR 262700009", "99999999", items=(("A", 2), ("B", 2)),
                    parse_notes="no carton count on the courier's paperwork — 2 is the invoice's own "
                                "quantities added up, which is a guess at the cartons, not a count")
    with store:
        store.execute("UPDATE dispatches SET box_count = 2, box_count_estimated = 0")
    assert db._was_estimated(db.get_dispatch(store, did))



# --- a joined mail's total: both invoices, never one alone (10 Oct 2026) -------------

def test_the_total_reads_with_a_small_l_for_the_i():
    import invoice_parser
    for line in ("AccountNo:911030067598401. Total lnvoice Amount(Inclusive ofalltaxes) Rs 26242.50",
                 "Total Invoice Amount（Inclusiveofalltaxes) Rs 181440.02",
                 "Total1nvoiceAmount(Inclusiveofalltaxes)Rs 100.00"):
        result = {"notes": []}
        invoice_parser._parse_invoice_total(line, result)
        assert result.get("invoice_total") in ("26242.50", "181440.02", "100.00"), line


def _pair(store, blank_file, first_total, second_total, lorry=""):
    first = _dispatch(store, blank_file, "FR 262703006", "320563925", customer="LI TECH", total=first_total,
                      consignment_total=lorry)
    second = _dispatch(store, blank_file, "BI 262700281", "320563925", customer="LI TECH", total=second_total,
                       consignment_total=lorry)
    db.merge_consignment(store, second)
    return db.get_dispatch(store, first)


def test_both_totals_are_added_and_checked_against_the_waybill(store, blank_file):
    d = _pair(store, blank_file, "23992.50", "26242.50", lorry="50235.0")
    assert d["invoice_total"] == "50235.00"
    assert "add up to" not in d["parse_notes"]


def test_a_sum_the_waybill_disagrees_with_is_pointed_out(store, blank_file):
    d = _pair(store, blank_file, "23992.50", "26000.00", lorry="50235.0")
    assert d["invoice_total"] == "49992.50"
    assert "add up to ₹49,992.50, but the courier's waybill says ₹50,235.00" in d["parse_notes"]


def test_a_total_not_read_takes_the_waybills_for_the_lorry(store, blank_file):
    d = _pair(store, blank_file, "23992.50", "", lorry="50235.0")
    assert d["invoice_total"] == "50235.00"                       # never the FR's 23992.50 alone
    assert "the total of BI 262700281 could not be read, so the courier's waybill total" in d["parse_notes"]


def test_with_no_waybill_total_it_is_left_to_be_typed(store, blank_file):
    d = _pair(store, blank_file, "23992.50", "")
    assert d["invoice_total"] == ""
    assert "invoice total could not be read — type it in" in json.loads(d["hold_reasons"])
    assert "type the total of FR 262703006 and BI 262700281 together" in d["parse_notes"]


def test_the_freight_calculator_starts_from_the_joined_total(store, blank_file):
    d = _pair(store, blank_file, "23992.50", "26242.50", lorry="50235.0")
    page = client().get(f"/freight/drawer?dispatch_id={d['id']}").get_data(as_text=True)
    assert 'value="50235.00"' in page


def test_uploading_li_tech_gives_one_mail_with_both_totals(store, sample, monkeypatch):
    import app as webapp
    monkeypatch.setattr(webapp.ocr_worker, "enqueue", lambda dispatch_id: None)
    browser = client()
    for name, original in (("oct5_fr_litech.pdf", "FR262703006 - LI TECH ELECTRIC.pdf"),
                           ("oct5_bi_litech.pdf", "BI262700281 - LI TECH ELECTRIC.pdf")):
        with open(sample(name), "rb") as handle:
            browser.post("/upload", data={"invoices": (handle, original)}, content_type="multipart/form-data")
    for (did,) in store.execute("SELECT id FROM dispatches ORDER BY id").fetchall():
        dispatch = db.get_dispatch(store, did)
        if dispatch is not None:
            db.apply_ocr(store, did, ocr_worker._parse(dispatch["invoice_pdf_path"]))
    rows = store.execute("SELECT * FROM dispatches").fetchall()
    assert len(rows) == 1
    d = rows[0]
    assert (d["invoice_no"], d["extra_invoice_nos"]) == ("FR 262703006", "BI 262700281")
    assert d["invoice_total"] == "50235.00" and d["consignment_total"] == "50235.0"
    assert sorted(i["item_name"] for i in db.get_items(store, d["id"])) == ["BASIL", "CARIBBEAN - NATURALRATTAN"]


def test_sent_mail_is_newest_first_and_the_queue_still_first_in_first_out(store, blank_file):
    """13 Oct 2026: the Sent tab opened on 30/09 mail with today's at the bottom."""
    older = _dispatch(store, blank_file, "FR 262700011", "11111111", customer="A", status="sent")
    newer = _dispatch(store, blank_file, "FR 262700012", "22222222", customer="B", status="sent")
    first_in = _dispatch(store, blank_file, "FR 262700013", "33333333", customer="C")
    second_in = _dispatch(store, blank_file, "FR 262700014", "44444444", customer="D")
    with store:
        store.execute("UPDATE dispatches SET sent_at = '2026-09-30 10:00:00' WHERE id = ?", (older,))
        store.execute("UPDATE dispatches SET sent_at = '2026-10-13 09:00:00' WHERE id = ?", (newer,))
    assert [r["id"] for r in db.queue(store, "sent")] == [newer, older]
    assert [r["id"] for r in db.queue(store, "open")] == [first_in, second_in]
    assert [r["id"] for r in db.queue(store, None)] == [first_in, second_in, newer, older]
    # Sent the same moment (a batch): the later one first.
    with store:
        store.execute("UPDATE dispatches SET sent_at = '2026-10-13 09:00:00' WHERE id = ?", (older,))
    assert [r["id"] for r in db.queue(store, "sent")] == [newer, older]
