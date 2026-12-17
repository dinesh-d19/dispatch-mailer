"""Test fixtures.

Every test gets its own database and its own storage directory, so a test can
never see another test's dispatches and a failing run leaves nothing behind.

The real Microsoft Graph API is never reachable from here: `send_batch` takes
its transport as an argument and the tests pass their own.
"""

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "parsing"))

SAMPLES = os.path.join(ROOT, "tests", "sample_invoices")


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch):
    """Every test is signed in unless it says otherwise: the Gatepass sign-in
    has tests of its own (test_sso.py), which switch this back off."""
    import app as webapp
    monkeypatch.setitem(webapp.app.config, "LOGIN_DISABLED", True)


@pytest.fixture(scope="session", autouse=True)
def _cache_ocr():
    """Recognise each sample PDF once per run, not once per test.

    OCR costs about thirteen seconds a page, and two dozen tests reading the
    same six bundles took the suite past twelve minutes — long enough that it
    stops being run, which is the only thing a test suite must not become.

    The results are cached by file and page, and handed back as they are: the
    parser filters and reads pages but never writes to them.
    """
    import scan_reader

    if not scan_reader.available():
        yield
        return

    real = scan_reader.read_pages
    cache = {}

    def cached(pdf_path, page_indexes=None):
        key = (os.path.realpath(pdf_path),
               tuple(page_indexes) if page_indexes is not None else None)
        if key not in cache:
            cache[key] = real(pdf_path, page_indexes)
        return cache[key]

    scan_reader.read_pages = cached
    yield
    scan_reader.read_pages = real


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A fresh database and storage tree. Returns an open connection."""
    import db

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "dispatch.db"))
    monkeypatch.setattr(db, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(db, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(db, "OUTBOX_DIR", str(tmp_path / "outbox"))
    db.init_db()
    conn = db.connect()
    yield conn
    conn.close()


@pytest.fixture
def sample():
    """Path to one of the real supplier invoices, or a skip.

    The sample PDFs are real invoices carrying a GSTIN and named customers and
    are not in the repository — same rule as the gate pass app. A fresh clone
    skips these tests rather than failing.
    """
    def _get(name):
        path = os.path.join(SAMPLES, name)
        if not os.path.exists(path):
            pytest.skip(f"{name} is not present — see tests/sample_invoices/README.md")
        return path
    return _get


@pytest.fixture
def blank_file(tmp_path):
    """A stand-in attachment that passes the validity checks."""
    def _make(name="lr.pdf", size=2048):
        path = tmp_path / name
        path.write_bytes(b"%PDF-1.4\n" + b"x" * size)
        return str(path)
    return _make
