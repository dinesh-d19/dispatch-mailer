"""6 Oct 2026: Open in Outlook asks before an SM Express or Delhivery mail goes
with no freight — empty, nought or no row at all — and never refuses it."""

import pytest

import db
import mailer


def client():
    import app as webapp
    return webapp.app.test_client()


@pytest.mark.parametrize("courier, value, asked", [
    ("SM Express Logistics", "", True),
    ("SM Express Logistics", "₹ 0/-", True),
    ("Delhivery", "0", True),
    ("Delhivery", "0.00", True),
    ("Delhivery", "₹ 1542/-", False),
    ("Delhivery", "N/A", False),                    # words are the office's answer
    ("SM Express Logistics", "Paid by customer", False),
    ("PK Travels", "", False),                      # not one of the two
    ("Blue Dart", "", False),
])
def test_when_it_asks(courier, value, asked):
    assert mailer.freight_missing({"courier_name": courier}, [{"key": "freight", "value": value}]) is asked


def test_no_freight_row_at_all_is_asked_about():
    assert mailer.freight_missing({"courier_name": "Delhivery"}, [{"key": "lr", "value": "320639054"}])


@pytest.fixture
def ready(store, blank_file):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) VALUES ('LA ESPADA', 'laespada', 'l@x.com')")
        store.execute(
            "INSERT INTO dispatches (invoice_no, invoice_date, dispatch_date, customer_id, customer_name, status, "
            "courier_name, lr_number, box_count, weight_kg, invoice_total, invoice_pdf_path, lr_copy_path) VALUES "
            "('FR 262703033', '2026-10-03', '2026-10-04', 1, 'LA ESPADA', 'draft', 'Delhivery', '320639054', "
            "20, '145.09', '186410.01', ?, ?)", (blank_file("i.pdf"), blank_file("lr.pdf")))
        store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, category_source) "
                      "VALUES (1, 1, 'CLASSIC', 1, 'fan', 'hsn')")
    db.refresh(store, 1)
    return 1


def test_the_check_names_the_mail_and_does_not_refuse_it(store, ready):
    assert mailer.build(store, ready)["problem"] is None             # sendable as it is
    reply = client().post("/outlook/check", data={"id": [str(ready)]}).get_json()
    assert reply == {"ok": True, "warnings": [{"id": ready, "invoice_no": "FR 262703033",
                                                "courier": "Delhivery", "calculator": False}]}
    opened = client().post("/outlook/handoff", data={"id": [str(ready)]}).get_json()
    assert opened["ok"] and opened["ids"] == [ready]                   # Proceed anyway: nothing blocks it


def test_with_freight_typed_it_asks_nothing(store, ready):
    rows = mailer.mail_rows(db.get_dispatch(store, ready), db.get_settings(store), {})
    index = next(r["index"] for r in rows if r["key"] == "freight")
    client().post(f"/dispatch/{ready}/mailtable/{index}?next=pane", data={"value": "1542"})
    assert client().post("/outlook/check", data={"id": [str(ready)]}).get_json()["warnings"] == []


def test_sm_express_is_asked_about_too(store, ready):
    """Its freight cell is typed like any other now, so Go Back goes to it."""
    with store:
        store.execute("UPDATE dispatches SET courier_name = 'SM Express Logistics'")
    db.refresh(store, ready)
    warning = client().post("/outlook/check", data={"id": [str(ready)]}).get_json()["warnings"][0]
    assert warning["courier"] == "SM Express Logistics" and warning["calculator"] is False


def test_the_queue_carries_the_question(store, ready):
    page = client().get(f"/?open={ready}").get_data(as_text=True)
    assert 'data-freight-ask="back">Go Back / Add Freight</button>' in page
    assert 'data-freight-ask="go">Proceed Anyway</button>' in page
