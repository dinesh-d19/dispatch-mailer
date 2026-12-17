"""The wording, measured against the office's own template.

The layout is Acme_Dispatch_Invoice.docx: a greeting, one sentence, an
optional Note, and a two-column table — Total Items, Total Cartons, Logistics Partner,
LR No./ Date, and a freight row for the couriers who are billed freight. It
replaced the earlier "Dispatch Abstract" wording on 25 Sep 2026.

The worked example is LP262700362, SHUBH HOME FURNISHINGS, which is the very
invoice the template's example was written from — with two corrections the
documents themselves make. The example says 10 cartons; the SM Express docket
has "No of Pcs" circled as 6 (10 is the number of item lines). The example's
freight, Rs. 13620.05, is the invoice's own total; the docket's charges box is
blank, so the freight is the office's rate — 64 kg at Rs. 20, plus 0.2% of the
invoice as insurance, plus 18% GST: Rs. 1542.54.

The rules still carried over from the seven real mails:

  * fans are aggregated onto one line; every spare is named on its own line
  * the summary joins categories with " + ", and only "Fan" takes a plural
"""

import db
import mailtext

SHUBH_ITEMS = [
    ("REMOTE PROPELLER DC MOTOR", 1, "remote"), ("REMOTE LCD 2+2.5UF", 1, "remote"),
    ("MOTOR HUMANOID", 1, "motor"), ("ORBIT MAIN MOTOR", 1, "motor"),
    ("HAWK DISPLAY PCB", 1, "other_spare"), ("MOTOR LOGAN", 2, "motor"),
    ("MOTOR PLUTO", 1, "motor"), ("MOTOR CHERRY", 1, "motor"),
    ("REMOTE AVALON", 2, "remote"), ("LED STRIP", 1, "other_spare"),
    ("MAINTENANCE OR REPAIR SERVICES", 3, "service"),
]

SHUBH_MAIL = """Dear Sir / Madam,

Your consignment has been dispatched from Bangalore. Details are as follows.

Total Items
1 No Remote Propeller Dc Motor
1 No Remote Lcd 2+2.5uf
1 No Motor Humanoid
1 No Orbit Main Motor
1 No Hawk Display Pcb
2 Nos Motor Logan
1 No Motor Pluto
1 No Motor Cherry
2 Nos Remote Avalon
1 No Led Strip

Total Cartons
6

Logistics Partner
SM Express Logistics

LR No./ Date
71644940
13-08-2026

Freight Charges (To Be Paid To Logistics Partner)
₹ 1543/-

Please refer to the attached Invoice and SM Express Logistics Document for your reference.

​
Regards,
Vinay Sarode"""

NOTE = ("1 No Humanoid Fan which was received back after repair work now being "
        "sent back and also 2 Nos Motor Replacement which was received for defective.")


def _render(courier="SM Express Logistics", note="", charge="1542.54", items=SHUBH_ITEMS,
            boxes=6, lr="71644940", customer="SHUBH HOME FURNISHINGS"):
    settings = {**db.DEFAULT_SETTINGS, **db._courier_defaults()}
    dispatch = {
        "customer_name": customer, "dispatch_location": "Bangalore",
        "invoice_total": "13620.05", "courier_charge": charge, "box_count": boxes,
        "invoice_no": "LP262700362", "invoice_date": "2026-08-13", "dispatch_date": "",
        "lr_number": lr, "courier_name": courier, "weight_kg": "64",
        "freight_amount": "", "repair_note": note,
    }
    lines = [{"item_name": n, "quantity": q, "category": c} for n, q, c in items]
    values = mailtext.values_for(dispatch, lines, None, signature="Vinay Sarode")
    return mailtext.render(db.template_for(settings, "mail_body", courier), values).strip()


def test_the_shubh_home_mail_matches_the_template():
    assert _render() == SHUBH_MAIL


def test_the_subject_is_the_templates():
    assert db.HOUSE_SUBJECT == "Acme Dispatch Information"


def test_a_note_goes_above_the_table():
    mail = _render(note=NOTE)
    assert "Details are as follows.\n\nNote:\n" + NOTE + "\n\nTotal Items\n" in mail


def test_no_note_leaves_no_trace():
    """Not a blank Note:, not an empty line where it would have been."""
    mail = _render(note="")
    assert "Note" not in mail
    assert "follows.\n\nTotal Items" in mail


def test_services_are_not_listed_as_items():
    assert "MAINTENANCE" not in _render()


def test_blue_dart_and_professional_have_no_freight_row():
    """No freight is worked out for them, so there is no charge to print."""
    for courier in ("Blue Dart", "The Professional Couriers"):
        assert "Freight" not in _render(courier=courier, charge="")


def test_the_courier_is_named_as_the_office_names_it():
    assert "Logistics Partner\nProfessional\n" in _render(courier="The Professional Couriers", charge="")
    assert "Logistics Partner\nDelhivery Transport\n" in _render(courier="Delhivery")


def test_an_lr_with_a_slash_keeps_it():
    assert "LR No./ Date\nNTPT/287569\n13-08-2026" in _render(lr="NTPT/287569")


def test_fans_are_counted_together_and_spares_named():
    mail = _render(items=[("TWISTER", 2, "fan"), ("CLOUD", 1, "fan"), ("MOTOR LOGAN", 1, "motor")])
    assert "Total Items\n3 Nos Fans\n1 No Motor Logan\n" in mail


def test_a_company_is_addressed_as_m_s_and_a_contact_by_name():
    assert mailtext.partner_name(None, {"customer_name": "SHUBH HOME FURNISHINGS"}) == \
        "M/S SHUBH HOME FURNISHINGS"
    assert mailtext.partner_name(None, {"customer_name": "M/S Katson Agency"}) == "M/S Katson Agency"
    ravi = {"name": "X", "contact_name": "Ravi Kumar", "contact_title": "Mr."}
    assert mailtext.partner_name(ravi, {"customer_name": "X"}) == "Mr. Ravi"


def test_freight_is_written_in_rupees():
    assert mailtext.freight_rs("1542.54") == "₹ 1543/-"
    assert mailtext.freight_rs("5733.00") == "₹ 5733/-"
    assert mailtext.freight_rs("") == ""


# --- as the customer sees it -------------------------------------------------

def test_it_goes_out_as_the_templates_table():
    html = mailtext.to_html(_render(note=NOTE))
    for label in ("Total Items", "Total Cartons", "Logistics Partner", "LR No.<br>Date",
                  "Freight Charges (To Be Paid To Logistics Partner)"):
        assert f"font-weight:bold;\">{label}</td>" in html
    assert html.count("<table") == 1
    assert "1 No Motor Humanoid<br>\n1 No Orbit Main Motor" in html
    assert "<b>Note:</b><br>\n<i>1 No Humanoid Fan" in html
    assert "Regards,<br>\nVinay Sarode" in html


def test_whatever_is_typed_is_escaped():
    html = mailtext.to_html("Dear <script>x</script>,\n\nCourier\nA & B\n")
    assert "<script>" not in html and "A &amp; B" in html


# --- the helpers the wording is built from ------------------------------------

def test_only_fan_takes_a_plural():
    """"23 Nos Fans", but "2 Nos Motor" and "2 Nos Remote"."""
    assert mailtext.item_summary(
        [{"item_name": "x", "quantity": 23, "category": "fan"}]) == "23 Nos Fans"
    assert mailtext.item_summary(
        [{"item_name": "x", "quantity": 2, "category": "motor"}]) == "2 Nos Motor"
    assert mailtext.item_summary(
        [{"item_name": "x", "quantity": 1, "category": "remote"}]) == "1 No Remote"


def test_categories_are_joined_with_a_plus():
    got = mailtext.item_summary([
        {"item_name": "a", "quantity": 2, "category": "fan"},
        {"item_name": "b", "quantity": 2, "category": "motor"}])
    assert got == "2 Nos Fans + 2 Nos Motor"


def test_one_carton_is_a_package_and_more_is_a_number():
    assert mailtext.cartons(1) == "1 Package"
    assert mailtext.cartons(24) == "24"
    assert mailtext.cartons(0) == ""


def test_each_carrier_is_named_three_ways():
    """The docket says THE PROFESSIONAL COURIERS, the sentence says
    Professional; the waybill says Delhivery, the freight line says Delhivery
    Transport; SM Express Logistics shortens only on the freight line."""
    assert mailtext.courier_mail_name("The Professional Couriers") == "Professional"
    assert mailtext.courier_mail_name("Delhivery") == "Delhivery Transport"
    assert mailtext.courier_freight_name("Delhivery") == "Delhivery Transport"
    assert mailtext.courier_freight_name("SM Express Logistics") == "SM Express"
    assert mailtext.courier_mail_name("Blue Dart") == "Blue Dart"


def test_freight_is_written_the_way_the_office_writes_it():
    assert mailtext.freight_plain("5733") == "5733/-"
    assert mailtext.freight_plain("2781.00") == "2781/-"
    assert mailtext.freight_plain("") == ""
