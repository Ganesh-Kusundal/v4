#!/usr/bin/env bash
set -euo pipefail

# Unified local stack supervisor for TradeX v4:
#   - API  tradex_interfaces  on 127.0.0.1:8000 (serves no pages)
#   - UI   vibe-trading       on 127.0.0.1:3090, proxies /api to the API
#          TRADEX_UI_MODE=dev (default, Vite dev server) | built (build + vite preview)
# Never touches port 3000.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
V4_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LOG_DIR="${V4_ROOT}/.run-logs"
mkdir -p "${LOG_DIR}"

PYTHON_BIN="${V4_ROOT}/.venv/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3 || true)"
fi

check_port() {
  local port="$1"
  lsof -tiTCP:"${port}" -sTCP:LISTEN 2>/dev/null | head -n 1 || true
}

probe_url() {
  local url="$1"
  curl -sf --max-time 2 "${url}" >/dev/null 2>&1
}

# Poll a health URL until it answers or the attempt budget runs out.
# Replaces fixed sleeps: a slow cold start must not be reported down.
wait_url() {
  local url="$1" tries="${2:-30}"
  for _ in $(seq 1 "${tries}"); do
    if probe_url "${url}"; then
      return 0
    fi
    sleep 1
  done
  return 1
}

cmd_status() {
  local core_pid bff_pid
  core_pid="$(check_port 8000)"
  bff_pid="$(check_port 3090)"

  printf "core       :8000  pid=%-8s  health=%s\n" "${core_pid:-none}" "$(probe_url http://127.0.0.1:8000/api/system/status && echo up || echo down)"
  printf "vibe-ui    :3090  pid=%-8s  health=%s\n" "${bff_pid:-none}" "$(probe_url http://127.0.0.1:3090/health && echo up || echo down)"
}

start_core() {
  local pid
  pid="$(check_port 8000)"
  if [[ -n "${pid}" ]]; then
    echo "core :8000 already listening (pid ${pid})"
    return 0
  fi
  echo "starting tradex_interfaces on :8000..."
  (
    cd "${V4_ROOT}"
    # serve refuses to boot without every risk limit. These are PAPER dev
    # defaults, used only when unset; .env.local (loaded with override) wins.
    export TRADEX_RISK_MAX_ORDER_VALUE="${TRADEX_RISK_MAX_ORDER_VALUE:-500000}"
    export TRADEX_RISK_MAX_POSITION_VALUE="${TRADEX_RISK_MAX_POSITION_VALUE:-2000000}"
    export TRADEX_RISK_MAX_ORDERS_PER_MINUTE="${TRADEX_RISK_MAX_ORDERS_PER_MINUTE:-30}"
    export TRADEX_RISK_MAX_DAILY_LOSS="${TRADEX_RISK_MAX_DAILY_LOSS:-50000}"
    export TRADEX_RISK_MAX_DRAWDOWN_PCT="${TRADEX_RISK_MAX_DRAWDOWN_PCT:-10}"
    # The WS origin check compares exactly: open the UI at this address, not localhost.
    export TRADEX_UI_ORIGIN="${TRADEX_UI_ORIGIN:-http://127.0.0.1:3090}"
    env_args=()
    [[ -f .env.local ]] && env_args=(--env-file .env.local)
    data_mode="${TRADEX_SERVE_DATA:-auto}"
    orders_mode="${TRADEX_SERVE_ORDERS:-paper}"
    mode_args=()
    if [[ "${data_mode}" != "none" ]]; then
      mode_args=(--data "${data_mode}" --orders "${orders_mode}")
    fi
    nohup "${PYTHON_BIN}" -m tradex_interfaces.cli ${env_args[@]+"${env_args[@]}"} serve --host 127.0.0.1 --port 8000 ${mode_args[@]+"${mode_args[@]}"} \
      >"${LOG_DIR}/core.log" 2>&1 </dev/null &
  )
}

start_vibe() {
  local pid
  pid="$(check_port 3090)"
  if [[ -n "${pid}" ]]; then
    echo "vibe-trading :3090 already listening (pid ${pid})"
    return 0
  fi
  echo "starting vibe-trading on :3090..."
  (
    cd "${V4_ROOT}/vibe-trading"
    # Vite ignores PORT; the port is a flag, and strictPort fails loudly if taken.
    if [[ "${TRADEX_UI_MODE:-dev}" == "built" ]]; then
      npm run build >"${LOG_DIR}/vibe-trading-build.log" 2>&1 || { echo "UI build failed (see .run-logs/vibe-trading-build.log)" >&2; exit 1; }
      nohup npm run preview -- --port 3090 --strictPort >"${LOG_DIR}/vibe-trading.log" 2>&1 </dev/null &
    else
      nohup npm run dev -- --port 3090 --strictPort >"${LOG_DIR}/vibe-trading.log" 2>&1 </dev/null &
    fi
  )
}

stop_port() {
  local name="$1"
  local port="$2"
  local pids
  pids="$(lsof -tiTCP:"${port}" -sTCP:LISTEN 2>/dev/null || true)"
  if [[ -z "${pids}" ]]; then
    echo "${name} :${port} not running"
    return 0
  fi
  echo "stopping ${name} :${port} (pids: ${pids//$'\n'/ })"
  # shellcheck disable=SC2086
  kill ${pids} 2>/dev/null || true
}

usage() {
  echo "Usage: $(basename "$0") {status|start|stop|restart}"
}

ACTION="${1:-status}"

case "${ACTION}" in
  status)
    cmd_status
    ;;
  start)
    start_core
    wait_url http://127.0.0.1:8000/api/system/status 60 || echo "warning: core health did not answer in 60s (see .run-logs/core.log)" >&2
    start_vibe
    wait_url http://127.0.0.1:3090/health 30 || echo "warning: vibe-ui health did not answer in 30s" >&2
    cmd_status
    ;;
  stop)
    stop_port "vibe-trading" 3090
    stop_port "core" 8000
    ;;
  restart)
    stop_port "vibe-trading" 3090
    stop_port "core" 8000
    sleep 2
    start_core
    wait_url http://127.0.0.1:8000/api/system/status 60 || echo "warning: core health did not answer in 60s (see .run-logs/core.log)" >&2
    start_vibe
    wait_url http://127.0.0.1:3090/health 30 || echo "warning: vibe-ui health did not answer in 30s" >&2
    cmd_status
    ;;
  *)
    usage
    exit 1
    ;;
esac
