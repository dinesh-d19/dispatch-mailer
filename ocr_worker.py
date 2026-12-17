"""Reading scans in the background.

OCR takes a dozen seconds a page. Fifty invoices is a quarter of an hour, which
cannot happen inside an upload request — the browser would give up long before
the first row appeared.

So the upload creates the rows immediately, marked `pending`, and this worker
reads them one at a time behind it. The queue shows "reading the scan…" and
each row replaces itself the moment its own scan is done, so the operator can
start on the ones that are already in while the rest arrive.

One reader, not a pool — and that is measured, not assumed. On the office
machine (12 cores) six real bundles took 120s one at a time and 120s two at a
time; each scan simply took twice as long. Pinning threads per worker bought at
best 15% on the total, at the cost of the first row taking 55s to appear
instead of 19s. The office starts on the first rows while the rest arrive, so
the first row is the number that matters.

The reading itself runs in a separate process, supervised from the thread
here. A thread cannot be stopped from outside, so a scan that hung the OCR
engine would have wedged the worker for good, with every upload behind it
saying READING for ever. A process can be killed: past its time budget it is,
a fresh one takes its place with the models loaded again, and the dispatch is
tried once more before it is marked failed.
"""

import multiprocessing
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import traceback

import db

HERE = os.path.dirname(os.path.abspath(__file__))

# Time allowed for one bundle, scaled by its length. Real bundles take 13-43s
# alone on this machine — so a flat 15-20s cutoff would fail half of them — and
# a ten-page bundle legitimately takes several minutes. The point of the limit
# is to catch a hang, not to hurry a slow scan.
SECONDS_BASE = 60
SECONDS_PER_PAGE = 45

# One retry. The OCR is local and deterministic, so a scan that crashed the
# engine will usually crash it again; but a timeout can be contention (a test
# run, a big batch on a busy machine) and deserves a second go.
ATTEMPTS = 2
RETRY_PAUSE = 3

_queue = queue.Queue()
_lock = threading.Lock()

# The reader renders every page of a scan to a picture in a temporary folder.
# Its own cleanup never runs when it is killed — past its budget, or with the
# server — so the pictures of a customer's invoice would stay in /tmp. Each
# reader therefore gets a scratch folder of its own that the supervisor
# deletes when it stops the reader, however it stopped; and anything left by
# a server that was itself killed is swept once it is older than any reading.
SCRATCH_PREFIXES = ("dispatch-reader-", "dispatch-ocr-", "dispatch-zoom-", "dispatch-top-")
STALE_SCRATCH_SECONDS = 2 * 60 * 60


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True                   # exists, but somebody else's
    return True


def _owner(name):
    """The server process a reader scratch folder belongs to, from its name
    (dispatch-reader-<pid>-xxxx), or None when the name does not say."""
    parts = name[len("dispatch-reader-"):].split("-", 1)
    return int(parts[0]) if name.startswith("dispatch-reader-") and parts[0].isdigit() else None


def sweep_stale_scratch(max_age=STALE_SCRATCH_SECONDS):
    """Delete reader scratch left behind in the temp folder. Returns how many.

    A reader folder whose server is no longer running goes at once — the
    server was stopped mid-read and nobody else will clean it. Anything else
    goes only once it is older than any reading could take: another copy of
    the app may be reading into it right now."""
    root = tempfile.gettempdir()
    now = time.time()
    gone = 0
    for name in os.listdir(root):
        if not name.startswith(SCRATCH_PREFIXES):
            continue
        path = os.path.join(root, name)
        owner = _owner(name)
        try:
            if not os.path.isdir(path) or owner == os.getpid():
                continue
            orphaned = owner is not None and not _alive(owner)
            if orphaned or now - os.path.getmtime(path) >= max_age:
                shutil.rmtree(path, ignore_errors=True)
                gone += 1
        except OSError:
            pass
    return gone


# Readers working the queue side by side. Each read already uses every core,
# so a second reader buys throughput, not speed: measured on four cores, four
# scans took 35.2s with one reader and 28.6s with two (1.23x), for ~200 MB more.
# More than two gains little on the office server. OCR_READERS overrides.
READERS = max(1, int(os.environ.get("OCR_READERS", "2") or 2))
_workers = []


def start():
    """Start the readers if they are not already running. Safe to call repeatedly."""
    with _lock:
        _workers[:] = [w for w in _workers if w.is_alive()]
        if len(_workers) >= READERS:
            return
        if not _workers:
            sweep_stale_scratch()    # what a stopped server left mid-read
        while len(_workers) < READERS:
            worker = threading.Thread(target=_run, name=f"ocr-worker-{len(_workers) + 1}", daemon=True)
            worker.start()
            _workers.append(worker)


def enqueue(dispatch_id):
    start()
    _queue.put(dispatch_id)


def pending():
    return _queue.qsize()


def requeue_unfinished():
    """Pick up anything left `pending` by a restart.

    Without this, a dispatch whose scan was being read when the server stopped
    would sit at "reading the scan…" for ever, and the only way out would be to
    delete it and upload it again.
    """
    conn = db.connect()
    rows = conn.execute(
        "SELECT id FROM dispatches WHERE ocr_state = 'pending'"
    ).fetchall()
    conn.close()
    for row in rows:
        enqueue(row["id"])
    return len(rows)


class ReadFailed(Exception):
    """The scan could not be read, and this is why."""


def _serve(conn, target_name, scratch=None):
    """The OCR process: read one path at a time, answer with the result.

    Runs in its own process so that it can be killed. The models are loaded
    once, on the first scan, and stay warm for every scan after it. Every
    temporary file it makes goes under `scratch`, which its supervisor deletes.
    """
    if scratch:
        tempfile.tempdir = scratch
    # Behind the web requests, always (26 Oct 2026). Reading a batch of scans
    # used every core of the office server, and every click on the queue —
    # Save details, Open in Outlook — waited behind it; Open in Outlook waited
    # so long the browser stopped letting the page launch the helper. At a
    # lower priority the scans still use all the machine that is idle, and a
    # click is answered first.
    try:
        os.nice(int(os.environ.get("OCR_NICE", "10")))
    except (OSError, ValueError, AttributeError):
        pass
    sys.path.insert(0, HERE)
    sys.path.insert(0, os.path.join(HERE, "parsing"))
    target = _load_target(target_name)
    while True:
        try:
            path = conn.recv()
        except EOFError:
            return
        try:
            conn.send((True, target(path)))
        except Exception:
            conn.send((False, traceback.format_exc(limit=4)))


def _parse(path):
    import invoice_parser
    import scan_reader
    try:
        return invoice_parser.parse_invoice(
            path, ocr=scan_reader.read_pages,
            read_top=scan_reader.read_top_strip, read_zoom=scan_reader.read_zoom,
            read_figure=scan_reader.read_figure)
    finally:
        scan_reader.forget()


def _load_target(name):
    """The function the reader process runs on each path.

    Named rather than passed, because the reader is a fresh process and has to
    import it for itself. "parse" is the real thing; "some/file.py:function"
    loads a stand-in, which is how the tests make it hang or crash on purpose.
    """
    if name == "parse":
        return _parse
    import importlib.util
    path, function = name.rsplit(":", 1)
    spec = importlib.util.spec_from_file_location("ocr_reader_target", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, function)


class Reader:
    """One OCR process, kept warm, replaced when it hangs or dies."""

    def __init__(self, target_name="parse"):
        self.target_name = target_name
        self._ctx = multiprocessing.get_context("spawn")
        self._proc = None
        self._conn = None
        self._scratch = None

    def _start(self):
        parent, child = self._ctx.Pipe()
        self._scratch = tempfile.mkdtemp(prefix=f"dispatch-reader-{os.getpid()}-")
        self._proc = self._ctx.Process(target=_serve, args=(child, self.target_name, self._scratch),
                                       name="ocr-reader", daemon=True)
        self._proc.start()
        child.close()
        self._conn = parent

    def _kill(self):
        if self._proc is not None and self._proc.is_alive():
            self._proc.kill()
        if self._proc is not None:
            self._proc.join(timeout=5)
        if self._scratch:
            shutil.rmtree(self._scratch, ignore_errors=True)
        self._proc = None
        self._conn = None
        self._scratch = None

    def read(self, path, timeout):
        if self._proc is None or not self._proc.is_alive():
            self._start()
        self._conn.send(path)
        if not self._conn.poll(timeout):
            self._kill()
            raise ReadFailed(f"took longer than {timeout:.0f}s — the reader was "
                             "stopped and restarted")
        try:
            ok, payload = self._conn.recv()
        except (EOFError, OSError):
            # The process died outright — a native crash inside the engine.
            self._kill()
            raise ReadFailed("the reader crashed on this scan")
        if not ok:
            raise ReadFailed(payload.strip().splitlines()[-1])
        return payload

    def close(self):
        self._kill()


def budget_for(path):
    """Seconds allowed for this bundle, from how many pages it has."""
    try:
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            pages = len(pdf.pages)
    except Exception:
        pages = 4
    return SECONDS_BASE + SECONDS_PER_PAGE * max(1, pages)


_in_flight = set()


def _run():
    reader = Reader()                # each worker thread supervises its own process
    while True:
        dispatch_id = _queue.get()
        # The same scan asked for twice (Re-read pressed while it is being
        # read) waits for the first reading to finish instead of racing it.
        with _lock:
            busy = dispatch_id in _in_flight
            if not busy:
                _in_flight.add(dispatch_id)
        if busy:
            _queue.task_done()
            time.sleep(1)
            _queue.put(dispatch_id)
            continue
        sweep_stale_scratch()
        try:
            _read_one(dispatch_id, reader)
        except Exception:
            # Nothing that goes wrong with one dispatch may take the worker
            # down: every dispatch behind it in the queue would stop too.
            traceback.print_exc()
            _mark_failed(dispatch_id, "could not be read: an internal error")
        finally:
            with _lock:
                _in_flight.discard(dispatch_id)
            _queue.task_done()


def _mark_failed(dispatch_id, why):
    try:
        conn = db.connect()
        db.set_ocr_state(conn, dispatch_id, "failed")
        db.add_parse_note(conn, dispatch_id, f"the scan {why}")
        conn.close()
    except Exception:
        traceback.print_exc()


def _read_one(dispatch_id, reader, attempts=ATTEMPTS, pause=RETRY_PAUSE):
    conn = db.connect()
    try:
        dispatch = db.get_dispatch(conn, dispatch_id)
        path = dispatch["invoice_pdf_path"] if dispatch is not None else ""
    finally:
        conn.close()
    if not path:
        return

    budget = budget_for(path)
    last = None
    for attempt in range(1, attempts + 1):
        try:
            parsed = reader.read(path, budget)
            break
        except ReadFailed as exc:
            last = exc
            if attempt < attempts:
                time.sleep(pause * attempt)
    else:
        _mark_failed(dispatch_id, f"{last} (tried {attempts} times)")
        return

    conn = db.connect()
    try:
        # The dispatch may have been removed while its scan was being read.
        if db.get_dispatch(conn, dispatch_id) is None:
            return
        if parsed.get("read_by_ocr"):
            db.apply_ocr(conn, dispatch_id, parsed)
        else:
            db.set_ocr_state(conn, dispatch_id, "failed")
            db.add_parse_note(conn, dispatch_id,
                              "the scan was read but nothing on it could be recognised")
    finally:
        conn.close()
