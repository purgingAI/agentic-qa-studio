#!/usr/bin/env bash
# OpenWallet Test Studio -- one-command entry point on Linux / macOS (run.ps1 is the Windows one).
#
#   ./run.sh setup      Create the venv and install dependencies (+ Playwright's Chromium)
#   ./run.sh            Start the Studio (port from .env, default 8012)
#   ./run.sh test       Run the whole suite          ./run.sh test tests_pw/refunds
#   ./run.sh dbcheck    Is MySQL reachable?          ./run.sh migrate
#
# Same layout as run.ps1: the virtual environment lives in .venv.
set -euo pipefail
export P10_MODE=studio
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$ROOT/.venv"
PY="$VENV/bin/python"
cmd="${1:-studio}"; shift || true

need_venv() { [ -x "$PY" ] || { echo "No virtual environment. Run:  ./run.sh setup" >&2; exit 1; }; }

case "${cmd,,}" in
  setup)
    if [ ! -x "$PY" ]; then
      # the pinned packages have wheels for 3.11-3.13; 3.14 would need a Rust toolchain to build pydantic-core
      BASE=""
      for c in python3.13 python3.12 python3.11 "$HOME/.pyenv/versions/3.13.7/bin/python3.13"; do
        if command -v "$c" >/dev/null 2>&1; then BASE="$(command -v "$c")"; break; fi
      done
      [ -n "$BASE" ] || { echo "Install Python 3.11-3.13 and retry." >&2; exit 1; }
      echo "Creating virtual environment with $BASE"
      "$BASE" -m venv "$VENV"
    fi
    "$PY" -m pip install --upgrade pip --quiet
    "$PY" -m pip install -r "$ROOT/requirements.txt"
    "$PY" -m playwright install chromium
    [ -f "$ROOT/.env" ] || { cp "$ROOT/.env.example" "$ROOT/.env"; echo "Created .env -- fill in P10_USER and P10_PASS before running tests."; }
    echo "Setup complete. Start the Studio with:  ./run.sh"
    ;;
  studio)
    need_venv; cd "$ROOT"
    port="$(grep -E '^\s*STUDIO_PORT\s*=' .env 2>/dev/null | head -1 | sed -E 's/.*=\s*([0-9]+).*/\1/')"
    echo; echo "  OpenWallet Test Studio"; echo "  http://127.0.0.1:${port:-8012}"; echo "  Ctrl+C to stop"; echo
    exec "$PY" -m studio.main
    ;;
  test)    need_venv; cd "$ROOT"; exec "$PY" -m pytest "$@" ;;
  migrate) need_venv; cd "$ROOT"; exec "$PY" -m studio.migrate "$@" ;;
  dbcheck) need_venv; cd "$ROOT"; exec "$PY" -m studio.dbcheck ;;
  *) echo "Unknown command '$cmd'. Use: setup | studio | test | migrate | dbcheck" >&2; exit 1 ;;
esac
