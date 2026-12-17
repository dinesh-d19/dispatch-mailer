"""The reader process: a scan that hangs or crashes must not stop the queue.

These run a real child process — the point is that it can be killed — with a
stand-in in place of the OCR so each test takes seconds, not minutes.
"""

import os

import pytest

import ocr_worker

FAKE = os.path.join(os.path.dirname(__file__), "_fake_reader.py")


@pytest.fixture
def reader():
    made = []

    def make(function):
        r = ocr_worker.Reader(f"{FAKE}:{function}")
        made.append(r)
        return r
    yield make
    for r in made:
        r.close()


def test_a_scan_is_read(reader, tmp_path):
    assert reader("ok").read(str(tmp_path / "a.pdf"), timeout=30)["invoice_no"] == "FR 1"


def test_the_reader_stays_warm_between_scans(reader, tmp_path):
    r = reader("ok")
    r.read(str(tmp_path / "a.pdf"), timeout=30)
    first = r._proc.pid
    r.read(str(tmp_path / "b.pdf"), timeout=30)
    assert r._proc.pid == first, "the models should not be reloaded for every scan"


def test_a_hung_scan_is_stopped_at_its_budget(reader, tmp_path):
    r = reader("hang")
    with pytest.raises(ocr_worker.ReadFailed) as caught:
        r.read(str(tmp_path / "a.pdf"), timeout=2)
    assert "longer than" in str(caught.value)
    assert r._proc is None, "the hung process must be gone, not left running"


def test_after_a_hang_the_next_scan_still_reads(reader, tmp_path):
    """The whole point: one stuck scan must not leave everything behind it
    saying READING for ever."""
    r = reader("flaky")
    with pytest.raises(ocr_worker.ReadFailed):
        r.read(str(tmp_path / "a.pdf"), timeout=2)
    assert r.read(str(tmp_path / "a.pdf"), timeout=30)["invoice_no"] == "FR 2"


def test_a_native_crash_is_reported_not_hung_on(reader, tmp_path):
    r = reader("crash")
    with pytest.raises(ocr_worker.ReadFailed) as caught:
        r.read(str(tmp_path / "a.pdf"), timeout=30)
    assert "crashed" in str(caught.value)


def test_an_exception_in_the_parser_says_what_it_was(reader, tmp_path):
    with pytest.raises(ocr_worker.ReadFailed) as caught:
        reader("raise_error").read(str(tmp_path / "a.pdf"), timeout=30)
    assert "upside down" in str(caught.value)


# --- the retry, end to end through the database -----------------------------

def _pending(store, tmp_path, name="a.pdf"):
    pdf = tmp_path / name
    pdf.write_bytes(b"%PDF-1.4")
    with store:
        cur = store.execute(
            "INSERT INTO dispatches (invoice_no, customer_name, invoice_pdf_path, "
            "ocr_state, status) VALUES ('', '', ?, 'pending', 'draft')", (str(pdf),))
    return cur.lastrowid, str(pdf)


def test_a_hang_is_retried_once_and_then_succeeds(store, tmp_path, reader, monkeypatch):
    dispatch_id, _ = _pending(store, tmp_path)
    monkeypatch.setattr(ocr_worker, "budget_for", lambda path: 2)
    applied = []
    monkeypatch.setattr(ocr_worker.db, "apply_ocr",
                        lambda conn, did, parsed: applied.append(parsed))

    ocr_worker._read_one(dispatch_id, reader("flaky"), attempts=2, pause=0)

    assert applied and applied[0]["invoice_no"] == "FR 2"


def test_a_scan_that_keeps_hanging_ends_up_failed_with_a_reason(store, tmp_path, reader,
                                                               monkeypatch):
    dispatch_id, _ = _pending(store, tmp_path)
    monkeypatch.setattr(ocr_worker, "budget_for", lambda path: 1)

    ocr_worker._read_one(dispatch_id, reader("hang"), attempts=2, pause=0)

    row = ocr_worker.db.get_dispatch(store, dispatch_id)
    assert row["ocr_state"] == "failed"
    assert "tried 2 times" in row["parse_notes"]


def test_the_budget_grows_with_the_bundle(tmp_path, sample):
    one_page = ocr_worker.budget_for(sample("docket_only_sumangali.pdf"))
    three_pages = ocr_worker.budget_for(sample("courier_new_katson.pdf"))
    assert three_pages > one_page
    # Real bundles take up to ~45s alone; the budget must never be tighter.
    assert one_page >= 90


def test_a_killed_reader_leaves_no_page_pictures_behind(reader, tmp_path):
    """Past its budget the reader is killed, and its own cleanup never runs:
    the rendered pages of a customer's invoice must not stay in /tmp."""
    r = reader("render_then_hang")
    scan = str(tmp_path / "a.pdf")
    with pytest.raises(ocr_worker.ReadFailed):
        r.read(scan, timeout=3)
    work = open(scan + ".where").read()
    assert not os.path.exists(work)
    assert r._scratch is None


def test_a_closed_reader_removes_its_scratch(reader, tmp_path):
    r = reader("ok")
    r.read(str(tmp_path / "a.pdf"), timeout=30)
    scratch = r._scratch
    assert scratch and os.path.isdir(scratch)
    r.close()
    assert not os.path.exists(scratch)


def test_stale_scratch_is_swept_and_fresh_scratch_is_left(tmp_path, monkeypatch):
    import tempfile
    import time
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    old = tmp_path / "dispatch-ocr-old"
    fresh = tmp_path / "dispatch-ocr-fresh"
    other = tmp_path / "someone-elses"
    for d in (old, fresh, other):
        d.mkdir()
    os.utime(old, (time.time() - 3 * 3600,) * 2)
    os.utime(other, (time.time() - 3 * 3600,) * 2)
    assert ocr_worker.sweep_stale_scratch() == 1
    assert not old.exists() and fresh.exists() and other.exists()


def test_scratch_of_a_stopped_server_goes_at_once(tmp_path, monkeypatch):
    """The server itself was stopped mid-read: its reader folder is swept on
    the next start, not two hours later. A running server's folder stays."""
    import subprocess
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    finished = subprocess.Popen(["true"])
    finished.wait()                          # reaped: that pid is no longer running
    gone_pid = finished.pid
    dead = tmp_path / f"dispatch-reader-{gone_pid}-abc"
    live = tmp_path / f"dispatch-reader-{os.getppid()}-def"
    mine = tmp_path / f"dispatch-reader-{os.getpid()}-ghi"
    for d in (dead, live, mine):
        d.mkdir()
        (d / "page-0-1.png").write_bytes(b"\x89PNG")
    import time
    for _ in range(50):                      # make sure the short-lived pid is gone
        if not ocr_worker._alive(gone_pid):
            break
        time.sleep(0.05)
    assert ocr_worker.sweep_stale_scratch() == 1
    assert not dead.exists() and live.exists() and mine.exists()
