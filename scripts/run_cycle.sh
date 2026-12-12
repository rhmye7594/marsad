#!/usr/bin/env sh
# One monitoring cycle, for cron / systemd timer / GitHub Actions.
# Idempotent: articles are keyed by URL fingerprint, so a re-run stores nothing twice.
set -e
cd "$(dirname "$0")/.."
exec python3 -m app.cli run-cycle
