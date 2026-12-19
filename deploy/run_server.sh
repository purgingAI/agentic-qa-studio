#!/usr/bin/env bash
# Test Studio on a shared server (no root needed):
#
#   deploy/run_server.sh           start it if it is not running
#   deploy/run_server.sh status    is it up
#   deploy/run_server.sh stop      stop it (and take it out of cron)
#   deploy/run_server.sh cron      also keep it running: cron re-runs this every minute and at reboot (opt-in)
#
# On purpose, because this box is shared:
#   * HTTPS only, with your certificate (QA_CERT, QA_KEY), and optionally behind a company sign-in page
#     (QA_AUTH_DIR, QA_LOGIN_URL) — the Studio holds test logins in memory and drives UAT.
#   * No Android here (no KVM): phones come from testers' laptops through phone_helper.py (QA_LOCAL_ADB=0).
#   * Chrome's missing system libraries live in ~/qa-studio/libs (unpacked from the distro RPMs, no root).
#   * Claude = this server's Claude Code session (`claude -p`) on a `claude setup-token` token
#     (QA_CLAUDE_TOKEN_FILE); the API key in .env is only a fallback.
set -u
QA="$HOME/qa-studio"; APP="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; PORT="${QA_PORT:-8013}"; LOG="$QA/studio.log"
CERT="${QA_CERT:-$QA/certs/server.crt}"; KEY="${QA_KEY:-$QA/certs/server.key}"
up() { ss -ltn 2>/dev/null | grep -q ":$PORT "; }
case "${1:-up}" in
  status) up && echo "  qa-studio :$PORT up" || echo "  qa-studio :$PORT DOWN"; exit 0;;
  stop)
    crontab -l 2>/dev/null | grep -v 'deploy/run_server.sh' | crontab -
    PID=$(ss -ltnp 2>/dev/null | grep ":$PORT " | grep -oP 'pid=\K[0-9]+' | head -1)
    [ -n "$PID" ] && kill "$PID" && echo "  stopped :$PORT"; exit 0;;
esac
if [ "${1:-up}" = cron ] && ! crontab -l 2>/dev/null | grep -q 'deploy/run_server.sh'; then
  ( crontab -l 2>/dev/null; echo "* * * * * $APP/deploy/run_server.sh >/dev/null 2>&1";
    echo "@reboot $APP/deploy/run_server.sh >/dev/null 2>&1" ) | crontab -
fi
up && exit 0
# started less than a minute ago and still loading: don't start twice
[ -f "$QA/.starting" ] && [ $(( $(date +%s) - $(stat -c %Y "$QA/.starting") )) -lt 60 ] && exit 0
touch "$QA/.starting"
PIN=$(openssl x509 -in "$CERT" -outform DER | sha256sum | cut -d' ' -f1)
IP=$(hostname -I | awk '{print $1}')
cd "$APP" || exit 1
nohup setsid env P10_MODE=studio STUDIO_HOST=0.0.0.0 STUDIO_PORT="$PORT" \
  QA_SSL_CERT="$CERT" QA_SSL_KEY="$KEY" QA_CERT_PIN="$PIN" \
  QA_AUTH_DIR="${QA_AUTH_DIR:-}" QA_LOGIN_URL="${QA_LOGIN_URL:-}" \
  QA_REPOS_DIR="$QA/repos" QA_LOCAL_ADB=0 P10_HEADLESS=1 \
  QA_CLAUDE_TOKEN_FILE="${QA_CLAUDE_TOKEN_FILE:-$QA/claude_token}" \
  LD_LIBRARY_PATH="$QA/libs/usr/lib64" \
  "$QA/.venv/bin/python" -m studio.main >> "$LOG" 2>&1 < /dev/null &
echo "  qa-studio: starting on https://$IP:$PORT"
