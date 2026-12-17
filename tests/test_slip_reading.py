"""5 Oct 2026: a courier slip is never mistaken for an e-way bill, and the LR,
weight and carton count have fallbacks for any courier's paperwork — by label,
and (offered, never kept) by the long number standing alone on the slip. The
Customer email box is gone from the edit form: the TO box is the one place.

The two SM Express bundles of that day are read end to end where present
(tests/sample_invoices/README.md)."""

import pytest

import couriers
import ocr_worker


def client():
    import app as webapp
    return webapp.app.test_client()


SM_SLIP = """BOOKING BRANCH ORIGIN Courier Consignment Note Non Negotiable
SM EXPRESS LOGISTICSPVT.LTD.
SMHouse,PlotNo.61Marol Co-Operative Ind.Estate 71704085
Ph.:022-68420900/11/12/13 Customer A/c N6. 6290048
CIN:U64120MH2006PTC159694·GSTIN:29ABCDE0001F1Z5 E-WAYBILL
No.oiR HX8XT GROSSWt VOL.Wt 26 ChargeableWt. Mode of Payment"""

EWAY = """Part-A Slip
202301004383
-WayBill No:
-Way Bill Date: 03-10-202605:52PM
ReasonforTransportation Outward-Supply
ransporter 29ABCDE0001F1Z5-SMEXPRESSLOGISTICSPRIVATELIMITED"""


def test_a_slip_with_an_e_waybill_box_is_still_a_slip():
    assert not couriers.is_eway_bill(SM_SLIP)
    assert couriers.is_eway_bill(EWAY)
    assert couriers.is_eway_bill("Part-A Slip\nE-WayBill No: 162522114981")


@pytest.mark.parametrize("text, lr", [
    ("LR No: 749214167", "749214167"),
    ("Docket No. 30384813", "30384813"),
    ("CN No:12345678", "12345678"),
    ("Consignment Note No 71704088", "71704088"),
    ("Tracking Number 1234567890", "1234567890"),
    ("Waybill No: 320639054", "320639054"),
    ("AWB No 16446491036", "16446491036"),
    ("E-Way Bill No: 202301004383", ""),             # the e-way bill's, not the courier's
    ("Ack No: 112632785143252", ""),
])
def test_an_lr_after_its_label(text, lr):
    assert couriers.read_labelled_lr(text) == lr


@pytest.mark.parametrize("text, kg", [
    ("ACTUAL WEIGHT(kg) 145.09", "145.09"), ("Charged Wt: 26", "26"), ("Gr. Wt 3 kg", "3"),
    ("NET WT 12.5", "12.5"), ("26 KGS", "26"), ("Our liability Rs.1000 only", ""),
])
def test_a_weight_after_its_label(text, kg):
    assert couriers.read_labelled_weight(text) == kg


@pytest.mark.parametrize("text, boxes", [
    ("NO OF PKGS: 4", "4"), ("TOTAL CARTONS 6", "6"), ("No. of Articles - 2", "2"),
    ("3Boxes:62x33x31", "3"), ("Pkgs 12", "12"), ("BOXESXDIMENSION(LxWxH)cm 62x33", ""),
])
def test_a_carton_count_after_its_label(text, boxes):
    assert couriers.read_labelled_boxes(text) == boxes


def test_the_number_standing_alone_is_offered_not_taken():
    assert couriers.standout_number(SM_SLIP) == "71704085"
    assert couriers.standout_number("Ph 9000000005\nCustomer A/c No 62900459") == ""
    assert couriers.standout_number("OfficeNo:080-26702448,26709947") == ""      # Chittoor's second line
    assert couriers.standout_number("Bangalore 560002\n080-2670 26709947") == ""
    assert couriers.standout_number("To : TIRUPATHI(9000000001)\n9000000005") == ""             # mobiles
    page = {"text": "SOME CARRIER PVT LTD\nConsignment Note\n 55501234 \nPh 0802345678", "words": []}
    read = couriers.read_page(page)
    assert read["lr_number"] == "" and read["lr_guess"] == "55501234"


def test_no_customer_email_box_in_the_edit_form(store, blank_file):
    with store:
        store.execute("INSERT INTO customers (name, match_key, email) VALUES ('X', 'x', 'x@x.com')")
        store.execute("INSERT INTO dispatches (invoice_no, customer_id, customer_name, status, invoice_pdf_path) "
                      "VALUES ('FR 262700001', 1, 'X', 'draft', ?)", (blank_file("i.pdf"),))
    pane = client().get("/dispatch/1/pane").get_data(as_text=True)
    form = pane.split('id="editform-1"', 1)[1].split("</form>", 1)[0]
    assert 'name="customer_email"' not in form and "Customer email" not in form
    assert 'data-field="to"' in pane


# --- the office's SM Express bundles of 5 Oct 2026 -----------------------------------

@pytest.mark.parametrize("name, number, lr, weight", [
    ("oct5_lp_exim.pdf", "LP 262700479", "71704085", "26"),
    ("oct5_mu_zaneta.pdf", "MU262700454", "71704088", "109"),
])
def test_the_sm_slip_gives_its_lr(sample, name, number, lr, weight):
    parsed = ocr_worker._parse(sample(name))
    assert parsed["invoice_no"] == number
    assert parsed["courier_name"] == "SM Express Logistics"
    assert parsed["lr_number"] == lr
    assert parsed["weight_kg"] == weight
    assert parsed["box_count"]                       # the item quantities, said to be a guess


def test_zaneta_items(sample):
    items = ocr_worker._parse(sample("oct5_mu_zaneta.pdf"))["items"]
    assert [(i["item_name"], i["quantity"]) for i in items] == [
        ("HUDDLE", "1"), ("HUDDLE", "3"), ("CUDDLE52WHITE", "1"), ("MAGNUMMATTEWHITE", "2"),
        ("SNUGGLE52-ANTIQUEGOLD", "1")]
