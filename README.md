# MailStream Logistics

> **Portfolio copy.** Built by me for a real internal workflow. Company names, contacts, branding and data have been replaced with placeholders ("Acme", example domains, sample data).

Turns the day's tax invoices into dispatch mails to customers — a queue you
review and hand to Outlook in one go, instead of writing thirty to fifty mails
by hand.

Upload the invoice PDFs; the app reads each one (scans included), works out the
mail — customer, items, cartons, courier, LR — and holds back anything still
missing, marked where it is typed in. **Open in Outlook** opens each mail in
classic Outlook's new-message window — the formatted table as the body, every
file attached — and it is sent from there.

That last step is done by the **MailStream helper** on the office PC, installed
once per PC from the account menu (*Set up Outlook on this PC* → `/helper`): a
small PowerShell script that owns the `mailstream:` link type for that Windows
user (no administrator). The button hands the browser a `mailstream:` link with
a one-time ticket (two minutes, single use); the helper fetches the mails with
it, opens them through Outlook's own automation, and confirms — only then is
the mail logged and its files deleted. It takes links only from this server's
own names, over https. Nothing is downloaded, and nothing is sent until someone
presses Send in Outlook. A `mailto:` link could not do this: it carries plain
text only — no table, no attachments. Source: `windows/`.

---

## Signing in — through Gatepass

MailStream has no accounts. People sign in to **Gatepass**
(`https://gatepass.example.ts.net`), choose MailStream on its app chooser,
and Gatepass sends them here with a one-minute signed token (`sso.py`: JWT,
HMAC-SHA256, used once). The two apps are separate repositories with separate
databases; all they share is the secret in `storage/sso_secret`
(`MAILSTREAM_SSO_SECRET` overrides it), which Gatepass holds as
`GATE_PASS_MAILSTREAM_SECRET`. Who may come here is the "MailStream Logistics"
permission on Gatepass's People page.

Every page needs a session; without one it is back to Gatepass's login. The
avatar above Settings shows who is signed in, with *Switch application* (the
chooser) and *Logout* (ends the session here and then Gatepass's). Sessions
last 12 hours. Cross-site writes are refused, as in Gatepass.

## Deploying to the office server

Once, and to update — on the server, from a checkout of this repository:

```bash
sudo bash deploy/install.sh
```

It installs the code at `/opt/mailstream` (from the private GitHub repository,
with a read-only deploy key), runs it as the `mailstream` user under gunicorn
on 127.0.0.1:8092 with a private Python 3.12 (for the scan reader), and makes
it reachable three ways, all on port 10000:

- `https://gatepass.example.ts.net:10000` — Tailscale Funnel;
- `https://192.168.1.45:10000` and `https://acme-server.local:10000` — nginx
  on the office network, with Gate Pass's certificate.

Gatepass and MailStream send people between each other on whichever of those
names they came in on (only names on the approved list). A watchdog
(`deploy/linkwatch.sh`, every minute) restarts the app, reloads nginx or puts
the Funnel link back if any of them stops answering. `storage/` — the
database, the session key, the shared secret — is kept on every update. `MAILSTREAM_STORAGE`
moves it elsewhere (the EC2 server keeps it in `/var/lib/mailstream`).

---

## Keeping it fast

The office server runs MailStream as **one process** (gunicorn, one worker, 8
threads). Python runs one thread at a time, so anything slow in that process
makes every click wait. On 26 Oct 2026, Save details, "use these from now on"
and Open in Outlook had all become slow, and Open in Outlook often needed
several clicks. The rules that fixed it:

- **Never build the whole queue to find one row.** Use `db.queue_row(conn, id)`.
  The pane (twice per load) and every list entry's 3-second poll used to build
  every mail ever sent and keep one. With 1,500 sent, each took 150 ms; now it
  takes 1–6 ms, however long the history.
- **A list reads the settings once and every row's items in one query,** not
  once per row.
- **The Sent and All tabs draw the 250 most recent sent mails** (`db.SENT_SHOWN`)
  and say how many more there are; search still reaches all of them.
- **The send bar asks whether the list is empty** (`db.queue_has_rows`), not for
  the whole list.
- **The OCR readers run at a lower priority** (`os.nice(10)`, `OCR_NICE` to
  change it). A batch of scans uses the idle machine and never delays a click.
- **Open in Outlook is one request:** the freight question comes back with the
  ticket. A browser lets a page launch the helper only for a few seconds after
  a click, and two requests on a busy server ran past that. *Proceed anyway*
  launches the same ticket from its own click. A second click while one is on
  its way does nothing. If the helper has not picked the mail up within 3½
  seconds, an **Open in Outlook now** button launches the same ticket from a
  fresh click.
- **The stylesheet and scripts are gzipped** by the app itself (216 KB → 45 KB),
  since Funnel serves the app directly.

**Round trips matter more than milliseconds on the public link.** The link
`gatepass.example.ts.net:10000`, for a PC off the tailnet, goes through
Tailscale's Funnel relay in Tokyo, and each request costs one to several
seconds there. So the page asks as little as it can:

- **Scripts and the stylesheet are versioned** (`asset()`, `?v=<mtime>`) and
  kept by the browser for a year, so a page load no longer asks again for each
  one. A changed file gets a new link at once. Other static files are kept a
  day.
- **The next mail is fetched before it is clicked.** When a pane opens, the
  next two in the list are fetched, and so is any dispatch the pointer rests
  on. A click on one shows it from memory, with no request. Saving anything,
  or a scan finishing, clears what was fetched, and nothing older than 30
  seconds is used.
- **No page reload after Open in Outlook:** the list and pane are redrawn in
  place.
- **Outlook's progress is asked one question at a time,** never every second
  regardless.

In the building, the office address (`https://192.168.1.45` → MailStream at
`:10000`) skips the relay and answers in about 0.1 s. It is the one to bookmark
on office PCs.

`tests/test_speed.py` holds these.

## Running it

Python 3.12+.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python3 app.py
```

<http://127.0.0.1:8092>. `DISPATCH_DEBUG=1` turns on the Werkzeug debugger and
should never be set anywhere but a laptop — it is an interactive Python console
on the error page.

```bash
.venv/bin/python3 -m pytest tests/ -q
```

51 tests: the parser against real invoices, the categoriser's precedence rules,
the courier function, the queue state machine and the send path. Microsoft
Graph is never contacted — `send_batch` takes its transport as an argument and
the tests pass their own.

The sample invoices the parser tests read are **not in this repository** — they
are real invoices carrying a GSTIN and named customers. Without them those
tests skip rather than fail.

---

## How a row goes green

A row is red until every one of these is true, and it prints whichever are not:

| Held because | Cleared by |
|---|---|
| The customer has no email on file | An inline form on the row itself |
| An item has no category | The Uncategorised screen — taught once, remembered |
| LR number or dispatch date missing | Typed on the row |
| No LR copy attached | Uploaded on the row |
| An attachment is the wrong type, empty, or too big | Re-uploading it |
| The invoice number or total could not be read | Typed on the row |
| A mail for this invoice already went out | Nothing — that is the point |
| The invoice date could not be read | Typed on the row |
| The courier could not be identified | Picked from a list on the row |
| The LR number is handwritten | Read off the scan and typed, with the OCR guess pre-filled |
| The consignment weight is unknown | Typed on the row |
| The customer's name came off a waybill unspaced | Corrected inline, once |
| The courier rate table is not set up | The Settings screen |

Falling back to the billing-software PDF when no signed scan was filed is **not**
a hold. It earns the row a visible "using system copy" note and nothing more.

A **stock transfer memo is refused at upload** rather than held: it moves goods
between our own branches, so there is no customer to mail.

## What actually arrives: dispatch bundles

The files the office produces are not bare tax invoices. Each one is a bundle:

| Page | What it is | Text layer? |
|---|---|---|
| 1–2 | The signed tax invoice, scanned | **No** |
| 3 | The courier's waybill (Delhivery) | **Yes** |

That one page of machine-readable text used to convince the parser the whole
bundle was readable, so instead of *"this is a scan, type it in"* the operator
got six separate complaints about fields that were never going to be found.
Waybill pages are now set aside before anything else is decided, and a bundle
reports itself honestly as a scan.

**The waybill is read** (`parsing/waybill_parser.py`). Off a real bundle it
yields the invoice number, the recipient, the invoice total, the AWB number,
the pickup date, the box count and the actual weight — which takes a scanned
bundle from *seven* things to type down to two: the items, and an email address
the first time that customer appears.

What a waybill cannot give is the item list. It says only "SAID TO CONTAIN:
CEILING FAN", so fan and spare counts still need the invoice, which on a
scanned bundle means OCR — Phase 2.

Three details it took a real bundle to find:

* The waybill prints `FR262702382`; the tax invoice prints `FR 262702382`. The
  invoice's spelling wins — it is what the duplicate check keys on and what the
  customer reads.
* The AWB carries no label at all, and the page also holds an e-way-bill number
  and an e-invoice reference. The AWB is the one printed **twice**.
* Recipient names arrive with every space stripped — `M/S.MVPATEL&CO`. Good
  enough to match a customer, unusable as a salutation, so a waybill-named
  customer holds every dispatch until somebody has read the name. Correct it
  once and the squash-matching in `find_customer` recognises that customer on
  every later bundle.

## Attachments

Two documents go on the mail: the invoice copy and the LR copy.

**What the office uploads is the signed scan.** A PDF whose invoice pages carry
no text layer is, by definition, something that went through a scanner, so it is
filed as the signed copy and attached as such. Filed the other way round it wore
an amber *"using system copy"* note on every real dispatch, telling the operator
the opposite of the truth. The billing software's own PDF is the one that *has*
text, and that is the case the fallback note is for.

**Attachments keep the name they were uploaded with.** The file on disk has an
internal name (`invoice-01120304-1a2b3c4d.pdf`), but the mail and the Outlook
helper carry the original — upload `LP262700381 - EXIM SEATINGS.pdf` and that is
what the customer receives. The uploaded names sit in `invoice_pdf_name`,
`invoice_scan_name` and `lr_copy_name`. A file uploaded before these existed
goes out as `Invoice FR 262702382.pdf` / `LR 313494799.pdf`, as it used to.

**The same file is never attached twice.** The uploaded bundle is the signed
invoice with the courier's waybill behind it; where that bundle is also filed as
the LR copy, one attachment goes out rather than two identical PDFs.

## Reading a scan

The invoice pages of a bundle carry no text at all, so `parsing/scan_reader.py`
renders them and recognises the words on them, handing back page dicts in
exactly the shape pdfplumber would have produced. The whole of the parser then
works on them unchanged — the same column bucketing, the same header matching.

Engine: **RapidOCR** (ONNX, CPU), installed from pip with no system packages,
because the server cannot have `apt-get` run against it casually. Rendering is
poppler's `pdftoppm`, already present.

It runs **in the background**. A page takes a dozen seconds; fifty invoices is a
quarter of an hour, which cannot happen inside an upload request. The upload
returns in under a second with every row marked *reading the scan…*, one worker
thread reads them in turn, and each row replaces itself over htmx when its own
scan lands — so the ones already in are usable while the rest arrive.

A text layer is always believed over a recognised one, and OCR only ever fills
a field nobody has typed into.

### What a scan cost, before it worked

Four things had to change, and each was found on a real bundle rather than
reasoned about:

* **Line tolerance was in PDF points.** A recognised page is measured in image
  pixels at 200 dpi, so everything on it is 2.8x further apart. "Model" and
  "Qty" sat 4 units apart on the same printed line, were judged to be on
  different rows, and the item table was never found at all. The tolerance is
  now derived from how tall the words on the page actually are — the same
  number as before on a PDF, the right one on a scan, at any resolution.
* **"Total Amount in words" stopped matching**, because OCR runs words together
  ("Total Amountinwords:"). The item area then ran to the foot of the page and
  the bank details and terms were appended to the item name, one wrapped line
  at a time. Markers are compared with the spaces removed from both sides.
* **The grand total** is printed "Total InvoiceAmount（Inclusiveofalltaxes) Rs
  146975.00" — no space, and a full-width bracket. Matched space-insensitively,
  line by line.
* **Categorising** had to become OCR-tolerant: "Ceiling Fan" arrives as
  "CeilingFan", and sometimes as "CelingFan". Two extra passes handle that, and
  they are off for text-layer invoices, because an invoice that says exactly
  what it says should be matched exactly.

### What it still cannot do

Recognition runs words together, so an item comes back as
`KAMAL52ANTIQUEBRASS`. That is the name the customer reads, so item names,
quantities and categories are editable on the dispatch page, and a row that was
read from a scan says so.

## Which courier

Acme uses whichever carrier suits the destination, so a day's queue holds
paperwork from half a dozen companies in half a dozen layouts, nearly all of it
scanned. The customer is told which courier has their goods, so the name is
read off the document rather than assumed — `parsing/couriers.py`.

| Courier | Recognised by | LR number |
|---|---|---|
| Delhivery | its waybill's form labels (a real text PDF) | printed, `313494799` |
| The Professional Couriers | `tpcindia`, Propremium branding | printed, `HRD364362185` |
| PK Travels | `ivcargo`, `pkspeedparcel` | printed, `L.R No: 749/214167` |
| SM Express Logistics | company name and CIN | printed, `71704111` |
| Sai Krishna Transport | company name | **handwritten** |
| Blue Dart | **no docket at all** | **handwritten, on the invoice** |

### One set of rules per courier

Every docket puts its fields somewhere different, so each courier has rules of
its own — `couriers.POSITIONAL` says where to look rather than what to look for.

| Courier | LR number | Chargeable weight | Cartons | Date |
|---|---|---|---|---|
| Delhivery | repeated digit run | `ACTUAL WEIGHT` | `TOTAL NUMBER OF BOXES` | `PickupDate` |
| The Professional Couriers | under the barcode | the **Wt. KG. GMS.** box | `Pieces` | `Dt:` |
| SM Express Logistics | below the barcode | rightmost weight column | *handwritten* | *handwritten* |
| PK Travels | `L.R No:` | — | — | `Date:` |
| Sai Krishna Transport | *handwritten* | *handwritten* | *handwritten* | *handwritten* |
| Blue Dart | *handwritten, on the invoice* | not billed | not counted | the invoice's own |

The Professional's weight is the one worth spelling out. `0.510` is in the
**Wt. KG. GMS.** box on the right-hand edge, and that is the chargeable weight
— always written there. It is *not* under the `ACTUAL WEIGHT` heading, which is
a different box further left and is left empty. Anchoring on that heading found
the number anyway, by reaching across the page into the box next door, and
would have picked up whatever happened to be there on a docket that filled both
in.

### SM Express, zone by zone

`parsing/sm_express_parser.py` reads their slip by where things are. What
matters is the split between what the printer put there and what somebody wrote
in biro:

| Field | Where | Read? |
|---|---|---|
| LR number | under the top-right barcode | **yes** |
| Invoice reference | beside `E-WAY BILL` | **yes** |
| No of Pcs | circled, middle table | only when legible |
| Chargeable Wt | circled, middle table | only when legible |
| Dispatch date | bottom-left, by the signature | rarely |

The circled figures are never half-read. On one real slip a chargeable weight
of 12 came back as `2` — a wrong weight, a wrong courier charge and a wrong
figure in a customer's mail. Blank asks a question; `2` does not. On a clearer
slip the same field reads 135 without trouble.

The invoice reference is the only thing on any docket that says which invoice
it belongs to, so it is also a cross-check: a slip marked for a different
invoice is flagged rather than trusted. That is how a customer gets told their
goods are travelling under somebody else's waybill.

Two things a real slip taught this parser. Read off the whole page, the date
pattern matched the printed phone line `022-68420900/11/12/13` and dispatched
a consignment in 2013 — so the date is taken from its own corner and its year
has to be plausible. And a Professional docket dated `10/08/24` against an
invoice dated `10-08-2026` has a misread year, not a two-year-old dispatch:
where day and month agree, the invoice's year is taken.

### Fields found by position

A consignment note is a printed grid filled in by hand, so the headings are
reliable and the values under them are ink. `couriers.POSITIONAL` says where to
look rather than what to look for.

For SM Express, per the office: the LR number is below the barcode, the box
count is under *No. of Pcs*, the **chargeable** weight is the rightmost of the
three weight columns, and the dispatch date is in the bottom-left by the
consignor signature.

Chargeable matters. The note carries Gross, Volumetric and Chargeable side by
side; the courier bills on the last, and so does this app. Scanning for the
first number near the word "weight" finds the wrong column.

**What is written by hand does not come back.** On a real SM note the box count
is circled in pen and the date is scrawled beside the signature, and the
recogniser produces no word for either — at 200 dpi or at 350. It reads print,
not ink. So those two are typed, with a field on the row; the LR number and the
chargeable weight, which are printed, are read.

**No courier document is itself the signal.** Blue Dart send nothing back — the
airway bill is written by hand across the top of the invoice. So a bundle with
no docket is a Blue Dart consignment, and the row is held until somebody reads
the number off the scan.

### Blue Dart

They send no docket at all, so the absence of one is what identifies them. The
airway bill number is written by hand across the top of the invoice, above the
letterhead, and there is nothing else to read it from.

That strip is read on its own — cropped, at 300 dpi rather than the 200 used
for the page — because over a full page the recogniser had almost nothing to
work with. Against five real invoices it returned the right number twice.

Which is why **the reading is never used as the LR number.** It pre-fills the
field for correction and the row stays held. What decides how loudly the queue
argues is not the recogniser's own confidence — that was 0.83 on a number that
was unrecognisable and 0.81 on one that was exact — but whether the digits look
like a waybill number off this account's book (`couriers.BLUE_DART_SERIES`).
On those five, no good reading was doubted and no bad one was trusted:

    16446491036   matches the series   amber, offered for checking
    16446491176   matches the series   amber, offered for checking
    16446441051   one digit out        red, "type it from the scan"
    08116494191   nothing like it      red, "type it from the scan"

Blue Dart is neither billed per consignment nor quoted a carton count here, so
neither holds a row back. They have wording of their own — the office's house
style — in `mail_body.blue-dart` and `mail_subject.blue-dart`:

    Subject: Dispatch Details — Invoice LP262700373 | Blue Dart LR 16446491176

    Dear Sir/Madam,

    We are pleased to provide you with the information covering dispatch of
    1 No Remote which has been dispatched from Bangalore.
    ...

Any courier can be given wording of its own by saving a
`mail_body.<courier-slug>` setting; there is no code to change.

Two of its placeholders take some finding:

**`{{ salutation }}`** is `Mr. Ravi` where a contact name *and* a title are on
file, and `Sir/Madam` otherwise — which is most of the time, because the
customer is a company. The title is stored, never worked out from the name: a
name does not say whether somebody is Mr or Ms, and a mail that guesses wrong
has insulted its reader in the first two words. It is a choice on the customer
screen.

**`{{ dispatch_location }}`** comes from the first two digits of the supplier's
GSTIN, which are the state the invoice was raised in — 29 is Karnataka and so
Bangalore, 27 is Maharashtra and so Mumbai. The map is a setting, because
branches open. The customer's GSTIN is labelled `GSTIN/PAN` and is deliberately
not matched, or the mail would say the goods left from wherever the customer
is.

**Handwriting is never taken as the LR number.** On a real invoice, OCR returned
`164116491010` for a number that is not that. It is offered as a starting point
in the input box for the operator to correct — `lr_guess`, never `lr_number`.

**The GST e-way bill is not a docket.** It names the transporter, so it trips
courier identification, but the long numbers on it are the e-way bill number and
the HSN. Read as a docket it put the ceiling-fan HSN `84145120` into a
customer's mail as their tracking number. Dockets are preferred over e-way
bills, and among dockets the one that actually yields an LR wins.

## Customer names

Recognition returns a whole phrase in one box and drops the spaces inside it,
so a name arrives as `PREMIOENTERPRISES`. That is a fine matching key and an
embarrassing salutation, and a queue where every row demands the same
correction is a queue nobody finishes.

`names.respace` puts back what is recoverable without guessing — a capital in
the middle of a word, and the short closed list of words companies put in their
names:

    PREMIOENTERPRISES     ->  PREMIO ENTERPRISES
    SSRESIDENCY           ->  SS RESIDENCY
    THELIGHTSTORY         ->  THE LIGHT STORY
    MaterialStudio        ->  Material Studio
    MVPATEL&CO            ->  MVPATEL & CO
    LAESPADA              ->  LAESPADA          (left alone)

What cannot be recovered is left alone: `LAESPADA` could be LA ESPADA or LAES
PADA and nothing here pretends to know. Either way the row still asks a person
to confirm the name before it goes out — this only shortens the correction from
typing to reading.

## Reading the notification mail

`email_parser.py` reads dispatch details out of the mail text rather than off a
scan. The figures that matter most — cartons, chargeable weight, dispatch date
— are the ones written by hand on a docket and the ones OCR loses. The same
figures arrive typed.

Entry scope is a business rule, not a parsing one, so what is *read* and what
is *entered* are kept separate:

| Courier | Entered | Freight |
|---|---|---|
| Blue Dart | LR and date only | ignored — not billed per consignment here |
| SM Express | LR, date, cartons, freight, weight | checked against the rates |
| The Professional Couriers | the same | checked against the rates |
| Delhivery | LR, date, cartons, freight | taken exactly as stated |

A Blue Dart mail may well quote cartons and freight; both are read, neither is
entered, and `ignored` says which.

## What the extraction says about itself

Every parse now carries how it got there, so a figure in a customer's mail can
be traced back to the thing it was read off:

```json
{"invoice_number": "LP 262700348", "courier_name": "The Professional Couriers",
 "lr_number": "HRD364081891", "box_count": 1, "chargeable_weight": "0.700",
 "dispatch_date": "2026-08-10", "extraction_path": "courier_docket",
 "confidence_score": 1.0, "requires_human_review": false}
```

`extraction_path` is one of `courier_docket`, `eway_transporter` or
`direct_invoice_top_margin`. Anything inferred drops the score and raises the
flag.

**Carton counts fall back to the invoice's quantities** where the docket gives
nothing — and are marked as estimates, because that is what they are. A fan can
be two cartons and several spares can share a third, which is why the warehouse
writes the number by hand. It is a starting figure for somebody to correct.

## Wording per courier

Each courier has its own wording, seeded in the house style and editable on its
own — changing how Delhivery dispatches read should not touch what goes out
with Blue Dart. They differ only where the courier does: Blue Dart carries
neither a courier charge nor an invoice total, because they are not billed per
consignment here and the office's own wording for them carries neither.

Keeping those seeded templates current without trampling edits needs a marker,
so whatever is seeded is remembered alongside it under `<key>.shipped`. If the
live value still equals what was shipped, nobody has touched it and it can be
replaced; if it differs by a character, it is theirs for ever. Recognising old
versions by some phrase they happen to contain works once and then quietly
stops.

One wording detail: the house line is *"the Blue Dart Lr No."*, which with a
courier called The Professional Couriers reads *"the The Professional
Couriers"*. `{{ courier_ref }}` is the name for use after an article, and
`{{ courier_name }}` the one for the start of a line.

## What every mail carries

* **Greeting:** *Dear Sir / Madam,* — typed over in the mail where the person
  is known.
* **Total Items:** each spare in title case — the invoice's `1 No LED DRIVE 45
  WFORCRYS/ZEPH` goes out as `1 No Led Drive 45 Wforcrys/Zeph`. A letter right
  after a digit stays small (`1.8+1.8uf`). The item list on the pane keeps the
  invoice's own spelling.
* **Closing:** *Please refer to the attached Invoice and {courier} Document for
  your reference.*, two blank lines, then *Regards,*.
* **CC:** the *Always CC* address on Settings (`ops@example.com`) is on
  every mail. The pane shows it as a locked chip; other CCs go beside it.
* **Freight** reads `₹ 1542/-`, rounded to the nearest rupee (a half goes up):
  the calculator's total, and any bare number typed into the freight cell
  (`1542`, `1542.54`, even the old `Rs. 2190.00/-`). Words such as `N/A` or
  `Direct` stay as typed. Freight never holds a mail: blank, `0.00`, `N/A` or
  `Direct` are all sendable.
* **One blank line** under the table, before the closing.
* **Service charges are not items.** An invoice line with HSN `34052000` (the
  customisation charge) is dropped as the invoice is read, from a text PDF or
  a scan alike, and never counted in Total Items.

**Every clock is IST.** The app sets its own process to UTC+5:30 on start
(`fmt.py`), whatever zone the server is in, so SQLite's `localtime`, the mail
log and the dispatch stamps are all Bangalore time, shown `DD/MM/YYYY HH:mm`.
Stamps written before 5 Oct 2026 are in whatever zone the server had then.

**Customer Master** has a bin beside each row's Save. It asks *"Are you sure
you want to delete …?"* and then removes the customer for good; its dispatches
stay, keeping the name read off the invoice, and an open one asks for an
address again.

**One consignment, one mail.** The office often bills one lorry on two
invoices (FR 262703033 and BI 262700288 to LA ESPADA, both under Delhivery LR
320639054) and uploads each PDF. Two open dispatches with the same LR number for
the same customer are joined as soon as both are read: the older keeps the
mail, and the newer's items, invoice total and invoice PDF are added to it. The
list shows "BI 262700288 + FR 262703033"; the extra numbers sit in
`extra_invoice_nos` and count for duplicates and search. Rows already sent, on
the mail log, written by hand or still being read are never joined.

The joined mail's **invoice total is both invoices added together**, and it is
what the freight calculator starts from. It is checked against the Delhivery
waybill's TOTAL INVOICE VALUE for the consignment (kept as
`consignment_total`), and any difference is pointed out. If one invoice's total
could not be read, the waybill's consignment total is used and the row says so.
With no waybill total, the row is held for the total to be typed. It never goes
out carrying one invoice's total alone: on 10 Oct 2026 LI TECH's BI total,
printed "Total lnvoice Amount" and read with a small l, was lost that way.

**Reading a scan.** The invoice number is taken beside "Invoice No:", or on the
line just above or below it — never "whatever comes next", which once was the
invoice date. A number not in the supplier's form (two letters, nine digits) is
replaced by the one in the file name ("FR262703034 - ARIHANT.pdf"). A waybill
covering two invoices fills in neither the invoice number nor the total. "M/S",
"MIS" and "e:M/S" come off customer names. No date outside 2020 to next year is
accepted (OCR once read 04/10/26 followed by the LR as 2632). A page scanned at a
slight tilt is straightened before its item table is read.

**Courier slips, any courier.** A page is an e-way bill only if it carries two
e-way markers ("Part-A Slip", "Way Bill Date", "Reason for Transportation", …),
and never if it calls itself a Consignment Note. SM Express print an "E-WAYBILL
No." box on their own slip, and on 5 Oct 2026 two slips lost their LR to that.
Where the courier's own rule finds nothing:

- the LR is read after a label on the same line (LR No, Docket No, CN No,
  Consignment Note No, Tracking No, Waybill No, AWB), then from the invoice's
  own text;
- the weight is read after Actual, Charged, Gross, Gr. or Net Wt, or before
  "kg";
- the cartons are read from No. of Pkgs, Total Cartons, Boxes, Pkgs, Cartons or
  Articles. With no count on the paperwork, the item quantities stand in, and
  the row says so.

**Cartons.** A count on the courier's paperwork stands ("TOTAL NUMBER OF
BOXES: 20", "No. of Pkgs: 2"), and so does one typed by a person. A count of 0
is no count. Without one, the cartons are the invoice's quantities added up,
never the number of lines. Services and the 34052000 charge are left out, and a
line whose quantity was not read counts as 1 until somebody types it (the row is
held for that anyway). A guess is marked as one (`box_count_estimated`) and is
worked out again whenever the items change: a quantity corrected, a line added,
or a second invoice joined. NEW INDIA's two invoices are 2 + 12 = 14 cartons,
not the first invoice's 2. On upgrade, every open guessed row is recounted once.

**Document mismatch (Delhivery).** One PDF can hold an invoice and another
lorry's waybill: on 16 Oct 2026, LA ESPADA's FR 262703204 had behind it the
Delhivery waybill for BI 262700317 to N.K. TRADERS. At upload a scan's invoice
cannot be read yet, so the dispatch starts from the waybill. Once the invoice is
read, its own number and customer replace the waybill's, unless a person typed
them.

The invoice is then compared with the waybill. **The invoice number
decides.** A waybill that lists this invoice's number belongs to it, however it
spells the customer. On 17 Oct 2026 the right waybill for SHUBHAM WAKCHAURE was
held because it read "Shubham, ShubhamWakchaure" against the invoice's "MR
ShubhamWakchaure". A waybill listing only other numbers is another lorry's.
Only where the waybill prints no invoice number is the customer compared, and
then generously (`names.same_customer`): titles (M/S, MR, DR, SHRI), legal
forms (Pvt Ltd, LLP), "&" for "and", word order and every name the recipient
is printed under. Only Delhivery is checked: its waybill prints both outright,
while other couriers' slips are handwritten. On a disagreement the dispatch is **held** with a red
*Document Mismatch Warning* banner, and its LR, cartons and weight are marked
*⚠️ Unverified LR*. Open in Outlook stays off until somebody presses *I've
checked — they belong together*, replaces the LR copy, or removes the dispatch.

**Item rows.** A line that has a row's own serial number (one past the last,
across pages), HSN or amounts is an item of its own, even when its quantity
did not read. Only a line with nothing but a name is a wrapped name. Stray
marks come off a quantity ("1-", "1.", a 1 read as l or I). Last, the items'
amounts are added up and compared with the invoice's printed Taxable Amount;
a difference is pointed out with the amount missing. On 15 Oct 2026, SHUBH
HOME's KAMAL 52 MATTE WHITE (quantity read "1-", on page 2) had been glued onto
HUGGER above it and left the mail.

**Today's documents are pinned.** `tests/test_oct5_golden.py` reads all seven
office documents of 5 Oct 2026 and checks every field: invoice number, LR,
cartons (and whether they are a guess), weight, total, dispatch date and items.
A change that brings back any of that day's faults fails it. The later reading
steps are fail-safe: if one trips over an unfamiliar page, everything read
before it is kept, and the row names the part to check by hand.

A long number standing alone on the slip is only *offered* ("The courier slip
reads …, Use it"), never kept, because it could be anybody's number.

The edit form has no Customer email box: the TO addresses are the one place an
address is typed.

**The queue list is first in, first out.** Rows are in upload order, with scans
still being read at the bottom. The **Sent** tab is the other way round: the
mail sent (or opened in Outlook) most recently is on top. On **All**, what is
still waiting comes first. A row moves into its place the moment it is
read, and the counts update after every save, without a page refresh.

**No freight? It asks, it never blocks.** For SM Express and Delhivery,
Open in Outlook first checks the mail's freight row (`/outlook/check`). If the
row is missing, empty or nought, it asks: *"Freight charges are empty for
Delhivery (BI 262700288). Do you want to proceed without adding freight?"*

- **Go Back / Add Freight** puts the cursor in that mail's freight cell, opening
  the dispatch on the right first if needed.
- **Proceed Anyway** opens Outlook as it is.

Words typed there ("N/A", "Paid by customer") count as an answer. Other couriers
are never asked.

**Open in Outlook** unlocks as soon as the mail can go: an address typed in
redraws the button at once. The footer button stays in view. With nothing
ticked it opens the dispatch shown on the right, if it is ready. **Save
details** also counts as checking the customer's name; there is no separate
"the name reads right" click.

The dispatch date reads **DD/MM/YY** (`05/10/26`). It is a short text box,
because a browser's own date box cannot show a two-digit year. A calendar
button inside its edge opens the browser's picker, and two small **Today** /
**Yest.** chips beside it fill in that day in IST. "5/10/2026" or "051026" is
tidied to 05/10/26 on leaving the box. A date that is no date (31/02/26) is
marked, and the form will not save until it is fixed. The server checks it too
and keeps the date as ISO. Leaving the Edit
details form unsaved — another dispatch, a change elsewhere in the pane, Open
in Outlook, another page — asks *Save Details* or *Discard Changes* first.

## Editing one mail

The mail on the dispatch page is not a preview, it is the mail: a text box
holding exactly what will be sent, editable before it goes. No amount of
parsing gets every item name right — one real line reads
`FANROD26MM_(ININCHES)` — and the customer reads it.

An edit changes **that dispatch only**. The template, and every mail after it,
is untouched; one awkward item name should not rewrite the house wording. "Back
to the template" undoes it.

Placeholders left in an edited mail are still filled, so changing the wording
does not freeze the LR number along with it. What is typed *over* them is
literal, which is the point and also the trap — an edited mail no longer
follows the fields on the row. The queue row says **mail edited** so that is
not a thing you find out afterwards.

## Duplicate mails

Three defences, because sending a customer the same dispatch mail twice is the
failure that costs the most goodwill:

1. `invoice_no` is uniquely indexed, so the same invoice cannot be queued
   twice. Re-uploading today's folder tomorrow does nothing.
2. Typing a number that is already in the queue is refused with a sentence on
   the row, not a database error.
3. Once a mail has gone out, that dispatch's invoice number is frozen by a
   trigger — it cannot be renamed to sneak a second copy through.

## Categorising items

The hard part is that **a fan's name never says "fan"**. The models are called
VIENNA, MICRON, HAWK, BUDDY, PHOENIX 52 WALNUT. No keyword rule could ever find
them.

What saves it is the invoice's own Description column — "Ceiling Fan",
"Pedestal Fan", "Table Fan" — which the parser now reads. So two signals are
used, in this order:

1. the **item name**, against the learned patterns
2. the **description**, against the same patterns

Name first, and that order is load-bearing: a rod is printed as
`FAN ROD19MM_(IN INCHES)` with the description `Parts of Electric Fans`. The
description only says it is a spare; the name says which one.

Sixteen seed rules categorise every line on every real invoice tested. Anything
new goes to the Uncategorised screen, is assigned once, and is remembered —
including for every line already waiting on it.

There is a sixth category beyond the five in the brief: **`service`**. Invoices
carry lines like `ERECTION COMMISSIONING AND INSTALLATION SERVICES`. Filed as a
spare, that would tell a customer they are receiving three spare parts that do
not exist. Services are left out of the spares breakdown.

## Money and dates

`Decimal` throughout — parsed as a string, stored as a string, added as
`Decimal`. `fmt.dec` **raises on a float** rather than rounding it quietly.
Money prints Indian-grouped: `₹1,83,932.09`.

Dates are stored ISO so the queue can sort and filter, and are shown and mailed
`DD/MM/YYYY`, always day-first. The invoice's own printed date is kept verbatim
in `invoice_date_raw` so a bad parse is recoverable.

## Rules the database enforces

Triggers, not conventions — they hold against a database browser too:

| Rule | What happens if you try |
|---|---|
| The mail log is append-only | `mail log is append-only` |
| A sent dispatch is never deleted | `a sent dispatch cannot be deleted` |
| A sent dispatch's invoice number is frozen | `the invoice number of a sent dispatch is immutable` |

One relaxation, and only one: a **dry-run** log entry may be deleted, alongside
the dispatch it belongs to. A rehearsal reached nobody, so it is not evidence
of anything. Editing one is still refused, and entries for mails that were sent
— or that failed on the way out — cannot be touched at all.

## Removing a dispatch

**Removing deletes it.** There is no cancelled state to land in: a row nobody
intends to send is a row in the way, and parking it kept the invoice number
claimed so the same PDF could not be uploaded again. Removing frees the number.
If it is wanted back, upload it.

The exception is anything already mailed. A sent dispatch, or one whose mail
failed on its way out, stays — the mail log is the proof of what went out and
it points at the row.

---

## Layout

```
app.py              routes: queue, inline edits, settings, log
db.py               all SQL, and hold_reasons() — the rules that gate a send
schema.sql          tables, indexes and the triggers above
categorise.py       item name / description -> category, and the seed rules
courier.py          compute_courier_charge — STUB, awaiting the real formula
mailtext.py         {{ placeholder }} rendering; no code execution in templates
mailer.py           build one mail; send a batch; dry run writes to the outbox
fmt.py              Decimal money, Indian grouping, DD/MM/YYYY
parsing/            invoice_parser.py, extended from the gate pass app
templates/          Jinja; _row.html is one queue row, swapped over htmx
storage/            the database, uploads and the outbox (not in git)
tests/              pytest; Graph is always injected, never reached
```

### What came from the gate pass app

`invoice_parser.py` and `stock_transfer_parser.py` are that app's, extended
here — additively, so the gate pass app is unaffected by the new keys:

* each item now carries `description`, `unit_price` and `line_total`
* the invoice's grand total is read into `invoice_total`
* amounts survive a supplier who draws no rule between Unit Price and Total,
  where both land in one cell as `8471.19 33884.76`

The screen styles are that app's stylesheet unchanged, with the queue appended,
so the two look like one product.

## Phases 2 and 3

Not built, not designed out either. Phase 2 is a watched folder that OCRs
incoming scans and matches them to dispatch records — `invoice_scan_path` is
already a separate field from `invoice_pdf_path`, and the "using system copy"
note is already the thing OCR would clear. Phase 3 is delivery tracking and
resend — the mail log already numbers attempts per dispatch.
