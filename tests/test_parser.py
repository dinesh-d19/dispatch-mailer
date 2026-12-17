"""The parser, against the real invoices it was tuned on.

These assert the things the dispatch mail depends on and the gate pass app
never needed: the grand total, the Description column, and the per-line
amounts.
"""

import invoice_parser


def test_reads_the_grand_total(sample):
    parsed = invoice_parser.parse_invoice(sample("acme-exports_sample.pdf"))
    assert parsed["invoice_total"] == "8796.00"
    assert parsed["invoice_no"] == "FR 262702171"
    # Nothing failed to parse. There may still be a note about the carton
    # count being estimated from the quantities, which is not a failure.
    assert not any("could not" in n for n in parsed["notes"])


def test_total_is_never_the_amount_in_words(sample):
    """"Total Amount in words: Eight Thousand ... Only" sits directly above the
    figure. Matching it would put the word "Eight" in a customer's mail."""
    parsed = invoice_parser.parse_invoice(sample("acme-exports_sample.pdf"))
    assert parsed["invoice_total"][0].isdigit()


def test_description_column_is_captured(sample):
    """The only signal that identifies a fan: the model name never says so."""
    parsed = invoice_parser.parse_invoice(sample("acme-exports_sample.pdf"))
    assert parsed["items"][0]["description"] == "Ceiling Fan"
    assert parsed["items"][0]["item_name"] == "MICRON MODREN OAK"


def test_amounts_survive_a_merged_price_column(sample):
    """This invoice draws no rule between Unit Price and Total, so both land in
    one cell as "8471.19 33884.76". Read whole, that cell yields nothing."""
    parsed = invoice_parser.parse_invoice(sample("acme-exports_two_page.pdf"))
    first = parsed["items"][0]
    assert first["unit_price"] == "8471.19"
    assert first["line_total"] == "33884.76"


def test_items_run_across_pages(sample):
    parsed = invoice_parser.parse_invoice(sample("acme-exports_two_page.pdf"))
    assert len(parsed["items"]) > 7
    assert parsed["invoice_total"] == "183932.09"


def test_a_scan_degrades_to_manual_entry(sample):
    """No text layer is not a crash and not a guess — it is a note that says
    what to do."""
    parsed = invoice_parser.parse_invoice(sample("mangaldeep_scan.pdf"))
    assert parsed["items"] == []
    assert parsed["invoice_total"] == ""
    assert "scan or photo" in parsed["notes"][0]


def test_a_transfer_memo_is_flagged(sample):
    """It moves goods between our own branches: there is nobody to mail."""
    parsed = invoice_parser.parse_invoice(sample("transfer_memo_doc63.pdf"))
    assert parsed["is_stock_transfer"] is True
    assert parsed["invoice_total"] == ""


def test_money_normalises_and_rejects(sample):
    assert invoice_parser._money("8,796.00") == "8796.00"
    assert invoice_parser._money("Rs. 1,234.50") == "1234.50"
    assert invoice_parser._money("Eight Thousand") == ""
    assert invoice_parser._money("") == ""


def test_money_tokens_ignore_quantities_and_hsn():
    """A row carries 84145120 and 4 alongside the amounts."""
    assert invoice_parser._money_tokens("84145120 4 8471.19 33884.76") == [
        "8471.19", "33884.76"
    ]


# ---------------------------------------------------------------------------
# Dispatch bundles: what actually arrives from the office
# ---------------------------------------------------------------------------
# Not a bare tax invoice — the signed invoice scanned, with the courier's
# waybill stapled behind it. The invoice pages carry no text; the waybill does.

def test_a_bundle_is_reported_as_a_scan_not_as_six_missing_fields(sample):
    """The waybill's text layer used to convince the parser the bundle was
    readable, so the operator got six complaints about fields that were never
    going to be found instead of one instruction."""
    parsed = invoice_parser.parse_invoice(sample("bundle_scan_with_waybill.pdf"))
    assert parsed["has_waybill"] is True
    assert len(parsed["notes"]) == 1
    assert "scan" in parsed["notes"][0]
    assert parsed["items"] == []


def test_a_fully_scanned_bundle_has_no_waybill_text_either(sample):
    parsed = invoice_parser.parse_invoice(sample("bundle_all_scanned.pdf"))
    assert parsed["has_waybill"] is False
    assert len(parsed["notes"]) == 1
    assert "no text in it" in parsed["notes"][0]


def test_a_waybill_page_never_contributes_items(sample):
    """It says only "SAID TO CONTAIN: CEILING FAN". Read as an invoice its box
    dimensions would become line items with quantities."""
    parsed = invoice_parser.parse_invoice(sample("bundle_two_invoices.pdf"))
    assert parsed["items"] == []
    # The header fields, by contrast, are legitimately taken from it — see
    # tests/test_waybill.py — except the two that belong to the consignment
    # rather than this invoice: this waybill lists FR262702396 and BI262700188,
    # so its reference number and total are no single invoice's (5 Oct 2026).
    assert parsed["invoice_no"] == "" and parsed["invoice_total"] == ""
    assert parsed["lr_number"]


def test_a_real_invoice_is_not_taken_for_a_waybill(sample):
    """Two markers are required so this cannot start swallowing invoices."""
    parsed = invoice_parser.parse_invoice(sample("acme-exports_sample.pdf"))
    assert parsed["has_waybill"] is False
    assert parsed["invoice_total"] == "8796.00"


# ---------------------------------------------------------------------------
# Two-page invoices
# ---------------------------------------------------------------------------

def test_the_item_table_stops_at_the_footer_on_a_first_page(sample):
    """The first page of a two-page invoice carries none of the totals labels
    — no "Total Amount in words", no "Taxable Amount", no "Bank Details". It
    runs from the last item straight into the bank block, so nothing said where
    the item table stopped and the last item's name grew to include the account
    number and the terms and conditions:

        GRANDMASTERMATTEWHITE70 INCHES AccountName:AcmeLLP
        Bank:AxisBankLtd., Branch:TavarekereBranch,Bangalore. ...

    which is what would have been read out to the customer as what they had
    been sent.
    """
    import scan_reader
    if not scan_reader.available():
        import pytest
        pytest.skip("OCR is not installed")

    parsed = invoice_parser.parse_invoice(
        sample("invoice_two_page_items.pdf"), ocr=scan_reader.read_pages)

    names = [i["item_name"] for i in parsed["items"]]
    assert "GRANDMASTERMATTEWHITE70 INCHES" in names
    for name in names:
        assert "AccountName" not in name
        assert "Bank:" not in name
        assert "Terms" not in name
        assert len(name) < 60


def test_items_from_both_pages_are_kept(sample):
    """Nine on the first page, two on the second."""
    import scan_reader
    if not scan_reader.available():
        import pytest
        pytest.skip("OCR is not installed")

    parsed = invoice_parser.parse_invoice(
        sample("invoice_two_page_items.pdf"), ocr=scan_reader.read_pages)
    assert len(parsed["items"]) == 11
    assert parsed["items"][-1]["item_name"] == "DOMEMAGNOLIA"
    # The grand total is on the last page; the first page's figure is the
    # taxable amount and is not it.
    assert parsed["invoice_total"] == "279429.99"


def test_a_wrapped_name_still_joins_the_item_above(sample):
    """"INCHES" on its own line is the rest of item 9, not a new item."""
    import scan_reader
    if not scan_reader.available():
        import pytest
        pytest.skip("OCR is not installed")

    parsed = invoice_parser.parse_invoice(
        sample("invoice_two_page_items.pdf"), ocr=scan_reader.read_pages)
    assert not any(i["item_name"].strip() == "INCHES" for i in parsed["items"])
