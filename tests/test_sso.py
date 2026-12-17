"""Signing in through Gatepass.

MailStream has no accounts. Gatepass signs a one-minute token naming the person
and saying they may use MailStream; /auth/sso checks it and starts a session.
Nothing else here answers without one."""

import time

import pytest

import app as webapp
import sso

SECRET = "test-shared-secret-for-mailstream-sso"


@pytest.fixture
def gate(monkeypatch, store):
    monkeypatch.setitem(webapp.app.config, "LOGIN_DISABLED", False)
    monkeypatch.setenv("MAILSTREAM_SSO_SECRET", SECRET)
    sso._used.clear()
    return webapp.app.test_client()


def token(**overrides):
    now = time.time()
    claims = {"iss": "gatepass", "aud": "mailstream", "iat": int(now), "exp": int(now) + 60,
              "jti": f"j-{now}-{len(overrides)}-{sorted(overrides)}", "user_id": "usr_102",
              "name": "Dinesh Dharani", "email": "operator@example-fans.com",
              "permissions": {"gatepass": True, "mailstream": True}}
    claims.update(overrides)
    return sso.sign(claims, overrides.pop("secret", SECRET) if "secret" in overrides else SECRET)


def test_nothing_answers_without_signing_in(gate):
    for path in ("/", "/settings", "/log", "/customers"):
        response = gate.get(path)
        assert response.status_code == 302
        assert response.headers["Location"] == "https://gatepass.example.ts.net/login?next=%2F"
    assert gate.post("/queue/clear").status_code == 401
    assert gate.post("/dispatch/1/outlook.eml").status_code == 401
    htmx = gate.get("/dispatch/1/pane", headers={"HX-Request": "true"})
    assert htmx.status_code == 401 and htmx.headers["HX-Redirect"].endswith("/login?next=%2F")


def test_a_good_token_signs_in_and_shows_who(gate):
    response = gate.get("/auth/sso?token=" + token())
    assert response.status_code == 302 and response.headers["Location"].endswith("/")
    page = gate.get("/").get_data(as_text=True)
    assert "Dinesh Dharani" in page and "operator@example-fans.com" in page
    assert '>DD</button>' in page                                   # initials, above Settings
    assert "https://gatepass.example.ts.net/select-app" in page  # Switch application
    assert 'action="/auth/logout"' in page


def test_the_session_cookie_is_its_own_and_http_only(gate):
    response = gate.get("/auth/sso?token=" + token())
    cookie = response.headers["Set-Cookie"]
    assert cookie.startswith("mailstream_session=") and "HttpOnly" in cookie and "SameSite=Lax" in cookie


@pytest.mark.parametrize("change, says", [
    ({"exp": int(time.time()) - 120}, "expired"),
    ({"aud": "gatepass"}, "another app"),
    ({"iss": "someone"}, "another app"),
    ({"permissions": {"gatepass": True, "mailstream": False}}, "does not have MailStream access"),
    ({"exp": int(time.time()) + 3600}, "not one Gatepass made"),
])
def test_a_bad_token_is_refused_with_the_reason(gate, change, says):
    response = gate.get("/auth/sso?token=" + token(**change))
    assert response.status_code == 403 and says in response.get_data(as_text=True)
    assert gate.get("/").status_code == 302                        # still signed out


def test_a_token_signed_with_another_secret_is_refused(gate):
    forged = sso.sign({"iss": "gatepass", "aud": "mailstream", "iat": int(time.time()),
                       "exp": int(time.time()) + 60, "jti": "x", "user_id": "usr_1",
                       "permissions": {"mailstream": True}}, "not-the-secret")
    response = gate.get("/auth/sso?token=" + forged)
    assert response.status_code == 403 and "not one Gatepass made" in response.get_data(as_text=True)


def test_a_token_works_once(gate):
    once = token()
    assert gate.get("/auth/sso?token=" + once).status_code == 302
    other = webapp.app.test_client()
    replay = other.get("/auth/sso?token=" + once)
    assert replay.status_code == 403 and "already been used" in replay.get_data(as_text=True)


def test_without_a_secret_nobody_signs_in(gate, monkeypatch, tmp_path):
    monkeypatch.delenv("MAILSTREAM_SSO_SECRET")
    monkeypatch.setattr(sso, "load_secret", lambda storage: "")
    response = gate.get("/auth/sso?token=" + token())
    assert response.status_code == 403 and "not set up" in response.get_data(as_text=True)


def test_logout_ends_the_session_and_signs_out_of_gatepass(gate):
    gate.get("/auth/sso?token=" + token())
    response = gate.post("/auth/logout")
    assert response.headers["Location"] == "https://gatepass.example.ts.net/logout/sso"
    assert gate.get("/").status_code == 302


def test_a_write_from_another_site_is_refused(gate):
    gate.get("/auth/sso?token=" + token())
    forged = gate.post("/queue/clear", headers={"Origin": "https://evil.example"})
    assert forged.status_code == 403
    same = gate.post("/queue/clear", headers={"Origin": "http://localhost"}, follow_redirects=False)
    assert same.status_code == 302


def test_the_secret_is_made_once_and_kept_private(tmp_path, monkeypatch):
    import os
    import stat
    monkeypatch.delenv("MAILSTREAM_SSO_SECRET", raising=False)
    first = sso.load_secret(str(tmp_path))
    assert len(first) >= 48 and sso.load_secret(str(tmp_path)) == first
    assert stat.S_IMODE(os.stat(tmp_path / "sso_secret").st_mode) == 0o600


# --- the way back to Gatepass is the name the office came in on ------------------------

@pytest.mark.parametrize("host, back", [
    ("192.168.1.45:10000", "https://192.168.1.45"),
    ("acme-server.local:10000", "https://acme-server.local"),
    ("gatepass.example.ts.net:10000", "https://gatepass.example.ts.net"),
    ("evil.example:10000", "https://gatepass.example.ts.net"),     # not listed: never followed
])
def test_gatepass_is_reached_on_the_same_name(gate, monkeypatch, host, back):
    monkeypatch.setattr(webapp, "ALLOWED_HOSTS",
                        {"192.168.1.45", "acme-server.local", "gatepass.example.ts.net"})
    response = gate.get("/", headers={"Host": host})
    assert response.headers["Location"] == back + "/login?next=%2F"


def test_the_menu_links_follow_the_name_too(gate, monkeypatch):
    monkeypatch.setattr(webapp, "ALLOWED_HOSTS", {"192.168.1.45"})
    gate.get("/auth/sso?token=" + token(), headers={"Host": "192.168.1.45:10000"})
    page = gate.get("/", headers={"Host": "192.168.1.45:10000"}).get_data(as_text=True)
    assert "https://192.168.1.45/select-app" in page
    out = gate.post("/auth/logout", headers={"Host": "192.168.1.45:10000"})
    assert out.headers["Location"] == "https://192.168.1.45/logout/sso"


def test_a_fixed_gatepass_address_wins(gate, monkeypatch):
    monkeypatch.setattr(webapp, "GATEPASS_URL", "http://localhost:8095")
    assert gate.get("/").headers["Location"] == "http://localhost:8095/login?next=%2F"
