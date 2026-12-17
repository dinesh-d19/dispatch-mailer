"""HSN: the supplier's own tax code decides fan, part or service.

A fan's model name never says "fan" — VIENNA, HAWK, BUDDY — and a part's
often does ("FAN ROD"). The HSN code on the line is the one signal that is not
a guess: the supplier chose it, and the tax on the line depends on it.
"""

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "parsing"))

import pytest

import categorise
import db
import invoice_parser
import mailtext


@pytest.fixture
def patterns(store):
    return db.pattern_map(store)


# --- the rule -----------------------------------------------------------------

@pytest.mark.parametrize("hsn, kind", [
    ("84145120", "fan"),        # ceiling
    ("84145110", "fan"),        # table   — on the BI invoice, HAWK/BUDDY
    ("84145130", "fan"),        # pedestal
    ("84145990", "fan"),        # other fans
    ("84149030", "spare"),      # parts
    ("998736", "service"),      # SAC: installation
    ("8414", None),             # chapter alone covers fans and parts both
    ("", None),
    ("85044090", None),         # something else entirely
])
def test_what_each_code_means(hsn, kind):
    assert categorise.hsn_kind(hsn) == kind


def test_a_fan_is_a_fan_whatever_its_name(patterns):
    assert categorise.categorise("HAWK BLACK", "", patterns, hsn="84145130") == ("fan", "hsn")


def test_a_part_is_never_a_fan_whatever_its_name(patterns):
    """"FAN" in a part's name must not make it a fan — the code says part."""
    cat, _ = categorise.categorise("FAN BLADE SET", "", patterns, hsn="84149030")
    assert cat != "fan"
    assert cat in categorise.SPARE_CATEGORIES


def test_the_code_says_part_and_the_name_says_which(patterns):
    """84149030 is every part there is; "1 No Remote" needs the name."""
    assert categorise.categorise("CHERRY REMOTE", "", patterns, hsn="84149030")[0] == "remote"
    assert categorise.categorise("FAN ROD19MM", "", patterns, hsn="84149030")[0] == "rod"
    assert categorise.categorise("OSC MOTOR", "", patterns, hsn="84149030")[0] == "motor"


def test_an_unnamed_part_goes_out_as_a_spare_instead_of_holding_the_row(patterns):
    assert categorise.categorise("CAPACITOR2UF", "", patterns, hsn="84149030") == \
        ("other_spare", "hsn")


def test_a_service_line_is_a_service(patterns):
    assert categorise.categorise("ERECTION COMMISSIONING", "", patterns, hsn="998736") == \
        ("service", "hsn")


def test_with_no_code_the_names_still_decide(patterns):
    """A scan whose HSN did not survive falls back to what worked before."""
    assert categorise.categorise("VIENNA", "Ceiling Fan", patterns)[0] == "fan"


# --- the motor patterns -------------------------------------------------------

def test_every_shipped_pattern_reaches_the_database(store):
    """The motor seeds were dropped without a word for weeks: INSERT OR IGNORE
    swallowed the CHECK failure from a table older than the category."""
    have = set(db.pattern_map(store))
    for pattern, _ in categorise.seeds():
        assert categorise.match_key(pattern) in have, pattern


def test_an_old_products_table_is_brought_up_to_date(store):
    """A database created before `motor` existed gets it, keeps what it had."""
    with store:
        store.execute("DROP TABLE products")
        store.execute("""CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT, pattern TEXT NOT NULL,
            match_key TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL CHECK (category IN ('fan','rod','remote','canopy','other_spare','service')),
            source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('seed','manual')),
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))""")
        store.execute("INSERT INTO products (pattern, match_key, category) "
                      "VALUES ('Vienna', 'vienna', 'fan')")
    assert db._seed_products(store), "the old table must be heard refusing motor"

    db._migrate_products_categories(store)

    keys = db.pattern_map(store)
    assert keys["vienna"] == "fan"
    assert keys["osc motor"] == "motor"
    assert db._seed_products(store) == []


def test_a_motor_line_can_be_stored(store):
    """Before the rebuild the item table refused `motor` too — the first motor
    ever recognised would have failed the whole invoice."""
    with store:
        store.execute("INSERT INTO dispatches (invoice_no, customer_name, status) "
                      "VALUES ('FR 9', 'X', 'draft')")
        did = store.execute("SELECT MAX(id) FROM dispatches").fetchone()[0]
        store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, hsn, "
                      "category, category_source) VALUES (?, 1, 'OSC MOTOR', '84149030', "
                      "'motor', 'hsn')", (did,))


# --- read off real invoices ----------------------------------------------------

def test_hsn_is_read_off_a_text_invoice(sample):
    items = invoice_parser.parse_invoice(sample("acme-exports_service_line.pdf"))["items"]
    codes = [i["hsn"] for i in items]
    assert codes == ["84145120", "84149030", "998736"]


def test_table_and_pedestal_fans_are_fans(sample, patterns):
    """The BI invoice codes HAWK as 84145130 and BUDDY as 84145110. A rule keyed
    on 84145120 alone would have held both."""
    items = invoice_parser.parse_invoice(sample("acme-exports_bi_series.pdf"))["items"]
    for item in items:
        assert categorise.categorise(item["item_name"], item["description"], patterns,
                                     hsn=item["hsn"])[0] == "fan"


# --- into the mail ---------------------------------------------------------------

@pytest.mark.parametrize("lines, expected", [
    ([(2, "fan")], "2 Nos Fans"),
    ([(1, "fan")], "1 No Fan"),
    ([(1, "motor"), (1, "remote")], "1 No Motor + 1 No Remote"),
    ([(2, "fan"), (1, "motor")], "2 Nos Fans + 1 No Motor"),
])
def test_the_summary_the_mail_carries(lines, expected):
    items = [{"item_name": "x", "quantity": q, "category": c} for q, c in lines]
    assert mailtext.item_summary(items) == expected
