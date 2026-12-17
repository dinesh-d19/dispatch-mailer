"""5 Nov 2026: what the live server's own notes said was missed in its last
30 days (408 dispatches), fixed at the cause.

  * LP 262700587 (EXIM SEATINGS, 4 Nov) was read whole, then thrown away: its
    customer stub was stored under the respaced name's key and looked for
    under the name as read, so the next attempt inserted again and hit UNIQUE
    — "the scan could not be read: an internal error", three times.
  * Its name read "EXIMSEATINGS :M/S EXIMSEATINGS": the Ship To name, its
    "Name" label lost, stuck onto the Bill To name.
"""

import pytest

import db
import invoice_parser
import ocr_worker


# --- a customer is looked up by the key it is stored under ---------------------------

def test_a_name_read_closed_up_finds_the_stub_it_left(store):
    first = db.ensure_customer(store, "EXIMSEATINGS", name_unchecked=True)
    store.commit()
    again = db.ensure_customer(store, "EXIMSEATINGS", name_unchecked=True)
    assert first is not None and again["id"] == first["id"]
    assert store.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 1


def test_a_customer_renamed_since_is_found_not_inserted_again(store):
    """The live case: the customer first came in under the doubled name, and
    was then renamed "EXIM SEATINGS" in the Customer Master. Renaming keeps the
    key the first spelling was stored under, so the lookup by the name as read
    missed it and the insert collided with that key — every time."""
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) "
                      "VALUES ('EXIM SEATINGS', 'exim seatings m s exim seatings', 'e@x.com')")
    for spelling in ("EXIMSEATINGS :M/S EXIMSEATINGS", "EXIM SEATINGS", "EXIMSEATINGS"):
        assert db.ensure_customer(store, spelling, name_unchecked=True)["name"] == "EXIM SEATINGS"
    assert store.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 1


def test_reading_the_same_scan_twice_keeps_everything(store, blank_file):
    """What the worker does when it retries: apply the same reading again."""
    parsed = {**invoice_parser.blank_result(), "invoice_no": "LP 262700587", "customer_name": "EXIMSEATINGS",
              "invoice_total": "66485.01", "read_by_ocr": True, "is_scanned_invoice": True,
              "items": [{"sl_no": 1, "item_name": "CHERRY", "quantity": "1"}]}
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, status, invoice_pdf_path, ocr_state) "
                      "VALUES ('', 'draft', ?, 'pending')", (blank_file("lp.pdf"),))
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    db.apply_ocr(store, did, dict(parsed))
    with store:
        store.execute("UPDATE dispatches SET customer_id = NULL WHERE id = ?", (did,))
    db.apply_ocr(store, did, dict(parsed))                      # used to raise IntegrityError
    row = db.get_dispatch(store, did)
    assert (row["invoice_no"], row["invoice_total"]) == ("LP 262700587", "66485.01")
    assert row["customer_id"] is not None


# --- the Ship To name is not part of the Bill To name --------------------------------

@pytest.mark.parametrize("raw, clean", [
    ("EXIMSEATINGS :M/S EXIMSEATINGS", "EXIMSEATINGS"),
    ("LA ESPADA ：M/S LA ESPADA", "LA ESPADA"),
    ("ABC TRADERS : MIS ABC TRADERS", "ABC TRADERS"),
    ("M/S LA ESPADA", "LA ESPADA"),                          # the leading honorific, as before
    ("SMARTESSENCIALINDIAPVTLTD Name SMARTESSENCIALINDIAPVTLTD", "SMARTESSENCIALINDIAPVTLTD"),
    ("NAMEDEEP TRADERS", "NAMEDEEP TRADERS"),
])
def test_the_ship_to_name_is_cut_off(raw, clean):
    assert invoice_parser._clean_name(raw) == clean


@pytest.mark.parametrize("line, number", [
    ("Invoice No: FR R262703554", "FR 262703554"),           # the R read twice (4 Nov 2026)
    ("Invoice No: LP P262700587", "LP 262700587"),
    ("Invoice No: FR 262703554", "FR 262703554"),            # as before
    ("Invoice No: FR262703249", "FR262703249"),
    ("Invoice No: FR X262703554", "FR X262703554"),          # not a series letter: left for the file name
])
def test_a_series_letter_read_twice(line, number):
    result = invoice_parser.blank_result()
    invoice_parser._parse_invoice_no(line, result)
    assert result["invoice_no"] == number


def test_the_exim_scan_reads_whole(sample):
    parsed = ocr_worker._parse(sample("nov4_lp_exim.pdf"))
    assert (parsed["invoice_no"].replace(" ", ""), parsed["customer_name"], parsed["invoice_date"],
            parsed["invoice_total"], parsed["lr_number"], parsed["courier_name"]) == \
        ("LP262700587", "EXIMSEATINGS", "03-11-2026", "66485.01", "72130022", "SM Express Logistics")
    assert [(i["item_name"], i["quantity"]) for i in parsed["items"]] == [
        ("GRANDMASTERMATTEBLACK70 INCHES", "1"), ("CHERRY", "1"), ("KINGEDWARD(COPPER)12IN", "1")]


# --- a quantity that is a length --------------------------------------------------------

import categorise
import mailtext


@pytest.mark.parametrize("name, unit", [
    ("FAN ROD 19MM_(IN INCHES)", "Inches"), ("FANROD19MM_(ININCHES)", "Inches"),
    ("DOWNROD IN FEET", "Feet"), ("ROD (IN MTR)", "Mtr"),
    ("GRANDMASTERMATTEBLACK70 INCHES", ""),                  # a fan's size, not a length
    ("CHERRY", ""),
])
def test_a_length_is_known_by_its_name(name, unit):
    assert categorise.length_unit(name) == unit


RAINFOREST = [{"item_name": "PHOENIX 52 MATTE BLACK", "quantity": 8, "category": "fan", "hsn": "84145120"},
              {"item_name": "FAN ROD 19MM_(IN INCHES)", "quantity": 688, "category": "other_spare",
               "hsn": "84149030"},
              {"item_name": "BIG CANOPY MATT BLACK", "quantity": 6, "category": "other_spare", "hsn": "84149030"}]


def test_the_mail_says_inches_not_nos():
    assert mailtext.itemized_breakdown(RAINFOREST) == "8 Nos Fans\n688 Inches Fan Rod 19mm\n6 Nos Big Canopy Matt Black"


def test_a_unit_typed_on_the_pane_still_wins():
    typed = [dict(RAINFOREST[1], unit="Pcs")]
    assert mailtext.itemized_breakdown(typed) == "688 Pcs Fan Rod 19mm"


def test_a_length_is_one_thing_in_the_carton_guess():
    assert db.physical_quantity(RAINFOREST) == 8 + 1 + 6
    result = {**invoice_parser.blank_result(), "items": [dict(i, quantity=str(i["quantity"])) for i in RAINFOREST]}
    invoice_parser._estimate_box_count(result)
    assert result["box_count"] == "15"
