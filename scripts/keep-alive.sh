#!/usr/bin/env bash
# Continuous poller — closes the GitHub Actions cron gap.
# Run: ./scripts/keep-alive.sh
# Or install LaunchAgent: ./scripts/install-keepalive.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# Prefer project venv if present
if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
elif [[ -x "$ROOT/venv/bin/python" ]]; then
  PY="$ROOT/venv/bin/python"
else
  PY="python3"
fi
export PYTHONUNBUFFERED=1
INTERVAL="${POLL_INTERVAL_SECONDS:-120}"
echo "[keep-alive] root=$ROOT py=$PY interval=${INTERVAL}s"
exec "$PY" -m src.main loop --pages 1 --interval "$INTERVAL" --limit 6
