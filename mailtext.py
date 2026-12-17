"""Rendering one dispatch into the subject line and body that get sent.

The template is a row in the settings table, edited on the settings screen, and
substitution is a plain `{{ name }}` swap — no expressions, no loops, no code.
That is a deliberate limit. The person who will actually maintain the house
wording is not a programmer, an unclosed tag should not be able to take the app
down, and a template stored in a database that could execute code is a hole
nobody needs.

The lists that a template cannot build for itself — the item table and the
spares breakdown — are assembled here and handed in as finished text.
"""

import json
import re

import categorise
import fmt

PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")

# Shown on the settings screen so the wording can be edited without guessing.
PLACEHOLDERS = (
    ("customer_name", "the customer, as written in the customer book"),
    ("salutation", "who to address: Mr. Ravi, the contact's name, or Sir or Madam"),
    ("dispatch_location", "the branch it left from, e.g. Bangalore"),
    ("summary_item_count", "what was sent, by kind: 2 Nos Remote"),
    ("itemized_breakdown", "one line per item: 1 No Feather Remote"),
    ("total_packages", "how many packages, 1 unless counted otherwise"),
    ("invoice_no", "invoice number, e.g. FR 262702140"),
    ("invoice_date", "invoice date, DD/MM/YYYY"),
    ("dispatch_date", "dispatch date, DD/MM/YYYY"),
    ("lr_number", "the LR number"),
    ("lr_date", "the LR date, dotted: 18.08.2026"),
    ("item_summary", "what was sent, by kind: 2 Nos Remote"),
    ("item_detail", "what was sent, by name: 2 Nos Elegance Remote"),
    ("courier_name", "the courier carrying it, e.g. Delhivery, Blue Dart"),
    ("courier_ref", "the courier, for use after the word \u201cthe\u201d"),
    ("courier_mail_name", "the courier as the office names it in a mail"),
    ("courier_freight_name", "the courier as it is named on the freight line"),
    ("freight_plain", "the freight written plainly: 5733/-"),
    ("signature", "who the mail is signed by"),
    ("box_count", "how many boxes the consignment is"),
    ("weight_kg", "the chargeable weight in kilograms"),
    ("fan_count", "how many fans, counted by quantity"),
    ("spares_count", "how many spares in total"),
    ("spares_breakdown", "spares by type, e.g. 8 remotes, 2 rods"),
    ("item_list", "every line: quantity and item name"),
    ("invoice_total", "invoice total, e.g. ₹1,83,932.09"),
    ("courier_charge", "the courier charge"),
    ("freight_amount", "the freight the courier quoted, where they quote one"),
    ("grand_total", "invoice total plus courier charge"),
    ("partner_name", "who the mail is to: the contact, or M/S and the company"),
    ("item_lines", "one line per item, services left out: 1 No Motor Humanoid"),
    ("cartons_count", "the carton count as a bare number: 6"),
    ("lr_no_date", "LR number and date together: 71644940/13-08-2026"),
    ("freight_rs", "the freight line's value: ₹ 1543/- (blank where none)"),
    ("repair_note", "the repair / replacement note, when one has been written"),
)

# Labelled blocks in the mail. A block whose value comes out empty is dropped
# whole — label, value and the blank line after it — so a dispatch with no
# repair note, or a courier who is not billed freight, leaves no stray heading
# and no gap. It is also how the mail becomes a table: these labels are the
# left-hand column.
COURIER_LABEL = "Logistics Partner"
FREIGHT_LABEL = "Freight Charges (To Be Paid To Logistics Partner)"
# The names these two rows had before 29 Sep 2026. Templates, edited mails and
# stored tables written then still say them; they are still read as the same
# rows, and drawn under the names above.
LEGACY_LABELS = {"Courier": COURIER_LABEL, "Freight Charges To Be Courier Partner": FREIGHT_LABEL}
TABLE_LABELS = ("Total Items", "Total Cartons", COURIER_LABEL, "LR No./ Date",
                FREIGHT_LABEL) + tuple(LEGACY_LABELS)
NOTE_LABEL = "Note:"


def render(template, values):
    """Swap `{{ name }}` for its value. An unknown placeholder is left exactly
    as it was written rather than being silently blanked — a customer reading
    `{{ lr_numbr }}` in their mail tells you about the typo; an empty gap where
    the LR number should be does not."""
    filled = PLACEHOLDER_RE.sub(
        lambda m: str(values.get(m.group(1), m.group(0))), template or ""
    )
    return tidy(filled)


def blocks(text):
    """The text as paragraphs: runs of lines separated by blank lines."""
    out, current = [], []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        if line.strip():
            current.append(line.rstrip())
        elif current:
            out.append(current)
            current = []
    if current:
        out.append(current)
    return out


# --- the mail's own text, typed freely around its table ----------------------------

# An extra blank line is kept as a line holding only a zero-width space. The
# mail is read as paragraphs split on blank lines, which would fold three blank
# lines into one paragraph break; a spacer line is not blank to that reading,
# so the space survives — and it draws as an empty line, and shows in the box
# as the blank line that was typed. (Not a no-break space: str.strip() eats
# that, and the line would read as blank again.)
SPACER = "\u200b"


def typed_to_text(typed):
    """What was typed in a free-text box, as mail text."""
    lines = [l.rstrip() for l in (typed or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    out, blanks = [], 0
    for line in lines:
        if not line.strip() or line.strip() == SPACER:
            blanks += 1
            continue
        if blanks:
            out.append("")                          # the paragraph break
            out.extend([SPACER] * (blanks - 1))     # and every blank line past it
            blanks = 0
        out.append(line)
    return "\n".join(out)


def text_to_typed(text):
    """Mail text as it goes back in the box: spacer lines as blank lines."""
    return "\n".join("" if line.strip() == SPACER else line for line in (text or "").split("\n"))


def free_parts(raw_body):
    """(opening blocks, Note blocks, table blocks, closing blocks) of a mail.

    The opening is everything above the table but the Note, which has a box of
    its own; the closing is everything after the table. None of the four when
    the mail has no table.
    """
    before, table, after = split_table(raw_body)
    if not table:
        return None
    head = blocks(before)
    note = [b for b in head if _labelled(b) == NOTE_LABEL]
    opening = [b for b in head if _labelled(b) != NOTE_LABEL]
    return opening, note, table, blocks(after)


def join_blocks(bs):
    return "\n\n".join("\n".join(b) for b in bs)


def keep_placeholders(typed_blocks, candidates, values):
    """Typed paragraphs, each put back as the placeholder text it came from if
    it still reads the same — so a line left alone keeps following the dispatch
    and only what was actually changed is fixed as typed."""
    rendered = {}
    for block in candidates:
        bare = list(block)
        while bare and bare[0] == SPACER:
            bare = bare[1:]
        key = " ".join(render("\n".join(bare), values).split())
        rendered.setdefault(key, bare)
    out = []
    for block in typed_blocks:
        spacers = []
        while block and block[0] == SPACER:
            spacers.append(SPACER)
            block = block[1:]
        key = " ".join("\n".join(block).split())
        out.append(spacers + list(rendered.get(key, block)))
    return out


def _labelled(block):
    head = block[0].strip()
    if head in TABLE_LABELS:
        return head
    if head == NOTE_LABEL or head.startswith(NOTE_LABEL + " "):
        return NOTE_LABEL
    return None


def _is_empty_block(block):
    label = _labelled(block)
    if label == NOTE_LABEL:
        return len(block) == 1 and not block[0].strip()[len(NOTE_LABEL):].strip()
    return bool(label) and len(block) == 1


def tidy(text):
    """Drop labelled blocks with nothing under them.

    Only whole blocks, and only ones headed by a known label, so ordinary
    wording is never touched however it is laid out. And a text with nothing
    to drop is returned exactly as it came: a mail somebody has edited goes out
    as they typed it, down to its spacing and its last line ending.
    """
    if "\n" not in (text or ""):
        return text                    # a subject line, or a one-liner
    all_blocks = blocks(text)
    if not any(_is_empty_block(b) for b in all_blocks):
        return text
    kept = ["\n".join(b) for b in all_blocks if not _is_empty_block(b)]
    return "\n\n".join(kept) + ("\n" if text.endswith("\n") else "")


# Which value fills each table row. A mail somebody has edited keeps their
# wording everywhere else; these rows always carry the dispatch's own figures.
BLOCK_VALUES = {
    "Total Items": "item_lines",
    "Total Cartons": "cartons_count",
    COURIER_LABEL: "courier_mail_name",
    "LR No./ Date": "lr_no_date",
    FREIGHT_LABEL: "freight_rs",
    "Courier": "courier_mail_name",
    "Freight Charges To Be Courier Partner": "freight_rs",
}


def _squash(text):
    return re.sub(r"[^a-z]", "", (text or "").lower())


def label_lines(label):
    """A label as it is shown: "LR No./ Date" stacks as "LR No." over "Date".

    Only the display changes. The mail's text keeps the one-line label, which
    is what the table is found by when a mail is read back.
    """
    if _squash(label) == "lrnodate":
        return ["LR No.", "Date"]
    return [label]


def label_html(label):
    from html import escape
    return "<br>".join(escape(line) for line in label_lines(label))


_LABEL_BY_SQUASH = {_squash(label): label for label in TABLE_LABELS}


def _table_label(block):
    """(label, how many lines it takes) — a label wrapped onto two lines counts.

    A mail copied out of the rendered table comes back with "LR No./ Date"
    split as "LR No." and "Date", and it then matches nothing: the row fell
    out of the table and went to the customer as loose lines.
    """
    one = _LABEL_BY_SQUASH.get(_squash(block[0]))
    if one:
        return one, 1
    if len(block) >= 2:
        two = _LABEL_BY_SQUASH.get(_squash(block[0] + block[1]))
        if two:
            return two, 2
    return None, 0


# --- the mail's table, row by row ---------------------------------------------
#
# The table is a list of rows, each a label and a value. A standard row has a
# key, and its value comes from the dispatch unless somebody has typed one; a
# row somebody added has no key and only ever says what was typed. Stored per
# dispatch as JSON (dispatches.mail_table); an empty column means the standard
# rows, all filled from the dispatch.

STANDARD_ROWS = (
    ("items", "Total Items", "item_lines", "type the items — e.g. 1 No CLIFF BLACK"),
    ("cartons", "Total Cartons", "cartons_count", "how many cartons"),
    ("courier", COURIER_LABEL, "courier_mail_name", "Please select or enter the courier name"),
    ("lr", "LR No./ Date", "lr_no_date", "LR number, and the date on the line below"),
    ("freight", FREIGHT_LABEL, "freight_rs", "e.g. 1542 — written ₹ 1542/-"),
)
_AUTO_FIELD = {key: field for key, _, field, _ in STANDARD_ROWS}
_PLACEHOLDER = {key: hint for key, _, _, hint in STANDARD_ROWS}
KEY_BY_LABEL = {_squash(label): key for key, label, _, _ in STANDARD_ROWS}
KEY_BY_LABEL.update({_squash(old): KEY_BY_LABEL[_squash(new)] for old, new in LEGACY_LABELS.items()})


def default_rows(freight_applies=True):
    """The standard rows. No freight row except for SM Express and Delhivery —
    for anyone else it comes from the calculator's Apply, or is added by hand."""
    return [{"key": key, "label": label, "value": None}
            for key, label, _, _ in STANDARD_ROWS
            if key != "freight" or freight_applies]


def stored_rows(raw):
    """The rows saved on a dispatch, or None when it has never been edited."""
    if not (raw or "").strip():
        return None
    try:
        rows = json.loads(raw)
    except ValueError:
        return None
    return [r for r in rows if isinstance(r, dict) and "label" in r]


def resolve_rows(rows, values, freight_applies=True, freight_locked=False):
    """Each row with the value it will show: what was typed, or the dispatch's.

    `manual` says which: a typed value wins, and stays until it is reset.
    """
    rows = rows if rows is not None else default_rows(freight_applies)
    out = []
    for index, row in enumerate(rows):
        key = row.get("key")
        auto = str(values.get(_AUTO_FIELD.get(key, ""), "") or "").strip() if key else ""
        typed = row.get("value")
        manual = typed is not None
        # A freight row this courier does not carry as standard, never filled
        # and never added by hand, is not shown at all. (One added by hand
        # starts as "" rather than None, so it stays.)
        if key == "freight" and not freight_applies and typed is None:
            continue
        optional = False
        out.append({
            "index": index, "key": key, "label": LEGACY_LABELS.get(row.get("label") or "", row.get("label") or ""),
            # A freight amount always reads "₹ 1542/-", whenever it was typed.
            "value": ((freight_text(typed) if key == "freight" else (typed or "").strip())
                      if manual else auto),
            "auto": auto, "manual": manual, "optional": optional,
            "source": row.get("source") or "", "calc": row.get("calc") or "",
            "locked": key == "freight" and freight_locked,
            "shown_label": "\n".join(label_lines(LEGACY_LABELS.get(row.get("label") or "", row.get("label") or ""))),
            "placeholder": ("not charged for this courier — leave empty, or type one"
                            if optional else _PLACEHOLDER.get(key) or "type a value"),
        })
    return out


def split_table(text, extra_labels=()):
    """(text before the table, the table's blocks, text after it).

    The table is found by its labels — including one wrapped onto two lines —
    wherever they are. A mail written without the table at all comes back with
    no table blocks, and is then left exactly as it is.
    """
    all_blocks = blocks(text)
    # A row somebody added carries a label this app did not write; the rows
    # already on the dispatch say which labels those are.
    extra = {l.strip() for l in extra_labels if l and l.strip()}
    marks = [i for i, b in enumerate(all_blocks)
             if _table_label(b)[0] or (b[0].strip() in extra and len(b) > 1)]
    if not marks:
        return text, [], ""
    first, last = marks[0], marks[-1]
    before = [b for i, b in enumerate(all_blocks) if i < first]
    middle_other = [b for i, b in enumerate(all_blocks)
                    if first <= i <= last and i not in marks]
    after = middle_other + [b for i, b in enumerate(all_blocks) if i > last]
    join = lambda bs: "\n\n".join("\n".join(b) for b in bs)
    return join(before), [all_blocks[i] for i in marks], join(after)


def compose(text, resolved):
    """The mail with its table replaced by these rows, empty ones left out.

    Empty rows are shown on the pane, as a box to fill; they are never sent.
    """
    before, table, after = split_table(text, [r["label"] for r in resolved])
    if not table:
        return text
    rows = ["\n".join([r["label"]] + r["value"].split("\n"))
            for r in resolved if r["value"] and r["label"]]
    parts = [p for p in (before, "\n\n".join(rows), after) if p.strip()]
    return "\n\n".join(parts) + ("\n" if text.endswith("\n") else "")


def sync_blocks(text, values):
    """A hand-edited mail with its standard rows filled from the dispatch."""
    return compose(text, resolve_rows(None, values))


# --- the foot of every mail ------------------------------------------------------
#
# Under the sign-off, on every mail and not to be edited away: the delivery
# notice. Added when the mail is built, so the pane, the preview and what is
# sent all end the same way.

TEAM_LINE = "Acme Team"
NOTICE_TITLE = "\U0001F69A Important Delivery Notice:"
NOTICE_TEXT = ("Please inspect your package thoroughly before accepting or signing for "
               "delivery. If you notice any damage, tampering, or issues with the package, "
               "please raise your concern immediately with the delivery partner (courier "
               "rider) before they leave.")


def with_footer(body, team=None):
    """The mail with the delivery notice after its sign-off.

    (The team line and the fan mark that stood between them were taken off on
    29 Sep 2026: the sign-off is what the closing box says, and no more.)
    """
    body = (body or "").rstrip()
    lines = body.split("\n")
    if lines and lines[-1].strip() == TEAM_LINE:
        lines = lines[:-1]                      # a line left from before: not wanted now
    body = "\n".join(lines).rstrip()
    return f"{body}\n\n{NOTICE_TITLE}\n{NOTICE_TEXT}"


def notice_html():
    from html import escape
    return ('<div style="margin:14pt 0 0;padding:10px 12px;background:#fffbeb;'
            'border:1px solid #fde68a;border-radius:6px;font-family:Arial,sans-serif;'
            'font-size:10pt;line-height:1.6;color:#78350f;">\n'
            f'<b>{escape(NOTICE_TITLE)}</b><br>\n{escape(NOTICE_TEXT)}\n</div>')


def to_html(text, extra_labels=()):
    """The mail as the office's Word template lays it out: a two-column table.

    Paragraphs stay paragraphs. The labelled blocks become rows of one table —
    label bold on the left, value on the right, one line per item — and a note
    is a bold "Note:" over the note in italics. Arial 10.5pt, thin light-grey
    borders and 8px padding on every cell, set inline for Outlook.

    Everything is escaped: what arrives here is text somebody may have typed.
    """
    from html import escape

    # Written for Outlook's Word-based renderer as much as for a browser:
    # borders and padding inline on every cell, widths in pixels as attributes
    # (Outlook ignores table-layout:fixed and percentage columns), and one row
    # to a line — the HTML must never become one long line, or whatever
    # encodes it has to cut through tags to wrap it.
    font = "font-family:Arial,sans-serif;font-size:10.5pt;color:#111827;"
    cell = "border:1px solid #e5e7eb;padding:8px;vertical-align:top;" + font
    parts, rows = [], []

    def flush():
        if rows:
            # Exactly one blank line under the table (5 Oct 2026): an empty
            # line of the mail's own font, not a margin — Outlook drops margins
            # on a table, and a browser adds them to the paragraph's own.
            parts.append(
                '<table width="628" cellspacing="0" cellpadding="0" border="0" '
                'style="border-collapse:collapse;width:628px;margin:6pt 0 0;">\n'
                + "\n".join(rows) + "\n</table>\n"
                f'<p style="{font}margin:0;">&nbsp;</p>')
            rows.clear()

    for block in blocks(text):
        label = _labelled(block)
        wrapped, taken = _table_label(block)
        if wrapped and label is None:
            label, block = wrapped, [wrapped] + block[taken:]
        if label is None and block[0].strip() in extra_labels and len(block) > 1:
            label = block[0].strip()
        if label in TABLE_LABELS or (label in extra_labels and label):
            value = "<br>\n".join(escape(line.strip()) for line in block[1:])
            rows.append(f'<tr><td width="239" style="{cell}width:239px;font-weight:bold;">'
                        f'{label_html(label)}</td>\n'
                        f'<td width="389" style="{cell}width:389px;">{value}</td></tr>')
            continue
        flush()
        if block[0].strip() == NOTICE_TITLE:
            parts.append(notice_html())
            continue
        if label == NOTE_LABEL:
            first = block[0].strip()[len(NOTE_LABEL):].strip()
            lines = ([first] if first else []) + [l.strip() for l in block[1:]]
            note = "<br>\n".join(escape(l) for l in lines)
            parts.append(f'<p style="{font}margin:0 0 10pt;"><b>Note:</b><br>\n'
                         f'<i>{note}</i></p>')
        else:
            lines = [escape(l) for l in block]
            parts.append(f'<p style="{font}margin:0 0 10pt;">' + "<br>\n".join(lines) + "</p>")
    flush()
    return '<div style="' + font + '">\n' + "\n".join(parts) + "\n</div>"


def html_document(text, extra_labels=()):
    """The mail as a whole HTML document, its character set declared: what
    Outlook is handed as the body of a new mail."""
    return ('<!DOCTYPE html>\n<html>\n<head>\n'
            '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">\n'
            "</head>\n<body>\n" + to_html(text, extra_labels) + "\n</body>\n</html>\n")


def values_for(dispatch, items, customer, signature=""):
    """Everything a template may refer to, already formatted for reading.

    `dispatch` is a row, `items` its lines, `customer` the row we are mailing.
    """
    # A service charge stored before it was left out at reading (HSN 34052000)
    # is still not something the customer receives.
    items = [i for i in items if not categorise.is_service_charge(_field(i, "hsn"))]
    fans, spares = _counts(items)
    total = fmt.dec(dispatch["invoice_total"])
    charge = fmt.dec(dispatch["courier_charge"])
    grand = (total + charge) if (total is not None and charge is not None) else None

    return {
        "signature": signature,
        "customer_name": (customer["name"] if customer else dispatch["customer_name"]),
        "salutation": salutation(customer),
        "dispatch_location": dispatch["dispatch_location"],
        "summary_item_count": item_summary(items),
        "itemized_breakdown": itemized_breakdown(items),
        "total_packages": cartons(dispatch["box_count"] or 1),
        "invoice_no": dispatch["invoice_no"],
        "invoice_date": fmt.date_out(dispatch["invoice_date"]),
        "dispatch_date": fmt.date_out(dispatch["dispatch_date"]),
        "lr_number": dispatch["lr_number"],
        # The LR date is the invoice's own date. Blue Dart send no docket, so
        # there is no other date to quote, and the two are the same day.
        "lr_date": fmt.date_dots(dispatch["invoice_date"]),
        "item_summary": item_summary(items),
        "item_detail": item_detail(items),
        "courier_name": dispatch["courier_name"],
        "courier_ref": courier_ref(dispatch["courier_name"]),
        "courier_mail_name": courier_mail_name(dispatch["courier_name"]),
        "courier_freight_name": courier_freight_name(dispatch["courier_name"]),
        "freight_plain": freight_plain(dispatch["courier_charge"]),
        "box_count": str(dispatch["box_count"] or ""),
        "weight_kg": dispatch["weight_kg"],
        "fan_count": str(fans),
        "spares_count": str(sum(spares.values())),
        "spares_breakdown": spares_breakdown(spares),
        "item_list": item_list(items),
        "invoice_total": fmt.money(dispatch["invoice_total"]),
        "courier_charge": fmt.money(dispatch["courier_charge"]),
        "freight_amount": fmt.money(dispatch["freight_amount"]),
        "grand_total": fmt.money(grand) if grand is not None else "",
        "partner_name": partner_name(customer, dispatch),
        "item_lines": itemized_breakdown(items),
        "cartons_count": str(dispatch["box_count"] or ""),
        "lr_no_date": lr_no_date(dispatch),
        "freight_rs": freight_rs(dispatch["courier_charge"]),
        "repair_note": _field(dispatch, "repair_note"),
    }


def _field(row, key):
    try:
        return (row[key] or "").strip()
    except (KeyError, IndexError):
        return ""


def partner_name(customer, dispatch):
    """'Mr. Ravi' or 'Ravi Kumar' where a contact is on file, otherwise 'M/S'
    and the company, and 'Sir or Madam' where there is neither.

    As the office's template has it: "Dear M/S SHUBH HOME FURNISHINGS,".
    """
    person = salutation(customer)
    if person != DEFAULT_SALUTATION:
        return person
    company = (customer["name"] if customer else dispatch["customer_name"]) or ""
    company = company.strip()
    if not company:
        return DEFAULT_SALUTATION
    if re.match(r"(?i)^m\s*/\s*s\b", company):
        return company
    return f"M/S {company}"


def lr_no_date(dispatch):
    """The LR number, and its date on the line below — one table row, two lines,
    under the "LR No." / "Date" of its label. Blank with no LR number to quote."""
    number = (dispatch["lr_number"] or "").strip()
    if not number:
        return ""
    date = fmt.date_dashes(dispatch["invoice_date"])
    return f"{number}\n{date}" if date else number


def freight_rs(amount):
    """'₹ 1543/-', '₹ 5733/-', or "" where no freight is charged.

    Blank for the couriers the freight line is left out for — Blue Dart and
    The Professional Couriers, by the `couriers_without_charge` setting —
    because no charge is worked out for them at all, and a blank value drops
    the whole row from the mail.
    """
    value = fmt.dec(amount)
    if value is None or value <= 0:
        return ""
    return fmt.rupees_mail(value)


# A freight typed as a bare amount, with or without the old "Rs." or the "/-":
# "1542", "1,542.54", "Rs. 2190.00/-", "₹1542".
_TYPED_AMOUNT = re.compile(r"^\s*(?:rs\.?|inr|₹)?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:/-|/|-)?\s*$", re.I)


def freight_text(typed):
    """A freight typed into the mail's table, as the mail writes it.

    An amount becomes '₹ 1542/-', rounded to the rupee — "1542" and
    "Rs. 1542.40/-" alike. Anything that is not an amount ("N/A", "Direct",
    "To pay") is the office's own words and stays exactly as typed.
    """
    text = (typed or "").strip()
    amount = _TYPED_AMOUNT.match(text)
    return fmt.rupees_mail(amount.group(1).replace(",", "")) if amount else text


def _counts(items):
    fans = 0
    spares = {}
    for item in items:
        qty = item["quantity"] or 0
        if item["category"] == "fan":
            fans += qty
        elif item["category"] in categorise.SPARE_CATEGORIES:
            spares[item["category"]] = spares.get(item["category"], 0) + qty
    return fans, spares


def spares_breakdown(spares):
    """{'remote': 8, 'rod': 2} -> '8 remotes and 2 rods'.

    Broken out by type because that is what the brief asks for and what the
    customer actually checks against the cartons. 'none' rather than an empty
    string, so the sentence around it still reads.
    """
    if not spares:
        return "none"
    order = [c for c in categorise.SPARE_CATEGORIES if c in spares]
    parts = [
        fmt.plural(
            spares[c],
            categorise.CATEGORY_LABELS[c].lower(),
            categorise.CATEGORY_PLURALS[c],
        )
        for c in order
    ]
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


# What the office calls each carrier in a mail, which is not always what its
# paperwork calls itself: the docket says THE PROFESSIONAL COURIERS and the
# mail says Professional; the waybill says Delhivery and the mail says
# Delhivery Transport.
COURIER_MAIL_NAMES = {
    "The Professional Couriers": "Professional",
    "Delhivery": "Delhivery Transport",
}

# And a third name again on the freight line, where SM Express Logistics is
# shortened. Read off the real mails; anything not listed keeps its mail name.
COURIER_FREIGHT_NAMES = {"SM Express Logistics": "SM Express"}


def courier_freight_name(courier_name):
    name = (courier_name or "").strip()
    return COURIER_FREIGHT_NAMES.get(name) or courier_mail_name(name)


def freight_plain(amount):
    """'5733/-' — the freight as the office writes it in a mail."""
    value = fmt.dec(amount)
    if value is None:
        return ""
    whole = int(value)
    return f"{whole}/-" if value == whole else f"{value}/-"


def courier_mail_name(courier_name):
    return COURIER_MAIL_NAMES.get((courier_name or "").strip(), courier_name or "")


def courier_ref(courier_name):
    """The courier's name for use after the word "the".

    The house wording is "the Blue Dart Lr No." — which with a courier called
    The Professional Couriers reads "the The Professional Couriers". So the
    article is dropped from the name in that position, and kept where the name
    starts a line.
    """
    name = (courier_name or "").strip()
    return name[4:] if name.lower().startswith("the ") else name


def salutation(customer):
    """Who the mail opens to.

    "Mr. Ravi" where a contact and a title are both on file; the contact's
    name alone where there is no title; "Sir or Madam" where there is no
    contact at all — which is most of the time, because the customer is a
    company (and partner_name then addresses the company, "M/S ...").

    The title is never worked out from the name. A name does not say whether
    somebody is Mr or Ms, and a mail that guesses wrong has insulted the reader
    in its first two words; the name on its own never does.
    """
    if customer is None:
        return DEFAULT_SALUTATION
    name = " ".join((customer["contact_name"] or "").split())
    title = (customer["contact_title"] or "").strip()
    if not name:
        return DEFAULT_SALUTATION
    # With a title, "Mr. Ravi"; without one, the name as it was typed —
    # "Ravi Kumar" — which addresses the person without guessing a title.
    return f"{title} {name.split()[0]}" if title else name


DEFAULT_SALUTATION = "Sir or Madam"


def itemized_breakdown(items):
    """The Total Item block, written the way the office writes it.

        23 Nos Fans                    fans, however many models, on one line
        1 No Tron Motor                every spare named, one line each
        1 No Tron Osc Motor            each word capitalised, the rest small

    The rule is not arbitrary and holds across every real mail read: a customer
    receiving fans is told how many fans, because the model names are on the
    invoice anyway; a customer receiving a spare is told which spare, because
    that is the whole content of the parcel.
    """
    fans = sum(i["quantity"] or 0 for i in items if i["category"] == "fan")

    lines = []
    if fans:
        lines.append(f"{fans} {'No' if fans == 1 else 'Nos'} "
                     f"{SUMMARY_PLURALS['fan'] if fans != 1 else 'Fan'}")
    for item in items:
        # A fitter's time is not something the customer unpacks.
        if item["category"] in ("fan", "service"):
            continue
        name = item["item_name"].strip()
        if not name:
            continue
        quantity = item["quantity"] or 0
        # A length says so: "688 Inches Fan Rod 19mm", never "688 Nos Fan Rod
        # 19mm_(In Inches)". A unit typed on the pane still wins.
        length = categorise.length_unit(name)
        if length:
            name = categorise.without_length_unit(name) or name
        unit = (_field(item, "unit") or length or ("No" if quantity == 1 else "Nos"))
        lines.append(f"{quantity} {unit} {title_case(name)}")
    return "\n".join(lines)


# A word starts at the beginning, after a space, or after one of these: the
# invoices write "45 WFORCRYS/ZEPH" for two names joined by a slash.
_WORD_START = re.compile(r"(^|[\s/\-(])([a-z])")


def title_case(name):
    """'REMOTE LCD 1.8+1.8UF' -> 'Remote Lcd 1.8+1.8uf' (1 Oct 2026).

    Invoices and scans shout every spare's name in capitals; the mail reads
    better with each word's first letter capital and the rest small. Unlike
    str.title(), a letter straight after a digit stays small — '1.8UF' is a
    value with its unit, not two words.
    """
    return _WORD_START.sub(lambda m: m.group(1) + m.group(2).upper(), name.lower())


def cartons(box_count):
    """'1 Package' for one, and the bare number for more.

    Exactly as the office writes it: "Total Cartons / 1 Package", but
    "Total Cartons / 24".
    """
    count = box_count or 0
    return "1 Package" if count == 1 else str(count or "")


# Only "Fan" takes a plural in this wording. The office writes "23 Nos Fans"
# but "2 Nos Motor" and "2 Nos Remote" — read off seven real dispatch mails.
SUMMARY_PLURALS = {"fan": "Fans"}


def item_summary(items):
    """'1 No Remote', '23 Nos Fans', '2 Nos Fans + 2 Nos Motor'.

    By kind rather than by name — what the customer checks off the lorry is how
    many fans and how many spares, not the model names. Categories are joined
    with " + ", which is how the office writes it.
    """
    counts = _counts_by_category(items)
    order = [c for c in categorise.CATEGORIES if c in counts]
    parts = []
    for category in order:
        n = counts[category]
        label = categorise.CATEGORY_LABELS[category]
        if n != 1:
            label = SUMMARY_PLURALS.get(category, label)
        parts.append(f"{n} {'No' if n == 1 else 'Nos'} {label}")
    return " + ".join(parts)


def _counts_by_category(items):
    counts = {}
    for item in items:
        if not item["category"]:
            continue
        length = categorise.length_unit(item["item_name"] or "")
        counts[item["category"]] = counts.get(item["category"], 0) + (1 if length else (item["quantity"] or 0))
    return counts


def item_detail(items):
    """'2 Nos Elegance Remote' — quantity and the name as invoiced."""
    parts = [f"{item['quantity']} Nos {item['item_name']}".strip()
             for item in items if item["item_name"].strip()]
    return _join(parts)


def _join(parts):
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def item_list(items):
    """The item table, as aligned plain text.

    Aligned with spaces rather than tabs: a tab is rendered at a width the
    sender does not control, and the whole point is that the customer can read
    the quantities in a column.
    """
    lines = []
    width = max((len(i["item_name"]) for i in items), default=0)
    width = min(max(width, 20), 52)
    for item in items:
        name = item["item_name"][:width]
        lines.append(f"  {name.ljust(width)}  {item['quantity']}")
    return "\n".join(lines)


def unknown_placeholders(template):
    """Placeholders in a template that this app cannot fill. The settings
    screen shows these as a warning when the wording is saved."""
    known = {name for name, _ in PLACEHOLDERS}
    return sorted({m for m in PLACEHOLDER_RE.findall(template or "") if m not in known})
