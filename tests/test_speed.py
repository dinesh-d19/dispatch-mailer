"""26 Oct 2026: the office link was slow — Save details, "use these from now
on", and Open in Outlook, which then often needed several clicks. Every pane
and every list entry's poll (every 3 s per scan being read) rebuilt the whole
queue, every mail ever sent, to find one row; each row re-read the settings;
and the OCR readers competed with the web process for every core.

These tests hold the fixes: one row is built for one row, the Sent tab draws
the most recent mail only, the freight question rides with the Outlook ticket
(one round trip, inside the browser's launch window), the stylesheet goes out
gzipped, and the readers run at a lower priority."""

import gzip

import pytest

import db
import ocr_worker


def client():
    import app as webapp
    return webapp.app.test_client()


def _many(store, blank_file, sent=30, open_=3, courier="PK Travels"):
    path = blank_file("i.pdf")
    with store:
        for n in range(open_ + sent):
            status = "draft" if n < open_ else "sent"
            store.execute("INSERT INTO customers (name, match_key, email) VALUES (?, ?, ?)",
                          (f"C {n}", f"c{n}", f"c{n}@x.com"))
            store.execute(
                "INSERT INTO dispatches (invoice_no, customer_id, customer_name, status, courier_name, lr_number, "
                "box_count, invoice_total, invoice_date, dispatch_date, invoice_pdf_path, lr_copy_path, sent_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 2, '100.00', '2026-10-20', '2026-10-21', ?, ?, ?)",
                (f"FR {262700000 + n}", n + 1, f"C {n}", status, courier, str(71700000 + n), path, path,
                 f"2026-10-{1 + n % 25:02d} 10:00:00" if status == "sent" else None))
            store.execute("INSERT INTO dispatch_items (dispatch_id, sl_no, item_name, quantity, category, "
                          "category_source) VALUES (?, 1, 'FAN', 1, 'fan', 'hsn')", (n + 1,))
    for n in range(1, open_ + 1):
        db.refresh(store, n)


@pytest.fixture
def counted(monkeypatch):
    built = []
    real = db._queue_row
    monkeypatch.setattr(db, "_queue_row", lambda *a, **k: built.append(1) or real(*a, **k))
    return built


@pytest.mark.parametrize("url", ["/dispatch/1/item", "/dispatch/1/pane"])
def test_one_row_is_built_for_one_row(store, blank_file, counted, url):
    _many(store, blank_file)
    counted.clear()
    assert client().get(url).status_code == 200
    assert len(counted) == 1


def test_saving_on_the_pane_builds_one_row_on_any_tab(store, blank_file, counted):
    _many(store, blank_file)
    counted.clear()
    client().post("/dispatch/1/edit?next=pane&status=sent", data={"lr_number": "71700000"})
    assert len(counted) <= 2                       # the row before and after — never the list


def test_a_list_reads_the_settings_once(store, blank_file, monkeypatch):
    _many(store, blank_file)
    reads = []
    real = db.get_settings
    monkeypatch.setattr(db, "get_settings", lambda conn: reads.append(1) or real(conn))
    db.queue(store, "sent")
    assert len(reads) == 1


def test_the_sent_tab_draws_the_most_recent_and_says_how_many_more(store, blank_file, monkeypatch):
    monkeypatch.setattr(db, "SENT_SHOWN", 10)
    _many(store, blank_file, sent=14)
    page = client().get("/?status=sent").get_data(as_text=True)
    assert page.count('class="ditem-wrap"') == 10
    assert "4 older sent mails not shown" in page
    # Search still reaches every one of them.
    assert "FR 262700016" in client().get("/?status=sent&q=262700016").get_data(as_text=True)
    assert 'class="qt qt-sent on' in page and '<span class="n">14</span>' in page.split('class="qt qt-sent', 1)[1][:900]


def test_the_freight_question_comes_with_the_ticket(store, blank_file):
    _many(store, blank_file, sent=0, open_=1, courier="Delhivery")
    reply = client().post("/outlook/handoff", data={"id": ["1"]}).get_json()
    assert reply["ok"] and reply["ticket"] and reply["link"].startswith("mailstream:open?")
    assert reply["warnings"] == [{"id": 1, "invoice_no": "FR 262700000", "courier": "Delhivery",
                                  "calculator": False}]


def test_no_question_without_one(store, blank_file):
    _many(store, blank_file, sent=0, open_=1)
    assert client().post("/outlook/handoff", data={"id": ["1"]}).get_json()["warnings"] == []


def test_the_stylesheet_goes_out_gzipped(store):
    plain = client().get("/static/css/style.css")
    packed = client().get("/static/css/style.css", headers={"Accept-Encoding": "gzip, br"})
    assert packed.headers["Content-Encoding"] == "gzip" and "Accept-Encoding" in packed.headers["Vary"]
    assert gzip.decompress(packed.data) == plain.data
    assert len(packed.data) < len(plain.data) / 3
    assert "Content-Encoding" not in plain.headers           # only for a browser that asks


def test_the_readers_step_behind_the_web_requests(monkeypatch):
    asked = []
    monkeypatch.setattr(ocr_worker.os, "nice", lambda n: asked.append(n))

    class Closed:
        def recv(self):
            raise EOFError

    ocr_worker._serve(Closed(), "parse")
    assert asked == [10]


# --- fewer round trips on the public link (26 Oct 2026) -------------------------------

def test_pages_link_versioned_files_kept_for_good(store):
    import re
    page = client().get("/").get_data(as_text=True)
    links = re.findall(r'(?:href|src)="(/static/[^"]+)"', page)
    assert links and all("?v=" in link for link in links)
    for link in links:
        reply = client().get(link)
        assert reply.headers["Cache-Control"] == "public, max-age=31536000, immutable"


def test_an_unversioned_file_is_kept_a_day(store):
    assert client().get("/static/img/fan-mark.png").headers["Cache-Control"] == "public, max-age=86400"


def test_a_changed_file_gets_a_new_link(store, tmp_path, monkeypatch):
    import app as webapp
    (tmp_path / "x.css").write_text("a{}")
    monkeypatch.setattr(webapp.app, "static_folder", str(tmp_path))
    with webapp.app.test_request_context():
        first = webapp.asset("x.css")
        import os, time
        os.utime(tmp_path / "x.css", (time.time() + 60, time.time() + 60))
        assert webapp.asset("x.css") != first


def test_the_page_no_longer_reloads_itself_after_outlook():
    js = open("static/js/queue.js", encoding="utf-8").read()
    assert "location.reload()" not in js
    assert "setInterval(async" not in js               # status asked one at a time, never piled up
