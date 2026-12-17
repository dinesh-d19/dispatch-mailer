"""9 Dec 2026: what went wrong in the day's eighteen uploads, fixed at the cause.

  * LA ESPADA (FR 262703817) was not read: the scan made "Model Name" into
    "Modei Name", the item names came from the Model No column (00056, 0001),
    and its customer was "Name M/S LAESPADA" — both labels of the line read
    before the name.
  * GIANIS RETAIL (FR 262703816) had no items: "Qty" read as "aty".
  * Two totals were missed: "Total lInvoice Amount", and an amount read before
    its "Rs".
  * SM slips: SRI KRISHNA's 18 kg was taken as 18 cartons; S S AMALGUS's 14 kg
    went out as 1 kg; SUMANGALI's 116 kg as 16.
  * The queue was slow: every entry being read asked after itself every three
    seconds — 1,073 requests in six minutes, on the cores doing the reading.
"""

import pytest

import couriers
import db
import invoice_parser
import scan_reader
import sm_express_parser as sm


def client():
    import app as webapp
    return webapp.app.test_client()


# --- the item table's headings, as the scan reads them ---------------------------------

def test_a_misread_model_name_heading_is_still_the_name_column():
    texts = {0: "s.no", 1: "model no", 2: "modei name", 3: "hsn", 4: "qty"}
    assert invoice_parser._name_column_index(texts, None, None) == 2


def test_model_no_is_never_the_name_when_a_name_column_exists():
    texts = {0: "s.no", 1: "model no", 2: "model name", 3: "qty"}
    assert invoice_parser._name_column_index(texts, None, None) == 2


@pytest.mark.parametrize("heading", ["qty", "aty", "0ty", "q1y"])
def test_the_quantity_heading_as_misread(heading):
    assert invoice_parser.QTY_MISREAD_RE.fullmatch(heading)


# --- the customer's name ---------------------------------------------------------------

@pytest.mark.parametrize("text, name", [
    # Both labels read before either name, the name on the same line.
    ("Bill To :\nName Name M/S LAESPADA\nAddress : x", "LAESPADA"),
    # The Ship To label read with a full stop.
    ("Bill To :\nName ：M/SSSAMALGUS Name.:M/S SSAMALGUS\nAddress : x", "SSAMALGUS"),
    # Labels alone on the line, the name under them.
    ("Bill To :\nName Name\nM/S LAESPADA    M/S LAESPADA\nAddress : x", "LAESPADA"),
])
def test_the_name_label_is_not_part_of_the_name(text, name):
    result = {}
    invoice_parser._parse_customer(text, result)
    assert result["customer_name"].replace(" ", "").upper().removeprefix("M/S") == name


# --- the invoice total -----------------------------------------------------------------

@pytest.mark.parametrize("text, total", [
    ("Total lInvoice Amount(Inclusive of all taxes)\nRs 10995.00", "10995.00"),
    ("Total InvoiceAmount(Inclusiveofalltaxes) 18995.00\nRs", "18995.00"),
])
def test_the_total_as_misread(text, total):
    result = {}
    invoice_parser._parse_invoice_total(text, result)
    assert result["invoice_total"] == total


# --- the SM slip -----------------------------------------------------------------------

def _word(text, x0, top, width=60, height=20):
    return {"text": text, "x0": x0, "x1": x0 + width, "top": top, "bottom": top + height}


def test_the_pieces_are_not_taken_from_the_weight_cell_beside_them():
    """SRI KRISHNA: "No of Pcs ... Chargeable Wt" on one line, 18 kg under the
    last of them — and nothing readable under No of Pcs."""
    words = [_word("No.ofPcs", 100, 100, width=70), _word("GROSSWt", 400, 100),
             _word("VOL.Wt", 500, 100), _word("ChargeableWt", 620, 100, width=90),
             _word("18", 640, 130, width=30)]
    page = {"words": words, "text": "", "width": 1654.0, "height": 2339.0}
    assert "box_count" not in couriers.read_positional(page, "SM Express Logistics")


def _slip():
    return {"width": 1654.0, "height": 2339.0,
            "words": [_word("GROSSWt", 780, 275), _word("VOL.Wt", 890, 276)]}


def test_a_lone_doubtful_reading_of_a_circle_is_refused():
    """S S AMALGUS: the cell alone read "1" at 0.62 where 14 was written."""
    found = {"detected": [], "cell": {"digits": "1", "confidence": 0.62, "share": 1.0}}
    assert sm.circled_figure(_slip(), lambda spec: found, "weight") == ""


def test_a_lone_sure_reading_of_a_circle_is_taken():
    found = {"detected": [], "cell": {"digits": "1", "confidence": 0.98, "share": 1.0}}
    assert sm.circled_figure(_slip(), lambda spec: found, "pieces") == "1"


def _scanned(store, blank_file):
    dispatch_id = db.create_dispatch(
        store, {"invoice_no": "LP 262700664", "customer_name": "SUMANGALI", "items": []},
        blank_file("scan.pdf"))
    store.execute("UPDATE dispatches SET ocr_state = 'pending' WHERE id = ?", (dispatch_id,))
    store.commit()
    return dispatch_id


def _read(weight, fans):
    return {"courier_name": "SM Express Logistics", "weight_kg": weight, "read_by_ocr": True,
            "items": [{"sl_no": 1, "item_name": "CHAKRA 20", "description": "Electrical Fan - Ceiling Fan",
                       "hsn": "84145120", "quantity": fans}]}


def test_a_slip_weight_too_light_for_its_fans_is_left_blank_and_said(store, blank_file):
    dispatch_id = _scanned(store, blank_file)
    db.apply_ocr(store, dispatch_id, _read("16", 9))
    dispatch = db.get_dispatch(store, dispatch_id)
    assert dispatch["weight_kg"] == ""
    assert "too light for 9 fan(s)" in dispatch["parse_notes"]


def test_a_slip_weight_that_fits_its_fans_is_kept(store, blank_file):
    dispatch_id = _scanned(store, blank_file)
    db.apply_ocr(store, dispatch_id, _read("116", 9))
    assert db.get_dispatch(store, dispatch_id)["weight_kg"] == "116"


def test_a_typed_weight_is_never_blanked(store, blank_file):
    dispatch_id = _scanned(store, blank_file)
    db.update_dispatch(store, dispatch_id, weight_kg="5")
    db.apply_ocr(store, dispatch_id, _read("16", 9))
    assert db.get_dispatch(store, dispatch_id)["weight_kg"] == "5"


# --- the queue asks once for every entry being read ------------------------------------

def test_one_request_answers_for_every_entry_being_read(store, blank_file):
    reading = _scanned(store, blank_file)
    read = db.create_dispatch(store, {"invoice_no": "LP 262700665", "customer_name": "MBS DECOR",
                                      "items": []}, blank_file("other.pdf"))
    answer = client().get(f"/queue/reading?ids={reading},{read},x").get_json()
    assert answer == {"busy": [reading]}


def test_an_entry_being_read_is_watched_not_polled(store, blank_file):
    reading = _scanned(store, blank_file)
    html = client().get(f"/dispatch/{reading}/item").get_data(as_text=True)
    assert f'data-poll="/dispatch/{reading}/item' in html
    assert "every 3s" not in html


# --- the day's scans, end to end -------------------------------------------------------

DAY = {
    "dec9_fr_laespada.pdf": ("LAESPADA", "82970.00",
                             [("ORION", 1), ("CHAKRA", 2), ("NIMBUS", 1), ("CLASSIC", 1)]),
    "dec9_fr_gianis.pdf": ("GIANISRETAIL", "75980.01", [("ATOM", 4)]),
    "dec9_fr_newindia.pdf": (None, "10995.00", [("KAMAL", 1)]),
    "dec9_lp_exim.pdf": (None, "18995.00", [("JIVE", 1)]),
}


@pytest.mark.skipif(not scan_reader.available(), reason="OCR is not installed")
@pytest.mark.parametrize("filename", sorted(DAY))
def test_the_days_scans_are_read(sample, filename):
    customer, total, items = DAY[filename]
    parsed = invoice_parser.parse_invoice(
        sample(filename), ocr=scan_reader.read_pages, read_top=scan_reader.read_top_strip,
        read_zoom=scan_reader.read_zoom, read_figure=scan_reader.read_figure)
    scan_reader.forget()
    if customer:
        assert parsed["customer_name"].replace(" ", "").upper() == customer
    assert parsed["invoice_total"] == total
    got = [(i["item_name"].replace(" ", "").upper(), int(i["quantity"])) for i in parsed["items"]]
    assert len(got) == len(items)
    for (name, qty), (word, want) in zip(got, items):
        assert word in name and qty == want
