"""Signing in through Gatepass.

Gatepass is the one place accounts live. MailStream has no users of its own and
no link to Gatepass's database: when somebody chooses MailStream on Gatepass's
app chooser, Gatepass signs a short token saying who they are and that they may
use MailStream, and sends the browser here with it. This module checks that
token; the app then keeps its own session.

The token is a JWT signed with HMAC-SHA256 under a secret both apps hold in
their own configuration (never in either database or either repository). It is
built with the standard library alone, as Gatepass's is.

What makes a token good here, all of it required:
  * the signature, under the shared secret (compared in constant time);
  * issued by "gatepass", for "mailstream";
  * short-lived — it travels in a URL, so it is only good for a minute or two;
  * permissions.mailstream is true;
  * used once — a token copied out of a browser history is refused the second
    time.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

ISSUER = "gatepass"
AUDIENCE = "mailstream"
LEEWAY = 30                 # seconds of clock difference between the two machines
LONGEST_LIFETIME = 300      # a token that claims to live longer than this is refused


class InvalidToken(Exception):
    """The token cannot be used to sign in. The message says why, for the page."""


class NoAccess(InvalidToken):
    """A good token for somebody who does not have MailStream access."""


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(claims, secret):
    """A signed token. Gatepass makes these; the tests make them here."""
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    mac = hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(mac)}"


_used = {}                  # jti -> when it stops mattering
_used_lock = threading.Lock()


def verify(token, secret, now=None):
    """The claims of a good token, or InvalidToken saying what is wrong."""
    if not secret:
        raise InvalidToken("sign-in through Gatepass is not set up on this server")
    parts = (token or "").split(".")
    if len(parts) != 3:
        raise InvalidToken("the sign-in link is incomplete")
    try:
        header = json.loads(_unb64(parts[0]))
        claims = json.loads(_unb64(parts[1]))
        signature = _unb64(parts[2])
    except (ValueError, TypeError):
        raise InvalidToken("the sign-in link is damaged")
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise InvalidToken("the sign-in link is not one Gatepass made")
    expected = hmac.new(secret.encode(), f"{parts[0]}.{parts[1]}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(expected, signature):
        raise InvalidToken("the sign-in link is not one Gatepass made")
    if not isinstance(claims, dict):
        raise InvalidToken("the sign-in link is damaged")

    now = time.time() if now is None else now
    if claims.get("iss") != ISSUER or claims.get("aud") != AUDIENCE:
        raise InvalidToken("the sign-in link is meant for another app")
    issued, expires = claims.get("iat"), claims.get("exp")
    if not isinstance(issued, (int, float)) or not isinstance(expires, (int, float)):
        raise InvalidToken("the sign-in link is damaged")
    if expires - issued > LONGEST_LIFETIME or issued > now + LEEWAY:
        raise InvalidToken("the sign-in link is not one Gatepass made")
    if now > expires + LEEWAY:
        raise InvalidToken("the sign-in link has expired — choose MailStream on Gatepass again")
    if not (claims.get("permissions") or {}).get(AUDIENCE):
        raise NoAccess("your Gatepass account does not have MailStream access — ask an admin")
    if not claims.get("user_id") or not claims.get("jti"):
        raise InvalidToken("the sign-in link is damaged")

    with _used_lock:
        for jti in [j for j, until in _used.items() if until < now]:
            del _used[jti]
        if claims["jti"] in _used:
            raise InvalidToken("that sign-in link has already been used — choose MailStream on Gatepass again")
        _used[claims["jti"]] = expires + LEEWAY
    return claims


def load_secret(storage_dir):
    """The secret shared with Gatepass.

    MAILSTREAM_SSO_SECRET wins; otherwise storage/sso_secret, made on first
    start (readable by this user only). Whatever it is, the same value goes into
    Gatepass's GATE_PASS_MAILSTREAM_SECRET — that is the whole of the link
    between the two apps.
    """
    from_env = (os.environ.get("MAILSTREAM_SSO_SECRET") or "").strip()
    if from_env:
        return from_env
    path = os.path.join(storage_dir, "sso_secret")
    if not os.path.exists(path):
        os.makedirs(storage_dir, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_urlsafe(48))
    with open(path, encoding="utf-8") as handle:
        return handle.read().strip()
