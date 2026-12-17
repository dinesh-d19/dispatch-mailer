"""Stand-ins for the OCR, run inside the reader process by test_ocr_worker."""

import os
import time


def ok(path):
    return {"read_by_ocr": True, "invoice_no": "FR 1", "path": path}


def hang(path):
    time.sleep(3600)


def crash(path):
    os._exit(1)               # a native crash, not a Python exception


def raise_error(path):
    raise ValueError("this page is upside down")


def flaky(path):
    """Hangs the first time for a given path, succeeds after that."""
    marker = path + ".seen"
    if not os.path.exists(marker):
        open(marker, "w").close()
        time.sleep(3600)
    return {"read_by_ocr": True, "invoice_no": "FR 2"}


def render_then_hang(path):
    """Renders a page picture the way scan_reader does, then hangs — killed,
    it never gets to clean its temporary folder up itself."""
    import tempfile
    work = tempfile.mkdtemp(prefix="dispatch-ocr-")
    with open(os.path.join(work, "page-0-1.png"), "wb") as handle:
        handle.write(b"\x89PNG customer invoice page")
    with open(path + ".where", "w") as handle:
        handle.write(work)
    time.sleep(3600)
