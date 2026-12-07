#!/usr/bin/env bash
# setup.sh - runs Cadence straight from this project folder (nothing is copied
# or packed) and gives it a desktop shortcut with an icon.
#
#   bash setup.sh                  set up / repair (safe to run again)
#   bash setup.sh --remove         remove the shortcuts (the venv and files stay)
#   bash setup.sh --reset-presets  add the default (test) presets to gui/presets.json
#                                  again, in the "test" group; your own presets are kept
#   bash setup.sh --group-presets  only sort gui/presets.json into groups (see step 4)
#
# What it does:
#   1. creates <project>/.venv (or reuses a working one made for this folder) and pip-installs
#      <project>/requirements.txt - only again when that file changed
#   2. downloads Playwright's Chromium
#   3. checks that "google-chrome" can be started (uses Chromium through a shim if not)
#   4. on a fresh install (no gui/presets.json yet) writes the default presets from
#      gui/presets.default.json (one per test in test/), so 📂 Load preset is not empty;
#      then gives every preset without a group one: "test" for the test presets
#      (names starting with test_), "misc" for all others (groups you set are kept)
#   5. adds "Cadence" to the app menu and the desktop, plus the `cadence`
#      command, all pointing at run.sh in this folder (icon: local/media/img/icon.svg)
# The shortcut stores this folder's path: after moving the project, run setup.sh again.
set -euo pipefail

APP_ID="cadence"
APP_NAME="Cadence"
OLD_APP_ID="agent-console"                       # the name before the rename to Cadence
MIN_PY_MINOR=10
ROOT=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)   # setup.sh lives in the project root
VENV="$ROOT/.venv"
REQ="$ROOT/requirements.txt"
PRESETS="$ROOT/gui/presets.json"                 # your presets (private, git-ignored)
DEFAULT_PRESETS="$ROOT/gui/presets.default.json" # the shipped ones (shared)
DEFAULT_GROUP="misc"                             # group of a preset saved without one
TEST_GROUP="test"                                # group of the test presets (test_*)
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS="$DATA/applications"
BIN_LINK="$HOME/.local/bin/$APP_ID"

step() { printf '\n==> %s\n' "$*"; }             # Inputs: text. Output: a step heading.
ok()   { printf '  ✓ %s\n' "$*"; }               # Inputs: text. Output: a success line.
warn() { printf '  ! %s\n' "$*" >&2; }           # Inputs: text. Output: a warning (stderr).
die()  { printf '\nError: %s\n' "$*" >&2; exit 1; }  # Inputs: text. Output: the error; exits 1.

ask() {
  # Inputs: $1 - question; $2 - default answer, y or n. Output: exit status 0 = yes,
  # 1 = no; the default when there is no terminal to answer from.
  local reply hint="[y/N]"
  [[ ${2:-n} == y ]] && hint="[Y/n]"
  if [[ ! -t 0 ]]; then [[ ${2:-n} == y ]]; return; fi
  read -r -p "  ? $1 $hint " reply || reply=""
  reply=${reply:-${2:-n}}
  [[ $reply == [Yy]* ]]
}

desktop_dir() {
  # Inputs: none. Output: prints the user's desktop folder, or nothing when there is
  # none (xdg-user-dir answers $HOME when no desktop folder is configured).
  local desk
  desk=$(xdg-user-dir DESKTOP 2>/dev/null || true)
  [[ -n $desk ]] || desk="$HOME/Desktop"
  if [[ -d $desk && $(realpath -m "$desk") != "$(realpath -m "$HOME")" ]]; then echo "$desk"; fi
}

remove_shortcuts() {
  # Inputs: none. Output: none; deletes the menu entry, the desktop icon and the
  # ~/.local/bin command made by this script (the project and .venv are not touched).
  local desk
  rm -f "$APPS/$APP_ID.desktop"
  update-desktop-database "$APPS" >/dev/null 2>&1 || true
  desk=$(desktop_dir)
  if [[ -n $desk ]]; then rm -f "$desk/$APP_ID.desktop"; fi
  if [[ -L $BIN_LINK ]]; then rm -f "$BIN_LINK"; fi
  remove_old_shortcuts
  ok "Removed the $APP_NAME shortcuts (the project folder and .venv are unchanged)."
}

remove_old_shortcuts() {
  # Inputs: none. Output: none; deletes the menu entry, desktop icon and command left by
  # a setup from before the rename to Cadence (agent-console), so only Cadence's remain.
  local desk found=""
  if [[ -e $APPS/$OLD_APP_ID.desktop ]]; then rm -f "$APPS/$OLD_APP_ID.desktop"; found=1; fi
  desk=$(desktop_dir)
  if [[ -n $desk && -e $desk/$OLD_APP_ID.desktop ]]; then rm -f "$desk/$OLD_APP_ID.desktop"; found=1; fi
  if [[ -L $HOME/.local/bin/$OLD_APP_ID ]]; then rm -f "$HOME/.local/bin/$OLD_APP_ID"; found=1; fi
  if [[ -n $found ]]; then
    update-desktop-database "$APPS" >/dev/null 2>&1 || true
    ok "Removed the old Agent Console shortcuts and command (now: $APP_ID)."
  fi
}

# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------
py_version_ok() {
  # Inputs: $1 - a python executable. Output: 0 when it is Python 3.MIN_PY_MINOR or newer.
  "$1" -c "import sys; sys.exit(0 if sys.version_info >= (3, $MIN_PY_MINOR) else 1)" >/dev/null 2>&1
}

find_python() {
  # Inputs: none. Output: prints the newest suitable python on PATH; returns 1 when none.
  local name path
  for name in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    path=$(command -v "$name" 2>/dev/null) || continue
    if py_version_ok "$path"; then echo "$path"; return 0; fi
  done
  return 1
}

venv_matches_folder() {
  # Inputs: none. Output: 0 when VENV's scripts were made for this folder, 1 when they
  # name another one (the project was moved or copied: bin/pip, bin/activate, ... still
  # point at the old .venv). Read from pip's script: its "#!<venv>/bin/python" line, or,
  # for a long path, the "exec '<venv>/bin/python'" line pip writes instead.
  local pip_script="$VENV/bin/pip" head
  [[ -f $pip_script ]] || return 1
  head=$(head -n 2 "$pip_script" 2>/dev/null) || return 1
  [[ $head == "#!$VENV/bin/python"* || $head == *"'$VENV/bin/python"* \
      || $head == *"\"$VENV/bin/python"* ]]
}

setup_venv() {
  # Inputs: none. Output: none; makes sure VENV runs Python 3.10+ with pip (an existing
  # working venv is kept), offering python3-venv on Debian/Ubuntu when it is missing.
  step "Python environment ($VENV)"
  if [[ -x $VENV/bin/python ]] && py_version_ok "$VENV/bin/python" \
      && "$VENV/bin/python" -m pip --version >/dev/null 2>&1 && venv_matches_folder; then
    ok "Using the existing venv ($("$VENV/bin/python" -V 2>&1))"
    return 0
  fi
  if [[ -d $VENV ]] && ! venv_matches_folder; then
    warn "the venv was made for another folder (the project was moved or copied); rebuilding it."
  fi
  local py minor
  py=$(find_python) || die "Python 3.$MIN_PY_MINOR or newer was not found. Install it (e.g. sudo apt install python3 python3-venv) and run this again."
  if ! "$py" -c "import venv, ensurepip" >/dev/null 2>&1; then
    minor=$("$py" -c 'import sys; print(sys.version_info[1])')
    warn "$py cannot create a venv (python3-venv is missing)."
    if command -v apt-get >/dev/null 2>&1 && ask "Install python3.$minor-venv with sudo apt?" y; then
      sudo apt-get install -y "python3.$minor-venv" || sudo apt-get install -y python3-venv || true
    fi
    "$py" -c "import venv, ensurepip" >/dev/null 2>&1 || die "install the venv module for $py, then run this again."
  fi
  rm -rf "$VENV"
  "$py" -m venv "$VENV"
  ok "Created the venv ($("$VENV/bin/python" -V 2>&1))"
  if ! "$VENV/bin/python" -c "import tkinter" >/dev/null 2>&1; then
    warn "tkinter is missing, so the 📂 folder pickers will not open (sudo apt install python3-tk)."
  fi
}

install_packages() {
  # Inputs: none. Output: none; pip-installs requirements.txt into the venv (skipped when
  # it has not changed since the last run) and Playwright's Chromium.
  step "Python packages"
  [[ -f $REQ ]] || die "$REQ not found."
  local stamp="$VENV/.requirements.sha256" sum
  sum=$(sha256sum "$REQ" | cut -d' ' -f1)
  if [[ -f $stamp && $(<"$stamp") == "$sum" ]]; then
    ok "Already up to date"
  else
    "$VENV/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip wheel
    "$VENV/bin/python" -m pip install --disable-pip-version-check -r "$REQ"
    echo "$sum" > "$stamp"
    ok "Installed"
  fi
  step "Playwright browser (Chromium)"
  if "$VENV/bin/python" -m playwright install chromium; then
    ok "Ready"
  else
    warn "download failed; retry later: $VENV/bin/python -m playwright install chromium"
  fi
}

check_chrome() {
  # Inputs: none. Output: none; the sessions start "google-chrome". When it is missing,
  # writes .venv/bin/google-chrome running another Chrome / Chromium (run.sh puts
  # .venv/bin first on PATH), or Playwright's Chromium as a last resort.
  step "Google Chrome (used by \"Persistent Chrome login\")"
  local shim="$VENV/bin/google-chrome" alt target=""
  rm -f "$shim"
  if command -v google-chrome >/dev/null 2>&1; then ok "Found $(command -v google-chrome)"; return 0; fi
  for alt in google-chrome-stable chromium chromium-browser; do
    if command -v "$alt" >/dev/null 2>&1; then target=$(command -v "$alt"); break; fi
  done
  if [[ -z $target ]]; then
    target=$("$VENV/bin/python" -c 'from playwright.sync_api import sync_playwright
with sync_playwright() as p: print(p.chromium.executable_path)' 2>/dev/null) || target=""
    warn "Google Chrome is not installed; Google sign-in (Gemini) may refuse the fallback."
  fi
  if [[ -n $target && -x $target ]]; then
    printf '#!/bin/sh\nexec "%s" "$@"\n' "$target" > "$shim"
    chmod 755 "$shim"
    ok "Using $target as google-chrome"
  else
    warn "no Chrome found: install Google Chrome, or untick \"Persistent Chrome login\" in the app."
  fi
}

# ---------------------------------------------------------------------------
# Default presets and preset groups
# ---------------------------------------------------------------------------
update_presets() {
  # Inputs: $1 - "merge" (add every default preset of gui/presets.default.json to
  # gui/presets.json, replacing those with the same name) or "group" (no merge).
  # Output: none. Then every preset without a "group" gets one - TEST_GROUP for a name
  # starting with test_, DEFAULT_GROUP otherwise - so the merged defaults land in the
  # "test" group; a group you set is never changed, and a preset of yours with another
  # name is never touched. Writes through a temp file renamed into place, like the GUI.
  local py="$VENV/bin/python"
  [[ -x $py ]] || py=$(find_python) || die "Python 3.$MIN_PY_MINOR or newer is needed to update the presets."
  "$py" - "$PRESETS" "$DEFAULT_PRESETS" "$1" "$DEFAULT_GROUP" "$TEST_GROUP" <<'PYEOF'
import json, os, sys

mine_path, default_path, mode, default_group, test_group = sys.argv[1:6]
try:
    mine = json.load(open(mine_path, encoding="utf-8"))
except (OSError, json.JSONDecodeError) as exc:
    sys.exit(f"  ! {mine_path} cannot be read ({exc}); fix or delete it and run again.")
if not isinstance(mine, dict) or not isinstance(mine.get("presets"), dict):
    mine = {"presets": {}}
presets = mine["presets"]

added = 0
if mode == "merge":
    defaults = json.load(open(default_path, encoding="utf-8")).get("presets", {})
    presets.update(defaults)
    added = len(defaults)

grouped = {}
for name, preset in presets.items():
    if isinstance(preset, dict) and not " ".join(str(preset.get("group") or "").split()):
        preset["group"] = test_group if name.startswith("test_") else default_group
        grouped[preset["group"]] = grouped.get(preset["group"], 0) + 1

if added or grouped:
    tmp = mine_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mine, f, indent=2, ensure_ascii=False)
    os.replace(tmp, mine_path)
if mode == "merge":
    print(f"  ✓ Added / reset {added} default preset(s) (group \"{test_group}\"); "
          f"{len(presets) - added} of yours kept.")
if grouped:
    print("  ✓ Grouped " + ", ".join(f"{n} preset(s) into \"{g}\"" for g, n in sorted(grouped.items()))
          + ".")
else:
    print("  ✓ Every preset already has a group.")
groups = {}
for name, preset in presets.items():
    if isinstance(preset, dict):
        groups[preset.get("group")] = groups.get(preset.get("group"), 0) + 1
print("  ✓ Groups: " + (", ".join(f"{g} ({n})" for g, n in sorted(groups.items(), key=str)) or "none"))
PYEOF
}

install_presets() {
  # Inputs: $1 - "merge" to add the default presets to an existing gui/presets.json
  # (--reset-presets), anything else = only on a fresh install. Output: none. With no
  # gui/presets.json yet it is copied from gui/presets.default.json. Afterwards every
  # preset without a group is sorted into one (update_presets): the test presets into
  # "test", the others into "misc".
  step "Presets (gui/presets.json)"
  if [[ ! -f $DEFAULT_PRESETS ]]; then
    warn "no gui/presets.default.json in this copy; no default presets added."
    if [[ -f $PRESETS ]]; then update_presets group; fi
    return 0
  fi
  if [[ ! -f $PRESETS ]]; then
    cp "$DEFAULT_PRESETS" "$PRESETS"
    ok "Fresh install: wrote the default presets (📂 Load preset in the app)."
    update_presets group
    return 0
  fi
  if [[ ${1:-} != merge ]]; then
    ok "Keeping your presets (bash setup.sh --reset-presets adds the defaults again)."
    update_presets group
    return 0
  fi
  update_presets merge
}

# ---------------------------------------------------------------------------
# Shortcuts
# ---------------------------------------------------------------------------
pick_icon() {
  # Inputs: none. Output: prints the shortcut's icon: local/media/img/icon.svg, else the
  # app's logo (local/media/img/logo.svg); dies when neither exists.
  local img="$ROOT/local/media/img"
  if [[ -f $img/icon.svg ]]; then echo "$img/icon.svg"
  elif [[ -f $img/logo.svg ]]; then echo "$img/logo.svg"
  else die "no icon: put icon.svg (or logo.svg) in local/media/img/."; fi
}

write_desktop_file() {
  # Inputs: $1 - .desktop file to write; $2 - icon path. Output: none. Clicking it runs
  # run.sh; right-click actions stop the app or open its log.
  local exe="$ROOT/run.sh"
  cat > "$1" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=$APP_NAME
GenericName=LLM Coding Agents
Comment=Run LLM coding agents (ChatGPT, Claude, Gemini) from a local web UI
Exec="$exe"
Path=$ROOT
Icon=$2
Terminal=false
StartupNotify=false
Categories=Development;Utility;
Keywords=LLM;agent;ChatGPT;Claude;Gemini;coding;
Actions=stop;log;

[Desktop Action stop]
Name=Stop $APP_NAME
Exec="$exe" --stop

[Desktop Action log]
Name=Open the log file
Exec="$exe" --log
EOF
}

install_shortcuts() {
  # Inputs: none. Output: none; adds the app-menu entry, the desktop icon and the
  # ~/.local/bin/cadence command; the old Agent Console ones go (remove_old_shortcuts).
  step "Shortcut and icon"
  local icon desk
  remove_old_shortcuts
  icon=$(pick_icon)
  chmod 755 "$ROOT/run.sh"
  mkdir -p "$APPS"
  write_desktop_file "$APPS/$APP_ID.desktop" "$icon"
  update-desktop-database "$APPS" >/dev/null 2>&1 || true
  ok "App menu: $APP_NAME (icon: ${icon#"$ROOT"/})"

  desk=$(desktop_dir)
  if [[ -n $desk ]]; then
    cp "$APPS/$APP_ID.desktop" "$desk/$APP_ID.desktop"
    chmod 755 "$desk/$APP_ID.desktop"           # GNOME / KDE only launch executable shortcuts
    gio set "$desk/$APP_ID.desktop" metadata::trusted true >/dev/null 2>&1 || true
    ok "Desktop icon: $desk/$APP_ID.desktop"
  else
    warn "no desktop folder found; only the app-menu entry was added."
  fi

  mkdir -p "$(dirname "$BIN_LINK")"
  ln -sfn "$ROOT/run.sh" "$BIN_LINK"
  ok "Terminal command: $APP_ID"
}

main() {
  # Inputs: the command-line options. Output: none; runs every setup step, removes the
  # shortcuts with --remove, re-adds the default presets with --reset-presets, or only
  # sorts the presets into groups with --group-presets.
  case "${1:-}" in
    "") ;;
    --remove) remove_shortcuts; return 0 ;;
    --reset-presets) install_presets merge; return 0 ;;
    --group-presets)
      step "Preset groups (gui/presets.json)"
      [[ -f $PRESETS ]] || die "$PRESETS not found (run bash setup.sh first)."
      update_presets group; return 0 ;;
    -h|--help) sed -n '2,24s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; return 0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  (( EUID != 0 )) || die "run this as your normal user, not with sudo."
  [[ -f $ROOT/gui/gui.py ]] || die "gui/gui.py not found in $ROOT - put setup.sh and run.sh in the project root."

  setup_venv
  install_packages
  check_chrome
  install_presets
  install_shortcuts

  step "Done"
  cat <<EOF
  Start:  double-click "$APP_NAME" on the desktop or in the app menu, or run: $APP_ID
          (it opens in your browser; clicking again re-opens the running app)
  Stop:   right-click the icon > "Stop $APP_NAME", or: $APP_ID --stop
  Log:    $APP_ID --log
  Help:   the 📖 Tutorial button in the app's left bar
  Moved the project folder? Run this script again so the shortcut points to the new place.
EOF
}

main "$@"
