"""The Customer Master: search, sort, add by hand, and save a row."""

import db


def client():
    import app as webapp
    return webapp.app.test_client()


def seed(store):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email, cc_emails, notes, is_stub) "
                      "VALUES ('BAGYAS ENTERPRISES', 'bagyasenterprises', 'a@x.com, b@x.com', 'c@x.com', 'keep me', 0)")
        store.execute("INSERT INTO customers (name, match_key, email, is_stub) "
                      "VALUES ('ARA INTERIORS', 'arainteriors', '', 1)")
        store.execute("INSERT INTO customers (name, match_key, email, contact_name, is_stub) "
                      "VALUES ('ZEN FANS', 'zenfans', 'z@x.com', 'Ravi Kumar', 0)")


def names(page):
    import re
    return re.findall(r'name="name" value="([^"]+)"', page)


def test_the_page(store):
    seed(store)
    page = client().get("/customers").get_data(as_text=True)
    assert "Customer Master" in page and "Customer book" not in page
    assert "Built from the invoices as they arrive" not in page
    assert "+ Add Customer" in page and 'name="q"' in page and 'name="sort"' in page
    assert 'name="notes"' not in page and "<th>Notes</th>" not in page
    assert 'data-value="a@x.com"' in page and 'data-value="b@x.com"' in page    # chips
    assert names(page)[0] == "ARA INTERIORS"                    # needs an email: first by default


def test_search_and_sort(store):
    seed(store)
    assert names(client().get("/customers?q=ravi").get_data(as_text=True)) == ["ZEN FANS"]
    assert names(client().get("/customers?q=b@x").get_data(as_text=True)) == ["BAGYAS ENTERPRISES"]
    assert names(client().get("/customers?sort=za").get_data(as_text=True)) == ["ZEN FANS", "BAGYAS ENTERPRISES", "ARA INTERIORS"]
    assert names(client().get("/customers?sort=recent").get_data(as_text=True))[0] == "ZEN FANS"


def test_a_customer_is_added_by_hand(store):
    client().post("/customers/add", data={"name": "  Mysore  Lights ", "email": "m@x.com, n@x.com",
                                          "cc_emails": "", "contact_title": "Mr.", "contact_name": "Anand"})
    c = store.execute("SELECT name, email, contact_title, contact_name, is_stub FROM customers").fetchone()
    assert tuple(c) == ("Mysore Lights", "m@x.com, n@x.com", "Mr.", "Anand", 0)


def test_the_same_customer_is_not_added_twice(store):
    seed(store)
    response = client().post("/customers/add", data={"name": "Bagyas Enterprises"}, follow_redirects=True)
    assert "already in the Customer Master" in response.get_data(as_text=True)
    assert store.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 3


def test_saving_a_row_keeps_the_notes_it_no_longer_shows(store):
    seed(store)
    cid = store.execute("SELECT id FROM customers WHERE name = 'BAGYAS ENTERPRISES'").fetchone()[0]
    client().post(f"/customers/{cid}", data={"name": "BAGYAS ENTERPRISES", "email": "a@x.com",
                                             "cc_emails": "", "contact_title": "", "contact_name": ""})
    row = store.execute("SELECT email, cc_emails, notes FROM customers WHERE id = ?", (cid,)).fetchone()
    assert tuple(row) == ("a@x.com", "", "keep me")


def test_a_customer_named_by_an_invoice_is_on_the_list(store):
    with store:
        db.ensure_customer(store, "NEW WAVE TRADERS")
    page = client().get("/customers").get_data(as_text=True)
    assert 'value="NEW WAVE TRADERS"' in page and "needs an email" in page
