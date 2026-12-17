"""29 Oct 2026, DIGITAL GADGETS: an FR and a BI on one Delhivery lorry, neither
joined nor read whole. Each rule below is the general one, not a patch for
those two files:

  * a heading row scanned askew is followed along its slope, up to MAX_TILT,
    when another heading lies on the same line;
  * a total printed on the line under its label is read, and failing that the
    e-way bill's Value of Goods — of this invoice's own e-way bill only;
  * the Ship To heading is never part of a customer's name;
  * under one LR, the courier listing both invoices joins them, whatever the
    names were read as; names are compared as the documents check does.
"""

import pytest

import db
import invoice_parser
import mailtext
import ocr_worker


def client():
    import app as webapp
    return webapp.app.test_client()


# --- a heading row scanned askew -----------------------------------------------------

def _word(text, x0, top, width=60, height=30):
    return {"text": text, "x0": x0, "x1": x0 + width, "top": top, "bottom": top + height}


def _tilted_table(tilt):
    """Model ... Qty ... Total, each word `tilt` px lower per 100 px to the
    right, and two rows under them tilted the same way."""
    def at(x, y):
        return y + tilt * x / 100

    words = [_word("S.no", 70, at(70, 750)), _word("Model", 200, at(200, 750)),
             _word("HSN", 640, at(640, 750)), _word("Description", 830, at(830, 750), 120),
             _word("Qty", 1150, at(1150, 750)), _word("UnitPrice", 1240, at(1240, 750), 100),
             _word("Total", 1420, at(1420, 750))]
    for row, (name, qty, price, total) in enumerate((("RITZ52MATTEWHITE", "3", "10672.88", "32018.64"),
                                                     ("CLOUD", "1", "9147.46", "9147.46"))):
        y = 820 + 45 * row
        words += [_word(str(row + 1), 105, at(105, y), 20), _word(name, 180, at(180, y), 230),
                  _word("84145120", 580, at(580, y), 110), _word(qty, 1155, at(1155, y), 20),
                  _word(price, 1275, at(1275, y), 100), _word(total, 1445, at(1445, y), 100)]
    return words


@pytest.mark.parametrize("tilt", [0, 1.4, 3.5, 5])        # px per 100 px: up to ~3 degrees
def test_a_heading_row_is_followed_along_its_tilt(tilt):
    items = invoice_parser.extract_items(_tilted_table(tilt), [])
    assert [(i["item_name"], i["quantity"]) for i in items] == [("RITZ52MATTEWHITE", "3"), ("CLOUD", "1")]


def test_a_model_on_another_line_is_not_taken_for_the_heading():
    """No other heading along the line through the two: not one printed row."""
    words = [_word("Model", 200, 600), _word("Qty", 1150, 650)]
    assert invoice_parser._tilted_name_headings(words, words[1], 12) == []


def test_steeper_than_max_tilt_is_not_followed():
    words = [_word("Model", 200, 600), _word("HSN", 640, 640), _word("Qty", 1150, 690)]
    assert invoice_parser._tilted_name_headings(words, words[2], 12) == []


# --- the total under its label --------------------------------------------------------

@pytest.mark.parametrize("text", [
    "IFSCCodeNo:UTIB0001541 Total InvoiceAmount（Inclusiveof alltaxes)\nRs 89958.00\nTerms",
    "Account No:911030067598401. Total Invoice Amount(inclusive ofalltaxes)\nRs 89958.00",
    "Total Invoice Amount(Inclusive of all taxes) Rs 89958.00",
])
def test_the_total_on_its_own_line_or_the_next(text):
    result = invoice_parser.blank_result()
    invoice_parser._parse_invoice_total(text, result)
    assert result["invoice_total"] == "89958.00"


def test_the_amount_in_words_is_never_the_total():
    result = invoice_parser.blank_result()
    invoice_parser._parse_invoice_total("TotalAmount inwords: EightyNineThousand\nRs 12.00", result)
    assert result["invoice_total"] == ""


EWAY = ("Part-A Slip\nocument No. FR262703485\nocumentDate 28-10-2026\n"
        "alueofGoods 89958.00\n'ansporter 29ABCDE0008F1Z5-DELHIVERYLIMITED")


def test_the_e_way_bill_value_stands_in_for_an_unread_total():
    result = {**invoice_parser.blank_result(), "invoice_no": "FR 262703485",
              "notes": ["could not find the invoice total"]}
    invoice_parser._total_from_eway(result, [{"text": EWAY}])
    assert result["invoice_total"] == "89958.00"
    assert result["notes"] == ["the invoice total was taken from the e-way bill's value of goods "
                               "(Rs. 89958.00) — check it against the invoice"]


def test_another_invoices_e_way_bill_is_never_used():
    result = {**invoice_parser.blank_result(), "invoice_no": "BI 262700358"}
    invoice_parser._total_from_eway(result, [{"text": EWAY}])
    assert result["invoice_total"] == ""


def test_a_read_total_is_never_replaced():
    result = {**invoice_parser.blank_result(), "invoice_no": "FR 262703485", "invoice_total": "1.00"}
    invoice_parser._total_from_eway(result, [{"text": EWAY}])
    assert result["invoice_total"] == "1.00"


# --- the Ship To heading is not the name -----------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    ("DIGITALGADGETS Ship To:", "DIGITALGADGETS"),
    ("M/S DIGITAL GADGETS ShipTo", "DIGITAL GADGETS"),
    ("SHIPTON TRADERS", "SHIPTON TRADERS"),                   # a name that starts so is left alone
])
def test_the_ship_to_heading_is_taken_off(raw, clean):
    assert invoice_parser._clean_name(raw) == clean


# --- joined by the courier's word --------------------------------------------------------

def _dispatch(store, blank_file, invoice_no, customer, lorry_nos="", lr="322014954"):
    with store:
        store.execute(
            "INSERT INTO dispatches (invoice_no, customer_name, status, courier_name, lr_number, "
            "invoice_total, invoice_pdf_path, lorry_invoice_nos) VALUES (?, ?, 'draft', 'Delhivery', ?, "
            "'100.00', ?, ?)", (invoice_no, customer, lr, blank_file(f"{invoice_no}.pdf"), lorry_nos))
    return store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]


def test_the_courier_listing_both_joins_them_whatever_the_names(store, blank_file):
    first = _dispatch(store, blank_file, "BI 262700358", "DIGITALGADGETS", "FR 262703485")
    second = _dispatch(store, blank_file, "FR 262703485", "SOMETHING ELSE ENTIRELY", "BI 262700358")
    assert db.merge_consignment(store, second) == first
    assert db.get_dispatch(store, first)["extra_invoice_nos"] == "FR 262703485"


def test_listed_by_one_side_is_enough(store, blank_file):
    first = _dispatch(store, blank_file, "BI 262700358", "A")
    second = _dispatch(store, blank_file, "FR 262703485", "B", "BI262700358")
    assert db.merge_consignment(store, second) == first


def test_names_read_differently_off_two_scans_still_join(store, blank_file):
    first = _dispatch(store, blank_file, "BI 262700358", "DIGITALGADGETS")
    second = _dispatch(store, blank_file, "FR 262703485", "DIGITAL GADGETS Ship To:")
    assert db.merge_consignment(store, second) == first


@pytest.mark.parametrize("change", ["another lr", "another customer, not listed"])
def test_not_joined(store, blank_file, change):
    first = _dispatch(store, blank_file, "BI 262700358", "DIGITALGADGETS")
    if change == "another lr":
        second = _dispatch(store, blank_file, "FR 262703485", "DIGITALGADGETS", "BI 262700358", lr="999888777")
    else:
        second = _dispatch(store, blank_file, "FR 262703485", "N.K. TRADERS")
    assert db.merge_consignment(store, second) == second
    assert store.execute("SELECT COUNT(*) FROM dispatches").fetchone()[0] == 2


# --- the two real files, uploaded --------------------------------------------------------

def test_uploading_both_gives_one_mail_with_every_fan(store, sample, monkeypatch):
    import app as webapp
    monkeypatch.setattr(webapp.ocr_worker, "enqueue", lambda dispatch_id: None)
    browser = client()
    for name, original in (("oct29_bi_digital.pdf", "BI262700358 - DIGITAL GADGETS.pdf"),
                           ("oct29_fr_digital.pdf", "FR262703485 - DIGITAL GADGETS.pdf")):
        with open(sample(name), "rb") as handle:
            browser.post("/upload", data={"invoices": (handle, original)}, content_type="multipart/form-data")
    for (did,) in store.execute("SELECT id FROM dispatches ORDER BY id").fetchall():
        dispatch = db.get_dispatch(store, did)
        if dispatch is not None:
            db.apply_ocr(store, did, ocr_worker._parse(dispatch["invoice_pdf_path"]))
    (row,) = store.execute("SELECT * FROM dispatches").fetchall()
    assert (row["invoice_no"], row["extra_invoice_nos"]) == ("BI 262700358", "FR 262703485")
    assert row["invoice_total"] == "118146.01"                   # 28188.01 + 89958.00, as the waybill says
    assert (row["box_count"], row["box_count_estimated"]) == (9, 0)
    items = db.get_items(store, row["id"])
    assert len(items) == 6 and sum(int(i["quantity"]) for i in items) == 9
    values = mailtext.values_for(db.get_dispatch(store, row["id"]), items, None)
    assert values["item_lines"] == "9 Nos Fans"
    assert "could not" not in (row["parse_notes"] or "")
