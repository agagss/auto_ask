import argparse
import asyncio
import shutil
from pathlib import Path
from datetime import datetime

from llm.session.chatgpt_session import ChatGPTSession
from llm.session.claude_session import ClaudeSession
from llm.session.gemini_session import GeminiSession
from llm.session.deepseek_session import DeepSeekSession

# --bot name -> factory for a logged-in session (also the CLI choices).
BOTS = {
    "chatgpt": lambda: ChatGPTSession(login_to_chatgpt=True),
    "claude": lambda: ClaudeSession(login_to_claude=True),
    "gemini": lambda: GeminiSession(login_to_gemini=True),
    "deepseek": lambda: DeepSeekSession(login_to_deepseek=True),
}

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
    """Inputs: name (str) - a key of BOTS ("chatgpt", "claude", "gemini", "deepseek").
    Output: a fresh session. Raises ValueError for an unknown name.
    """
    try:
        return BOTS[name]()
    except KeyError:
        raise ValueError(f"Unsupported bot name: {name}") from None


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


async def run_test(bot_name: str, out_dir, task: str, title: str = "",
                   setup=None, after=None, **pipeline_kwargs) -> bool:
    """
    Inputs: bot_name (str) - a key of BOTS; out_dir (str|Path) - test output
    folder; task (str); title (str) - chat-title prefix ("" = untitled);
    setup, after (callable|None) - run before / after the pipeline;
    pipeline_kwargs - forwarded to bot.run().
    Output: bool - the pipeline result. The remote chat is deleted and the
    browser stopped, pass or fail.
    """
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    if setup:
        setup()

    bot = make_bot(bot_name)
    if title:
        bot.chat_title = make_title(title)
    try:
        ok = await bot.run(task=task.strip() + "\n", **pipeline_kwargs)
        print("success:", ok)
        if after:
            after()
        await hold_then_clean(out_dir)
        return ok
    finally:
        # delete the remote chat from Recents, pass or fail
        await bot.delete_current_chat()
        await bot.stop()



def cli(default_task: str, runner) -> None:
    """
    Inputs: default_task (str); runner (async callable(bot_name, task)).
    Output: None. Parses --bot / --task-file and runs the test.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--bot", choices=list(BOTS), default="chatgpt")
    ap.add_argument("--task-file", help="Text file containing the task prompt")
    args = ap.parse_args()
    task = (Path(args.task_file).read_text(encoding="utf-8")
            if args.task_file else default_task)
    asyncio.run(runner(args.bot, task))
