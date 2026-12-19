#!/usr/bin/env bash
# Replace the Studio's Claude (Anthropic API) key: asks for it without echoing, checks it with one tiny call,
# writes it to .env (mode 600) and restarts the Studio. The key never appears on screen or in a log.
set -u
APP="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; ENV="$APP/.env"
read -rsp "New Anthropic API key (input hidden): " KEY; echo
KEY="$(printf %s "$KEY" | tr -d '[:space:]')"
[ -n "$KEY" ] || { echo "No key given — nothing changed."; exit 1; }
R=$(curl -s -m 30 https://api.anthropic.com/v1/messages -H "x-api-key: $KEY" -H "anthropic-version: 2023-06-01" \
    -H "content-type: application/json" -d '{"model":"claude-haiku-5-5","max_tokens":5,"messages":[{"role":"user","content":"hi"}]}')
if ! printf %s "$R" | grep -q '"type":"message"'; then
  echo "That key does not work: $(printf %s "$R" | grep -o '"message":"[^"]*"' | head -1)"; echo "Nothing changed."; exit 1
fi
echo "Key works (ends …${KEY: -4})."
touch "$ENV"; chmod 600 "$ENV"
if grep -q '^ANTHROPIC_API_KEY=' "$ENV"; then
  TMP="$(mktemp)"; awk -v k="$KEY" 'BEGIN{FS=OFS="="} /^ANTHROPIC_API_KEY=/{print "ANTHROPIC_API_KEY=" k; next} {print}' "$ENV" > "$TMP"
  cat "$TMP" > "$ENV"; rm -f "$TMP"
else
  echo "ANTHROPIC_API_KEY=$KEY" >> "$ENV"
fi
echo "Saved to .env. Restarting the Studio (test logins are kept in memory, so sign them in again)…"
PORT="${QA_PORT:-8013}"
PID=$(ss -ltnp 2>/dev/null | grep ":$PORT " | grep -oP 'pid=\K[0-9]+' | head -1)
[ -n "$PID" ] && kill "$PID" && sleep 2
rm -f "$HOME/qa-studio/.starting"
"$APP/deploy/run_server.sh"
