"""Destination Cities Master: the Freight Calculator's list, kept on Settings."""

import json
import re

import pytest

import db
import freight


def client():
    import app as webapp
    return webapp.app.test_client()


def names(store, courier="SM Express"):
    return [c["name"] for c in db.freight_cities(store, courier)]


# --- seeding ------------------------------------------------------------------------

def test_the_sheets_cities_are_there_to_start_with(store):
    rows = db.freight_cities(store)
    assert len(rows) == len(freight.SM_RATES) == 36
    mumbai = next(c for c in rows if c["name"] == "MUMBAI")
    assert (mumbai["road_rate"], mumbai["air_rate"], mumbai["courier"]) == ("16", "80", "SM Express")
    assert "bombay" in mumbai["aliases"]


def test_a_deleted_city_does_not_come_back_on_restart(store):
    goa = next(c for c in db.freight_cities(store) if c["name"] == "GOA")
    db.delete_freight_city(store, goa["id"])
    db._seed_freight_cities(store)             # as every start does
    assert "GOA" not in names(store)


# --- the Settings card ------------------------------------------------------------------

def test_settings_shows_the_master_sheet(store):
    page = client().get("/settings").get_data(as_text=True)
    assert "Destination Cities Master" in page and "Add Destination City" in page
    for heading in ("City Name", "State / Region", "Courier Partner", "Road Rate (₹/kg)",
                    "Air Rate (₹/kg)", "Actions"):
        assert heading in page
    assert "Mumbai" in page and "₹80" in page


def test_a_city_is_added(store):
    page = client().post("/settings/cities/add", data={
        "name": "  mysuru ", "state": "Karnataka", "courier": "SM Express",
        "road_rate": "18.50", "air_rate": ""}).get_data(as_text=True)
    city = next(c for c in db.freight_cities(store) if c["name"] == "MYSURU")
    assert (city["state"], city["road_rate"], city["air_rate"]) == ("Karnataka", "18.5", "")
    assert "Mysuru" in page and "city-edit" not in page          # back to the plain list


def test_a_city_is_changed(store):
    mumbai = next(c for c in db.freight_cities(store) if c["name"] == "MUMBAI")
    client().post(f"/settings/cities/{mumbai['id']}", data={
        "name": "Mumbai", "state": "Maharashtra", "courier": "SM Express",
        "road_rate": "17", "air_rate": "82"})
    city = db.get_freight_city(store, mumbai["id"])
    assert (city["state"], city["road_rate"], city["air_rate"]) == ("Maharashtra", "17", "82")
    assert "bombay" in city["aliases"]                          # kept through an edit


def test_a_city_is_deleted(store):
    goa = next(c for c in db.freight_cities(store) if c["name"] == "GOA")
    client().post(f"/settings/cities/{goa['id']}/delete")
    assert "GOA" not in names(store)


@pytest.mark.parametrize("form, error", [
    ({"name": "", "courier": "SM Express"}, "needs a name"),
    ({"name": "X", "courier": "Blue Dart"}, "SM Express or Delhivery"),
    ({"name": "X", "courier": "SM Express", "road_rate": "sixteen"}, "road rate"),
    ({"name": "X", "courier": "SM Express", "air_rate": "-4"}, "air rate"),
])
def test_a_bad_row_is_refused_and_kept_on_screen(store, form, error):
    page = client().post("/settings/cities/add", data=form).get_data(as_text=True)
    assert error in page and "city-edit" in page                # the row stays open to fix
    assert len(db.freight_cities(store)) == 36


def test_the_same_city_twice_for_one_courier_is_refused(store):
    page = client().post("/settings/cities/add", data={
        "name": "mumbai", "courier": "SM Express", "road_rate": "1"}).get_data(as_text=True)
    assert "already in the list" in page
    # Only SM Express is worked out by the calculator, so it is the only
    # courier a city can be listed for.
    client().post("/settings/cities/add", data={"name": "Mumbai", "courier": "Delhivery", "road_rate": "11"})
    assert names(store, "Delhivery") == []


def test_edit_and_add_open_a_row_to_fill(store):
    c = client()
    mumbai = next(x for x in db.freight_cities(store) if x["name"] == "MUMBAI")
    page = c.get(f"/settings/cities?edit={mumbai['id']}").get_data(as_text=True)
    assert page.count("city-edit") == 1 and 'value="80"' in page
    page = c.get("/settings/cities?add=1").get_data(as_text=True)
    assert page.count("city-edit") == 1 and 'placeholder="e.g. Mysuru"' in page


# --- the calculator reads the list ------------------------------------------------------

def _drawer_cities(page):
    data = re.search(r'<script type="application/json" id="city-data">(.*?)</script>', page, re.S).group(1)
    return json.loads(data)


def test_a_new_city_is_in_the_calculator_straight_away(store):
    client().post("/settings/cities/add", data={
        "name": "Mysuru", "state": "Karnataka", "courier": "SM Express", "road_rate": "18"})
    cities = _drawer_cities(client().get("/freight/drawer").get_data(as_text=True))
    mysuru = next(c for c in cities if c["name"] == "MYSURU")
    assert (mysuru["label"], mysuru["state"], mysuru["road"]) == ("Mysuru", "Karnataka", "18")


def test_a_changed_rate_is_what_the_calculator_fills_in(store, blank_file):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) VALUES ('V', 'v', 'v@example.com')")
        store.execute(
            "INSERT INTO dispatches (invoice_no, customer_id, customer_name, status, courier_name, "
            "weight_kg, invoice_total, invoice_pdf_path, ship_city, ship_state) VALUES "
            "('FR 1', 1, 'V', 'draft', 'SM Express Logistics', '10', '1000', ?, 'Mumbai', 'Maharashtra')",
            (blank_file("i.pdf"),))
        did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
    mumbai = next(x for x in db.freight_cities(store) if x["name"] == "MUMBAI")
    client().post(f"/settings/cities/{mumbai['id']}", data={
        "name": "Mumbai", "courier": "SM Express", "road_rate": "19", "air_rate": "80"})
    page = client().get(f"/freight/drawer?dispatch_id={did}").get_data(as_text=True)
    assert 'name="rate" inputmode="decimal" value="19"' in page


def test_a_deleted_city_is_not_offered(store):
    goa = next(c for c in db.freight_cities(store) if c["name"] == "GOA")
    client().post(f"/settings/cities/{goa['id']}/delete")
    cities = _drawer_cities(client().get("/freight/drawer").get_data(as_text=True))
    assert "GOA" not in [c["name"] for c in cities]


def test_find_city_looks_in_the_list_it_is_given(store):
    rows = db.city_tuples(store, "SM Express")
    assert freight.find_city("Bombay", "", rows=rows)[0] == "MUMBAI"       # by another spelling
    assert freight.find_city("Mysuru", "", rows=rows) is None
    client().post("/settings/cities/add", data={"name": "Mysuru", "courier": "SM Express", "road_rate": "18"})
    assert freight.find_city("Mysuru", "", rows=db.city_tuples(store, "SM Express"))[0] == "MYSURU"
