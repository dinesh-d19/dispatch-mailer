"""What every mail carries by default (1 Oct 2026): the CC from Settings, the
Sir / Madam greeting, the closing line naming the courier, and the quick
dispatch dates on the pane."""

import pytest

import db
import mailer
import mailtext


def client():
    import app as webapp
    return webapp.app.test_client()


@pytest.fixture
def dispatch(store, blank_file):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email, cc_emails) "
                      "VALUES ('VILLAGE MODES', 'villagemodes', 'v@example.com', 'acc@example.com')")
        store.execute(
            "INSERT INTO dispatches (invoice_no, invoice_date, dispatch_date, customer_id, customer_name, "
            "status, courier_name, lr_number, box_count, weight_kg, invoice_total, invoice_pdf_path, "
            "lr_copy_path) VALUES ('BI 1', '2026-08-26', '2026-08-26', 1, 'VILLAGE MODES', 'draft', "
            "'PK Travels', '71703564', 1, '10', '1000.00', ?, ?)", (blank_file("i.pdf"), blank_file("l.pdf")))
        did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
        store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, "
                      "category_source) VALUES (?, 1, 'CLIFF BLACK', 1, 'fan', 'hsn')", (did,))
    db.refresh(store, did)
    return did


# --- the default CC -----------------------------------------------------------------

def test_every_mail_copies_the_default_cc_first(store, dispatch):
    assert db.get_settings(store)["default_cc"] == "ops@example.com"
    assert mailer.build(store, dispatch)["cc"] == ["ops@example.com", "acc@example.com"]


def test_more_ccs_go_beside_it_and_it_is_never_doubled(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={
        "to": "v@example.com", "cc": "ops@example.com, sales@example.com"})
    assert mailer.build(store, dispatch)["cc"] == ["ops@example.com", "sales@example.com"]


def test_clearing_this_mails_ccs_keeps_the_default(store, dispatch):
    client().post(f"/dispatch/{dispatch}/recipients?next=pane", data={"to": "v@example.com", "cc": ""})
    assert mailer.build(store, dispatch)["cc"] == ["ops@example.com"]


def test_the_pane_shows_it_fixed_and_does_not_save_it_as_the_mails_own(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert '<span class="tag-fixed" title="On every mail — change it on Settings">ops@example.com</span>' in page
    assert 'data-value="ops@example.com"' not in page            # not a removable chip
    assert 'name="cc" value="acc@example.com"' in page


def test_settings_changes_it(store, dispatch):
    page = client().get("/settings").get_data(as_text=True)
    assert 'name="default_cc"' in page and "ops@example.com" in page
    client().post("/settings", data={**_settings_form(store), "default_cc": "a@example.com; not-an-address"})
    assert db.get_settings(store)["default_cc"] == "a@example.com"
    assert mailer.build(store, dispatch)["cc"] == ["a@example.com", "acc@example.com"]
    client().post("/settings", data={**_settings_form(store), "default_cc": ""})
    assert mailer.build(store, dispatch)["cc"] == ["acc@example.com"]


def _settings_form(store):
    settings = db.get_settings(store)
    return {key: settings.get(key) or "" for key in ("from_address", "from_name", "signature")}


# --- the wording --------------------------------------------------------------------

def test_sir_or_madam_and_the_closing_line_with_the_courier(store, dispatch):
    body = mailer.build(store, dispatch)["body"]
    assert body.startswith("Dear Sir / Madam,\n\nYour consignment has been dispatched")
    closing = "Please refer to the attached Invoice and PK Travels Document for your reference."
    assert closing in body
    after = body.split(closing, 1)[1]
    assert after.startswith(f"\n\n{mailtext.SPACER}\nRegards,")        # two blank lines, then Regards


def test_the_html_keeps_both_blank_lines(store, dispatch):
    html = mailtext.to_html(mailer.build(store, dispatch)["body"])
    closing = html.split("for your reference.", 1)[1]
    assert mailtext.SPACER in closing.split("Regards,", 1)[0]


# --- freight never holds a mail -----------------------------------------------------

@pytest.mark.parametrize("freight", ["", "0", "0.00", "N/A", "Direct"])
def test_any_freight_leaves_the_mail_ready(store, dispatch, freight):
    with store:
        store.execute("UPDATE dispatches SET freight_amount = ? WHERE id = ?", (freight, dispatch))
    db.refresh(store, dispatch)
    mail = mailer.build(store, dispatch)
    assert mail["problem"] is None
    assert db.get_dispatch(store, dispatch)["status"] == "ready"           # nothing held


# --- the dispatch date's quick buttons ----------------------------------------------

def test_today_and_yesterday_beside_the_dispatch_date(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    box = page.split('name="dispatch_date"', 1)[1].split("</label>", 1)[0]
    assert 'onclick="setDispatchDate(this, 0)" title="Today (IST)">Today</button>' in box
    assert 'onclick="setDispatchDate(this, 1)" title="Yesterday (IST)">Yest.</button>' in box
    assert 'onclick="pickDispatchDate(this)"' in box                    # the calendar, still there


# --- the dispatch date reads DD/MM/YY (5 Oct 2026) -----------------------------------

def test_the_short_date():
    import fmt
    assert fmt.date_short("2026-10-05") == "05/10/26"
    assert fmt.date_short("") == "" and fmt.date_short(None) == ""


def test_the_box_shows_dd_mm_yy(store, dispatch):
    page = client().get(f"/dispatch/{dispatch}/pane").get_data(as_text=True)
    assert ('<input type="text" name="dispatch_date" class="date-short" value="26/08/26"' in page)
    assert 'placeholder="DD/MM/YY"' in page


@pytest.mark.parametrize("typed, kept", [
    ("05/10/26", "2026-10-05"), ("5/10/2026", "2026-10-05"), ("2026-10-05", "2026-10-05"),
])
def test_a_typed_short_date_is_saved(store, dispatch, typed, kept):
    client().post(f"/dispatch/{dispatch}/edit?next=pane", data={"dispatch_date": typed})
    assert store.execute("SELECT dispatch_date FROM dispatches WHERE id = ?", (dispatch,)).fetchone()[0] == kept


def test_a_date_that_is_no_date_is_said_and_not_saved(store, dispatch):
    page = client().post(f"/dispatch/{dispatch}/edit?next=pane",
                         data={"dispatch_date": "32/13/26"}).get_data(as_text=True)
    assert "“32/13/26” is not a dispatch date — write it DD/MM/YY, e.g. 05/10/26" in page
    assert store.execute("SELECT dispatch_date FROM dispatches WHERE id = ?", (dispatch,)).fetchone()[0] == "2026-08-26"


def test_the_queue_carries_the_unsaved_changes_question(store, dispatch):
    page = client().get(f"/?open={dispatch}").get_data(as_text=True)
    assert "You have unsaved changes. Please save the details before proceeding." in page
    assert 'data-unsaved="save">Save Details' in page and 'data-unsaved="discard">Discard Changes' in page


# --- Total Items in title case ------------------------------------------------------

@pytest.mark.parametrize("invoiced, written", [
    ("REMOTE CUDDLE", "Remote Cuddle"),
    ("REMOTE LCD 1.8+1.8UF", "Remote Lcd 1.8+1.8uf"),
    ("LED DRIVE 45 WFORCRYS/ZEPH", "Led Drive 45 Wforcrys/Zeph"),
    ("MOTOR VIENNA 48", "Motor Vienna 48"),
])
def test_spare_names_in_title_case(invoiced, written):
    assert mailtext.title_case(invoiced) == written


def test_the_total_items_box_title_cases_every_spare(store, dispatch):
    with store:
        store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, "
                      "category_source) VALUES (?, 2, 'LED DRIVE 45 WFORCRYS/ZEPH', 1, 'other_spare', 'hsn')", (dispatch,))
    db.refresh(store, dispatch)
    body = mailer.build(store, dispatch)["body"]
    assert "1 No Fan\n1 No Led Drive 45 Wforcrys/Zeph" in body
    # The invoice's own line is left as invoiced; only the mail is written softer.
    assert store.execute("SELECT item_name FROM dispatch_items WHERE sl_no = 2").fetchone()[0] == \
        "LED DRIVE 45 WFORCRYS/ZEPH"
