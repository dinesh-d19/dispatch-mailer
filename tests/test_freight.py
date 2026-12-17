"""The freight calculator, against the office's own spreadsheet (total.xlsx)."""

import json
from decimal import Decimal

import pytest

import db
import freight
import mailer
import mailtext


# --- the formulas, checked against the sheet's own cells -------------------------

def test_sm_express_line_by_line_as_the_office_works_it():
    """82 kg at ₹20, invoice ₹1,07,965 — the office's own worked example."""
    lines, total = freight.calculate("SM Express", "82", "20", "107965")
    assert lines == [
        ("Charge rate (weight × rate)", Decimal("1640.00")),   # 82 × 20
        ("Insurance 0.2% of invoice", Decimal("215.93")),      # 107965 × 0.2%
        ("Pre-total", Decimal("1855.93")),                     # 1640.00 + 215.93
        ("GST 18%", Decimal("334.07")),                        # 1855.93 × 18%
    ]
    assert total == Decimal("2190.00")                         # 1855.93 + 334.07
    assert freight.mail_value(total) == "₹ 2190/-"


@pytest.mark.parametrize("weight, rate, invoice, expected", [
    # Each of these came out a paisa off when the total was rounded once at the
    # end instead of line by line.
    ("56.89", "16", "39977.68", "1168.44"),
    ("49.00", "25", "21658.11", "1496.62"),
    ("223.00", "20", "290907.54", "5949.35"),
    ("40.92", "35", "246109.74", "2270.82"),
])
def test_each_line_is_rounded_before_the_next(weight, rate, invoice, expected):
    lines, total = freight.calculate("SM Express", weight, rate, invoice)
    assert total == Decimal(expected)
    got = dict(lines)
    assert got["Pre-total"] + got["GST 18%"] == total          # the lines add up


def test_a_half_paisa_rounds_up_as_excel_does():
    # 0.625 × 1 kg: Decimal's default would make it 0.62; Excel makes it 0.63.
    lines, _ = freight.calculate("SM Express", "1", "0.625", "0")
    assert dict(lines)["Charge rate (weight × rate)"] == Decimal("0.63")


def test_the_calculator_works_out_sm_express_only():
    """Delhivery's freight is typed straight into the mail's table (30 Sep 2026)."""
    assert freight.COURIERS == ("SM Express",)
    assert freight.calculate("Delhivery", "1234", "10.5", "1035175") == (None, None)


def test_a_missing_figure_gives_no_total():
    assert freight.calculate("SM Express", "", "20", "100") == (None, None)
    assert freight.calculate("SM Express", "10", "abc", "100") == (None, None)


def test_amounts_may_carry_commas():
    assert freight.calculate("SM Express", "82", "20", "1,07,965")[1] == Decimal("2190.00")


# --- the rate table -----------------------------------------------------------------

def test_every_city_in_the_sheet_is_there():
    assert len(freight.SM_RATES) == 36
    assert freight.rate_for("MUMBAI", "road") == 16 and freight.rate_for("MUMBAI", "air") == 80
    assert freight.rate_for("PATNA", "air") == 140
    assert freight.rate_for("KALYAN", "road") == 22          # beyond the 20 in the brief


@pytest.mark.parametrize("city, state, expected", [
    ("Jaipur", "Rajasthan", "JAIPUR"),
    ("NewDelhi", "Delhi", "DELHI"),
    ("New Delhi", "", "DELHI"),
    ("locknow", "", "LUCKNOW"),              # the sheet's own spelling
    ("Gurgaon", "Haryana", "HARYANA"),       # the sheet keeps Haryana by state
    ("Kochi", "Kerala", None),               # not in the sheet: the rate is typed
])
def test_a_destination_finds_its_rate_row(city, state, expected):
    row = freight.find_city(city, state)
    assert (row[0] if row else None) == expected


def test_the_courier_decides_the_formula():
    assert freight.courier_for("SM Express Logistics") == "SM Express"
    assert freight.courier_for("Delhivery") == "Delhivery"
    assert freight.courier_for("Blue Dart") == ""


# --- where it is going, off the invoice ---------------------------------------------

def test_the_ship_to_city_is_the_second_address_on_the_line():
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "parsing"))
    import invoice_parser
    result = {}
    invoice_parser._parse_destination(
        "Name : M/S X\\nKochi-682013-Kerala Jaipur-302021-Rajasthan\\n", result)
    result2 = {}
    invoice_parser._parse_destination("Jaipur-302021-Rajasthan Kochi-682013-Kerala", result2)
    assert result2 == {"ship_city": "Kochi", "ship_pin": "682013", "ship_state": "Kerala"}


def test_a_typed_destination_is_never_overwritten_by_a_re_read(store):
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, customer_name, status, ship_city) "
                      "VALUES ('FR 1', 'X', 'draft', 'Mumbai')")
    did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    db.store_destination(store, did, {"ship_city": "Jaipur", "ship_pin": "302021"})
    assert db.get_dispatch(store, did)["ship_city"] == "Mumbai"


# --- putting it in the mail -----------------------------------------------------------

@pytest.fixture
def dispatch(store, blank_file):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) VALUES ('V', 'v', 'v@example.com')")
        store.execute(
            "INSERT INTO dispatches (invoice_no, invoice_date, dispatch_date, customer_id, customer_name, "
            "status, courier_name, lr_number, box_count, weight_kg, invoice_total, invoice_pdf_path, "
            "lr_copy_path, ship_city, ship_state) VALUES ('FR 262702503', '2026-08-26', '2026-08-26', 1, 'V', "
            "'draft', 'SM Express Logistics', '71703564', 3, '143', '107455.00', ?, ?, 'Mumbai', "
            "'Maharashtra')", (blank_file("i.pdf"), blank_file("l.pdf")))
        did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
        store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, "
                      "category_source) VALUES (?, 1, 'CLIFF BLACK', 1, 'fan', 'hsn')", (did,))
    db.refresh(store, did)
    return did


def client():
    import app as webapp
    return webapp.app.test_client()


def freight_row(store, did):
    d = db.get_dispatch(store, did)
    values = mailtext.values_for(d, db.get_items(store, did), None)
    return next((r for r in mailer.mail_rows(d, db.get_settings(store), values) if r["key"] == "freight"), None)


def test_the_drawer_fills_in_from_the_open_dispatch(store, dispatch):
    page = client().get(f"/freight/drawer?dispatch_id={dispatch}").get_data(as_text=True)
    assert 'name="city" value="MUMBAI"' in page                  # chosen, from Ship To
    assert "<b>Mumbai</b>" in page                                  # shown in the closed box
    assert '"name": "MUMBAI"' in page and '"road": "16"' in page    # and in the search list
    assert 'name="weight"' in page and 'value="143"' in page
    assert 'value="107455.00"' in page
    assert "₹ 2953/-" in page                # 143 × 16, + 0.2%, + 18%, to the rupee


def test_the_drawer_starts_blank_with_nothing_open(store):
    page = client().get("/freight/drawer").get_data(as_text=True)
    assert "No dispatch open" in page and "fc-apply" not in page


def test_apply_puts_the_total_in_the_mails_freight_row(store, dispatch):
    client().post(f"/dispatch/{dispatch}/freight?next=pane", data={
        "courier": "SM Express", "city": "MUMBAI", "mode": "road",
        "weight": "143", "rate": "16", "invoice": "107455.00"})
    row = freight_row(store, dispatch)
    assert row["value"] == "₹ 2953/-"
    assert row["source"] == "calculator" and "Mumbai" in row["calc"]


def test_apply_adds_the_row_when_the_mail_has_none(store, dispatch):
    rows = mailtext.default_rows(True)
    db.update_dispatch(store, dispatch, mail_table=json.dumps([r for r in rows if r["key"] != "freight"]))
    assert freight_row(store, dispatch) is None
    client().post(f"/dispatch/{dispatch}/freight?next=pane", data={
        "courier": "SM Express", "weight": "82", "rate": "20", "invoice": "107965"})
    assert freight_row(store, dispatch)["value"] == "₹ 2190/-"


def test_a_delhivery_dispatch_types_its_freight_instead(store, dispatch):
    db.update_dispatch(store, dispatch, courier_name="Delhivery")
    drawer = client().get(f"/freight/drawer?dispatch_id={dispatch}").get_data(as_text=True)
    assert "type its freight straight into the mail" in drawer
    assert "Apply &amp; Update Freight in Mail" not in drawer
    client().post(f"/dispatch/{dispatch}/freight?next=pane", data={
        "courier": "SM Express", "weight": "1234", "rate": "10.5", "invoice": "1035175"})
    assert freight_row(store, dispatch)["value"] == ""                   # Apply refused
    i = freight_row(store, dispatch)["index"]
    client().post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "Rs. 1850/-"})
    assert freight_row(store, dispatch)["value"] == "₹ 1850/-"         # typed, and kept

def holds(store, did):
    return json.loads(db.get_dispatch(store, did)["hold_reasons"] or "[]")


APPLY = {"courier": "SM Express", "city": "MUMBAI", "mode": "road",
         "weight": "143", "rate": "16", "invoice": "107455.00"}


def test_no_freight_is_worked_out_from_the_weight(store, dispatch):
    """The dispatch has a weight and an invoice total; nothing fills the row —
    and a blank freight holds nothing back (30 Sep 2026)."""
    assert freight_row(store, dispatch)["value"] == ""
    assert not any("freight" in r for r in holds(store, dispatch))


def test_the_hold_clears_when_the_calculator_applies(store, dispatch):
    client().post(f"/dispatch/{dispatch}/freight?next=pane", data=APPLY)
    assert db.FREIGHT_HOLD not in holds(store, dispatch)


def test_saving_a_weight_saves_only_the_weight(store, dispatch):
    c = client()
    c.post(f"/dispatch/{dispatch}/freight?next=pane", data=APPLY)
    c.post(f"/dispatch/{dispatch}/typed?next=pane", data={"weight_kg": "500"})
    assert db.get_dispatch(store, dispatch)["weight_kg"] == "500"
    assert freight_row(store, dispatch)["value"] == "₹ 2953/-"       # untouched


def test_saving_a_weight_with_no_freight_yet_puts_none_in(store, dispatch):
    client().post(f"/dispatch/{dispatch}/typed?next=pane", data={"weight_kg": "82"})
    assert freight_row(store, dispatch)["value"] == ""
    assert not any("freight" in r for r in holds(store, dispatch))


def test_the_drawer_starts_with_a_blank_weight_when_none_was_read(store, dispatch):
    db.update_dispatch(store, dispatch, weight_kg="")
    page = client().get(f"/freight/drawer?dispatch_id={dispatch}").get_data(as_text=True)
    field = page.split('name="weight"')[1][:120]
    assert 'value=""' in field or "value" not in field.split(">")[0]


def test_apply_saves_the_drawers_weight_to_the_dispatch(store, dispatch):
    db.update_dispatch(store, dispatch, weight_kg="")
    client().post(f"/dispatch/{dispatch}/freight?next=pane", data={**APPLY, "weight": "82.5"})
    assert db.get_dispatch(store, dispatch)["weight_kg"] == "82.5"


def test_typing_into_the_freight_cell_is_taken_as_typed(store, dispatch):
    """The calculator is a helper: a figure typed over its total stands."""
    c = client()
    c.post(f"/dispatch/{dispatch}/freight?next=pane", data=APPLY)
    i = freight_row(store, dispatch)["index"]
    c.post(f"/dispatch/{dispatch}/mailtable/{i}?next=pane", data={"value": "Rs. 3000/-"})
    assert freight_row(store, dispatch)["value"] == "₹ 3000/-"


def test_the_freight_cell_can_be_typed_on_the_page(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    cell = page.split('data-key="freight"')[1].split("</tr>")[0]
    assert "readonly" not in cell and 'name="value"' in cell
    assert "freightOpen()" in cell                                  # the calculator, one click away


def test_reset_table_keeps_the_calculators_freight(store, dispatch):
    c = client()
    c.post(f"/dispatch/{dispatch}/freight?next=pane", data=APPLY)
    c.post(f"/dispatch/{dispatch}/mailtable/reset?next=pane")
    assert freight_row(store, dispatch)["value"] == "₹ 2953/-"


def test_a_courier_not_billed_freight_is_not_held_for_it(store, dispatch):
    db.update_dispatch(store, dispatch, courier_name="Blue Dart")
    db.refresh(store, dispatch)
    assert db.FREIGHT_HOLD not in holds(store, dispatch)


def test_a_sent_dispatch_is_not_changed(store, dispatch):
    with store:
        store.execute("UPDATE dispatches SET status = 'sent', sent_at = datetime('now') WHERE id = ?", (dispatch,))
    before = db.get_dispatch(store, dispatch)["mail_table"]
    client().post(f"/dispatch/{dispatch}/freight?next=pane", data={
        "courier": "SM Express", "weight": "1", "rate": "1", "invoice": "1"})
    assert db.get_dispatch(store, dispatch)["mail_table"] == before
