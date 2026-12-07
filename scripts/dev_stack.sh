#!/usr/bin/env bash
set -euo pipefail

# Unified local stack supervisor for TradeX v4:
#   - tradex_gateway     on 127.0.0.1:8100
#   - tradex_interfaces  on 127.0.0.1:8000
#   - vibe-trading       on 127.0.0.1:3090 (HOST env overrides)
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
  local gw_pid core_pid bff_pid
  gw_pid="$(check_port 8100)"
  core_pid="$(check_port 8000)"
  bff_pid="$(check_port 3090)"

  printf "gateway    :8100  pid=%-8s  health=%s\n" "${gw_pid:-none}" "$(probe_url http://127.0.0.1:8100/v1/health && echo up || echo down)"
  printf "core       :8000  pid=%-8s  health=%s\n" "${core_pid:-none}" "$(probe_url http://127.0.0.1:8000/health && echo up || echo down)"
  printf "vibe-ui    :3090  pid=%-8s  health=%s\n" "${bff_pid:-none}" "$(probe_url http://127.0.0.1:3090/api/health && echo up || echo down)"
}

start_gateway() {
  local pid
  pid="$(check_port 8100)"
  if [[ -n "${pid}" ]]; then
    echo "gateway :8100 already listening (pid ${pid})"
    return 0
  fi
  echo "starting tradex_gateway on :8100..."
  (
    cd "${V4_ROOT}"
    nohup "${PYTHON_BIN}" -m tradex_gateway serve --host 127.0.0.1 --port 8100 \
      >"${LOG_DIR}/gateway.log" 2>&1 </dev/null &
  )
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
    nohup "${PYTHON_BIN}" -m tradex_interfaces.cli serve --host 127.0.0.1 --port 8000 \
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
    export PORT=3090
    export GATEWAY_URL="${GATEWAY_URL:-http://127.0.0.1:8100}"
    export CORE_API_URL="${CORE_API_URL:-http://127.0.0.1:8000}"
    nohup npm run dev >"${LOG_DIR}/vibe-trading.log" 2>&1 </dev/null &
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
  echo "Usage: $(basename "$0") {status|start|stop|restart} [--with-core]"
}

ACTION="${1:-status}"
WITH_CORE="${2:-}"

case "${ACTION}" in
  status)
    cmd_status
    ;;
  start)
    start_gateway
    if [[ "${WITH_CORE}" == "--with-core" ]]; then
      start_core
    fi
    start_vibe
    wait_url http://127.0.0.1:3090/api/health 30 || echo "warning: vibe-ui health did not answer in 30s" >&2
    cmd_status
    ;;
  stop)
    stop_port "vibe-trading" 3090
    stop_port "core" 8000
    stop_port "gateway" 8100
    ;;
  restart)
    stop_port "vibe-trading" 3090
    sleep 1
    start_gateway
    if [[ "${WITH_CORE}" == "--with-core" ]]; then
      start_core
    fi
    start_vibe
    wait_url http://127.0.0.1:3090/api/health 30 || echo "warning: vibe-ui health did not answer in 30s" >&2
    cmd_status
    ;;
  *)
    usage
    exit 1
    ;;
esac
