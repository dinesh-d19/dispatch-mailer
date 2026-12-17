"""Reading a scanned invoice with OCR.

What the office uploads is a scan: the invoice pages carry no text at all, so
there is nothing for pdfplumber to find. This module renders those pages to
images, recognises the words on them, and hands them back in exactly the shape
pdfplumber would have produced — `{"text": ..., "words": [{text, x0, x1, top,
bottom}]}` — so the whole of invoice_parser works on them unchanged, column
bucketing and all.

Engine choice: RapidOCR (ONNX runtime, CPU). It installs from pip with no
system packages, which matters because the server this runs on cannot have
apt-get run against it casually. Rendering is poppler's pdftoppm, already
present.

OCR is slow — a few seconds a page — so nothing here is called from a web
request. `ocr_worker` runs it in the background and the queue fills in as the
pages come back.
"""

import os
import re
import shutil
import subprocess
import tempfile
import threading

# 200 dpi. At 150 the rupee figures start losing digits; at 300 the recognition
# is no better and each page takes twice as long, which at fifty invoices a day
# is the difference between a coffee and a lunch break.
RENDER_DPI = 200

_engine = None
_engine_lock = threading.Lock()


def available():
    """Is OCR usable on this machine? Both halves have to be present."""
    if shutil.which("pdftoppm") is None:
        return False
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except ImportError:
        try:
            import rapidocr  # noqa: F401   — its successor, for Python 3.13+
        except ImportError:
            return False
    return True


class _RapidOCR3:
    """rapidocr 3 behind rapidocr_onnxruntime's calling convention.

    rapidocr_onnxruntime stops at Python 3.12; the office server runs 3.14,
    where only its successor `rapidocr` installs. That one answers with an
    object (boxes, txts, scores) instead of a list of [box, text, score] and a
    timing — turned back into the old shape here, so nothing else changes.
    """

    def __init__(self):
        from rapidocr import RapidOCR
        self._engine = RapidOCR()

    def __call__(self, image_path):
        if not isinstance(image_path, (str, bytes, os.PathLike)):
            # A cropped picture rather than a file: given as the array the
            # engine would have read from one — colour order and all.
            import numpy
            image_path = numpy.ascontiguousarray(numpy.asarray(image_path.convert("RGB"))[:, :, ::-1])
        out = self._engine(image_path)
        boxes = getattr(out, "boxes", None)
        if boxes is None or not len(boxes):
            return None, getattr(out, "elapse", 0)
        found = [[[list(map(float, point)) for point in box], text, float(score)]
                 for box, text, score in zip(boxes, out.txts, out.scores)]
        return found, getattr(out, "elapse", 0)


def _get_engine():
    """One engine, built once and shared.

    Loading the models takes a couple of seconds and a fair amount of memory,
    and the worker is a single thread, so building one per page would dominate
    the run time.
    """
    global _engine
    with _engine_lock:
        if _engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _engine = RapidOCR()
            except ImportError:
                _engine = _RapidOCR3()
        return _engine


def read_pages(pdf_path, page_indexes=None):
    """OCR the given pages of a PDF. Returns pdfplumber-shaped page dicts.

    Returns [] rather than raising if OCR is not installed or the render fails:
    the caller's fallback is manual entry, which is a worse day but not a
    broken one.
    """
    if not available():
        return []

    pages = []
    with tempfile.TemporaryDirectory(prefix="dispatch-ocr-") as work:
        for index in (page_indexes if page_indexes is not None else [0]):
            image = _render(pdf_path, index, work)
            if image is None:
                continue
            page = _recognise(image, index)
            if page:
                pages.append(page)
    return pages


# The handwritten Blue Dart waybill number is written across the very top of
# the invoice, above the letterhead. It is read on its own, from a crop, at a
# higher resolution than the rest of the page: at 200 dpi over a full page the
# recogniser had almost nothing to work with, and cropping to the strip stops
# it hunting for structure it will not find there.
TOP_STRIP_DPI = 300
TOP_STRIP_FRACTION = 0.18


# When a value under a known heading comes back empty, it is looked for again
# in a crop of just that corner, rendered larger. A consignment note is filled
# in on a dot-matrix printer through carbon paper, and on a faint copy the
# difference between finding 0.700 and finding nothing at all is resolution.
ZOOM_DPI = 450


def read_zoom(pdf_path, page_index, box, dpi=ZOOM_DPI):
    """OCR one rectangle of a page, rendered large.

    `box` is (x0, x1, top, bottom) as fractions of the page. Returns words in
    the same shape as read_pages, with coordinates inside the crop.
    """
    if not available():
        return []
    try:
        from PIL import Image
    except ImportError:
        return []

    full = _page_image(pdf_path, page_index, dpi)
    if full is None:
        return []
    try:
        x0, x1, top, bottom = box
        crop = full.crop((
            max(int(x0 * full.width), 0),
            max(int(top * full.height), 0),
            min(int(x1 * full.width), full.width),
            min(int(bottom * full.height), full.height),
        ))
        if crop.width < 8 or crop.height < 8:
            return []
    except Exception:
        return []
    try:
        # Handed over as the picture itself: the engine turns it into the
        # same array it would have read back from a saved file.
        found, _elapsed = _get_engine()(crop)
    except Exception:
        return []

    out = []
    for shape, text, confidence in (found or []):
        text = (text or "").strip()
        if not text:
            continue
        xs = [point[0] for point in shape]
        ys = [point[1] for point in shape]
        out.append({
            "text": text,
            "x0": float(min(xs)), "x1": float(max(xs)),
            "top": float(min(ys)), "bottom": float(max(ys)),
            "confidence": float(confidence),
        })
    out.sort(key=lambda w: (w["top"], w["x0"]))
    return out


def read_top_strip(pdf_path, page_index=0):
    """Digit runs written across the top of a page, with their confidence.

    Returns [{"text", "digits", "confidence"}] in reading order, or [].
    Nothing here decides whether a run is a waybill number — that is
    couriers.pick_handwritten_lr, which knows what one looks like.
    """
    if not available():
        return []
    try:
        from PIL import Image
    except ImportError:
        return []

    full = _page_image(pdf_path, page_index, TOP_STRIP_DPI)
    if full is None:
        return []
    try:
        strip = full.crop((0, 0, full.width,
                           max(int(full.height * TOP_STRIP_FRACTION), 1)))
        found, _elapsed = _get_engine()(strip)
    except Exception:
        return []

    out = []
    for box, text, confidence in (found or []):
        digits = re.sub(r"[^0-9]", "", text or "")
        if not digits:
            continue
        out.append({
            "text": (text or "").strip(),
            "digits": digits,
            "confidence": float(confidence),
            "top": float(min(point[1] for point in box)),
        })
    out.sort(key=lambda w: w["top"])
    return out


# The last page rendered large, kept for the next look at the same page. An SM
# slip can ask for five second looks — the LR, the invoice beside E-WAY BILL,
# the date, the weight, the pieces — and each one rendered the whole page at
# 450 dpi again to cut one corner out of it. One page, one resolution, one
# entry: a 450 dpi A4 page is some 60 MB, and the reader keeps no more than
# that. `forget()` drops it once a bundle has been read.
_last_image = {"key": None, "image": None}
_last_image_lock = threading.Lock()


def _page_image(pdf_path, index, dpi):
    """One page as a decoded picture, rendered once per bundle and resolution."""
    try:
        from PIL import Image
        stat = os.stat(pdf_path)
    except (ImportError, OSError):
        return None
    key = (os.path.realpath(pdf_path), stat.st_mtime_ns, stat.st_size, index, dpi)
    with _last_image_lock:
        if _last_image["key"] == key:
            return _last_image["image"]
    with tempfile.TemporaryDirectory(prefix="dispatch-zoom-") as work:
        rendered = _render(pdf_path, index, work, dpi=dpi)
        if rendered is None:
            return None
        try:
            with Image.open(rendered) as opened:
                image = opened.convert("RGB")
        except Exception:
            return None
    with _last_image_lock:
        _last_image["key"], _last_image["image"] = key, image
    return image


def forget():
    """Let go of the page kept for second looks — a customer's invoice, in memory."""
    with _last_image_lock:
        _last_image["key"] = _last_image["image"] = None


def _render(pdf_path, index, work, dpi=RENDER_DPI):
    """One page to a picture. pdftoppm counts pages from 1; we count from 0.

    Written as a plain PPM, not a PNG (8 Dec 2026). The pixels are the same —
    checked, not one differs — but squeezing a page into a PNG took 1.6 of the
    1.8 seconds pdftoppm spent on it, and the 450 dpi page a second look is cut
    from took 4.9s instead of 0.7s. The recogniser only ever unpacks it again.
    """
    stem = os.path.join(work, f"page-{index}")
    try:
        subprocess.run(
            ["pdftoppm", "-r", str(dpi),
             "-f", str(index + 1), "-l", str(index + 1), pdf_path, stem],
            check=True, capture_output=True, timeout=120,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    produced = sorted(f for f in os.listdir(work) if f.startswith(f"page-{index}-"))
    return os.path.join(work, produced[0]) if produced else None


def _recognise(image_path, index):
    """One image to words. Coordinates come back in image pixels, which is the
    same coordinate system for every word on the page — and relative position
    is all the column logic ever uses."""
    try:
        found, _elapsed = _get_engine()(image_path)
    except Exception:
        return None
    if not found:
        return None

    words = []
    for box, text, confidence in found:
        text = (text or "").strip()
        if not text:
            continue
        xs = [point[0] for point in box]
        ys = [point[1] for point in box]
        words.append({
            "text": text,
            "x0": float(min(xs)), "x1": float(max(xs)),
            "top": float(min(ys)), "bottom": float(max(ys)),
            "confidence": float(confidence),
        })

    words.sort(key=lambda w: (w["top"], w["x0"]))
    try:
        from PIL import Image
        with Image.open(image_path) as im:
            size = im.size
    except Exception:
        size = (0, 0)
    return {
        "width": float(size[0]),
        "height": float(size[1]),
        "text": _as_lines(words),
        "words": words,
        # No ruling lines: they are pixels in the scan, not objects in a PDF.
        # _column_bounds falls back to the column headings for exactly this.
        "edges": [],
        "index": index,
    }


def _as_lines(words):
    """Rebuild page text from the recognised words, one visual line per line.

    The regex-driven fields (invoice number, date, the grand total) read this
    text, so the words have to be reassembled in reading order rather than in
    whatever order the recogniser happened to emit them.
    """
    lines = []
    for word in words:
        for line in lines:
            if abs(line["top"] - word["top"]) <= _line_tolerance(word):
                line["words"].append(word)
                break
        else:
            lines.append({"top": word["top"], "words": [word]})

    out = []
    for line in lines:
        line["words"].sort(key=lambda w: w["x0"])
        out.append(" ".join(w["text"] for w in line["words"]))
    return "\n".join(out)


def _line_tolerance(word):
    """Half the word's own height. A 200 dpi scan is skewed by a degree or two,
    so a fixed tolerance in points either splits one row into three or merges
    two rows into one, depending on where you are down the page."""
    return max((word["bottom"] - word["top"]) / 2, 4.0)


# ── A handwritten figure inside a ruled cell (8 Dec 2026) ─────────────────────
#
# The SM slip's piece count and chargeable weight are written by hand inside a
# hand-drawn circle, and the circle is what defeated the reading: the detector
# took ring and digits for one blot, or found nothing; the recogniser, which
# knows Chinese as well as English, read a clean "12" as 凡. On the live server
# 107 of 132 SM slips since 13 Nov had their carton count guessed from the
# invoice instead, and 32 of the guesses were wrong.
#
# Two readings are made of the same cell, and both read digits only:
#   detected — the detector's boxes inside the value row, each re-read allowing
#              nothing but 0-9. Its own free reading of the weight 12 was "2";
#              the same box read as digits is 12.
#   cell     — the cell inside its ruled lines, with every stroke that touches
#              the cell's edge dropped (the circle crosses it; the figure does
#              not). Refused outright when a dropped stroke reaches well into
#              the middle, because then a digit is joined to the circle and
#              what is left is part of the number: 12 read as 2, 14 as 1.
# Which of them is believed is the slip reader's decision, not this module's.

FIGURE_INK_THRESHOLD = 190     # ruled lines are grey; anything darker counts
FIGURE_LINE_SHARE = 0.35       # a row or column this full of ink is a ruled line
FIGURE_GLUED_SHARE = 0.30      # dropped ink this deep inside = a digit on the circle
FIGURE_WIDEN = 0.35            # of the box's height, each side: 0.5 lost right answers


def read_figure(pdf_path, page_index, spec, dpi=ZOOM_DPI):
    """Read one handwritten figure. See the note above.

    `spec` is in fractions of the page: "box" (x0, x1, top, bottom) to look in,
    "cell" (left, right, top, bottom) where the cell's ruled lines should be,
    "text_height" of the printed heading and "pitch" of the column grid.
    Returns {"detected": [reading], "cell": reading or None, "cell_refused": why},
    each reading {"digits", "confidence", "share"}.
    """
    out = {"detected": [], "cell": None, "cell_refused": ""}
    if not available():
        return out
    try:
        import cv2
        import numpy
    except ImportError:
        return out
    full = _page_image(pdf_path, page_index, dpi)
    if full is None:
        return out
    try:
        x0, x1, top, bottom = spec["box"]
        left = int(x0 * full.width)
        upper = int(top * full.height)
        crop = numpy.asarray(full.crop((max(left, 0), max(upper, 0),
                                        min(int(x1 * full.width), full.width),
                                        min(int(bottom * full.height), full.height))))
        if crop.shape[0] < 16 or crop.shape[1] < 16:
            return out
        tall = spec["text_height"] * full.height
        pitch = spec["pitch"] * full.width
        cell = (spec["cell"][0] * full.width - left, spec["cell"][1] * full.width - left,
                spec["cell"][2] * full.height - upper, spec["cell"][3] * full.height - upper)
        bgr = numpy.ascontiguousarray(crop[:, :, ::-1])
        engine = _get_engine()
        out["detected"] = _detected_figures(engine, bgr, cell)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        out["cell"], out["cell_refused"] = _figure_in_cell(engine, gray, cell, tall, pitch)
    except Exception:
        return {"detected": [], "cell": None, "cell_refused": "could not be read"}
    return out


def _digits_only(engine, image):
    """The recogniser's reading of one picture, allowed to say nothing but 0-9.

    `share` is how much of the model's own belief the digit kept, at its least
    sure character: near 1 when it was reading a digit anyway, near 0 when the
    best it could do with a letter or a scribble was the nearest digit.
    """
    import numpy
    if image.ndim == 2:
        import cv2
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    height, width = image.shape[:2]
    if height < 8 or width < 8:
        return {"digits": "", "confidence": 0.0, "share": 0.0}
    rec = engine.text_rec
    batch = rec.resize_norm_img(image, max(rec.rec_image_shape[2] / rec.rec_image_shape[1],
                                           width / height))[numpy.newaxis].astype(numpy.float32)
    preds = rec.session(batch)[0][0]
    table = rec.postprocess_op.dict
    columns = [0] + [table[d] for d in "0123456789"]
    allowed = preds[:, columns]
    best = allowed.argmax(1)
    digits, sure, kept, previous = [], [], [], 0
    for step, choice in enumerate(best):
        if choice:
            kept.append(float(allowed[step, choice] / preds[step].max()))
            if choice != previous:
                digits.append("0123456789"[choice - 1])
                sure.append(float(allowed[step, choice]))
        previous = choice
    return {"digits": "".join(digits),
            "confidence": min(sure) if sure else 0.0,
            "share": min(kept) if kept else 0.0}


def _detected_figures(engine, bgr, cell):
    """The detector's boxes whose middle sits in the cell's value row."""
    import numpy
    found, _elapsed = engine(bgr)
    readings = []
    for box, _text, _confidence in (found or []):
        points = numpy.array(box, dtype=numpy.float32)
        xa, xb = int(points[:, 0].min()), int(points[:, 0].max())
        ya, yb = int(points[:, 1].min()), int(points[:, 1].max())
        middle_x, middle_y = (xa + xb) / 2, (ya + yb) / 2
        if not (cell[2] <= middle_y <= cell[3] + (cell[3] - cell[2]) * 0.1):
            continue
        if not (cell[0] - (cell[1] - cell[0]) * 0.5 <= middle_x <= cell[1] + (cell[1] - cell[0]) * 0.5):
            continue
        readings.append(_digits_only(engine, bgr[max(ya, 0):yb, max(xa, 0):xb]))
        # The box is the detector's idea of where the figure ends, and it can
        # stop short: on one slip it boxed the 3 of a two-figure weight and
        # read "3" at 99%. The same box widened either side is read again, and
        # the two have to agree — a digit left outside the box makes them differ.
        wider = int(FIGURE_WIDEN * (yb - ya))
        readings.append(_digits_only(engine, bgr[max(ya, 0):yb, max(xa - wider, 0):xb + wider]))
    return readings


def _ruled(profile):
    """(start, end) of each run where a row or column is mostly ink."""
    runs, start = [], None
    for at, share in enumerate(list(profile) + [0.0]):
        if share > FIGURE_LINE_SHARE and start is None:
            start = at
        elif share <= FIGURE_LINE_SHARE and start is not None:
            runs.append((start, at))
            start = None
    return runs


def _nearest(runs, wanted, within):
    close = [r for r in runs if abs((r[0] + r[1]) / 2 - wanted) <= within]
    return min(close, key=lambda r: abs((r[0] + r[1]) / 2 - wanted)) if close else None


def _figure_in_cell(engine, gray, cell, tall, pitch):
    """The figure inside the cell's ruled lines, with the circle taken off."""
    import cv2
    import numpy
    left_at, right_at, top_at, bottom_at = cell
    ink_mask = (gray < FIGURE_INK_THRESHOLD).astype(numpy.uint8)
    band = ink_mask[int(max(top_at - 1.2 * tall, 0)):int(max(bottom_at, 1))]
    columns = _ruled(band.mean(0))
    left = _nearest(columns, left_at, 0.15 * pitch)
    right = _nearest(columns, right_at, 0.15 * pitch)
    if not left or not right:
        return None, "the cell's ruled lines were not found"
    # Rows measured beside the cell, where no circle crosses the lines.
    beside = ink_mask[:, max(left[0] - int(0.9 * pitch), 0):left[0]]
    if beside.shape[1] < 4:
        beside = ink_mask[:, right[1]:right[1] + int(0.9 * pitch)]
    rows = _ruled(beside.mean(1))
    upper = _nearest(rows, top_at, 0.4 * tall)
    lower = _nearest(rows, bottom_at, 0.5 * tall)
    inset = max(3, int(0.12 * tall))
    y0 = (upper[1] if upper else int(top_at)) + inset
    y1 = (lower[0] if lower else int(bottom_at)) - inset
    x0, x1 = left[1] + inset, right[0] - inset
    inside = gray[max(y0, 0):y1, max(x0, 0):x1]
    if inside.shape[0] < 12 or inside.shape[1] < 12:
        return None, "the cell came out too small"

    _threshold, ink = cv2.threshold(inside, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    count, labels, stats, _centres = cv2.connectedComponentsWithStats(ink, 8)
    height, width = ink.shape
    margin_x, margin_y = 0.22 * width, 0.22 * height
    kept = numpy.zeros_like(ink)
    for k in range(1, count):
        x, y, w, h, area = stats[k]
        if area < 0.002 * height * width:
            continue                                   # a speck of the scan
        if x == 0 or y == 0 or x + w >= width or y + h >= height:
            ys, xs = numpy.nonzero(labels == k)
            deep = ((xs > margin_x) & (xs < width - margin_x)
                    & (ys > margin_y) & (ys < height - margin_y)).sum()
            if deep > FIGURE_GLUED_SHARE * area:
                return None, "a digit is joined to the circle"
            continue                                   # the circle, crossing the edge
        if h > 0.6 * height and w > 0.6 * height and area / float(w * h) < 0.3:
            return None, "the circle is inside the cell"
        kept[labels == k] = 255
    ys, xs = numpy.nonzero(kept)
    if not len(xs):
        return None, "nothing written inside the circle"
    pad = int(0.5 * tall)
    figure = cv2.copyMakeBorder(255 - kept[ys.min():ys.max() + 1, xs.min():xs.max() + 1],
                                pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255)
    return _digits_only(engine, figure), ""
