"""Every field of every document the office sent on 5 Oct 2026 (and the LI TECH
pair of 10 Oct), read end to end.

Each row here broke at least once that day: an LR lost to an "E-WAYBILL No."
box, a year read as 2632, the invoice date taken for the invoice number, the
quantities of an askew scan, a waybill's consignment total taken for one
invoice's. Whatever is changed in the reading later, these seven must still
come out exactly so. The PDFs are kept out of git like every sample
(tests/sample_invoices/README.md); without them this file skips.

Cartons: a count off the courier's paperwork where it gives one (Delhivery's
TOTAL NUMBER OF BOXES: 20), otherwise the invoice's quantities added up —
never the number of lines — and said to be a guess.
"""

import pytest

import db
import ocr_worker

GOLDEN = {
    # file: (invoice no, LR, cartons, cartons guessed?, weight, total, dispatch date, [(item, qty)])
    "oct5_bi_laespada.pdf": ("BI 262700288", "320639054", "20", False, "145.09", "25990.00", "04/10/26",
                             [("CLIFFBLACK", "2")]),
    "oct5_fr_laespada.pdf": ("FR 262703033", "320639054", "20", False, "145.09", "186410.01", "04/10/26",
                             [("RACE(DC)MATTEWHITE", "9"), ("MICRONMATTEWHITE", "2"), ("NIZAMANTIQUEBRASS", "5"),
                              ("CLASSIC", "1"), ("CLASSIC", "1")]),
    "oct5_bi_newindia.pdf": ("BI 262700287", "71704081", "2", True, "", "29990.01", "",
                             [("DIANA", "2")]),
    "oct5_fr_newindia.pdf": ("FR 262703031", "71704081", "12", True, "", "181440.02", "",
                             [("ATOMWALLMOUNT", "3"), ("MAGNUMMATTEWHITE", "3"), ("RITZ52MATTEWHITE", "3"),
                              ("PHOENIX52WALNUT", "3")]),
    "oct5_fr_arihant.pdf": ("FR 262703034", "30384813", "6", True, "3", "10799.98", "",
                            [("REMOTELCD1.8+1.8UF", "4"), ("REMOTE DAZZLE", "1"), ("DOMEAVALON", "1")]),
    # The 2 cartons are read off the circle on the slip since 8 Dec 2026 — the
    # office sent 2 — no longer the invoice's quantities added up.
    "oct5_lp_exim.pdf": ("LP 262700479", "71704085", "2", False, "26", "27490.00", "",
                         [("CLOUD", "1"), ("CARIBBEAN-NATURALRATTAN", "1")]),
    "oct5_mu_zaneta.pdf": ("MU262700454", "71704088", "8", True, "109", "167944.01", "",
                           [("HUDDLE", "1"), ("HUDDLE", "3"), ("CUDDLE52WHITE", "1"), ("MAGNUMMATTEWHITE", "2"),
                            ("SNUGGLE52-ANTIQUEGOLD", "1")]),
    # LI TECH (10 Oct 2026): one Delhivery lorry on two invoices. The BI total
    # was printed "Total lnvoice Amount" (a small l) and lost, so the joined mail
    # carried the FR's total alone.
    "oct5_fr_litech.pdf": ("FR 262703006", "320563925", "2", False, "21.08", "23992.50", "01/10/26",
                           [("CARIBBEAN-NATURALRATTAN", "1")]),
    "oct5_bi_litech.pdf": ("BI 262700281", "320563925", "2", False, "21.08", "26242.50", "01/10/26",
                           [("BASIL", "1")]),
    # SHUBH HOME (15 Oct 2026): row 13, KAMAL 52 MATTE WHITE, had its quantity
    # read "1-" and was taken for the wrapped name of row 12 above it.
    "oct15_lp_shubh.pdf": ("LP 262700513", "71829042", "38", False, "", "585320.02", "",
                           [("PRO-BRUSHGOLD", "1"), ("TWINZ-SINGLE(WALLMOUNT/ CEILING)", "2"),
                            ("DARKSHADOW-FANDELIER", "2"), ("CLASSIC", "1"), ("CLOUD", "5"), ("ALASKA", "3"),
                            ("TIFFANY", "1"), ("VENETIANBLACK-FANDELIER", "1"), ("DARKKNIGHT", "2"),
                            ("MICRONLEDMODRENOAK", "5"), ("DIANA", "2"), ("HUGGER52-MATTEBLACK", "1"),
                            ("KAMAL52MATTEWHITE", "1"), ("EDGE-BLACK", "2"), ("CHERRY", "1"), ("BUDDY", "1"),
                            ("LOOP42MATTEWHITE", "2"), ("CHAKRA28", "1"), ("REMOTEMAPLE/PINE", "1"),
                            ("REMOTELCD2+2.5UF", "1"), ("INVENTOSLIMMOTOR", "1"), ("INVENTOSLIMLEDPLATE", "1")]),
    # 16 Oct 2026: LA ESPADA's tax invoice with another lorry's Delhivery
    # waybill behind it (BI 262700317 to N.K. TRADERS). The invoice's own fields
    # are read and stand; the mismatch is reported (test_document_mismatch.py).
    "oct16_mismatch.pdf": ("FR 262703204", "321345024", "3", False, "15.06", "13995.00", "15/10/26",
                           [("ELEGANCE", "1")]),
    # 17 Oct 2026: the right waybill, held as a mismatch only because it names a
    # person "Shubham, ShubhamWakchaure" where the invoice says "MR
    # ShubhamWakchaure". The waybill names this invoice: they agree.
    "oct17_fr_shubham.pdf": ("FR262703249", "321412527", "2", False, "10.8", "40607.46", "16/10/26",
                             [("TWINKLE", "1"), ("FANRODSPARKLE/TWINKLE/VOGUE 26MM", "29"),
                              ("DELIVERYCHARGES.", "1")]),
    # 28 Oct 2026: LA ESPADA again, FR + BI on one Delhivery lorry. The BI scan
    # read its "Qty" heading as "Qly" and lost both quantities, so its table was
    # never found and the joined mail went out with the FR's ten lines alone.
    "oct28_bi_laespada.pdf": ("BI 262700352", "321953656", "18", False, "140.0", "57980.01", "27/10/26",
                              [("DIANA", "3"), ("CLIFFBLACK", "1")]),
    "oct28_fr_laespada.pdf": ("FR 262703456", "321953656", "18", False, "140.0", "181430.02", "27/10/26",
                              [("PHOENIX52MATTEBLACK", "2"), ("PHOENIX38MATTEBLACK", "1"), ("EDGE-BLACK", "1"),
                               ("MICRONLEDMODRENOAK", "1"), ("MICRONLEDMODRENOAK", "1"),
                               ("MICRONLEDMODRENOAK", "1"), ("MICRONLEDMODRENOAK", "1"),
                               ("PROPELLERMATTEBLACK", "2"), ("KAMAL52ANTIQUEBRASS", "2"), ("PENGUIN", "2")]),
    # 29 Oct 2026: DIGITAL GADGETS, FR + BI on one Delhivery lorry, not joined.
    # The FR went through the scanner 33px askew across its heading, so the
    # table was never found; its name read "DIGITALGADGETS Ship To:"; and both
    # totals were printed on the line under their label.
    "oct29_bi_digital.pdf": ("BI 262700358", "322014954", "9", False, "57.8", "28188.01", "28/10/26",
                             [("CLIFFBLACK", "2")]),
    "oct29_fr_digital.pdf": ("FR 262703485", "322014954", "9", False, "57.8", "89958.00", "28/10/26",
                             [("RITZ52MATTEWHITE", "3"), ("RITZ52MATTEBROWN", "1"), ("LOOP42MATTEWHITE", "1"),
                              ("RACE(DC)MATTEBLACK", "1"), ("CLOUD", "1")]),
}
# The one document here whose courier slip belongs to another invoice.
MISMATCHED = {"oct16_mismatch.pdf": {"invoice": ["FR 262703204", "BI 262700317"],
                                     "customer": ["LAESPADA", "N.K.TRADERS"]}}
INVOICE_DATES = {"oct5_fr_litech.pdf": "01-10-2026", "oct5_bi_litech.pdf": "01-10-2026",
                 "oct15_lp_shubh.pdf": "13-10-2026", "oct16_mismatch.pdf": "15-10-2026",
                 "oct17_fr_shubham.pdf": "16-10-2026",
                 "oct28_bi_laespada.pdf": "27-10-2026", "oct28_fr_laespada.pdf": "27-10-2026",
                 "oct29_bi_digital.pdf": "28-10-2026", "oct29_fr_digital.pdf": "28-10-2026"}
# What a Delhivery waybill covering several invoices says they come to together.
CONSIGNMENT_TOTALS = {"oct5_fr_laespada.pdf": "212400.01", "oct5_bi_laespada.pdf": "212400.01",
                      "oct5_fr_litech.pdf": "50235.0", "oct5_bi_litech.pdf": "50235.0",
                      "oct28_bi_laespada.pdf": "239410.03", "oct28_fr_laespada.pdf": "239410.03",
                      "oct29_bi_digital.pdf": "118146.01", "oct29_fr_digital.pdf": "118146.01"}

_read = {}


def read(sample, name):
    if name not in _read:
        _read[name] = ocr_worker._parse(sample(name))
    return _read[name]


@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_every_field(sample, name):
    number, lr, boxes, guessed, weight, total, date, items = GOLDEN[name]
    parsed = read(sample, name)
    got = (parsed["invoice_no"], parsed["lr_number"], parsed["box_count"], bool(parsed["box_count_estimated"]),
           parsed["weight_kg"], parsed["invoice_total"], parsed["dispatch_date_from_waybill"],
           [(i["item_name"], i["quantity"]) for i in parsed["items"]])
    assert got == GOLDEN[name]
    assert parsed["invoice_date"] == INVOICE_DATES.get(name, "03-10-2026")
    assert parsed.get("consignment_total", "") == CONSIGNMENT_TOTALS.get(name, "")
    assert not any("could not be worked out" in n for n in parsed["notes"])     # no step tripped
    assert not any("a line may have been missed" in n for n in parsed["notes"])  # items add up
    # The invoice and its courier slip agree — except where they do not.
    assert (parsed.get("document_mismatch") or {}) == MISMATCHED.get(name, {})
    assert not any(n.startswith("no courier document was recognised") for n in parsed["notes"]
                   if parsed["courier_name"])


@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_a_guessed_count_is_the_quantities_added_up(sample, name):
    parsed = read(sample, name)
    if parsed["box_count_estimated"]:
        assert int(parsed["box_count"]) == sum(int(i["quantity"]) for i in parsed["items"])
        assert int(parsed["box_count"]) != len(parsed["items"]) or all(i["quantity"] == "1" for i in parsed["items"])


def test_every_customer_name_is_clean(sample):
    for name in GOLDEN:
        assert "SHIP" not in read(sample, name)["customer_name"].upper()


def test_no_customer_name_keeps_its_honorific(sample):
    for name in GOLDEN:
        assert "M/S" not in read(sample, name)["customer_name"].upper().replace(" ", "")
