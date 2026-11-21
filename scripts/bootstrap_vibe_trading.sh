#!/usr/bin/env bash
# Bootstrap a pinned local Vibe-Trading reference clone.
#
# Safe by default:
# - no workspace coupling (standalone git clone/checkout only)
# - no destructive reset/clean unless --reset is explicitly passed
# - idempotent: existing checkout is left alone except optional pinned checkout
#
# Usage:
#   scripts/bootstrap_vibe_trading.sh [--dir DIR] [--ref REF] [--reset]
#
# Environment:
#   VIBE_TRADING_DIR   default target directory (default: <repo>/vibe-trading)
#   VIBE_TRADING_REF   default pinned ref/commit
#   VIBE_TRADING_URL   default git remote URL

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_DIR="${VIBE_TRADING_DIR:-${REPO_ROOT}/vibe-trading}"
DEFAULT_REF="${VIBE_TRADING_REF:-25c89a0aa21d72d9eb2303c14f6c1524dd8aed1e}"
DEFAULT_URL="${VIBE_TRADING_URL:-https://github.com/HKUDS/Vibe-Trading.git}"

DIR="$DEFAULT_DIR"
REF="$DEFAULT_REF"
URL="$DEFAULT_URL"
RESET=0

usage() {
  cat <<'USAGE'
Bootstrap a pinned local Vibe-Trading reference clone.

Options:
  --dir DIR    Target directory (default: $VIBE_TRADING_DIR or <repo>/vibe-trading)
  --ref REF    Pinned commit/ref to checkout (default: pinned Phase 1 ref)
  --url URL    Git remote URL (default: HKUDS/Vibe-Trading)
  --reset      Explicitly allow destructive local reset/clean in existing checkout
  -h, --help   Show this help

Safety:
  - No workspace packages are modified.
  - Existing directories are not deleted.
  - Without --reset, the script refuses to discard local changes.
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir)
      DIR="${2:?--dir requires a value}"
      shift 2
      ;;
    --ref)
      REF="${2:?--ref requires a value}"
      shift 2
      ;;
    --url)
      URL="${2:?--url requires a value}"
      shift 2
      ;;
    --reset)
      RESET=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if ! command -v git >/dev/null 2>&1; then
  echo "bootstrap_vibe_trading: git is required" >&2
  exit 1
fi

if [[ -e "$DIR" && ! -d "$DIR/.git" ]]; then
  echo "bootstrap_vibe_trading: $DIR exists but is not a git checkout" >&2
  echo "Refusing to modify it. Move it or choose --dir." >&2
  exit 1
fi

if [[ ! -d "$DIR/.git" ]]; then
  echo "==> cloning Vibe-Trading reference"
  echo "    url: $URL"
  echo "    dir: $DIR"
  git clone --no-checkout "$URL" "$DIR"
else
  echo "==> existing checkout found: $DIR"
fi

echo "==> ensuring remote origin"
if git -C "$DIR" remote get-url origin >/dev/null 2>&1; then
  CURRENT_URL="$(git -C "$DIR" remote get-url origin)"
  if [[ "$CURRENT_URL" != "$URL" ]]; then
    echo "bootstrap_vibe_trading: origin URL differs" >&2
    echo "  current: $CURRENT_URL" >&2
    echo "  wanted:  $URL" >&2
    echo "Refusing to change remotes automatically." >&2
    exit 1
  fi
else
  git -C "$DIR" remote add origin "$URL"
fi

echo "==> fetching pinned ref"
if ! git -C "$DIR" cat-file -e "${REF}^{commit}" 2>/dev/null; then
  git -C "$DIR" fetch --depth 1 origin "$REF" || git -C "$DIR" fetch origin "$REF"
fi

if [[ "$RESET" -eq 1 ]]; then
  echo "==> explicit --reset requested: discarding local changes"
  git -C "$DIR" reset --hard --quiet
  git -C "$DIR" clean -fd --quiet
else
  if [[ -n "$(git -C "$DIR" status --porcelain --untracked-files=normal 2>/dev/null || true)" ]]; then
    echo "bootstrap_vibe_trading: existing checkout has local changes" >&2
    echo "Refusing destructive reset by default. Re-run with --reset to discard local changes." >&2
    exit 1
  fi
fi

echo "==> checking out pinned ref"
git -C "$DIR" checkout --detach "$REF" --quiet

HEAD="$(git -C "$DIR" rev-parse HEAD)"
echo "==> Vibe-Trading reference ready"
echo "    dir:  $DIR"
echo "    head: $HEAD"
echo "    url:  $URL"
if [[ "$HEAD" != "$REF" && "$HEAD" != "$(git -C "$DIR" rev-parse "${REF}^{commit}" 2>/dev/null || true)" ]]; then
  echo "bootstrap_vibe_trading: HEAD does not match requested ref" >&2
  exit 1
fi
