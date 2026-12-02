import argparse
import asyncio
import shutil
from datetime import datetime
from pathlib import Path

from local import runner

# --bot name -> LLM name of local/runner.py (also the CLI choices).
BOTS = {"chatgpt": "ChatGPT", "claude": "Claude", "gemini": "Gemini", "deepseek": "DeepSeek"}

# Keys of run_test's pipeline_kwargs that are cfg fields, not extra bot.run arguments.
CFG_KWARGS = {"folder_name", "target_filename", "max_rounds", "del_chat_after_finish"}


def make_title(name: str) -> str:
    """
    Inputs: name (str) - test name, e.g. "python_pipeline".
    Output: str - "<name>_<yyyy_mm_dd>_<seconds since 00:00:00 today>",
    e.g. "python_pipeline_2026_11_01_45296".
    """
    now = datetime.now()
    secs = now.hour * 3600 + now.minute * 60 + now.second
    return f"{name}_{now:%Y_%m_%d}_{secs}"


def make_bot(name: str):
    """
    Inputs: name (str) - a key of BOTS ("chatgpt", "claude", "gemini", "deepseek").
    Output: a fresh logged-in session, made by runner.make_bot (the same factory the GUI
    and the command line use). Raises ValueError for an unknown name.
    """
    if name not in BOTS:
        raise ValueError(f"Unsupported bot name: {name}")
    return runner.make_bot({"llm": BOTS[name], "login": True, "prompt": "", "title": ""})


async def hold_then_clean(*folders) -> None:
    """
    Inputs: folders (str|Path) - output folders to delete.
    Output: None. Prints the folders, blocks until Enter (without freezing the
    event loop), then deletes each folder. Ctrl+C keeps them.
    """
    paths = [Path(f).resolve() for f in folders if f]
    print("\n[Test] Finished. Check the result in:")
    for p in paths:
        print(f"  {p}")
    await asyncio.to_thread(
        input, "[Test] Press Enter to DELETE these folders (Ctrl+C keeps them)... ")
    for p in paths:
        shutil.rmtree(p, ignore_errors=True)
        print(f"[Test] Deleted {p}")


def test_cfg(bot_name: str, out_dir, task: str, title: str = "", **pipeline_kwargs) -> dict:
    """
    Inputs: bot_name (str) - a key of BOTS; out_dir (str|Path) - test output folder;
    task (str); title (str) - chat-title prefix ("" = untitled); pipeline_kwargs - what
    the tests used to pass to bot.run(): folder_name (the project folder; default: the
    target file's folder, else out_dir), target_filename (relative to folder_name, or a
    path when folder_name is not given: the test's only Test file, run on every check
    in place of the default list), max_rounds, and any other bot.run argument
    (include_source, timeout, output_folder, run_cmd, extra_prompt, ...).
    Output: dict - a cfg for runner.run_job, built by runner.build_cfg with the GUI's
    defaults (combined prompt, Ignore defaults for the folder's languages, login on,
    6 retries) and the chat deleted when the run ends. The other bot.run arguments go
    to cfg["run_kwargs"]. Raises ValueError when the values are not valid.
    """
    if bot_name not in BOTS:
        raise ValueError(f"Unsupported bot name: {bot_name}")
    folder = pipeline_kwargs.get("folder_name")
    target = pipeline_kwargs.get("target_filename")
    if folder is None:                       # as before: the target file's folder
        if target:
            path = Path(target).expanduser().resolve()
            folder, target = path.parent, str(path)
        else:
            folder = out_dir
    root = str(Path(folder).expanduser().resolve())
    cfg, error = runner.build_cfg(
        BOTS[bot_name], task.strip() + "\n", root, "", make_title(title) if title else "",
        runner.default_prompt(), login=True, headless=False,
        delete_chat=pipeline_kwargs.get("del_chat_after_finish", True),
        rounds=pipeline_kwargs.get("max_rounds", 3), retries=6,
        ignore_s=runner.default_ignore(runner.input_kinds(root)))
    if error:
        raise ValueError(error)
    if target:                               # the old target file: now the one Test file
        cfg["test_files"] = [str(target)]
    cfg["run_kwargs"] = {k: v for k, v in pipeline_kwargs.items() if k not in CFG_KWARGS}
    return cfg


async def run_test(bot_name: str, out_dir, task: str, title: str = "",
                   setup=None, after=None, **pipeline_kwargs) -> bool:
    """
    Inputs: bot_name (str) - a key of BOTS; out_dir (str|Path) - test output
    folder; task (str); title (str) - chat-title prefix ("" = untitled);
    setup, after (callable|None) - run before / after the pipeline;
    pipeline_kwargs - as in test_cfg.
    Output: bool - the pipeline result. The run goes through runner.run_logged, the
    same path as the GUI and `python -m local.runner`: its log is
    log/<time>_<task>/ (console.log, run.json, meta.json, ...) and shows up in the
    GUI's 📜 Show log. The remote chat is deleted and the browser stopped, pass or
    fail. An error that ends the run is raised (after it is logged).
    """
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    if setup:
        setup()

    cfg = test_cfg(bot_name, out_dir, task, title, **pipeline_kwargs)
    status, _ = await runner.run_logged(cfg, source="test", raise_errors=True)
    ok = status == "success"
    print("success:", ok)
    if after:
        after()
    await hold_then_clean(out_dir)
    return ok


def cli(default_task: str, runner_fn) -> None:
    """
    Inputs: default_task (str); runner_fn (async callable(bot_name, task)).
    Output: None. Parses --bot / --task-file and runs the test.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--bot", choices=list(BOTS), default="chatgpt")
    ap.add_argument("--task-file", help="Text file containing the task prompt")
    args = ap.parse_args()
    task = (Path(args.task_file).read_text(encoding="utf-8")
            if args.task_file else default_task)
    asyncio.run(runner_fn(args.bot, task))
