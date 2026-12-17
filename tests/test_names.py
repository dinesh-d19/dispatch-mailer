"""Putting the spaces back into a name OCR ran together.

The name is what the customer reads at the top of their mail. Recognition
returns a whole phrase in one box with the spaces gone, and a queue where every
single row demands the same correction is a queue nobody finishes.
"""

import names


def test_company_words_are_split_off():
    assert names.respace("PREMIOENTERPRISES") == "PREMIO ENTERPRISES"
    assert names.respace("SSRESIDENCY") == "SS RESIDENCY"
    assert names.respace("BAGYASENTERPRISES.") == "BAGYAS ENTERPRISES"


def test_splitting_recurses_through_several_words():
    assert names.respace("THELIGHTSTORY") == "THE LIGHT STORY"


def test_a_capital_mid_word_is_a_boundary_the_recogniser_kept():
    assert names.respace("MaterialStudio") == "Material Studio"
    assert names.respace("SumangaliEnterprises LLP") == "Sumangali Enterprises LLP"


def test_an_ampersand_is_spaced_out():
    assert names.respace("MVPATEL&CO") == "MVPATEL & CO"
    assert names.respace("A&BENTERPRISES") == "A & B ENTERPRISES"


def test_suffixes_are_taken_in_order():
    assert names.respace("MACJSURATPVTLTD") == "MACJSURAT PVT LTD"


def test_a_name_that_cannot_be_split_is_left_alone():
    """LAESPADA could be LA ESPADA or LAES PADA. Nothing here pretends to
    know, which is why the row still asks a person to confirm."""
    assert names.respace("LAESPADA") == "LAESPADA"
    assert names.respace("MANGALDEEP") == "MANGALDEEP"


def test_a_name_already_spaced_is_untouched():
    for name in ("SS RESIDENCY", "The Light Story", "M V Patel and Co"):
        assert names.respace(name) == name


def test_a_company_word_alone_is_the_whole_name():
    """"STORES" is not a suffix of something, it is the name."""
    assert names.respace("STORES") == "STORES"


def test_blank_stays_blank():
    assert names.respace("") == ""
    assert names.respace(None) == ""
