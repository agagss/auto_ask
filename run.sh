#!/usr/bin/env bash
# run.sh - starts Cadence from this project folder in your browser, or re-opens
# it when it is already running (one copy at a time). The desktop icon runs this.
#
#   ./run.sh            start (or re-open) the app
#   ./run.sh --stop     stop it
#   ./run.sh --status   is it running, and on which address
#   ./run.sh --log      open the log file (log/gui.log)
#
# Environment: CADENCE_PORT - first port to try (default 7860; the old AGENT_CONSOLE_PORT
# is still read when CADENCE_PORT is not set).
set -uo pipefail

APP_NAME="Cadence"
SELF=$(readlink -f "${BASH_SOURCE[0]}")
ROOT=$(dirname "$SELF")             # run.sh lives in the project root
VENV="$ROOT/.venv"
PY="$VENV/bin/python"
RUN_DIR="$VENV/run"
PID_FILE="$RUN_DIR/gui.pid"
PORT_FILE="$RUN_DIR/gui.port"
LOG_FILE="$ROOT/log/gui.log"
BASE_PORT="${CADENCE_PORT:-${AGENT_CONSOLE_PORT:-7860}}"
LOG_MAX_BYTES=$((5 * 1024 * 1024))
GUI_FILE="gui/gui.py"               # started as: python gui/gui.py, from $ROOT
# The project's top folders that are imported as packages. A folder without __init__.py
# is a "namespace" package, which LOSES to any installed package of the same name (pip
# has one called llm), even though gui.py puts the project folder first on sys.path.
PKG_DIRS=(gui llm llm/session llm/protocols local agents)

trace() {
  # Inputs: $* - what the script is doing now. Output: none; prints "[run.sh HH:MM:SS] ..."
  # to stderr (the terminal) and appends it to log/gui.log, so a start from the desktop
  # icon (no terminal) leaves the same trail. Shows where a start stops.
  local line
  line="[run.sh $(date +%T)] $*"
  echo "$line" >&2
  if [[ -d $(dirname "$LOG_FILE") ]]; then echo "$line" >> "$LOG_FILE" 2>/dev/null || true; fi
}

icon_path() {
  # Inputs: none. Output: prints the icon shown in notifications (the shortcut's icon:
  # local/media/img/icon.svg, else the app's logo.svg).
  if [[ -f $ROOT/local/media/img/icon.svg ]]; then echo "$ROOT/local/media/img/icon.svg"
  else echo "$ROOT/local/media/img/logo.svg"; fi
}

notify() {
  # Inputs: $1 - message. Output: none; prints it and shows it as a desktop
  # notification (a click on the icon has no terminal to print to).
  echo "$1" >&2
  if command -v notify-send >/dev/null 2>&1; then
    notify-send -a "$APP_NAME" -i "$(icon_path)" "$APP_NAME" "$1" >/dev/null 2>&1 || true
  fi
}

running_pid() {
  # Inputs: none. Output: prints the pid of the running app and returns 0; returns 1
  # when it is not running (a stale pid file, or a pid reused by another program).
  # Recognises "gui/gui.py" and also "-m gui.gui" (a copy started by the module-style
  # run.sh still counts as running).
  local pid
  [[ -f $PID_FILE ]] || { trace "running check: no pid file ($PID_FILE) -> not running"; return 1; }
  pid=$(<"$PID_FILE")
  [[ $pid =~ ^[0-9]+$ ]] || { trace "running check: pid file holds '$pid' -> not running"; return 1; }
  kill -0 "$pid" 2>/dev/null || { trace "running check: pid $pid is gone -> not running"; return 1; }
  tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null \
    | grep -qE -- "gui/gui\.py|-m gui\.gui( |$)" \
    || { trace "running check: pid $pid is another program -> not running"; return 1; }
  trace "running check: the app is running as pid $pid"
  echo "$pid"
}

app_url() {
  # Inputs: none. Output: prints the running app's address (from the port file).
  echo "http://127.0.0.1:$(cat "$PORT_FILE" 2>/dev/null || echo "$BASE_PORT")/"
}

open_url() {
  # Inputs: $1 - URL. Output: none; opens it in the default browser.
  trace "opening $1 in the browser"
  xdg-open "$1" >/dev/null 2>&1 && return
  trace "xdg-open failed; trying python -m webbrowser"
  "$PY" -m webbrowser -t "$1" >/dev/null 2>&1 && return
  trace "no browser could be opened"
  echo "Open $1"
}

free_port() {
  # Inputs: $1 - first port to try. Output: prints the first free TCP port on 127.0.0.1
  # from there (100 tried); returns 1 when none is free.
  "$PY" - "$1" <<'PYEOF'
import socket, sys
first = int(sys.argv[1])
for port in range(first, first + 100):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            continue
    print(port)
    break
else:
    sys.exit(1)
PYEOF
}

stop_app() {
  # Inputs: none. Output: exit status 0; stops the running app (SIGTERM, then SIGKILL
  # after 5 s) and removes its pid / port files. Chrome windows it opened stay open.
  local pid i
  if ! pid=$(running_pid); then echo "$APP_NAME is not running."; return 0; fi
  kill "$pid" 2>/dev/null
  for i in $(seq 1 20); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.25
  done
  kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
  rm -f "$PID_FILE" "$PORT_FILE"
  notify "$APP_NAME stopped."
  return 0
}

show_log() {
  # Inputs: none. Output: none; opens the log in the default text viewer, or a pager
  # in a terminal without a desktop.
  mkdir -p "$(dirname "$LOG_FILE")"
  touch "$LOG_FILE"
  if [[ -t 1 && -z ${DISPLAY:-}${WAYLAND_DISPLAY:-} ]]; then
    "${PAGER:-less}" "$LOG_FILE"
  else
    xdg-open "$LOG_FILE" >/dev/null 2>&1 || "${PAGER:-less}" "$LOG_FILE"
  fi
}

ensure_packages() {
  # Inputs: none (uses PKG_DIRS). Output: none; puts an empty __init__.py in each of the
  # project's package folders that exists and has none (also llm/, which only holds
  # subfolders), so the project's
  # own gui / llm / local / agents always win over an installed package of that name.
  local d
  for d in "${PKG_DIRS[@]}"; do
    if [[ -d $ROOT/$d && ! -e $ROOT/$d/__init__.py ]]; then
      : > "$ROOT/$d/__init__.py" && trace "created $d/__init__.py (so the project's $d is used)"
    fi
  done
}

start_app() {
  # Inputs: none. Output: the app's exit status. Re-opens the browser when the app is
  # already running; otherwise starts gui/gui.py (python gui/gui.py, from the project
  # root; gui.py puts the project folder on sys.path itself) with the project's venv
  # on a free port (output to log/gui.log, and to the terminal
  # when there is one) and waits for it, showing a notification if it stops with an error.
  local pid port rc
  trace "start: project $ROOT, python $PY"
  if pid=$(running_pid); then
    trace "already running: re-opening the browser instead of starting another copy"
    open_url "$(app_url)"; return 0
  fi
  trace "checking the venv"
  if [[ ! -x $PY ]]; then
    notify "No venv in $ROOT/.venv - run: bash $ROOT/setup.sh"
    return 1
  fi
  trace "venv ok; checking $GUI_FILE"
  if [[ ! -f $ROOT/$GUI_FILE ]]; then
    notify "$ROOT/$GUI_FILE is missing."
    return 1
  fi
  mkdir -p "$RUN_DIR" "$(dirname "$LOG_FILE")"
  trace "files ok; looking for a free port from $BASE_PORT"
  if ! port=$(free_port "$BASE_PORT"); then
    notify "No free port between $BASE_PORT and $((BASE_PORT + 99))."
    return 1
  fi
  trace "port $port is free"
  if [[ -f $LOG_FILE ]] && (( $(stat -c %s "$LOG_FILE") > LOG_MAX_BYTES )); then
    trace "log is over $LOG_MAX_BYTES bytes: keeping it as $LOG_FILE.1"
    mv -f "$LOG_FILE" "$LOG_FILE.1"
  fi
  printf '\n===== %s  starting on http://127.0.0.1:%s/ =====\n' "$(date '+%F %T')" "$port" >> "$LOG_FILE"

  # .venv/bin first: the venv's tools, and the google-chrome shim setup.sh may have made.
  export PATH="$VENV/bin:$PATH" VIRTUAL_ENV="$VENV"
  export GRADIO_SERVER_NAME="127.0.0.1" GRADIO_SERVER_PORT="$port"
  export GRADIO_ANALYTICS_ENABLED="False" PYTHONUNBUFFERED=1
  # The sessions write their logs to the relative folder log/: start in the project root.
  trace "changing to the project folder $ROOT"
  cd "$ROOT" || { trace "cannot cd to $ROOT"; return 1; }
  ensure_packages

  if [[ -t 1 ]]; then
    trace "launching: $PY $GUI_FILE (output: this terminal + $LOG_FILE)"
    "$PY" "$ROOT/$GUI_FILE" > >(tee -a "$LOG_FILE") 2>&1 &
  else
    trace "launching: $PY $GUI_FILE (output: $LOG_FILE)"
    "$PY" "$ROOT/$GUI_FILE" >> "$LOG_FILE" 2>&1 &
  fi
  pid=$!
  trace "started as pid $pid; waiting for it (Gradio prints its address in 5-20 s)"
  echo "$pid" > "$PID_FILE"
  echo "$port" > "$PORT_FILE"
  trap 'kill "$pid" 2>/dev/null' INT TERM HUP
  wait "$pid"
  rc=$?
  trace "the app exited with code $rc"
  # wait returns early when a trapped signal arrives: let the app finish exiting.
  while kill -0 "$pid" 2>/dev/null; do sleep 0.2; done
  rm -f "$PID_FILE" "$PORT_FILE"
  if (( rc != 0 && rc != 129 && rc != 130 && rc != 143 )); then
    notify "$APP_NAME stopped with an error (exit code $rc). Details: $LOG_FILE"
  fi
  return "$rc"
}

case "${1:-}" in
  "")        start_app; exit $? ;;
  --stop)    stop_app; exit $? ;;
  --status)
    if pid=$(running_pid); then echo "$APP_NAME is running (pid $pid) at $(app_url)"; exit 0; fi
    echo "$APP_NAME is not running."; exit 1 ;;
  --log)     show_log; exit 0 ;;
  -h|--help) sed -n '2,11s/^# \{0,1\}//p' "$SELF"; exit 0 ;;
  *)         echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
esac
