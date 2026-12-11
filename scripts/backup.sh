#!/usr/bin/env bash
# Back up the state that cannot be re-fetched (F13).
#
# The parquet lake beyond the broker's ~90d serving window is irrecoverable
# once lost, and the runtime SQLite/token state dies with the directory --
# yet nothing in the repo wrote a backup (backups/ was gitignored and
# unwritten). This script is that writer.
#
#   scripts/backup.sh [DEST]          dry run (default): print the plan only
#   scripts/backup.sh --apply [DEST]  execute the rsync plan
#
# DEST defaults to backups/<YYYYmmdd-HHMMSS> under the repo root.
# Sources:
#   $TRADEX_DATALAKE_ROOT (default <repo>/data)  -- the ohlcv/ lake above all
#   $TRADEX_RUNTIME_DIR   (default <repo>/runtime) -- sqlite/token state only
#     (the tracked package tree src/, tests/, pyproject.toml is excluded)
#
# WARNINGS:
#   * The runtime copy includes broker token/TOTP state files -- treat DEST
#     like a credential: keep it private, never commit it (backups/ is
#     gitignored for exactly this reason).
#   * In-memory state (live sessions, rate-limit windows, the paper book)
#     is NOT backed up and does not survive a restart; see deploy/compose.yml.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APPLY=0
DEST=""

for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    -h|--help)
      sed -n '2,20p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *) DEST="$arg" ;;
  esac
done

if ! command -v rsync >/dev/null 2>&1; then
  echo "backup: rsync is required but not on PATH" >&2
  exit 1
fi

DATA_ROOT="${TRADEX_DATALAKE_ROOT:-$ROOT/data}"
RUNTIME_DIR="${TRADEX_RUNTIME_DIR:-$ROOT/runtime}"
# A relative runtime value is anchored to the repository root, exactly as
# tradex_domain.paths resolves it, so a backup never copies from somewhere the
# runtime state does not live.  A home relative value expands the same way the
# Python resolver expands it.
case "$RUNTIME_DIR" in
  "~") RUNTIME_DIR="$HOME" ;;
  "~/"*) RUNTIME_DIR="$HOME/${RUNTIME_DIR#\~/}" ;;
  /*) ;;
  *) RUNTIME_DIR="$ROOT/$RUNTIME_DIR" ;;
esac
DEST="${DEST:-$ROOT/backups/$(date +%Y%m%d-%H%M%S)}"

echo "backup plan:"
echo "  lake:    $DATA_ROOT/ohlcv -> $DEST/data/ohlcv"
echo "  runtime: $RUNTIME_DIR (state files only) -> $DEST/runtime/"
echo "  WARNING: runtime/ holds broker token/TOTP state -- DEST contains credentials."
echo "  WARNING: in-memory sessions, rate limits and the paper book are not backed up."

run_rsync() {
  local -a flags=(-a)
  if [ "$APPLY" -eq 0 ]; then
    flags+=(--dry-run --itemize-changes)
    echo "dry run (default): pass --apply to execute"
  else
    echo "applying backup to $DEST"
    mkdir -p "$DEST/data" "$DEST/runtime"
  fi

  if [ -d "$DATA_ROOT/ohlcv" ]; then
    rsync "${flags[@]}" "$DATA_ROOT/ohlcv/" "$DEST/data/ohlcv/"
  else
    echo "backup: no lake at $DATA_ROOT/ohlcv -- skipping (nothing to back up)" >&2
  fi

  if [ -d "$RUNTIME_DIR" ]; then
    rsync "${flags[@]}" \
      --exclude='src/' --exclude='tests/' --exclude='pyproject.toml' \
      --exclude='__pycache__/' --exclude='*.pyc' \
      "$RUNTIME_DIR/" "$DEST/runtime/"
  else
    echo "backup: no runtime dir at $RUNTIME_DIR -- skipping" >&2
  fi
}

run_rsync

if [ "$APPLY" -eq 1 ]; then
  echo "backup: complete -> $DEST"
fi
