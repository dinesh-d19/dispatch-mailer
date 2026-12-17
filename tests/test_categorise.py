"""The categoriser.

The rules that matter are about precedence, because that is where getting it
wrong is silent: a rod filed as a generic spare still sends a mail, it just
tells the customer the wrong thing.
"""

import categorise

PATTERNS = {categorise.match_key(p): c for p, c in categorise.seeds()}


def test_normalise_splits_letters_from_digits():
    """Without this 'rod' is not a token of 'ROD19MM' and no rule can find it."""
    assert categorise.normalise("FAN ROD19MM_(IN INCHES)") == "fan rod 19 mm in inches"


def test_normalise_collapses_styling():
    assert categorise.normalise("M/S  MANGALDEEP .") == "m s mangaldeep"
    assert categorise.normalise("Ceiling Fan") == "ceiling fan"


def test_a_fan_is_found_only_by_its_description():
    """MICRON MODREN OAK contains no word that says 'fan'."""
    assert categorise.categorise("MICRON MODREN OAK", "Ceiling Fan", PATTERNS) == (
        "fan", "description"
    )


def test_pedestal_and_table_fans_are_fans():
    assert categorise.categorise("HAWK BLACK", "Pedestal Fan", PATTERNS)[0] == "fan"
    assert categorise.categorise("BUDDY", "Table Fan", PATTERNS)[0] == "fan"


def test_the_name_beats_the_description():
    """A rod's description only says 'Parts of Electric Fans'. Reading the
    description first files every rod, remote and canopy as a generic spare."""
    category, source = categorise.categorise(
        "FAN ROD19MM_(IN INCHES)", "Parts of Electric Fans -", PATTERNS
    )
    assert category == "rod"
    assert source == "product_pattern"


def test_remotes_are_found_by_name_not_description():
    for name in ("REMOTE LCD 2+2.5UF", "REMOTE VENETIAN", "REMOTE MICA"):
        assert categorise.categorise(name, "Parts of Electric Fans -", PATTERNS)[0] == "remote"


def test_the_longest_rule_wins():
    """With both 'rod' and 'fan rod' taught, the specific one takes it."""
    patterns = {"rod": "other_spare", "fan rod": "rod"}
    assert categorise.categorise("FAN ROD 19MM", "", patterns)[0] == "rod"


def test_a_bare_word_never_matches_inside_another():
    """'rod' must not match 'rodeo', and — the real case — a one-word 'fan'
    rule must not swallow 'fan rod 19 mm'. No bare 'fan' is ever seeded."""
    assert "fan" not in PATTERNS
    assert categorise.categorise("RODEO SPECIAL", "", {"rod": "rod"})[0] is None


def test_installation_is_a_service_not_a_spare():
    """Filed as a spare, this tells a customer they are getting three spare
    parts that do not exist."""
    category, _ = categorise.categorise(
        "ERECTION COMMISSIONING AND INSTALLATION SERVICES",
        "INSTALLATION SERVICES OF FANS", PATTERNS,
    )
    assert category == "service"
    assert "service" not in categorise.SPARE_CATEGORIES


def test_unknown_items_are_left_alone():
    """Uncategorised is a held row and a question, never a guess."""
    assert categorise.categorise("GRANDMASTER MATTE WHITE 60 INCHES", "", PATTERNS) == (
        None, ""
    )


def test_every_category_has_a_label_and_a_plural():
    for category in categorise.CATEGORIES:
        assert categorise.CATEGORY_LABELS[category]
        assert categorise.CATEGORY_PLURALS[category]
