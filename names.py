"""Putting the spaces back into a customer's name.

OCR returns a whole phrase in one box and drops the spaces inside it, so the
name comes back as PREMIOENTERPRISES, SSRESIDENCY, THELIGHTSTORY,
SumangaliEnterprises. It is a fine matching key and an embarrassing salutation,
and a queue where every row demands the same correction is a queue nobody
finishes.

Two things are recoverable without guessing:

  * a capital in the middle of a word is a word boundary the recogniser kept —
    "MaterialStudio" is unambiguous
  * the words companies put in their names are a short, closed list —
    ENTERPRISES, RESIDENCY, TRADERS, PVT, LTD — and splitting on those is
    reliable in a way that splitting on a general dictionary is not

What cannot be recovered is left alone. LAESPADA could be LA ESPADA or LAES
PADA and nothing here will pretend to know, so the row still asks a person to
confirm the name before it goes out. This only shortens the correction from
typing to reading.
"""

import re

# Words that appear in Indian company names often enough to split on safely.
# Longest first, so ENTERPRISES is found before ENTERPRISE and PVT before PV.
COMPANY_WORDS = (
    # Carrier words, so a courier's letterhead splits as readily as a
    # customer's name: IDEALEXPRESSCARGO -> IDEAL EXPRESS CARGO.
    "LOGISTICS", "COURIERS", "COURIER", "CARGO", "TRANSPORT", "ROADLINES",
    "ROADWAYS", "CARRIERS", "TRAVELS", "PARCEL", "PACKERS", "MOVERS",
    "EXPRESS", "FREIGHT",
    "ENTERPRISES", "ENTERPRISE", "RESIDENCY", "ELECTRICALS", "ELECTRICAL",
    "ENGINEERING", "CONSTRUCTIONS", "CONSTRUCTION", "CORPORATION", "INTERIORS",
    "INTERIOR", "FURNISHINGS", "FURNISHING", "ASSOCIATES", "INDUSTRIES", "SOLUTIONS",
    "COLLECTION", "APPLIANCES", "MARKETING", "AGENCIES", "TRADERS", "TRADING",
    "LIGHTING", "LIGHTS", "PROJECTS", "BUILDERS", "SYSTEMS", "SERVICES",
    "COMPANY", "STUDIO", "STORES", "STORE", "DECOR", "HOMES", "HOME",
    "GALLERY", "WORLD", "POINT", "PLAZA", "HOUSE", "SALES", "STORY", "LIGHT",
    "PRIVATE", "LIMITED", "GROUP", "CENTRE", "CENTER", "PVT", "LTD", "LLP",
    "INC", "AND", "THE", "CO",
    # Seen on the office's own invoices since, or common enough in a shop's
    # name to be safe: VORAELECTRICSERVICE, DIGITALGADGETS, GIANISRETAIL,
    # KATSONAGENCY, ALLIANCEELECTRICMART.
    "ELECTRONICS", "ELECTRICS", "ELECTRIC", "SERVICE", "AGENCY", "GADGETS",
    "DIGITAL", "RETAILS", "RETAIL", "SEATINGS", "SEATING", "TECHNOLOGIES",
    "CREATIONS", "CONCEPTS", "DESIGNS", "DESIGN", "INTERNATIONAL", "VENTURES",
    "EXPORTS", "IMPORTS", "IMPEX", "OVERSEAS", "GLOBAL", "FURNITURE", "DECORS",
    "LIVING", "SPACES", "HARDWARE", "SANITARY", "SUPPLIERS", "DISTRIBUTORS",
    "DEALERS", "BROTHERS", "SONS", "AUTOMATION", "POWER", "ENERGY", "SOLAR",
    "CONSULTANTS", "ARCHITECTS", "EMPORIUM", "BAZAAR", "MART", "INDIA", "SQUARE",
    "NOVELTIES", "NOVELTY",
)
# Longest first, whatever order they are listed in above.
COMPANY_WORDS = tuple(sorted(set(COMPANY_WORDS), key=lambda w: (-len(w), w)))

_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def respace(name, learned=()):
    """'PREMIOENTERPRISES' -> 'PREMIO ENTERPRISES'. Unknown names come back
    unchanged.

    `learned` is words the office has already spaced correctly — the words of
    the names in the Customer Master — so a name met once and corrected comes
    apart by itself the next time it is read.
    """
    text = (name or "").strip().rstrip(".")
    if not text:
        return name or ""

    # An ampersand is a word boundary in its own right and gets spaced out,
    # otherwise "MVPATEL&CO" comes apart as "MVPATEL& CO".
    text = re.sub(r"\s*&\s*", " & ", text)

    extra = tuple(sorted({w.upper() for w in learned if len(w) >= 3 and w.isalpha()}
                         - set(COMPANY_WORDS), key=lambda w: (-len(w), w)))
    words = COMPANY_WORDS + extra
    parts = []
    for chunk in re.split(r"\s+", text):
        if chunk == "&":
            parts.append(chunk)
            continue
        parts.extend(_split_chunk(chunk, words))
    return " ".join(p for p in parts if p)


def _split_chunk(chunk, words=COMPANY_WORDS):
    """One space-free run -> the words inside it."""
    # A capital after a lower-case letter is a boundary the recogniser kept.
    pieces = _CAMEL_RE.split(chunk)
    learned = set(words) - set(COMPANY_WORDS)
    out = []
    for piece in pieces:
        for part in _split_on_company_words(piece, words):
            # What peeling from the end leaves is split once more — but only
            # by words the office itself has typed into a name, found anywhere
            # in it: RAINFOREST|ECHOES once RAINFOREST has been seen. The
            # general company words are not used this way; anywhere in a run
            # they split HOMESQUARE as HOMES QUARE.
            if learned and len(part) >= 7 and part.upper() not in learned:
                out.extend(_segment(part, learned))
            else:
                out.append(part)
    return out


def _split_on_company_words(text, words=COMPANY_WORDS):
    """Peel known company words off the end, longest first.

    From the end because that is where they sit: PREMIO **ENTERPRISES**, SS
    **RESIDENCY**. Recursive, so THELIGHTSTORY comes apart as STORY, then
    LIGHT, then THE.
    """
    if len(text) < 4:
        return [text]

    upper = text.upper()
    for word in words:
        if len(upper) <= len(word):
            continue
        if upper.endswith(word):
            head = text[: len(text) - len(word)]
            tail = text[len(text) - len(word):]
            # Never strip a name down to nothing — "STORES" on its own is the
            # whole name — nor split a lone letter off a short word: SMART is
            # not S MART. An initial before a long one is real: A & B
            # ENTERPRISES.
            if not head or (len(head) == 1 and len(word) < 6):
                return [text]
            return _split_on_company_words(head, words) + [tail]
    return [text]


def merge_spacing(*readings):
    """One name read more than once — Bill To and Ship To — with every gap any
    of the readings saw. The readings must be the same letters; one that is
    not is ignored.

        "VORAELECTRICSERVICEPVTLTD", "VORA ELECTRICSERVICEPVTLTD"
          -> "VORA ELECTRICSERVICEPVTLTD"
    """
    readings = [r for r in readings if r and r.strip()]
    if not readings:
        return ""
    letters = re.sub(r"\s+", "", readings[0])
    cuts = set()
    for reading in readings:
        if re.sub(r"\s+", "", reading).upper() != letters.upper():
            continue
        at = 0
        for ch in reading.strip():
            if ch.isspace():
                cuts.add(at)
            else:
                at += 1
    return "".join((" " if i in cuts and i else "") + ch for i, ch in enumerate(letters))


# ---------------------------------------------------------------------------
# Item names
# ---------------------------------------------------------------------------
#
# The same problem one column over: REMOTEPROPELLERDCMOTOR, MOTORHUMANOID,
# REMOTELCD2+2.5UF. The office writes them REMOTE PROPELLER DC MOTOR, MOTOR
# HUMANOID, REMOTE LCD 2+2.5UF, and that is what goes in the mail.
#
# The vocabulary is a closed list of part, finish and size words, the model
# names seen on the office's own invoices, and — because new models arrive —
# whatever it learns: every name on a text-layer invoice, where the spacing is
# exact, and every name somebody corrects by hand.

ITEM_WORDS = (
    # parts
    "REMOTE", "MOTOR", "PROPELLER", "DISPLAY", "PCB", "LED", "STRIP", "LCD",
    "MAIN", "ROD", "DOWNROD", "DOWN", "CANOPY", "BLADE", "BLADES", "CAPACITOR",
    "RECEIVER", "CONTROLLER", "CONTROL", "KIT", "OSC", "OSCILLATION", "SWITCH",
    "REGULATOR", "BRACKET", "PLATE", "COVER", "BOARD", "MODULE", "DRIVER",
    "LIGHT", "GLASS", "SHADE", "HOOK", "BALL", "SET", "PARTS", "SPARE", "SPARES",
    "FAN", "FANS", "CEILING", "PEDESTAL", "WALL", "MOUNT", "TABLE", "TRIPOD",
    "EXHAUST", "AIR", "CIRCULATOR", "DC", "AC", "BLDC",
    # finishes and colours
    "MATTE", "MATT", "WHITE", "BLACK", "BROWN", "WALNUT", "OAK", "TEAK", "WOOD",
    "WOODEN", "GOLD", "GOLDEN", "SILVER", "BRASS", "COPPER", "CHROME", "NICKEL",
    "ANTIQUE", "BRONZE", "GREY", "GRAY", "COFFEE", "DARK", "LIGHT", "MUD", "IVORY",
    "BEIGE", "SATIN", "POLISHED", "BRUSHED", "METALLIC",
    # sizes
    "INCHES", "INCH", "MM", "UF",
    # services
    "MAINTENANCE", "REPAIR", "SERVICES", "SERVICE", "INSTALLATION", "ERECTION",
    "COMMISSIONING", "OR", "AND", "OF", "IN",
    # models on the office's invoices
    "HUMANOID", "ORBIT", "HAWK", "LOGAN", "PLUTO", "CHERRY", "AVALON", "TWISTER",
    "CLOUD", "EDGE", "VIENNA", "MICRON", "MODREN", "BUDDY", "PHOENIX", "NIZAM",
    "GRANDMASTER", "RACE", "KAMAL", "ELEGANCE", "CHAKRA", "DRIFT", "HUGGER",
    "METALLICA", "MICA", "VENETIAN", "WINDFLOWER", "FANDELIER", "CLIFF", "HALO",
)

_ITEM_TOKEN_RE = re.compile(
    # 2+2.5UF, 19MM, 52 — a unit only where no letters follow it, or the W of
    # PHOENIX 52 WALNUT is taken for watts and the finish reads "ALNUT".
    r"\d[\d.+/xX]*(?:(?:UF|MFD|MM|CM|KG|HZ|W|V)(?![A-Za-z]))?"
    r"|[A-Za-z]+"
    r"|[^\sA-Za-z\d]+"
)


def respace_item(name, learned=()):
    """'REMOTELCD2+2.5UF' -> 'REMOTE LCD 2+2.5UF'. Unknown runs are left whole."""
    vocab = {w.upper() for w in ITEM_WORDS} | {w.upper() for w in learned if len(w) >= 2}
    out = []
    for chunk in (name or "").split():
        pieces = []
        for token in _ITEM_TOKEN_RE.findall(chunk):
            if token.isalpha():
                pieces.extend(("W", w) for w in _segment(token, vocab))
            elif token[0].isdigit():
                pieces.append(("W", token))
            else:
                pieces.append(("P", token))
        out.append(_join(pieces))
    return re.sub(r"\s+", " ", " ".join(out)).strip()


def _segment(run, vocab):
    """A run of letters as known words, or as itself when that is not possible.

    Fully covered by known words first, fewest words winning. Failing that,
    known words at the front or back with one unknown piece left over — that
    piece is somebody's new model name, and it stays whole. An unknown piece
    shorter than three letters is not allowed: MICAH is not MICA H.
    """
    upper = run.upper()
    whole = _cover(upper, vocab)
    if whole:
        return _keep_case(run, whole)
    best = None
    for cut in range(3, len(upper) - 2):
        head, tail = upper[:cut], upper[cut:]
        for known, unknown, known_first in ((head, tail, True), (tail, head, False)):
            words = _cover(known, vocab, min_len=3)
            if words and len(unknown) >= 3:
                score = len(known)
                if best is None or score > best[0]:
                    best = (score, words + [unknown] if known_first else [unknown] + words)
    return _keep_case(run, best[1]) if best else [run]


def _cover(text, vocab, min_len=2):
    """Split text into vocabulary words, fewest words first, or None."""
    n = len(text)
    best = [None] * (n + 1)
    best[0] = []
    for end in range(1, n + 1):
        for start in range(end):
            word = text[start:end]
            if best[start] is not None and len(word) >= min_len and word in vocab:
                candidate = best[start] + [word]
                if best[end] is None or len(candidate) < len(best[end]):
                    best[end] = candidate
    return best[n]


def _keep_case(original, words):
    out, at = [], 0
    for w in words:
        out.append(original[at:at + len(w)])
        at += len(w)
    return out


def _join(pieces):
    """Words with spaces; brackets hugging what they enclose; a dash spaced."""
    text = ""
    for kind, value in pieces:
        if kind == "W":
            text += ("" if not text or text.endswith(("(", "/", "_", "+")) else " ") + value
        elif value in ("-", "–"):
            text += " - "
        elif value.startswith("("):
            text += " " + value
        else:
            text += value
    return text.strip()


# --- Is this the same customer? (16–17 Oct 2026) --------------------------------
#
# The tax invoice and the courier's waybill name the customer in their own ways:
# "MR ShubhamWakchaure" on the invoice, "Shubham, ShubhamWakchaure" on the
# Delhivery waybill (a short name, then the full one); "M/S M V PATEL and CO"
# against "M/S.MVPATEL&CO"; "… PVT LTD" against "… PRIVATE LIMITED". All of those
# are one customer, and only a genuinely different name — LA ESPADA against
# N.K. TRADERS — is not.

_TITLE_RE = re.compile(
    r"^\W*(?:[a-z]{1,2}\s*[:：]\s*(?=m))?"
    r"(?:m\s*/\s*s\.?|(?:messrs|mis|mrs|mr|ms|miss|dr|shri|sri|smt|kum)\b\.?)\s*",
    re.IGNORECASE)
# Legal forms and joining words, which one document prints and the other drops.
_LEGAL_WORDS = {"PVT", "PRIVATE", "LTD", "LIMITED", "LLP", "INC", "CO", "COMPANY", "AND", "THE", "M/S"}
_LEGAL_TAIL_RE = re.compile(r"(?:PVT|PRIVATE|LTD|LIMITED|LLP|INC|COMPANY|CO)+$")


def _without_title(name):
    text = (name or "").strip()
    while True:
        bare = _TITLE_RE.sub("", text, count=1).strip()
        if bare == text or not bare:
            return text
        text = bare


def _name_words(name):
    words = re.findall(r"[A-Z0-9]+", _without_title(name).upper().replace("&", " AND "))
    return [w for w in words if w not in _LEGAL_WORDS]


def name_key(name):
    """A customer name reduced to what two documents can agree on: no title,
    no legal form, no spaces or punctuation, "&" as AND."""
    key = re.sub(r"[^A-Z0-9]", "", _without_title(name).upper().replace("&", "AND"))
    return _LEGAL_TAIL_RE.sub("", key) or key


def same_customer(a, b):
    """True when the two names can be one customer. Either may list several
    names, comma separated ("Shubham, ShubhamWakchaure"): any one agreeing is
    enough. Nothing to compare is no disagreement."""
    import difflib

    names_a = [n for n in re.split(r"[,;]", a or "") if n.strip()] or [""]
    names_b = [n for n in re.split(r"[,;]", b or "") if n.strip()] or [""]
    for one in names_a:
        for other in names_b:
            x, y = name_key(one), name_key(other)
            if not x or not y:
                return True
            short, long_ = sorted((x, y), key=len)
            if x == y or long_.startswith(short) or (len(short) >= 5 and short in long_):
                return True
            if sorted(_name_words(one)) == sorted(_name_words(other)) and _name_words(one):
                return True                       # "WAKCHAURE SHUBHAM" for "SHUBHAM WAKCHAURE"
            if difflib.SequenceMatcher(None, x, y).ratio() >= 0.75:
                return True
    return False
