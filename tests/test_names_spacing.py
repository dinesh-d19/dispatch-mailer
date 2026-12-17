"""Customer names come back from a scan with their spaces gone. Put back
from the words a company name is made of, from the name read a second time
(Ship To beside Bill To), and from names the office has already spaced."""

import pytest

import db
import names


@pytest.mark.parametrize("read, spaced", [
    ("VORAELECTRICSERVICEPVTLTD", "VORA ELECTRIC SERVICE PVT LTD"),
    ("DIGITALGADGETS", "DIGITAL GADGETS"),
    ("GIANISRETAIL", "GIANIS RETAIL"),
    ("KATSONAGENCY", "KATSON AGENCY"),
    ("PARAPPATTUTRADINGCOMPANY", "PARAPPATTU TRADING COMPANY"),
    ("ALLIANCEELECTRICMART", "ALLIANCE ELECTRIC MART"),
    ("EXIMSEATINGS", "EXIM SEATINGS"),
    ("THELIGHTSTORY", "THE LIGHT STORY"),
    ("SSRESIDENCY", "SS RESIDENCY"),
])
def test_company_words_put_the_spaces_back(read, spaced):
    assert names.respace(read) == spaced


@pytest.mark.parametrize("name", ["SMART", "LAESPADA", "Anju Sanghvi", "MBS DECOR"])
def test_what_cannot_be_known_is_left_alone(name):
    assert names.respace(name) == name


def test_both_readings_give_their_gaps():
    assert names.merge_spacing("VORAELECTRICSERVICEPVTLTD", "VORA ELECTRICSERVICEPVTLTD") == \
        "VORA ELECTRICSERVICEPVTLTD"
    assert names.merge_spacing("ABC", "XYZ D") == "ABC"            # not the same name: ignored


def test_a_name_the_office_has_spaced_is_learned(store):
    with store:
        store.execute("INSERT INTO customers (name, match_key) VALUES ('RAINFOREST ECHOES', 'rainforestechoes')")
    assert names.respace("RAINFORESTECHOES") == "RAINFORESTECHOES"             # unknown words alone
    assert names.respace("RAINFORESTECHOES", learned=db._name_words(store)) == "RAINFOREST ECHOES"
    with store:
        c = db.ensure_customer(store, "M/S RAINFORESTECHOESDECOR")
    assert c["name"] == "RAINFOREST ECHOES DECOR"


def test_the_parser_reads_bill_to_and_ship_to_together():
    import invoice_parser
    result = {"notes": []}
    invoice_parser._parse_customer(
        "Bill To: Ship To:\nName :M/SVORAELECTRICSERVICEPVTLTD Name :M/S VORA ELECTRICSERVICEPVTLTD\nAddress: x",
        result)
    assert result["customer_name"] == "VORA ELECTRICSERVICEPVTLTD"
    assert names.respace(result["customer_name"]) == "VORA ELECTRIC SERVICE PVT LTD"


@pytest.mark.parametrize("line, name", [
    ("Name M/S SNEPTUNEHOUSE Name :M/SNEPTUNEHOUSE", "NEPTUNE HOUSE"),
    ("Name :M/S SMBSDECORLLP Name :M/SMBSDECORLLP", "MBS DECOR LLP"),
    ("Name :M/S SSRESIDENCY Name :M/S SSRESIDENCY", "SS RESIDENCY"),      # both say it: kept
])
def test_an_s_of_m_s_read_twice_in_one_copy_is_dropped(line, name):
    import invoice_parser
    result = {"notes": []}
    invoice_parser._parse_customer("Bill To: Ship To:\n" + line + "\nAddress: x", result)
    assert names.respace(result["customer_name"]) == name


def test_rupam_novelties():
    assert names.respace("RUPAMNOVELTIES") == "RUPAM NOVELTIES"
