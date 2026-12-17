"""The courier charge, in one place.

Isolated on purpose. It is the only number in the mail this app works out for
itself rather than reading off a document, so it is the one most likely to be
argued about later — and the one that must be changeable without touching
anything else.

Two methods, chosen by the `method` key of the rate table:

  interim   ₹/kg on the waybill weight, plus insurance as a percentage of the
            invoice total, plus GST on the sum. This is what is in use now.
  slabs     weight bands with a rate each. The shape is ready for the real
            rate table when it arrives; nothing uses it yet.

No rupee value, percentage or kilogram boundary appears in this file. All of it
comes from the `courier_rates` setting and is edited on the settings screen.
"""

from decimal import Decimal

import fmt


class CourierRateNotConfigured(Exception):
    """No usable rate table has been entered yet.

    Raised rather than returning zero. A silent ₹0.00 courier charge would go
    out to fifty customers before anyone noticed; a raised exception holds the
    row back in the queue with the reason printed on it.
    """


class WeightUnknown(Exception):
    """The weight could not be read and nobody has typed one in.

    Separate from the above because it is a per-row problem with a per-row fix,
    not a settings problem: this bundle's waybill was itself a scan.
    """


def compute_courier_charge(dispatch, rates):
    """The courier charge for one dispatch, as a Decimal.

    `dispatch` is the dispatch row (or a dict of it). `rates` is the parsed
    `courier_rates` setting.
    """
    if not rates or not rates.get("configured"):
        raise CourierRateNotConfigured(
            "the courier rate table has not been set up yet — "
            "fill it in on the Settings screen before sending"
        )

    weight = fmt.dec(_get(dispatch, "weight_kg"))
    if weight is None or weight <= 0:
        raise WeightUnknown(
            "the consignment weight is not known — it could not be read from "
            "the waybill, so type it in before sending"
        )

    if rates.get("method") == "slabs":
        charge = fmt.paisa(_slab_charge(weight, rates))
    else:
        charge = _interim_charge(weight, rates, dispatch)

    minimum = fmt.dec(rates.get("minimum_charge"), default=Decimal("0"))
    if charge < minimum:
        charge = fmt.paisa(minimum)

    # The office's own working, line by line (total.xlsx, and as they set it
    # out): each line rounded to the paisa, then the rounded lines added.
    #
    #     charge      82 x 20                   1640.00
    #     insurance   107965 x 0.2%              215.93
    #     pre-total   1640.00 + 215.93          1855.93
    #     GST         1855.93 x 18%              334.07
    #     total       1855.93 + 334.07          2190.00
    #
    # This used to round once, at the very end, and to round a half-paisa to
    # even. On realistic figures that came out a paisa different about three
    # times in ten — and then the lines shown did not add up to the total.
    gst_percent = fmt.dec(rates.get("gst_percent"), default=Decimal("0"))
    gst = fmt.paisa(charge * gst_percent / Decimal("100")) if gst_percent else Decimal("0.00")
    return charge + gst


def _interim_charge(weight, rates, dispatch):
    """freight + insurance, before GST.

        freight   = per_kg x the waybill's actual weight
        insurance = insurance_percent of the invoice total

    Insurance is a percentage of what is in the lorry, not of the freight, so
    it needs the invoice total. A dispatch with no readable total is already
    held back for its own reasons, and this refuses rather than quietly
    insuring it for nothing.
    """
    per_kg = fmt.dec(rates.get("per_kg"))
    if per_kg is None:
        raise CourierRateNotConfigured(
            "the courier rate table has no per-kilogram rate in it"
        )
    freight = fmt.paisa(per_kg * weight)

    insurance_percent = fmt.dec(rates.get("insurance_percent"), default=Decimal("0"))
    insurance = Decimal("0")
    if insurance_percent:
        invoice_total = fmt.dec(_get(dispatch, "invoice_total"))
        if invoice_total is None:
            raise CourierRateNotConfigured(
                "insurance is charged on the invoice total, which has not been "
                "read yet — type it in before sending"
            )
        insurance = fmt.paisa(invoice_total * insurance_percent / Decimal("100"))

    return freight + insurance


def _slab_charge(weight, rates):
    """The charge before the minimum and GST, from a weight-band table.

    Slabs are read in ascending order and the first one the weight fits inside
    wins. Above the top slab, `per_kg_above_top_slab` is charged on the excess.
    Unused until the real rate table arrives.
    """
    slabs = sorted(
        (s for s in (rates.get("slabs") or []) if fmt.dec(s.get("upto_kg")) is not None),
        key=lambda s: fmt.dec(s["upto_kg"]),
    )
    if not slabs:
        raise CourierRateNotConfigured(
            "the courier rate table has no weight slabs in it yet"
        )

    for slab in slabs:
        if weight <= fmt.dec(slab["upto_kg"]):
            return fmt.dec(slab.get("rate"), default=Decimal("0"))

    top = slabs[-1]
    excess = weight - fmt.dec(top["upto_kg"])
    per_kg = fmt.dec(rates.get("per_kg_above_top_slab"), default=Decimal("0"))
    return fmt.dec(top.get("rate"), default=Decimal("0")) + excess * per_kg


def _get(dispatch, key):
    try:
        return dispatch[key]
    except (KeyError, IndexError, TypeError):
        return None
