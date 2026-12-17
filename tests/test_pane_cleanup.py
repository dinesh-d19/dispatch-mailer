"""The pane, tidied: no full page, Edit details at the top right, and the
things still missing named briefly."""

import pytest

import app as webapp
import db


def client():
    return webapp.app.test_client()


@pytest.mark.parametrize("reason, shown", [
    ("the Sai Krishna Transport Company LR number is handwritten — read it off the scan and type it in", "LR number"),
    ("LR number missing", "LR number"),
    ("the courier could not be identified — please select or enter the courier name", "Logistics Partner"),
    ("the courier could not be identified — please select or enter the courier name (this docket looks like VRL LOGISTICS)",
     "Logistics Partner"),
    ("dispatch date missing", "Dispatch Date"),
    ("no email address on file for VORAELECTRICSERVICE PVT LTD", "Email address"),
    ("check the customer's name reads right — “VORAELECTRICSERVICE PVT LTD” — it was recovered "
     "from the scan and it is what the mail says",
     "Customer's name — “VORAELECTRICSERVICE PVT LTD” enter the correct one."),
    ("invoice total could not be read — type it in", "invoice total could not be read — type it in"),
])
def test_what_is_missing_is_named_briefly(reason, shown):
    assert webapp.short_reason(reason) == shown


@pytest.fixture
def held(store, blank_file):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) VALUES ('V', 'v', '')")
        store.execute(
            "INSERT INTO dispatches (invoice_no, invoice_date, customer_id, customer_name, status, "
            "courier_name, lr_number, box_count, invoice_total, invoice_pdf_path) VALUES "
            "('FR 1', '2026-08-26', 1, 'V', 'draft', 'PK Travels', '', 1, '1000.00', ?)", (blank_file("i.pdf"),))
        did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
        store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, "
                      "category_source) VALUES (?, 1, 'CLIFF BLACK', 1, 'fan', 'hsn')", (did,))
    db.refresh(store, did)
    return did


def test_the_pane_names_them_briefly_and_keeps_the_sentence_as_a_tooltip(store, held):
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    banner = page.split('class="fixbar"')[1].split('id="subject-')[0]
    assert "Action Required:" in banner and "4 items need details before sending" in banner
    assert ">Email address</button>" in banner and ">Dispatch date</button>" in banner
    assert 'title="no email address on file for V"' in banner
    assert "Highlight Missing Fields" in banner
    assert "either way the dispatch is updated" not in page


def test_no_second_copy_of_the_boxes(store, held):
    """The gaps card and its inputs are gone: the missing boxes are marked where
    they already are — the edit form, the TO box, the freight row."""
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    assert "before this can go" not in page and 'class="gaps"' not in page
    assert 'class="is-missing" data-missing="dispatch_date"' in page
    assert 'class="is-missing" data-missing="lr_number"' in page
    assert "need-to" in page                                   # the TO box goes amber
    assert page.count('name="dispatch_date"') == 1              # one box, not two


def test_the_marks_go_once_the_boxes_are_filled(store, held):
    """What is left is a file, which no box settles: it stays in the banner as
    plain text, with nothing to highlight."""
    with store:
        store.execute("UPDATE customers SET email = 'v@example.com'")
        store.execute("UPDATE dispatches SET dispatch_date = '2026-08-27', lr_number = 'LR1'")
    db.refresh(store, held)
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    assert "data-missing" not in page and "need-to" not in page
    banner = page.split('class="fixbar"')[1].split('id="subject-')[0]
    assert "1 item needs details before sending" in banner
    assert 'class="fixchip is-plain"' in banner and "Highlight Missing Fields" not in banner


def test_there_is_no_full_page(store, held):
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    assert "Open full page" not in page
    response = client().get(f"/dispatch/{held}")
    assert response.status_code == 302 and f"open={held}" in response.headers["Location"]


def test_edit_details_opens_from_the_top(store, held):
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    head = page.split('class="dpane-meta"')[1].split("</div>")[0]
    assert "Edit details" in head and f'aria-controls="editform-{held}"' in head
    # A box in it is missing (the dispatch date), so it is open already.
    assert f'id="editform-{held}" hidden' not in page


def test_edit_details_stays_closed_when_nothing_in_it_is_missing(store, held):
    with store:
        store.execute("UPDATE dispatches SET dispatch_date = '2026-08-27', lr_number = 'LR1'")
    db.refresh(store, held)
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    assert f'id="editform-{held}" hidden' in page               # only the email is missing


def test_the_edit_form_saves_the_invoice_total(store, held):
    client().post(f"/dispatch/{held}/edit?next=pane", data={"invoice_total": "2500.50"})
    assert store.execute("SELECT invoice_total FROM dispatches WHERE id = ?", (held,)).fetchone()[0] == "2500.50"


def test_the_name_check_is_settled_by_save_details(store, held):
    """No separate "the name reads right" button any more (5 Oct 2026): the
    Save details that saves everything else is the person reading the name."""
    with store:
        store.execute("UPDATE customers SET name_unchecked = 1")
    db.refresh(store, held)
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    assert 'data-missing="customer_name"' in page and "The name reads right" not in page
    name = store.execute("SELECT name FROM customers").fetchone()[0]
    client().post(f"/dispatch/{held}/edit?next=pane", data={"customer_name": name})
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    assert 'data-missing="customer_name"' not in page


# --- no Uncategorised screen: a Kind picked on the queue is remembered ------------------

def test_there_is_no_uncategorised_screen(store):
    assert client().get("/uncategorised").status_code == 404
    page = client().get("/").get_data(as_text=True)
    assert 'title="Uncategorised"' not in page and "Assign them" not in page


def test_a_kind_picked_on_the_queue_is_learned_for_next_time(store, held):
    """Picking it on one line teaches the rule; another line already waiting on
    the same model is filled in by it straight away."""
    with store:
        for sl in (2, 3):
            store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category_source) "
                          "VALUES (?, ?, 'ZEPHYR NOVA', 1, '')", (held, sl))
        first, second = [r[0] for r in store.execute(
            "SELECT id FROM dispatch_items WHERE item_name = 'ZEPHYR NOVA' ORDER BY id")]
    client().post(f"/dispatch/{held}/item/{first}?next=pane",
                  data={"quantity": "1", "item_name": "ZEPHYR NOVA", "category": "fan"})
    rule = store.execute("SELECT category, source FROM products WHERE pattern = 'ZEPHYR NOVA'").fetchone()
    assert tuple(rule) == ("fan", "manual")
    assert store.execute("SELECT category FROM dispatch_items WHERE id = ?", (second,)).fetchone()[0] == "fan"


def test_saving_a_line_without_changing_its_kind_teaches_nothing(store, held):
    item = store.execute("SELECT id FROM dispatch_items WHERE dispatch_id = ?", (held,)).fetchone()[0]
    before = store.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    client().post(f"/dispatch/{held}/item/{item}?next=pane",
                  data={"quantity": "2", "item_name": "CLIFF BLACK", "category": "fan"})
    assert store.execute("SELECT COUNT(*) FROM products").fetchone()[0] == before


def test_the_mail_log_page(store, held):
    for status, extra in (("sent", {"graph_message_id": "<abc@x>"}), ("dry_run", {}),
                          ("failed", {"error": "Yahoo refused"})):
        db.log_mail(store, held, "FR 1", "a@x.com, b@x.com", "c@x.com", "Subj", "Body",
                    "Invoice FR 1.pdf, LR 7.pdf", status, bcc_addrs="d@x.com", **extra)
    page = client().get("/log").get_data(as_text=True)
    assert "Back to the queue" in page and 'class="ml-icon"' in page
    assert "MailStream Logistics</a>" in page and 'class="ml-sub"' not in page      # no subtitle
    for badge in ('ml-badge ml-sent">sent', 'ml-badge ml-dry_run">dry run', 'ml-badge ml-failed">failed'):
        assert badge in page
    assert "<strong>a@x.com</strong><strong>b@x.com</strong>" in page
    assert "cc c@x.com" in page and "bcc d@x.com" in page
    assert page.count('class="ml-file"') == 6 and "Yahoo refused" in page
    assert f'open={held}' in page and 'class="ml-invoice"' in page


def test_a_handwritten_lr_before_the_courier_is_known_reads_properly(store, held):
    with store:
        store.execute("UPDATE dispatches SET courier_name = '', lr_is_handwritten = 1 WHERE id = ?", (held,))
    db.refresh(store, held)
    reasons = db.get_dispatch(store, held)["hold_reasons"]
    assert "the LR number is handwritten" in reasons and "the the" not in reasons
    with store:
        store.execute("UPDATE dispatches SET courier_name = 'Blue Dart' WHERE id = ?", (held,))
    db.refresh(store, held)
    assert "the Blue Dart LR number is handwritten" in db.get_dispatch(store, held)["hold_reasons"]


def test_a_scan_already_in_the_queue_is_called_a_duplicate(store, held):
    """Not "type it in": the number it would be typed as is refused."""
    with store:
        store.execute("UPDATE dispatches SET invoice_no = '', parse_notes = ? WHERE id = ?",
                      ("the scan reads as invoice MU 262700344, which is already in the queue — "
                       "check whether this is a duplicate", held))
    db.refresh(store, held)
    reasons = db.get_dispatch(store, held)["hold_reasons"]
    assert "MU 262700344, which is already in the queue: remove this copy" in reasons
    assert "type it in" not in reasons.split("already in the queue")[0]
    page = client().get(f"/dispatch/{held}/pane").get_data(as_text=True)
    assert ">Possible duplicate</button>" in page and "Possible duplicate</span>" in page
