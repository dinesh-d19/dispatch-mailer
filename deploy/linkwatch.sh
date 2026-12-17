#!/usr/bin/env bash
# Keep MailStream reachable, every minute (mailstream-linkwatch.timer).
#
#   sudo deploy/linkwatch.sh            # check once, repair what is broken
#   sudo deploy/linkwatch.sh --check    # check only, change nothing
#
# Three ways in, each checked and put back if it has gone:
#   1. the app itself on 127.0.0.1:8092            -> restart mailstream
#   2. the office network, https://<LAN>:10000      -> re-render nginx, reload
#   3. Tailscale Funnel, https://<ts name>:10000    -> re-add the funnel entry
# and one only reported, never changed:
#   4. the firewall: ufw on without :10000 allowed blocks the office address
#      and the DuckDNS name — opening it is the administrator's call
# Silent while everything answers; one line per repair otherwise (journalctl
# -u mailstream-linkwatch).
set -uo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHECK_ONLY=0; [ "${1:-}" = "--check" ] && CHECK_ONLY=1
PORT=8092; FUNNEL_PORT=10000
SITE=/etc/nginx/sites-available/mailstream
log() { printf '%s  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
[ "$(id -u)" -eq 0 ] || { log "run with sudo"; exit 1; }
answers() { curl -fsS -o /dev/null -m 8 -k "$1"; }
status=0

# 1. The app.
if ! answers "http://127.0.0.1:$PORT/static/js/queue.js"; then
    status=1; log "the app is not answering on 127.0.0.1:$PORT"
    if [ "$CHECK_ONLY" = 0 ]; then
        systemctl restart mailstream; sleep 5
        answers "http://127.0.0.1:$PORT/static/js/queue.js" && log "restarted mailstream — answering again" \
            || log "restarted mailstream — STILL not answering (journalctl -u mailstream)"
    fi
fi

# 2. The office network. The LAN address is whatever Gate Pass's own site
#    listens on, so the two can never disagree; if it has moved, follow it.
LAN_IP="$(grep -oE 'listen [0-9.]+:443 ssl' /etc/nginx/sites-available/gate-pass 2>/dev/null \
          | awk '{print $2}' | cut -d: -f1 | grep -v '^127\.' | head -1)"
if [ -n "$LAN_IP" ]; then
    if ! grep -q "listen $LAN_IP:$FUNNEL_PORT ssl" "$SITE" 2>/dev/null; then
        status=1; log "nginx is not set up for $LAN_IP:$FUNNEL_PORT"
        if [ "$CHECK_ONLY" = 0 ]; then
            sed "s|__LAN_IP__|$LAN_IP|g" "$APP_DIR/deploy/nginx-mailstream.conf" > "$SITE"
            ln -sf "$SITE" /etc/nginx/sites-enabled/mailstream
            nginx -t -q && systemctl reload nginx && log "nginx now serves https://$LAN_IP:$FUNNEL_PORT"
        fi
    elif ! answers "https://127.0.0.1:$FUNNEL_PORT/static/js/queue.js"; then
        status=1; log "nginx is not answering on :$FUNNEL_PORT"
        if [ "$CHECK_ONLY" = 0 ]; then
            nginx -t -q && { systemctl reload nginx || systemctl restart nginx; }
            sleep 2
            answers "https://127.0.0.1:$FUNNEL_PORT/static/js/queue.js" && log "nginx reloaded — answering again" \
                || log "nginx reloaded — STILL not answering (nginx -t; journalctl -u nginx)"
        fi
    fi
fi

# 3. Tailscale Funnel. Gate Pass's watchdog rebuilds the whole serve config when
#    its own link breaks, keeping this entry; put it back if it is ever missing.
if ! tailscale serve status --json 2>/dev/null | python3 -c '
import json, sys
cfg = json.load(sys.stdin)
sys.exit(0 if any(h.endswith(":'"$FUNNEL_PORT"'") and (cfg.get("AllowFunnel") or {}).get(h)
                  for h in (cfg.get("Web") or {})) else 1)'; then
    status=1; log "the Funnel link on :$FUNNEL_PORT is missing"
    if [ "$CHECK_ONLY" = 0 ]; then
        tailscale funnel --bg --https="$FUNNEL_PORT" "http://127.0.0.1:$PORT" >/dev/null 2>&1 \
            && log "Funnel link on :$FUNNEL_PORT restored" || log "could not restore the Funnel link"
    fi
fi
# 4. The firewall. Only said, never changed: ufw is somebody's deliberate
#    choice, and the fix is one command for them to run.
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active" \
        && ! ufw status 2>/dev/null | grep -qE "^$FUNNEL_PORT(/tcp)?[[:space:]]+ALLOW"; then
    status=1
    log "WARNING: the firewall (ufw) blocks port $FUNNEL_PORT — MailStream is unreachable on the office" \
        "address and the DuckDNS name (ts.net still works). Fix: sudo ufw allow $FUNNEL_PORT/tcp comment 'MailStream'"
fi
exit "$status"
