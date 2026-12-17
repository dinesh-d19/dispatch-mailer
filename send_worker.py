"""Sending a batch in the background, one mail at a time, a few seconds apart.

Pressing Send all ready on fifty dispatches used to mean one web request that
sent fifty mails before it answered: the page sat blank for minutes, and a
reload in the middle of it would have left nobody sure which had gone.

So the button only queues them. This worker sends them one by one, with a
pause between each — a mailbox that fires fifty messages in two seconds looks
like a spammer to Yahoo and to every customer's mail server, and gets treated
like one. The queue page shows each row as SENDING until its turn has passed,
then SENT or FAILED, without a reload.

The pause applies to live sending only. A dry run writes files, and there is
nobody on the other end to be put off by speed.

It is safe to press twice: a dispatch already queued is not queued again, and
one that has been sent cannot be sent again — mailer.build refuses it.
"""

import threading
import time
import traceback

import db
import mailer

DEFAULT_PAUSE = 4          # seconds between live mails

_lock = threading.Lock()
_queue = []                # [(dispatch_id, dry_run, transport, pause)]
_pending = set()
_worker = None
_last = {"sent": 0, "failed": 0, "skipped": 0, "errors": []}


def enqueue(dispatch_ids, dry_run, transport, pause=DEFAULT_PAUSE):
    """Queue these dispatches. Returns how many were newly queued."""
    global _worker
    added = 0
    with _lock:
        for dispatch_id in dispatch_ids:
            if dispatch_id in _pending:
                continue
            _pending.add(dispatch_id)
            _queue.append((dispatch_id, dry_run, transport, pause))
            added += 1
        if added and (_worker is None or not _worker.is_alive()):
            _worker = threading.Thread(target=_run, name="send-worker", daemon=True)
            _worker.start()
    return added


def pending():
    """Dispatch ids queued or being sent right now."""
    with _lock:
        return set(_pending)


def is_sending(dispatch_id):
    with _lock:
        return dispatch_id in _pending


def last_result():
    with _lock:
        return dict(_last)


def _run():
    first = True
    while True:
        with _lock:
            if not _queue:
                return
            dispatch_id, dry_run, transport, pause = _queue.pop(0)
        if not first and not dry_run and pause:
            time.sleep(pause)
        first = False
        try:
            conn = db.connect()
            try:
                result = mailer.send_batch(conn, [dispatch_id], dry_run=dry_run,
                                           transport=transport)
            finally:
                conn.close()
            with _lock:
                for key in ("sent", "failed", "skipped"):
                    _last[key] += result[key]
                _last["errors"] = (_last["errors"] + result["errors"])[-20:]
        except Exception:
            traceback.print_exc()
        finally:
            with _lock:
                _pending.discard(dispatch_id)


def wait(timeout=30):
    """For tests: block until the queue is empty."""
    end = time.time() + timeout
    while time.time() < end:
        with _lock:
            if not _queue and not _pending:
                return True
        time.sleep(0.05)
    return False
