#!/usr/bin/env python3
r"""
install.py - sets up Cadence on Linux, macOS and Windows. Cadence runs straight from
this project folder (nothing is copied or packed); this gives it shortcuts with an icon.
setup.sh (Linux, macOS) and setup.ps1 (Windows) only find a Python 3.10+ and run this file.

  bash setup.sh [option]                                         Linux, macOS
  powershell -ExecutionPolicy Bypass -File setup.ps1 [option]    Windows
  python3 install.py [option]                                    any system, with Python 3.10+

  (no option)       set up / repair (safe to run again)
  --remove          remove the shortcuts (the venv and files stay)
  --reset-presets   add the default (test) presets to gui/presets.json again, in the
                    "test" group; your own presets are kept
  --group-presets   only sort gui/presets.json into groups (see step 4)

What it does:
  1. creates <project>/.venv (or reuses a working one made for this folder) and
     pip-installs <project>/requirements.txt - only again when that file changed
  2. downloads Playwright's Chromium
  3. finds Google Chrome (else Chromium, else Playwright's Chromium) and saves its path in
     .venv/chrome-path.txt, where the sessions read it; on Linux, when there is no
     google-chrome command, also a .venv/bin/google-chrome shim (run.sh puts .venv/bin
     first on PATH)
  4. on a fresh install (no gui/presets.json yet) writes the default presets from
     gui/presets.default.json; then gives every preset without a group one: "test" for
     the test presets (names starting with test_), "misc" for all others
  5. adds the shortcuts and the `cadence` command, all running run.sh (run.ps1 on Windows)
     in this folder:
       Linux    app-menu entry (right-click: Stop, log) and desktop icon;
                ~/.local/bin/cadence. Icon: local/media/img/icon.svg
       macOS    ~/Applications/Cadence/ holding Cadence, Stop Cadence and Cadence log,
                and Cadence on the desktop; ~/.local/bin/cadence. Icon: icon.icns, or
                icon.png converted with sips
       Windows  Start-menu folder (Cadence, Stop Cadence, Cadence log) and desktop icon;
                cadence.cmd in %LOCALAPPDATA%\Microsoft\WindowsApps. Icon: icon.ico, or
                icon.png wrapped into an .ico
The shortcuts store this folder's path: after moving the project, run setup again.
"""
from __future__ import annotations   # lets an older Python reach the version check below

import base64
import hashlib
import json
import os
import plistlib
import re
import shlex
import shutil
import struct
import subprocess
import sys
from pathlib import Path

MIN_PY_MINOR = 10
if sys.version_info < (3, MIN_PY_MINOR):
    sys.exit(f"Error: install.py needs Python 3.{MIN_PY_MINOR} or newer "
             f"(this is {sys.version.split()[0]}).")

APP_ID = "cadence"
APP_NAME = "Cadence"
OLD_APP_ID = "agent-console"          # the names before the rename to Cadence
OLD_APP_NAME = "Agent Console"
DESCRIPTION = "Run LLM coding agents (ChatGPT, Claude, Gemini) from a local web UI"

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = not (IS_WIN or IS_MAC)

ROOT = Path(__file__).resolve().parent   # install.py lives in the project root
HOME = Path.home()
VENV = ROOT / ".venv"
VENV_BIN = VENV / ("Scripts" if IS_WIN else "bin")
VENV_PY = VENV_BIN / ("python.exe" if IS_WIN else "python")
REQ = ROOT / "requirements.txt"
PRESETS = ROOT / "gui" / "presets.json"                  # your presets (private, git-ignored)
DEFAULT_PRESETS = ROOT / "gui" / "presets.default.json"  # the shipped ones (shared)
DEFAULT_GROUP = "misc"                                   # group of a preset saved without one
TEST_GROUP = "test"                                      # group of the test presets (test_*)
CHROME_FILE = VENV / "chrome-path.txt"                   # read by ChatSession.chrome_binary()
IMG = ROOT / "local" / "media" / "img"
RUN_SCRIPT = ROOT / ("run.ps1" if IS_WIN else "run.sh")
SETUP_CMD = "powershell -ExecutionPolicy Bypass -File setup.ps1" if IS_WIN else "bash setup.sh"

if IS_WIN:
    BIN_DIR = Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData" / "Local") / "Microsoft" / "WindowsApps"
else:
    BIN_DIR = HOME / ".local" / "bin"
LINUX_APPS = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share") / "applications"
MAC_APPS = HOME / "Applications" / APP_NAME
# (name, run script option, description) of every shortcut on macOS and Windows
LAUNCHERS = ((APP_NAME, "", DESCRIPTION),
             (f"Stop {APP_NAME}", "--stop", f"Stop {APP_NAME}"),
             (f"{APP_NAME} log", "--log", f"Open the {APP_NAME} log file"))
WIN_FOLDER_IDS = {"Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
                  "Programs": "A77F5D77-2E2B-44C3-A6A2-ABA601054A51"}

MARK = "+" if IS_WIN else "\u2713"     # Windows consoles may not show the check mark

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except AttributeError:
        pass


def step(text: str) -> None:
    """Inputs: text (str). Output: None; prints a step heading."""
    print(f"\n==> {text}", flush=True)


def ok(text: str) -> None:
    """Inputs: text (str). Output: None; prints a success line."""
    print(f"  {MARK} {text}", flush=True)


def warn(text: str) -> None:
    """Inputs: text (str). Output: None; prints a warning to stderr."""
    print(f"  ! {text}", file=sys.stderr, flush=True)


def die(text: str) -> None:
    """Inputs: text (str). Output: never returns; prints the error and exits 1."""
    print(f"\nError: {text}", file=sys.stderr, flush=True)
    sys.exit(1)


def ask(question: str, default: str = "n") -> bool:
    """
    Inputs: question (str); default (str) - "y" or "n".
    Output: bool - the answer; the default when there is no terminal to answer from.
    """
    hint = "[Y/n]" if default == "y" else "[y/N]"
    if not sys.stdin or not sys.stdin.isatty():
        return default == "y"
    try:
        reply = input(f"  ? {question} {hint} ").strip() or default
    except EOFError:
        reply = default
    return reply[:1].lower() == "y"


# ---------------------------------------------------------------------------
# Running other programs
# ---------------------------------------------------------------------------
def run(cmd: list, quiet: bool = False) -> bool:
    """
    Inputs: cmd (list) - program and arguments (Paths allowed); quiet (bool) - discard
    its output instead of showing it.
    Output: bool - True when it ran and exited 0.
    """
    sink = subprocess.DEVNULL if quiet else None
    try:
        return subprocess.run([str(c) for c in cmd], stdout=sink, stderr=sink).returncode == 0
    except OSError:
        return False


def output(cmd: list) -> str | None:
    """
    Inputs: cmd (list) - program and arguments.
    Output: str | None - the last non-empty line it printed when it exited 0, else None.
    """
    try:
        res = subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                             errors="replace")
    except OSError:
        return None
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    return lines[-1] if res.returncode == 0 and lines else None


def delete_path(path: Path) -> bool:
    """
    Inputs: path (Path) - a file, link or folder.
    Output: bool - True when something was there and is now gone.
    """
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            return False
        return True
    except OSError as exc:
        warn(f"could not delete {path} ({exc}).")
        return False


def on_path(folder: Path) -> bool:
    """Inputs: folder (Path). Output: bool - True when folder is on this process's PATH."""
    want = os.path.normcase(os.path.abspath(folder))
    return any(os.path.normcase(os.path.abspath(os.path.expanduser(p))) == want
               for p in os.environ.get("PATH", "").split(os.pathsep) if p)


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------
def py_version_ok(py) -> bool:
    """Inputs: py (str|Path) - a python executable. Output: bool - it is Python 3.MIN_PY_MINOR+."""
    return run([py, "-c", f"import sys; sys.exit(0 if sys.version_info >= (3, {MIN_PY_MINOR}) else 1)"],
               quiet=True)


def base_python() -> str:
    """
    Inputs: none.
    Output: str - the Python to build .venv from: this interpreter, or the one it was
    made from when it runs inside a venv (so .venv is never built from itself).
    """
    if sys.prefix != sys.base_prefix:
        return getattr(sys, "_base_executable", "") or sys.executable
    return sys.executable


def venv_matches_folder() -> bool:
    """
    Inputs: none.
    Output: bool - True when .venv's scripts were made for this folder, False when they
    name another one (the project was moved or copied) or cannot be read. Windows: the
    'set "VIRTUAL_ENV=<venv>"' line of Scripts\\activate.bat; elsewhere: pip's
    "#!<venv>/bin/python" line, or, for a long path, its "exec '<venv>/bin/python'" line.
    """
    try:
        if IS_WIN:
            text = (VENV_BIN / "activate.bat").read_text(errors="replace")
            m = re.search(r'VIRTUAL_ENV=([^"\r\n]+)', text)
            return bool(m) and (os.path.normcase(m.group(1).strip().rstrip("\\"))
                                == os.path.normcase(str(VENV)))
        head = "\n".join((VENV_BIN / "pip").read_text(errors="replace").splitlines()[:2])
    except OSError:
        return False
    py = f"{VENV}/bin/python"
    return head.startswith(f"#!{py}") or f"'{py}" in head or f'"{py}' in head


def tk_hint() -> str:
    """Inputs: none. Output: str - how to get tkinter on this system."""
    minor = sys.version_info[1]
    if IS_WIN:
        return "run the Python installer again and tick 'tcl/tk and IDLE'"
    if IS_MAC:
        return f"brew install python-tk@3.{minor}, or use the python.org installer"
    return "sudo apt install python3-tk"


def setup_venv() -> None:
    """
    Inputs: none.
    Output: None; makes sure .venv runs Python 3.10+ with pip (an existing working venv
    made for this folder is kept), offering python3-venv on Debian/Ubuntu when missing.
    """
    step(f"Python environment ({VENV})")
    if (VENV_PY.exists() and py_version_ok(VENV_PY)
            and run([VENV_PY, "-m", "pip", "--version"], quiet=True) and venv_matches_folder()):
        ok(f"Using the existing venv ({output([VENV_PY, '-V'])})")
        return
    if VENV.exists() and not venv_matches_folder():
        warn("the venv was made for another folder (the project was moved or copied); rebuilding it.")
    py = base_python()
    if not run([py, "-c", "import venv, ensurepip"], quiet=True):
        minor = sys.version_info[1]
        warn(f"{py} cannot create a venv (the venv module is missing).")
        if IS_LINUX and shutil.which("apt-get") and ask(f"Install python3.{minor}-venv with sudo apt?", "y"):
            (run(["sudo", "apt-get", "install", "-y", f"python3.{minor}-venv"])
             or run(["sudo", "apt-get", "install", "-y", "python3-venv"]))
        if not run([py, "-c", "import venv, ensurepip"], quiet=True):
            die(f"install the venv module for {py} (or reinstall Python from python.org), "
                "then run this again.")
    if VENV.exists() or VENV.is_symlink():
        try:
            if VENV.is_symlink():
                VENV.unlink()
            else:
                shutil.rmtree(VENV)
        except OSError as exc:
            die(f"could not delete the old {VENV} ({exc}); is {APP_NAME} still running? Stop it first.")
    if not run([py, "-m", "venv", VENV]):
        die(f"could not create {VENV}.")
    ok(f"Created the venv ({output([VENV_PY, '-V'])})")
    if not run([VENV_PY, "-c", "import tkinter"], quiet=True):
        warn(f"tkinter is missing, so the folder pickers will not open ({tk_hint()}).")


def install_packages() -> None:
    """
    Inputs: none.
    Output: None; pip-installs requirements.txt into the venv (skipped when it has not
    changed since the last run: .venv/.requirements.sha256) and Playwright's Chromium.
    """
    step("Python packages")
    if not REQ.is_file():
        die(f"{REQ} not found.")
    stamp = VENV / ".requirements.sha256"
    digest = hashlib.sha256(REQ.read_bytes()).hexdigest()
    try:
        current = stamp.read_text(encoding="ascii", errors="replace").strip().lower() == digest
    except OSError:
        current = False
    if current:
        ok("Already up to date")
    else:
        pip = [VENV_PY, "-m", "pip", "install", "--disable-pip-version-check"]
        if not run(pip + ["-q", "--upgrade", "pip", "wheel"]):
            die("could not upgrade pip in the venv.")
        if not run(pip + ["-r", REQ]):
            die(f"pip could not install {REQ}.")
        stamp.write_text(digest + "\n", encoding="ascii")
        ok("Installed")
    step("Playwright browser (Chromium)")
    if run([VENV_PY, "-m", "playwright", "install", "chromium"]):
        ok("Ready")
    else:
        warn(f'download failed; retry later: "{VENV_PY}" -m playwright install chromium')


# ---------------------------------------------------------------------------
# Chrome
# ---------------------------------------------------------------------------
def chrome_candidates() -> list[tuple[str, bool]]:
    """
    Inputs: none.
    Output: list of (path, is Google Chrome) - where Chrome may be on this system, Google
    Chrome first, then Chromium; paths may not exist.
    """
    google: list[str] = []
    chromium: list[str] = []
    if IS_WIN:
        try:
            import winreg
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    google.append(winreg.QueryValue(
                        hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe").strip('"'))
                except OSError:
                    pass
        except ImportError:
            pass
        for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if os.environ.get(var):
                google.append(str(Path(os.environ[var]) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        if os.environ.get("LOCALAPPDATA"):
            chromium.append(str(Path(os.environ["LOCALAPPDATA"]) / "Chromium" / "Application" / "chrome.exe"))
    elif IS_MAC:
        for apps in (Path("/Applications"), HOME / "Applications"):
            google.append(str(apps / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome"))
            chromium.append(str(apps / "Chromium.app" / "Contents" / "MacOS" / "Chromium"))
    else:
        google += [p for p in (shutil.which("google-chrome-stable"),) if p]
        chromium += [p for p in (shutil.which(n) for n in ("chromium", "chromium-browser")) if p]
    return [(p, True) for p in google if p] + [(p, False) for p in chromium if p]


def find_chrome() -> None:
    """
    Inputs: none.
    Output: None; writes the Chrome to use into .venv/chrome-path.txt (Google Chrome, else
    Chromium, else Playwright's Chromium). On Linux a google-chrome command is used as it
    is; without one, .venv/bin/google-chrome is written as a shim to the Chrome found.
    """
    step('Google Chrome (used by "Persistent Chrome login")')
    shim = VENV / "bin" / "google-chrome"
    for old in (CHROME_FILE, shim):
        if old.is_file() or old.is_symlink():
            old.unlink()
    if IS_LINUX and shutil.which("google-chrome"):
        ok(f"Found {shutil.which('google-chrome')}")
        return
    target, is_google = None, False
    for path, google in chrome_candidates():
        if Path(path).is_file():
            target, is_google = Path(path), google
            break
    if target and is_google:
        ok(f"Found {target}")
    else:
        if not target:
            found = output([VENV_PY, "-c", "from playwright.sync_api import sync_playwright\n"
                            "with sync_playwright() as p: print(p.chromium.executable_path)"])
            target = Path(found) if found else None
        warn("Google Chrome is not installed; Google sign-in (Gemini) may refuse the fallback.")
    if not (target and target.is_file()):
        warn('no Chrome found: install Google Chrome, or untick "Persistent Chrome login" in the app.')
        return
    CHROME_FILE.write_text(str(target) + "\n", encoding="utf-8")
    if IS_LINUX:
        shim.write_text(f'#!/bin/sh\nexec {shlex.quote(str(target))} "$@"\n')
        shim.chmod(0o755)
    ok(f"Using {target} as google-chrome")


# ---------------------------------------------------------------------------
# Default presets and preset groups
# ---------------------------------------------------------------------------
def update_presets(mode: str) -> None:
    """
    Inputs: mode (str) - "merge" (add every default preset of gui/presets.default.json to
    gui/presets.json, replacing those with the same name) or "group" (no merge).
    Output: None. Then every preset without a "group" gets one - TEST_GROUP for a name
    starting with test_, DEFAULT_GROUP otherwise; a group you set is never changed.
    Writes through a temp file renamed into place, like the GUI.
    """
    try:
        mine = json.loads(PRESETS.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"{PRESETS} cannot be read ({exc}); fix or delete it and run again.")
    if not isinstance(mine, dict) or not isinstance(mine.get("presets"), dict):
        mine = {"presets": {}}
    presets = mine["presets"]

    added = 0
    if mode == "merge":
        defaults = json.loads(DEFAULT_PRESETS.read_text(encoding="utf-8-sig")).get("presets", {})
        presets.update(defaults)
        added = len(defaults)

    grouped: dict[str, int] = {}
    for name, preset in presets.items():
        if isinstance(preset, dict) and not " ".join(str(preset.get("group") or "").split()):
            preset["group"] = TEST_GROUP if name.startswith("test_") else DEFAULT_GROUP
            grouped[preset["group"]] = grouped.get(preset["group"], 0) + 1

    if added or grouped:
        tmp = PRESETS.with_name(PRESETS.name + ".tmp")
        tmp.write_text(json.dumps(mine, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, PRESETS)
    if mode == "merge":
        ok(f'Added / reset {added} default preset(s) (group "{TEST_GROUP}"); '
           f"{len(presets) - added} of yours kept.")
    if grouped:
        ok("Grouped " + ", ".join(f'{n} preset(s) into "{g}"' for g, n in sorted(grouped.items())) + ".")
    else:
        ok("Every preset already has a group.")
    groups: dict = {}
    for preset in presets.values():
        if isinstance(preset, dict):
            groups[preset.get("group")] = groups.get(preset.get("group"), 0) + 1
    ok("Groups: " + (", ".join(f"{g} ({n})" for g, n in sorted(groups.items(), key=str)) or "none"))


def install_presets(mode: str = "") -> None:
    """
    Inputs: mode (str) - "merge" to add the default presets to an existing
    gui/presets.json (--reset-presets), anything else = only on a fresh install.
    Output: None. With no gui/presets.json yet it is copied from gui/presets.default.json;
    afterwards every preset without a group is sorted into one (update_presets).
    """
    step("Presets (gui/presets.json)")
    if not DEFAULT_PRESETS.is_file():
        warn("no gui/presets.default.json in this copy; no default presets added.")
        if PRESETS.is_file():
            update_presets("group")
        return
    if not PRESETS.is_file():
        shutil.copyfile(DEFAULT_PRESETS, PRESETS)
        ok("Fresh install: wrote the default presets (Load preset in the app).")
        update_presets("group")
        return
    if mode != "merge":
        ok(f"Keeping your presets ({SETUP_CMD} --reset-presets adds the defaults again).")
        update_presets("group")
        return
    update_presets("merge")


# ---------------------------------------------------------------------------
# Shortcuts: shared
# ---------------------------------------------------------------------------
def first_file(*names: str) -> Path | None:
    """Inputs: names (str) - file names in local/media/img. Output: Path | None - the first that exists."""
    return next((IMG / n for n in names if (IMG / n).is_file()), None)


def desktop_dir() -> Path | None:
    """
    Inputs: none.
    Output: Path | None - the user's desktop folder, or None when there is none
    (xdg-user-dir answers $HOME when no desktop folder is configured).
    """
    desk = None
    if IS_LINUX:
        found = output(["xdg-user-dir", "DESKTOP"])
        desk = Path(found) if found else None
    elif IS_WIN:
        desk = win_known_folder("Desktop")
    desk = desk or HOME / "Desktop"
    try:
        if desk.is_dir() and desk.resolve() != HOME.resolve():
            return desk
    except OSError:
        pass
    return None


def link_command() -> None:
    """
    Inputs: none.
    Output: None (Linux, macOS); links ~/.local/bin/cadence to run.sh and, on macOS,
    offers to put ~/.local/bin on PATH in the shell's startup file when it is not there.
    """
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    link = BIN_DIR / APP_ID
    if link.is_symlink() or link.is_file():
        link.unlink()
    link.symlink_to(RUN_SCRIPT)
    if on_path(BIN_DIR):
        ok(f"Terminal command: {APP_ID}")
        return
    line = 'export PATH="$HOME/.local/bin:$PATH"'
    if IS_MAC:
        rc = HOME / (".bash_profile" if os.environ.get("SHELL", "").endswith("bash") else ".zshrc")
        try:
            listed = line in rc.read_text(errors="replace")
        except OSError:
            listed = False
        if listed or ask(f"{BIN_DIR} is not on your PATH. Add it in {rc}?", "y"):
            if not listed:
                with rc.open("a", encoding="utf-8") as f:
                    f.write(f"\n# added by {APP_NAME} setup (the {APP_ID} command)\n{line}\n")
            ok(f"Terminal command: {APP_ID} (in new terminal windows; {rc} puts {BIN_DIR} on PATH)")
            return
    warn(f"linked {link}, but {BIN_DIR} is not on your PATH; add it ({line}) to use the "
         f"{APP_ID} command (or log out and in again).")


def remove_old_shortcuts() -> None:
    """
    Inputs: none.
    Output: None; deletes the menu entries, desktop icon and command left by a setup from
    before the rename to Cadence (agent-console / Agent Console).
    """
    found = False
    desk = desktop_dir()
    if IS_LINUX:
        found |= delete_path(LINUX_APPS / f"{OLD_APP_ID}.desktop")
        if desk:
            found |= delete_path(desk / f"{OLD_APP_ID}.desktop")
        old = BIN_DIR / OLD_APP_ID
        if old.is_symlink():
            found |= delete_path(old)
        if found:
            run(["update-desktop-database", LINUX_APPS], quiet=True)
    elif IS_WIN:
        found |= delete_path(win_programs() / OLD_APP_NAME)
        if desk:
            found |= delete_path(desk / f"{OLD_APP_NAME}.lnk")
        found |= delete_path(BIN_DIR / f"{OLD_APP_ID}.cmd")
    if found:
        ok(f"Removed the old {OLD_APP_NAME} shortcuts and command (now: {APP_ID}).")


def install_shortcuts() -> None:
    """Inputs: none. Output: None; adds this system's shortcuts and the cadence command."""
    step("Shortcuts and icon")
    remove_old_shortcuts()
    if not IS_WIN:
        RUN_SCRIPT.chmod(0o755)
    if IS_WIN:
        install_shortcuts_windows()
    elif IS_MAC:
        install_shortcuts_mac()
    else:
        install_shortcuts_linux()


def remove_shortcuts() -> None:
    """
    Inputs: none.
    Output: None; deletes the shortcuts and the cadence command made by this script, and
    the old Agent Console ones (the project and .venv are not touched).
    """
    desk = desktop_dir()
    if IS_LINUX:
        delete_path(LINUX_APPS / f"{APP_ID}.desktop")
        run(["update-desktop-database", LINUX_APPS], quiet=True)
        if desk:
            delete_path(desk / f"{APP_ID}.desktop")
    elif IS_MAC:
        delete_path(MAC_APPS)
        if desk and (desk / f"{APP_NAME}.app").is_symlink():
            delete_path(desk / f"{APP_NAME}.app")
    else:
        delete_path(win_programs() / APP_NAME)
        if desk:
            delete_path(desk / f"{APP_NAME}.lnk")
        delete_path(BIN_DIR / f"{APP_ID}.cmd")
    if not IS_WIN and (BIN_DIR / APP_ID).is_symlink():
        delete_path(BIN_DIR / APP_ID)
    remove_old_shortcuts()
    ok(f"Removed the {APP_NAME} shortcuts (the project folder and .venv are unchanged).")


# ---------------------------------------------------------------------------
# Shortcuts: Linux
# ---------------------------------------------------------------------------
def desktop_entry(icon: Path) -> str:
    """
    Inputs: icon (Path) - the icon file.
    Output: str - the .desktop file: clicking it runs run.sh; right-click actions stop
    the app or open its log.
    """
    exe = RUN_SCRIPT
    return f"""[Desktop Entry]
Type=Application
Version=1.0
Name={APP_NAME}
GenericName=LLM Coding Agents
Comment={DESCRIPTION}
Exec="{exe}"
Path={ROOT}
Icon={icon}
Terminal=false
StartupNotify=false
Categories=Development;Utility;
Keywords=LLM;agent;ChatGPT;Claude;Gemini;coding;
Actions=stop;log;

[Desktop Action stop]
Name=Stop {APP_NAME}
Exec="{exe}" --stop

[Desktop Action log]
Name=Open the log file
Exec="{exe}" --log
"""


def install_shortcuts_linux() -> None:
    """
    Inputs: none.
    Output: None; adds the app-menu entry, the desktop icon (marked trusted) and the
    ~/.local/bin/cadence command.
    """
    icon = first_file("icon.svg", "logo.svg")
    if not icon:
        die("no icon: put icon.svg (or logo.svg) in local/media/img/.")
    LINUX_APPS.mkdir(parents=True, exist_ok=True)
    entry = LINUX_APPS / f"{APP_ID}.desktop"
    entry.write_text(desktop_entry(icon), encoding="utf-8")
    run(["update-desktop-database", LINUX_APPS], quiet=True)
    ok(f"App menu: {APP_NAME} (icon: {icon.relative_to(ROOT)})")
    desk = desktop_dir()
    if desk:
        target = desk / f"{APP_ID}.desktop"
        shutil.copyfile(entry, target)
        target.chmod(0o755)                  # GNOME / KDE only launch executable shortcuts
        run(["gio", "set", target, "metadata::trusted", "true"], quiet=True)
        ok(f"Desktop icon: {target}")
    else:
        warn("no desktop folder found; only the app-menu entry was added.")
    link_command()


# ---------------------------------------------------------------------------
# Shortcuts: macOS
# ---------------------------------------------------------------------------
def mac_icon() -> Path | None:
    """
    Inputs: none.
    Output: Path | None - an .icns for the apps: local/media/img/icon.icns or logo.icns,
    else icon.png / logo.png converted with sips into .venv/cadence.icns; None when there
    is none (apps cannot use the .svg).
    """
    icns = first_file("icon.icns", "logo.icns")
    if icns:
        return icns
    png = first_file("icon.png", "logo.png")
    if not png:
        return None
    out = VENV / f"{APP_ID}.icns"
    if run(["sips", "-s", "format", "icns", png, "--out", out], quiet=True) and out.is_file():
        return out
    warn(f"sips could not turn {png.relative_to(ROOT)} into an .icns (a square 512x512 or "
         "1024x1024 png works best).")
    return None


def write_mac_app(app: Path, run_args: str, icon: Path | None) -> None:
    """
    Inputs: app (Path) - the .app bundle to write (replaced if it exists); run_args (str) -
    option for run.sh ("", "--stop", "--log"); icon (Path | None) - an .icns.
    Output: None; writes a minimal app bundle whose program runs run.sh in this folder.
    Finder starts apps with a short PATH, so Homebrew's folders and ~/.local/bin are added.
    """
    delete_path(app)
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    program = contents / "MacOS" / "launcher"
    program.write_text(
        "#!/bin/bash\n"
        f"# Runs {APP_NAME} from {ROOT} (written by install.py; run setup again after moving it).\n"
        'export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"\n'
        f"cd {shlex.quote(str(ROOT))} || exit 1\n"
        f"exec {shlex.quote(str(RUN_SCRIPT))} {run_args}".rstrip() + "\n",
        encoding="utf-8")
    program.chmod(0o755)
    slug = re.sub(r"[^a-z0-9]+", "-", app.stem.lower()).strip("-")
    info = {
        "CFBundleName": app.stem,
        "CFBundleDisplayName": app.stem,
        "CFBundleExecutable": "launcher",
        "CFBundleIdentifier": f"local.{APP_ID}.{slug}",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "10.13",
        "NSHighResolutionCapable": True,
    }
    if icon:
        shutil.copyfile(icon, contents / "Resources" / "app.icns")
        info["CFBundleIconFile"] = "app"
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    os.utime(app)                            # makes Finder pick up the new icon
    lsregister = Path("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
                      "LaunchServices.framework/Support/lsregister")
    if lsregister.exists():
        run([lsregister, "-f", app], quiet=True)


def install_shortcuts_mac() -> None:
    """
    Inputs: none.
    Output: None; adds ~/Applications/Cadence/ (Cadence, Stop Cadence, Cadence log),
    Cadence on the desktop (a link to the app) and the ~/.local/bin/cadence command.
    """
    icon = mac_icon()
    if icon:
        ok(f"Icon: {icon}")
    else:
        warn("no icon.icns or icon.png in local/media/img (apps cannot use .svg); using the default icon.")
    MAC_APPS.mkdir(parents=True, exist_ok=True)
    for name, run_args, _desc in LAUNCHERS:
        write_mac_app(MAC_APPS / f"{name}.app", run_args, icon)
    ok(f"Applications: {MAC_APPS} ({', '.join(name for name, _a, _d in LAUNCHERS)}; Spotlight finds them)")
    desk = desktop_dir()
    link = desk / f"{APP_NAME}.app" if desk else None
    if link and (link.is_symlink() or not link.exists()):
        if link.is_symlink():
            link.unlink()
        link.symlink_to(MAC_APPS / f"{APP_NAME}.app")
        ok(f"Desktop icon: {link}")
    elif link:
        warn(f"{link} already exists and is not a link made by setup; left it as it is.")
    else:
        warn("no desktop folder found; only the Applications entries were added.")
    link_command()


# ---------------------------------------------------------------------------
# Shortcuts: Windows
# ---------------------------------------------------------------------------
def win_known_folder(name: str) -> Path | None:
    """
    Inputs: name (str) - a key of WIN_FOLDER_IDS ("Desktop", "Programs").
    Output: Path | None - that folder from SHGetKnownFolderPath (follows OneDrive and other
    moved folders), or None when Windows cannot tell.
    """
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            """Windows GUID layout (only used to pass a folder id)."""
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        folder_id = GUID.from_buffer_copy(uuid.UUID(WIN_FOLDER_IDS[name]).bytes_le)
        found = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None,
                                                      ctypes.byref(found)) != 0:
            return None
        path = found.value
        ctypes.windll.ole32.CoTaskMemFree(found)
        return Path(path) if path else None
    except Exception:
        return None


def win_programs() -> Path:
    """Inputs: none. Output: Path - the user's Start-menu Programs folder."""
    return (win_known_folder("Programs")
            or Path(os.environ.get("APPDATA") or HOME / "AppData" / "Roaming")
            / "Microsoft" / "Windows" / "Start Menu" / "Programs")


def win_icon() -> Path | None:
    """
    Inputs: none.
    Output: Path | None - the shortcuts' .ico: local/media/img/icon.ico or logo.ico, else
    icon.png / logo.png wrapped into .venv/cadence.ico (Windows Vista and later read an
    .ico holding one PNG); None when there is none (shortcuts cannot use the .svg).
    """
    ico = first_file("icon.ico", "logo.ico")
    if ico:
        return ico
    png = first_file("icon.png", "logo.png")
    if not png:
        return None
    data = png.read_bytes()
    width, height = struct.unpack(">II", data[16:24])
    if width > 256 or height > 256:
        warn(f"{png} is {width}x{height}; icons should be at most 256x256, so it may not show.")
    header = struct.pack("<HHH", 0, 1, 1) + struct.pack(
        "<BBBBHHII", 0 if width >= 256 else width, 0 if height >= 256 else height,
        0, 0, 1, 32, len(data), 22)
    out = VENV / f"{APP_ID}.ico"
    out.write_bytes(header + data)
    return out


def write_win_shortcuts(items: list[tuple[Path, str, str]], icon: Path | None) -> bool:
    """
    Inputs: items - (.lnk file, run.ps1 option, tooltip) for each shortcut; icon (Path |
    None) - an .ico.
    Output: bool - True when PowerShell wrote them all. Each shortcut runs run.ps1 through
    PowerShell without a visible window. The script goes in as -EncodedCommand, so paths
    with quotes or non-ASCII letters arrive intact.
    """
    def q(value) -> str:
        """Inputs: value - any. Output: str - it as a single-quoted PowerShell string."""
        return "'" + str(value).replace("'", "''") + "'"

    system_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    powershell = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    lines = ["$ErrorActionPreference = 'Stop'", "$shell = New-Object -ComObject WScript.Shell"]
    for lnk, run_args, desc in items:
        arguments = (f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{RUN_SCRIPT}" '
                     f"{run_args}").strip()
        lines += [f"$l = $shell.CreateShortcut({q(lnk)})",
                  f"$l.TargetPath = {q(powershell)}",
                  f"$l.Arguments = {q(arguments)}",
                  f"$l.WorkingDirectory = {q(ROOT)}",
                  "$l.WindowStyle = 7",                        # start minimized
                  f"$l.Description = {q(desc)}"]
        if icon:
            lines.append(f"$l.IconLocation = {q(f'{icon},0')}")
        lines.append("$l.Save()")
    encoded = base64.b64encode("\n".join(lines).encode("utf-16-le")).decode("ascii")
    return run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-EncodedCommand", encoded])


def install_shortcuts_windows() -> None:
    """
    Inputs: none.
    Output: None; adds the Start-menu folder (Cadence, Stop Cadence, Cadence log), the
    desktop icon and the cadence command (cadence.cmd in WindowsApps, on PATH by default).
    """
    icon = win_icon()
    if icon:
        ok(f"Icon: {icon}")
    else:
        warn("no icon.ico or icon.png in local\\media\\img (shortcuts cannot use .svg); using the default icon.")
    menu = win_programs() / APP_NAME
    menu.mkdir(parents=True, exist_ok=True)
    items = [(menu / f"{name}.lnk", run_args, desc) for name, run_args, desc in LAUNCHERS]
    desk = desktop_dir()
    if desk:
        items.append((desk / f"{APP_NAME}.lnk", "", DESCRIPTION))
    if not write_win_shortcuts(items, icon):
        die("PowerShell could not write the shortcuts (see the message above).")
    ok(f"Start menu: {APP_NAME} (with 'Stop {APP_NAME}' and '{APP_NAME} log')")
    if desk:
        ok(f"Desktop icon: {desk / f'{APP_NAME}.lnk'}")
    else:
        warn("no desktop folder found; only the Start-menu entries were added.")

    BIN_DIR.mkdir(parents=True, exist_ok=True)
    cmd = BIN_DIR / f"{APP_ID}.cmd"
    cmd.write_text("@echo off\nsetlocal\nset CADENCE_NO_POPUP=1\n"
                   f'powershell -NoProfile -ExecutionPolicy Bypass -File "{RUN_SCRIPT}" %*\n',
                   encoding="oem", errors="replace")    # cmd.exe reads the OEM code page
    if on_path(BIN_DIR):
        ok(f"Terminal command: {APP_ID}")
    else:
        warn(f"wrote {cmd}, but that folder is not on your PATH; add it to use the {APP_ID} command.")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def is_admin() -> bool:
    """Inputs: none. Output: bool - True when running as root / as administrator."""
    if IS_WIN:
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.geteuid() == 0


def done_text() -> str:
    """Inputs: none. Output: str - how to start, stop and get help on this system."""
    if IS_WIN:
        where, stop = "on the desktop or in the Start menu", f'Start menu > "Stop {APP_NAME}"'
    elif IS_MAC:
        where, stop = f"on the desktop or in {MAC_APPS}", f'"Stop {APP_NAME}" in {MAC_APPS}'
    else:
        where, stop = "on the desktop or in the app menu", f'right-click the icon > "Stop {APP_NAME}"'
    return (f'  Start:  double-click "{APP_NAME}" {where}, or run: {APP_ID}\n'
            "          (it opens in your browser; clicking again re-opens the running app)\n"
            f"  Stop:   {stop}, or: {APP_ID} --stop\n"
            f"  Status: {APP_ID} --status\n"
            f"  Log:    {APP_ID} --log\n"
            "  Help:   the Tutorial button in the app's left bar\n"
            "  Moved the project folder? Run setup again so the shortcuts point to the new place.")


def main(argv: list[str]) -> int:
    """
    Inputs: argv (list[str]) - the command-line options.
    Output: int - exit status. Runs every setup step; --remove removes the shortcuts,
    --reset-presets re-adds the default presets, --group-presets only sorts the presets.
    """
    option = argv[0] if argv else ""
    if option in ("-h", "--help", "/?"):
        print(__doc__.strip())
        return 0
    if option == "--remove":
        remove_shortcuts()
        return 0
    if option == "--reset-presets":
        install_presets("merge")
        return 0
    if option == "--group-presets":
        step("Preset groups (gui/presets.json)")
        if not PRESETS.is_file():
            die(f"{PRESETS} not found (run {SETUP_CMD} first).")
        update_presets("group")
        return 0
    if option:
        die(f"unknown option: {option} (see --help)")
    if is_admin():
        die('run this as your normal user, not "as administrator".' if IS_WIN
            else "run this as your normal user, not with sudo.")
    if not (ROOT / "gui" / "gui.py").is_file():
        die(f"gui/gui.py not found in {ROOT} - keep install.py in the project root.")
    if not RUN_SCRIPT.is_file():
        die(f"{RUN_SCRIPT.name} not found - keep it next to install.py in the project root.")

    setup_venv()
    install_packages()
    find_chrome()
    install_presets()
    install_shortcuts()

    step("Done")
    print(done_text())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
