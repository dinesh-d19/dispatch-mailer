"""The SM slip's circled pieces and chargeable weight (8 Dec 2026).

Both are written by hand inside a hand-drawn circle. On the live server 107 of
132 SM consignments since 13 Nov had their carton count guessed from the
invoice instead of read, and 32 of those guesses were corrected by hand. The
circle defeats the page-level reading: the heading it is drawn through comes
back as "No.oiR" or nothing, and the figure inside is missed or read as a
Chinese character.

What these tests hold is the rule that matters more than the reading itself: a
figure is offered only when it is read with confidence and nothing else in the
cell says otherwise. A slip that cannot be read cleanly stays blank, which
asks a question; a wrong figure would not.
"""

import pytest

import invoice_parser
import scan_reader
import sm_express_parser as sm


def _word(text, x0, top, width=60, height=20):
    return {"text": text, "x0": x0, "x1": x0 + width, "top": top, "bottom": top + height}


def _slip(*extra):
    """The printed grid's two dependable headings, GROSS Wt and VOL.Wt."""
    return {"width": 1654.0, "height": 2339.0,
            "words": [_word("GROSSWt", 780, 275), _word("VOL.Wt", 890, 276), *extra]}


def _reading(digits, confidence=0.95, share=1.0):
    return {"digits": digits, "confidence": confidence, "share": share}


def _reader(detected=(), cell=None, calls=None):
    def figure(spec):
        if calls is not None:
            calls.append(spec)
        return {"detected": list(detected), "cell": cell, "cell_refused": ""}
    return figure


def test_one_sure_reading_is_taken():
    assert sm.circled_figure(_slip(), _reader([_reading("12")]), "pieces") == "12"


def test_both_readings_agreeing_is_taken():
    assert sm.circled_figure(_slip(), _reader([_reading("6")], _reading("6")), "pieces") == "6"


def test_two_readings_that_disagree_give_nothing():
    """14 with its 4 joined to the circle reads as 1 from the cell alone."""
    assert sm.circled_figure(_slip(), _reader([_reading("14")], _reading("1")), "pieces") == ""


def test_an_unsure_reading_that_disagrees_still_vetoes():
    """The detector's box said 14, faintly; the cell said 1, firmly. The faint
    reading is not believed — but it is enough to doubt the firm one."""
    figure = _reader([_reading("14", confidence=0.04, share=0.1)], _reading("1", 0.7))
    assert sm.circled_figure(_slip(), figure, "pieces") == ""


@pytest.mark.parametrize("reading", [
    _reading("12", confidence=0.3),          # not sure of the digits
    _reading("6", share=0.01),               # the best digit for a scribble
    _reading("1234"),                        # no slip carries 1234 pieces
    _reading("07"),                          # nor a figure with a leading zero
    _reading(""),
])
def test_a_reading_the_figure_cannot_be_is_refused(reading):
    assert sm.circled_figure(_slip(), _reader([reading]), "pieces") == ""


def test_a_four_figure_weight_is_allowed():
    assert sm.circled_figure(_slip(), _reader([_reading("1080")]), "weight") == "1080"


def test_no_grid_no_reading():
    """Without GROSS Wt and VOL.Wt there is nothing to measure the cell by,
    and the engine is not asked at all."""
    calls = []
    page = {"width": 1654.0, "height": 2339.0, "words": [_word("GROSSWt", 780, 275)]}
    assert sm.circled_figure(page, _reader([_reading("2")], calls=calls), "pieces") == ""
    assert calls == []


def test_a_failing_reader_is_a_blank_not_an_error():
    def broken(spec):
        raise RuntimeError("engine fell over")
    assert sm.circled_figure(_slip(), broken, "weight") == ""


def test_the_cells_sit_either_side_of_gross_weight():
    calls = []
    sm.circled_figure(_slip(), _reader(calls=calls), "pieces")
    sm.circled_figure(_slip(), _reader(calls=calls), "weight")
    pieces, weight = calls
    gross = 780 / 1654.0
    assert pieces["cell"][1] < gross < weight["cell"][0]
    # The row the figure is written in starts at the heading's foot.
    assert pieces["cell"][2] == pytest.approx(295 / 2339.0)


def test_a_figure_already_read_is_not_read_again():
    """The page-level reading still comes first; the second look is for blanks."""
    calls = []
    page = _slip(_word("No of Pcs", 600, 275), _word("Chargeable Wt", 1000, 276),
                 _word("2", 615, 320, width=20), _word("26", 1010, 322, width=30))
    zoom = lambda box: []
    zoom.figure = _reader([_reading("9")], calls=calls)
    read = sm.read(page, zoom=zoom)
    assert (read["box_count"], read["weight_kg"]) == ("2", "26")
    assert calls == []


# Real slips: (pieces, chargeable weight) as written on them. "" where
# today's reading declines — those may be read one day, but never as anything
# other than the figure written.
SLIPS = {
    "courier_sm_handwritten.pdf": (("", "1"), ("", "12")),
    "courier_sm_shubh_home.pdf": ("6", ("", "64")),
    "courier_sumangali.pdf": (("", "12"), "135"),
    "docket_only_sumangali.pdf": ("1", "3"),
    "oct5_bi_newindia.pdf": (("", "14"), ("", "208")),
    "oct5_lp_exim.pdf": ("2", "26"),
    "oct5_mu_zaneta.pdf": (("", "8"), "109"),
    # Checked by eye against the slip (8 Dec 2026). The first two had been
    # guessed from the invoice as 1 and 5 cartons.
    "bi_scan_village_modes.pdf": ("10", ("", "143")),
    "bundle_all_scanned.pdf": ("7", ("", "172")),
    "invoice_two_page_items.pdf": ("15", ("", "259")),
    "nov4_lp_exim.pdf": (("", "6"), "58"),
    # The 9 Dec 2026 uploads, checked by eye against the slips. Three had been
    # read wrong: 18 cartons (18 kg), 1 kg (14) and 16 kg (116) — the last is
    # blanked when stored, too light for nine fans (test_dec9_reading).
    "dec9_nb_srikrishna.pdf": (("", "1"), ("", "18")),
    "dec9_mu_amalgus.pdf": (("", "1"), ("", "14")),
    "dec9_lp_sumangali.pdf": (("", "9"), ("", "16", "116")),
    "dec9_fr_laxmi.pdf": (("", "1"), ("", "17")),
    "dec9_fr_newindia.pdf": (("", "2"), ("", "19")),
    "dec9_lp_exim.pdf": (("", "1"), ("", "15")),
    "dec9_lp_mbs.pdf": (("", "5"), ("", "67")),
    "dec9_mu_rupam.pdf": (("", "2"), ("", "26")),
    # 10 Dec 2026: read as 20 kg — a "20" off the LR down the slip's edge.
    "dec11_nb_shivaay.pdf": (("", "1"), ("", "1")),
}


def _allowed(expected):
    return expected if isinstance(expected, tuple) else (expected,)


@pytest.mark.skipif(not scan_reader.available(), reason="OCR is not installed")
@pytest.mark.parametrize("filename", sorted(SLIPS))
def test_real_slips_are_read_or_left_blank(sample, filename):
    pieces, weight = SLIPS[filename]
    parsed = invoice_parser.parse_invoice(
        sample(filename), ocr=scan_reader.read_pages, read_top=scan_reader.read_top_strip,
        read_zoom=scan_reader.read_zoom, read_figure=scan_reader.read_figure)
    scan_reader.forget()
    assert parsed["courier_name"] == "SM Express Logistics"
    assert parsed["weight_kg"] in _allowed(weight)
    if parsed["box_count_estimated"]:
        assert "" in _allowed(pieces)
    else:
        assert parsed["box_count"] in _allowed(pieces)


@pytest.mark.skipif(not scan_reader.available(), reason="OCR is not installed")
def test_a_read_carton_count_is_not_called_an_estimate(sample):
    parsed = invoice_parser.parse_invoice(
        sample("oct5_lp_exim.pdf"), ocr=scan_reader.read_pages,
        read_zoom=scan_reader.read_zoom, read_figure=scan_reader.read_figure)
    scan_reader.forget()
    assert (parsed["box_count"], parsed["box_count_estimated"]) == ("2", False)
    assert parsed["weight_kg"] == "26"
    assert not any("no carton count" in note for note in parsed["notes"])
