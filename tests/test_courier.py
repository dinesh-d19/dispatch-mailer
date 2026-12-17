"""The courier charge — weight-based, off the waybill's ACTUAL WEIGHT (kg).

The slab boundaries and rates have not been supplied yet, so what is pinned
here is the behaviour around them: that an unconfigured table and an unknown
weight each hold a row back instead of quoting a number, and that the
arithmetic is Decimal.

When the real slab table arrives, its worked examples belong in this file.
"""

from decimal import Decimal

import pytest

import courier

# Stand-in numbers, not Acme's. They exist to exercise the shape.
RATES = {
    "configured": True,
    "method": "slabs",
    "slabs": [{"upto_kg": "25", "rate": "400"}, {"upto_kg": "50", "rate": "700"}],
    "per_kg_above_top_slab": "12",
    "minimum_charge": "300",
    "gst_percent": "18",
}


def test_an_unconfigured_table_refuses_rather_than_returning_zero():
    """A silent ₹0.00 would reach fifty customers before anyone noticed."""
    with pytest.raises(courier.CourierRateNotConfigured):
        courier.compute_courier_charge({"weight_kg": "10"}, {})
    with pytest.raises(courier.CourierRateNotConfigured):
        courier.compute_courier_charge({"weight_kg": "10"}, {"configured": False})


def test_a_table_with_no_slabs_is_not_configured():
    with pytest.raises(courier.CourierRateNotConfigured):
        courier.compute_courier_charge(
            {"weight_kg": "10"}, {"configured": True, "method": "slabs", "slabs": []})


def test_an_unknown_weight_is_its_own_problem():
    """A per-row fix, not a settings one: this bundle's waybill was a scan."""
    with pytest.raises(courier.WeightUnknown):
        courier.compute_courier_charge({"weight_kg": ""}, RATES)
    with pytest.raises(courier.WeightUnknown):
        courier.compute_courier_charge({"weight_kg": "0"}, RATES)


def test_the_first_slab_the_weight_fits_wins():
    assert courier.compute_courier_charge({"weight_kg": "10"}, RATES) == Decimal("472.00")
    assert courier.compute_courier_charge({"weight_kg": "36.34"}, RATES) == Decimal("826.00")


def test_a_weight_exactly_on_a_boundary_stays_in_the_lower_slab():
    """25.00 kg is "up to 25", not over it."""
    assert courier.compute_courier_charge({"weight_kg": "25"}, RATES) == Decimal("472.00")


def test_above_the_top_slab_the_excess_is_charged_per_kilo():
    """111.88 kg: 700 + (61.88 x 12) = 1442.56, +18% = 1702.22."""
    assert courier.compute_courier_charge({"weight_kg": "111.88"}, RATES) == Decimal("1702.22")


def test_the_minimum_charge_is_a_floor():
    rates = dict(RATES, slabs=[{"upto_kg": "25", "rate": "100"}],
                 minimum_charge="300", gst_percent="0")
    assert courier.compute_courier_charge({"weight_kg": "5"}, rates) == Decimal("300.00")


def test_the_answer_is_a_decimal_at_two_places():
    """Never a float: this is added to an invoice total and mailed."""
    charge = courier.compute_courier_charge({"weight_kg": "36.34"}, RATES)
    assert isinstance(charge, Decimal)
    assert charge.as_tuple().exponent == -2


def test_a_boundary_weight_does_not_drift():
    """The check a float would fail: 111.88 must not land at 111.8799999."""
    rates = dict(RATES, slabs=[{"upto_kg": "111.88", "rate": "500"}], gst_percent="0",
                 minimum_charge="0")
    assert courier.compute_courier_charge({"weight_kg": "111.88"}, rates) == Decimal("500.00")


# ---------------------------------------------------------------------------
# The interim formula, in use until the slab table arrives
# ---------------------------------------------------------------------------
#     (per_kg x weight) + (insurance_percent% of the invoice total) + GST

INTERIM = {
    "configured": True,
    "method": "interim",
    "per_kg": "20",
    "insurance_percent": "0.2",
    "gst_percent": "18",
    "minimum_charge": "",
}


def test_the_interim_formula_against_a_real_dispatch():
    """M V Patel: 111.88 kg on invoice 109950.04.

        charge     20 x 111.88              = 2237.60
        insurance  0.2% of 109950.04        =  219.90
        pre-total  2237.60 + 219.90         = 2457.50
        GST        18% of 2457.50           =  442.35
        total      2457.50 + 442.35         = 2899.85
    """
    charge = courier.compute_courier_charge(
        {"weight_kg": "111.88", "invoice_total": "109950.04"}, INTERIM
    )
    assert charge == Decimal("2899.85")


def test_the_interim_formula_against_a_second_real_dispatch():
    """LA ESPADA: 36.34 kg on invoice 37995.00."""
    charge = courier.compute_courier_charge(
        {"weight_kg": "36.34", "invoice_total": "37995.00"}, INTERIM
    )
    assert charge == Decimal("947.29")


def test_insurance_is_charged_on_the_invoice_not_on_the_freight():
    """Doubling the goods doubles the insurance and leaves the freight alone."""
    light = courier.compute_courier_charge(
        {"weight_kg": "10", "invoice_total": "50000"}, INTERIM)
    heavy = courier.compute_courier_charge(
        {"weight_kg": "10", "invoice_total": "100000"}, INTERIM)
    assert heavy - light == (Decimal("50000") * Decimal("0.002") * Decimal("1.18"))


def test_an_unread_invoice_total_refuses_rather_than_insuring_for_nothing():
    with pytest.raises(courier.CourierRateNotConfigured):
        courier.compute_courier_charge({"weight_kg": "10", "invoice_total": ""}, INTERIM)


def test_the_interim_formula_still_needs_a_weight():
    with pytest.raises(courier.WeightUnknown):
        courier.compute_courier_charge(
            {"weight_kg": "", "invoice_total": "50000"}, INTERIM)


def test_the_office_worked_example():
    """82 kg at ₹20, invoice ₹1,07,965, as the office sets it out:
    1640.00 + 215.93 = 1855.93; GST 334.07; total 2190.00."""
    charge = courier.compute_courier_charge(
        {"weight_kg": "82", "invoice_total": "107965"}, INTERIM)
    assert charge == Decimal("2190.00")


def test_each_line_is_rounded_before_the_next():
    """56.89 kg, invoice 39977.68: charge 910.24, insurance 79.96 (79.95536),
    pre-total 990.20, GST 178.24 (178.236), total 1168.44. Rounding once at the
    end gave 1168.43 — a paisa short of the office's own figure."""
    charge = courier.compute_courier_charge(
        {"weight_kg": "56.89", "invoice_total": "39977.68"}, {**INTERIM, "per_kg": "16"})
    assert charge == Decimal("1168.44")


def test_the_automatic_freight_and_the_calculator_agree():
    import freight
    for weight, rate, invoice in [("82", "20", "107965"), ("8.25", "1", "1234.25"),
                                  ("223", "20", "290907.54"), ("0.5", "16", "999.99")]:
        auto = courier.compute_courier_charge(
            {"weight_kg": weight, "invoice_total": invoice}, {**INTERIM, "per_kg": rate})
        assert auto == freight.calculate("SM Express", weight, rate, invoice)[1]
