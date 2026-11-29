"""
run_preset.py - run a saved GUI preset (gui/presets.json) from the command line.

Put it in the project root and run:
    python run_preset.py --list               # list the presets, by group
    python run_preset.py test_python          # run one preset
    python run_preset.py test_python --headless --task "Add a --top N option"

It uses the GUI's own code (gui/gui.py: migrate_preset, build_cfg, run_job), so a preset
runs exactly as it does after 📂 Load preset + ▶ Run: same folders, Include / Ignore
lists, LLM, login, Docker settings, rounds and retries. The run's log goes to log/ as usual.
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)                       # the sessions write to the relative folder log/

from gui.gui import (NORMAL_MODE, VMODE_AUTO, build_cfg, default_ignore,  # noqa: E402
                     default_prompt, input_kinds, load_presets, migrate_preset,
                     preset_group, run_job)


def list_presets() -> None:
    """Inputs: none. Output: None. Prints every preset as 'group / name  (LLM)'."""
    presets = load_presets()
    if not presets:
        print("No presets in gui/presets.json.")
    for name, p in sorted(presets.items(), key=lambda kv: (preset_group(*kv), kv[0])):
        print(f"{preset_group(name, p):>10} / {name}  ({p.get('llm', '?')})")


def preset_cfg(name: str, args) -> dict:
    """
    Inputs: name (str) - a preset name; args (Namespace) - command-line overrides.
    Output: dict - the validated run config (build_cfg), as the GUI would build it.
    Exits with a message when the preset is missing or its values are not valid.
    """
    presets = load_presets()
    if name not in presets:
        sys.exit(f"No preset named {name!r}. Use --list to see them.")
    p = migrate_preset(presets[name])
    lang = args.lang
    ignore = p.get("ignore")
    if ignore is None:                      # as the GUI: defaults for the root's languages
        ignore = default_ignore(input_kinds(p.get("root")))
    cfg, error = build_cfg(
        p.get("llm", "ChatGPT"), args.task if args.task is not None else p.get("task", ""),
        p.get("root", ""), p.get("output", ""), p.get("title", ""),
        default_prompt(lang),               # the prompt is fixed (shown only in the GUI)
        p.get("login", True), args.headless or p.get("headless", False),
        p.get("delete_chat", False), args.rounds or p.get("rounds", 3),
        p.get("retries", 6), p.get("mode", NORMAL_MODE), p.get("sync", ""), lang,
        ignore, p.get("include"), p.get("docker", False),
        p.get("docker_vmode", VMODE_AUTO), p.get("docker_versions"))
    if error:
        sys.exit(f"Preset {name!r} cannot run: {error}")
    return cfg


def main() -> None:
    """Inputs: command-line arguments. Output: None; exit code 0 on success, 1 otherwise."""
    ap = argparse.ArgumentParser(description="Run a saved Agent Console preset.")
    ap.add_argument("preset", nargs="?", help="preset name (see --list)")
    ap.add_argument("--list", action="store_true", help="list the presets and exit")
    ap.add_argument("--task", help="use this task instead of the preset's")
    ap.add_argument("--headless", action="store_true", help="no browser window")
    ap.add_argument("--rounds", type=int, help="max rounds instead of the preset's")
    ap.add_argument("--lang", default="en", choices=["en", "zh"], help="prompt language")
    args = ap.parse_args()

    if args.list or not args.preset:
        list_presets()
        return
    cfg = preset_cfg(args.preset, args)
    print(f"[CLI] Running preset {args.preset!r} with {cfg['llm']} in {cfg['output']}")
    try:
        ok, message = asyncio.run(run_job(cfg))
    except KeyboardInterrupt:
        sys.exit("[CLI] Stopped.")
    print(f"[CLI] {message}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
