# Sample invoices

The four PDFs the parser tests read are **not in this repository**. They are real
supplier invoices and carry a supplier's GSTIN and address, government IRN
hashes, and the names of individual customers — none of which belongs in a
public repo.

Without them, `tests/test_flow.py` runs everything else and reports which tests
it skipped. Nothing fails.

To run the parser tests in full, put these files here:

| File | What it exercises |
|---|---|
| `acme-exports_sample.pdf` | The plain case: one item, one page |
| `acme-exports_two_page.pdf` | 13 items over two pages, no "Total Amount in words" line |
| `acme-exports_service_line.pdf` | A customer who is a person, a service line, a two-digit quantity |
| `acme-exports_bi_series.pdf` | The BI layout: two extra columns before the name |
| `mangaldeep_scan.pdf` | A scan with no text layer at all |
| `transfer_memo_doc69.pdf` | STOCK TRANSFER MEMO to Indospace — 2 lines, TOTAL 10 |
| `transfer_memo_doc66.pdf` | To Indiranagar — 4 lines, the longest model name |
| `transfer_memo_doc63.pdf` | To Sadashivanagar — 1 line |
| `oct5_bi_laespada.pdf`, `oct5_fr_laespada.pdf` | Two invoices on one Delhivery waybill: joined into one mail; the docket year once read 2632 |
| `oct5_bi_newindia.pdf`, `oct5_fr_newindia.pdf` | Two invoices on one SM Express LR; the FR page scanned askew; "e:M/S" in front of the name |
| `oct5_fr_arihant.pdf` | The invoice number on the line above an empty "Invoice No:" |
| `oct5_lp_exim.pdf`, `oct5_mu_zaneta.pdf` | SM Express slips with an "E-WAYBILL No." box — once taken for e-way bills, losing the LR |
| `oct5_fr_litech.pdf`, `oct5_bi_litech.pdf` | One Delhivery lorry on two invoices; the BI total printed "Total lnvoice Amount" (a small l) was lost, so the joined mail carried one invoice's total |
| `oct15_lp_shubh.pdf` | 22 lines over two pages; row 13 (KAMAL 52 MATTE WHITE) had its quantity read "1-" and was glued onto row 12 |
| `oct16_mismatch.pdf` | LA ESPADA's invoice FR 262703204 with another lorry's Delhivery waybill (BI 262700317 to N.K. TRADERS) behind it |
| `oct17_fr_shubham.pdf` | The right Delhivery waybill, once held as a mismatch for naming the customer "Shubham, ShubhamWakchaure" against the invoice's "MR ShubhamWakchaure" |
| `oct28_bi_laespada.pdf`, `oct28_fr_laespada.pdf` | LA ESPADA's FR + BI on one Delhivery lorry; the BI scan read "Qty" as "Qly" and lost both quantities, so its items were missing from the joined mail |
| `oct29_bi_digital.pdf`, `oct29_fr_digital.pdf` | DIGITAL GADGETS' FR + BI on one Delhivery lorry; the FR scanned 33px askew across its heading (table never found), its name read "DIGITALGADGETS Ship To:" (not joined), both totals printed under their label |
| `nov4_lp_exim.pdf` | EXIM SEATINGS' LP 262700587, read whole then thrown away: the name read "EXIMSEATINGS :M/S EXIMSEATINGS", and saving its customer hit UNIQUE on every retry |
| `dec_pk_premio_736.pdf`, `dec_pk_premio_752.pdf`, `dec_pk_premio_755.pdf` | PK Travels: LR read, but "2 Box of" under Qty was not, so the carton count was a guess |
| `dec_kallada_katson_748.pdf`, `dec_kallada_katson_769.pdf` | KALLADA LOGISTICS, "LR No MDW/260048": a slashed series LR, never read; the 748 quantity sits alone on its OCR line |
| `dec_mahalingesh_mangaldeep.pdf` | MAHALINGESH ROADLINES, "LR No:TRM/57454"; the e-way bill number 192632376342 was offered as the LR |
| `dec_mss_tileworld.pdf` | M.S.S Transport: the G.C. No. 8948176 is on the line below its label; the courier was guessed as "TRACKYOUR PARCEL" |
| `dec_ideal_hilight.pdf` | IDEAL EXPRESS CARGO: the receipt's printed "No. 57697" is the LR; the piece count is handwritten |

Each one is here because it broke the parser once. The two-page invoice is the
important one: its item box has to be bounded by the *second* full-width rule on
the page, because the first is the underline beneath the column headings — using
the first finds zero items on every invoice.

Add the supplier's invoice here whenever the parser changes, and keep it out of
git.
