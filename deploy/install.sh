#!/bin/bash
# Install or update MailStream Logistics on the office server, and link it to
# Gatepass for sign-in.
#
#   sudo bash deploy/install.sh
#
# Safe to run again: it updates the code to origin/main, reinstalls the
# dependencies and restarts the service, keeping storage/ (the database, the
# session key and the secret shared with Gatepass) exactly as it is.
#
# What it does, in order:
#   1. packages: python3-venv, git, poppler-utils (pdftoppm, for reading scans)
#      — and, in step 4, a private Python 3.12 for the scan reader
#   2. a service account, "mailstream", with no shell and no password
#   3. the code in /opt/mailstream, from the private GitHub repository, using
#      the read-only deploy key at /etc/mailstream/deploy_key
#   4. its Python environment
#   5. storage/, the shared sign-in secret, and /opt/mailstream/.env
#   6. the systemd service, on 127.0.0.1:8092
#   7. Tailscale Funnel: https://<this machine>.ts.net:10000 -> the service,
#      nginx on the office network (https://<LAN>:10000, <name>.local:10000),
#      and a watchdog that puts any of the three back if it goes down
#   8. Gatepass: the two settings that let its app chooser sign people in
#      here, then a restart of gate-pass so it reads them
set -euo pipefail

REPO="git@github.com:acme-dev/mailstream.git"
APP_DIR="/opt/mailstream"
APP_USER="mailstream"
PORT=8092
FUNNEL_PORT=10000
KEY_DIR="/etc/mailstream"
DEPLOY_KEY_SRC="${DEPLOY_KEY_SRC:-~/project/mailstream_deploy}"
GATEPASS_DIR="/opt/gate-pass"
GATEPASS_ENV="$GATEPASS_DIR/.env"

say()  { printf "\n\033[1m==> %s\033[0m\n" "$*"; }
note() { printf "    %s\n" "$*"; }
die()  { printf "\n\033[31mERROR: %s\033[0m\n" "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run with sudo:  sudo bash deploy/install.sh"

say "Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-venv git poppler-utils >/dev/null
note "python3-venv, git, poppler-utils"

say "Service account"
if id "$APP_USER" >/dev/null 2>&1; then
    note "$APP_USER already exists"
else
    adduser --system --group --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
    note "created $APP_USER (no shell, no password)"
fi

say "Deploy key"
install -d -m 750 -o root -g "$APP_USER" "$KEY_DIR"
if [ -f "$DEPLOY_KEY_SRC" ]; then
    install -m 640 -o root -g "$APP_USER" "$DEPLOY_KEY_SRC" "$KEY_DIR/deploy_key"
fi
[ -f "$KEY_DIR/deploy_key" ] || die "no deploy key at $DEPLOY_KEY_SRC or $KEY_DIR/deploy_key"
ssh-keyscan -t ed25519 github.com 2>/dev/null > "$KEY_DIR/known_hosts"
chmod 644 "$KEY_DIR/known_hosts"
GIT_SSH="ssh -i $KEY_DIR/deploy_key -o IdentitiesOnly=yes -o UserKnownHostsFile=$KEY_DIR/known_hosts"
note "read-only key for the repository, readable by $APP_USER only"

say "Application code"
if [ -d "$APP_DIR/.git" ]; then
    sudo -u "$APP_USER" GIT_SSH_COMMAND="$GIT_SSH" git -C "$APP_DIR" fetch --quiet origin
    sudo -u "$APP_USER" git -C "$APP_DIR" reset --quiet --hard origin/main
else
    install -d -o "$APP_USER" -g "$APP_USER" "$APP_DIR"
    # The home directory adduser made may hold dotfiles; clone beside it.
    sudo -u "$APP_USER" GIT_SSH_COMMAND="$GIT_SSH" git clone --quiet "$REPO" "$APP_DIR/.clone"
    shopt -s dotglob
    mv "$APP_DIR/.clone/"* "$APP_DIR/"
    rmdir "$APP_DIR/.clone"
    shopt -u dotglob
fi
sudo -u "$APP_USER" git -C "$APP_DIR" config core.sshCommand "$GIT_SSH"
note "at $(sudo -u "$APP_USER" git -C "$APP_DIR" log --oneline -1)"

say "Python environment"
# Python 3.12, in a folder of its own: the scan reader MailStream is tested
# with (rapidocr_onnxruntime) stops at 3.12, and this server's Python is newer.
# Its successor installs on newer Pythons but reads these scans worse (13 of
# 146 scan tests fail), so the app gets the Python the engine needs instead.
# uv (from PyPI) fetches it; the system Python is not touched.
#
# Run from the app's own folder, with its own HOME and cache and no config
# lookup: uv searches the current directory (and its parents) for uv.toml, and
# from wherever sudo was typed — someone's home — the service account may not
# be allowed to read it.
cd "$APP_DIR"
TOOLS="$APP_DIR/.tools"
AS_APP=(sudo -u "$APP_USER" env HOME="$APP_DIR" UV_NO_CONFIG=1 UV_CACHE_DIR="$APP_DIR/.cache/uv"
        PIP_CACHE_DIR="$APP_DIR/.cache/pip")
[ -x "$TOOLS/bin/pip" ] || "${AS_APP[@]}" python3 -m venv "$TOOLS"
"${AS_APP[@]}" "$TOOLS/bin/pip" install --quiet --upgrade uv
"${AS_APP[@]}" "$TOOLS/bin/uv" python install 3.12 --install-dir "$APP_DIR/.python" >/dev/null
PY312="$(ls -d "$APP_DIR"/.python/cpython-3.12*/bin/python3.12 2>/dev/null | sort -V | tail -1 || true)"
[ -x "$PY312" ] || die "Python 3.12 could not be installed"
if [ ! -x "$APP_DIR/.venv/bin/python" ] || ! "$APP_DIR/.venv/bin/python" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'; then
    rm -rf "$APP_DIR/.venv"
    "${AS_APP[@]}" "$TOOLS/bin/uv" venv --quiet --python "$PY312" "$APP_DIR/.venv"
fi
"${AS_APP[@]}" "$TOOLS/bin/uv" pip install --quiet --python "$APP_DIR/.venv/bin/python" -r "$APP_DIR/requirements.txt"
if "${AS_APP[@]}" "$TOOLS/bin/uv" pip install --quiet --python "$APP_DIR/.venv/bin/python" -r "$APP_DIR/requirements-ocr.txt"; then
    note "$("$APP_DIR/.venv/bin/python" --version); scans can be read (OCR installed)"
else
    note "$("$APP_DIR/.venv/bin/python" --version); OCR could not be installed — scans are typed in instead"
fi

say "Storage and settings"
install -d -m 750 -o "$APP_USER" -g "$APP_USER" "$APP_DIR/storage"
if [ ! -f "$APP_DIR/storage/sso_secret" ]; then
    python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$APP_DIR/storage/sso_secret"
    note "made a new secret shared with Gatepass"
fi
chown "$APP_USER:$APP_USER" "$APP_DIR/storage/sso_secret"
chmod 600 "$APP_DIR/storage/sso_secret"
HOSTNAME_TS="$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)"
[ -n "$HOSTNAME_TS" ] || die "could not read this machine's Tailscale name — is tailscale up?"
# Every name the office reaches this server by. Gatepass and MailStream send
# people between each other on the same one they came in on, and only on these.
# The LAN address is the one Gate Pass's own HTTPS site listens on.
LAN_IP="$(grep -oE 'listen [0-9.]+:443 ssl' /etc/nginx/sites-available/gate-pass 2>/dev/null \
          | awk '{print $2}' | cut -d: -f1 | grep -v '^127\.' | head -1 || true)"
SHORT="$(hostname -s)"
TS_IP="$(tailscale ip -4 2>/dev/null | head -1 || true)"
# Names another script put on the lists are kept: Gate Pass's
# deploy/enable-direct-link.sh adds the DuckDNS name (gatepass.acme.duckdns.org).
# Rewritten without it, every redeploy sent people who signed in on DuckDNS
# to MailStream on the ts.net name instead (28 Oct 2026).
KEPT="$( { sed -n 's/^MAILSTREAM_ALLOWED_HOSTS=//p' "$APP_DIR/.env" 2>/dev/null
           sed -n 's/^GATE_PASS_MAILSTREAM_HOSTS=//p' "$GATEPASS_ENV" 2>/dev/null; } \
         | tr -d "\"' " | tr ',' '\n' | grep -E '^[A-Za-z0-9.:-]+$' || true)"
# And the DuckDNS name itself, worked out as that script does, when the direct
# link is set up and has a certificate for it.
DIRECT=""
if [ -s /etc/gate-pass/direct-name ]; then
    DIRECT="${HOSTNAME_TS%%.*}.$(head -1 /etc/gate-pass/direct-name | tr -d '[:space:]')"
    grep -qxF "$DIRECT" /etc/gate-pass/direct-names 2>/dev/null || DIRECT=""
fi
ALLOWED="$(printf '%s\n' "$HOSTNAME_TS" "$LAN_IP" "$SHORT.local" "$SHORT" "$TS_IP" "$DIRECT" $KEPT \
           | grep -v '^$' | grep -v '^\.local$' | awk '!seen[$0]++' | paste -sd, -)"
cat > "$APP_DIR/.env" <<ENV
# Written by deploy/install.sh. Every way in is HTTPS (Funnel, or nginx with the
# office's local certificate), so the session cookie is HTTPS-only.
MAILSTREAM_HTTPS=1
# Back to Gatepass on the name the request came in on, if it is one of these.
MAILSTREAM_GATEPASS_URL=auto
MAILSTREAM_ALLOWED_HOSTS=$ALLOWED
ENV
chown root:"$APP_USER" "$APP_DIR/.env"
chmod 640 "$APP_DIR/.env"
note "names: $ALLOWED"

say "systemd service"
sed -e "s|__APP_DIR__|$APP_DIR|g" -e "s|__APP_USER__|$APP_USER|g" \
    "$APP_DIR/deploy/mailstream.service" > /etc/systemd/system/mailstream.service
systemctl daemon-reload
systemctl enable --quiet mailstream
systemctl restart mailstream
sleep 3
systemctl is-active --quiet mailstream || {
    journalctl -u mailstream -n 30 --no-pager
    die "the service did not start — the log above says why"
}
note "mailstream.service running on 127.0.0.1:$PORT"

say "Tailscale Funnel"
tailscale funnel --bg --https="$FUNNEL_PORT" "http://127.0.0.1:$PORT" >/dev/null
note "https://$HOSTNAME_TS:$FUNNEL_PORT"

say "Office network"
if [ -n "$LAN_IP" ] && [ -f /opt/gate-pass/deploy/certs/server.pem ]; then
    sed "s|__LAN_IP__|$LAN_IP|g" "$APP_DIR/deploy/nginx-mailstream.conf" > /etc/nginx/sites-available/mailstream
    ln -sf /etc/nginx/sites-available/mailstream /etc/nginx/sites-enabled/mailstream
    nginx -t -q || die "nginx does not accept the MailStream site — nothing was reloaded (nginx -t says why)"
    systemctl reload nginx
    # Allowed whether ufw is on or off: a rule added while it is off is kept,
    # and switching it on later then leaves MailStream reachable. On 30-10-2026
    # ufw was switched on with 80/443 only, and :10000 went dark on the office
    # address and the DuckDNS name alike (Tailscale bypasses ufw, so ts.net
    # alone still worked).
    if command -v ufw >/dev/null; then
        ufw allow "$FUNNEL_PORT/tcp" comment 'MailStream' >/dev/null \
            && note "firewall: port $FUNNEL_PORT allowed ($(ufw status | head -1 | sed 's/Status: //'))"
    fi
    note "https://$LAN_IP:$FUNNEL_PORT  and  https://$SHORT.local:$FUNNEL_PORT"
else
    note "skipped: Gate Pass has no HTTPS site on the LAN to share a certificate with"
fi

say "Watchdog"
for unit in mailstream-linkwatch.service mailstream-linkwatch.timer; do
    sed "s|__APP_DIR__|$APP_DIR|g" "$APP_DIR/deploy/$unit" > "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --quiet --now mailstream-linkwatch.timer
note "every minute: the app, the office network and the Funnel link — put back if down"

say "Linking Gatepass"
[ -f "$GATEPASS_DIR/sso.py" ] || die "Gatepass at $GATEPASS_DIR is older than the app chooser — update it first:
       sudo $GATEPASS_DIR/deploy/install.sh"
if [ ! -f "$GATEPASS_ENV" ]; then
    install -m 600 -o root -g root /dev/null "$GATEPASS_ENV"
fi
SECRET="$(cat "$APP_DIR/storage/sso_secret")"
tmp="$(mktemp)"
grep -v -E '^GATE_PASS_MAILSTREAM_(URL|SECRET|HOSTS)=' "$GATEPASS_ENV" > "$tmp" || true
{
    cat "$tmp"
    # MailStream on the same name the person signed in to Gatepass on.
    echo "GATE_PASS_MAILSTREAM_URL=https://{host}:$FUNNEL_PORT"
    echo "GATE_PASS_MAILSTREAM_HOSTS=$ALLOWED"
    echo "GATE_PASS_MAILSTREAM_SECRET=$SECRET"
} > "$GATEPASS_ENV"
rm -f "$tmp"                      # the file keeps its own owner and mode
systemctl restart gate-pass
sleep 2
systemctl is-active --quiet gate-pass || {
    journalctl -u gate-pass -n 30 --no-pager
    die "gate-pass did not come back after the restart — the log above says why"
}
note "gate-pass restarted with MailStream on its app chooser"

say "Done"
note "MailStream: https://$HOSTNAME_TS:$FUNNEL_PORT${LAN_IP:+  ·  https://$LAN_IP:$FUNNEL_PORT  ·  https://$SHORT.local:$FUNNEL_PORT}"
if [ -n "$DIRECT" ]; then
    note "Direct (fast from anywhere): https://$DIRECT:$FUNNEL_PORT  — sign in at https://$DIRECT/login"
fi
note "Sign in at https://$HOSTNAME_TS/login and choose MailStream Logistics."
note "An admin gives people access on Gatepass's People page (Permissions)."
