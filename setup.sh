#!/usr/bin/env bash
# setup.sh - Linux and macOS launcher of install.py, which holds every setup step (the same
# file setup.ps1 runs on Windows). It only finds a Python 3.10+ and runs install.py with it.
#
#   bash setup.sh                  set up / repair (safe to run again)
#   bash setup.sh --remove         remove the shortcuts (the venv and files stay)
#   bash setup.sh --reset-presets  add the default (test) presets to gui/presets.json
#                                  again, in the "test" group; your own presets are kept
#   bash setup.sh --group-presets  only sort gui/presets.json into groups
#   bash setup.sh --help           what install.py does, step by step
#
# Written for the bash 3.2 that macOS ships, with no GNU-only commands (no readlink -f,
# realpath or sha256sum).
set -euo pipefail

MIN_PY_MINOR=10
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)   # setup.sh lives in the project root

die() { printf '\nError: %s\n' "$*" >&2; exit 1; }      # Inputs: text. Output: the error; exits 1.

py_version_ok() {
  # Inputs: $1 - a python executable. Output: 0 when it is Python 3.MIN_PY_MINOR or newer.
  "$1" -c "import sys; sys.exit(0 if sys.version_info >= (3, $MIN_PY_MINOR) else 1)" >/dev/null 2>&1
}

find_python() {
  # Inputs: none. Output: prints the newest suitable python - on PATH first, then where
  # Homebrew and the python.org installer put it on macOS; returns 1 when there is none.
  # (macOS's own /usr/bin/python3 is 3.9, so the version test skips it.)
  local name path
  for name in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    path=$(command -v "$name" 2>/dev/null) || continue
    if py_version_ok "$path"; then echo "$path"; return 0; fi
  done
  for path in /opt/homebrew/bin/python3 /usr/local/bin/python3 \
      /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    if [[ -x $path ]] && py_version_ok "$path"; then echo "$path"; return 0; fi
  done
  return 1
}

[[ -f $ROOT/install.py ]] || die "install.py not found in $ROOT - keep it next to setup.sh."
if ! py=$(find_python); then
  if [[ $(uname -s) == Darwin ]]; then
    hint="brew install python@3.13 python-tk@3.13, or the installer from https://www.python.org/downloads/"
  else
    hint="e.g. sudo apt install python3 python3-venv python3-tk"
  fi
  die "Python 3.$MIN_PY_MINOR or newer was not found. Install it ($hint) and run this again."
fi
exec "$py" "$ROOT/install.py" "$@"
