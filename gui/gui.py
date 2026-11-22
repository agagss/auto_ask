"""
gradio_gui.py - Gradio front end for the LLM agent pipelines.

Run from the project root:   pip install "gradio>=5" && python gradio_gui.py

Top right: language picker (English / 中文), remembered in gui/settings.json.
Left bar : "New run", the collapsible "AI records" section (one button per LLM: ChatGPT /
           Claude / Gemini / DeepSeek) and, under it, "📜 Show log" (the run-log history)
           and "📖 Tutorial" (how to use the GUI, with diagrams: gui/tutorial.py).
Centre   : - New run   -> LLM, task, input root folder (+ its Include / Ignore lists; the
                          whole input group collapses with its ▾ button), output folder (empty
                          = the root, edited in place; every version is kept in the file
                          history), agent prompt, live log. There is no agent choice: the agent
                          is picked from the root's file types, and the prompt (one protocol
                          for every language, with the docker/ folder rule) covers whatever
                          files the session touches. "Run in Docker" runs every build and
                          test in an image built from the project's docker/ files
                          (local/docker_env.py).
                          "Login to LLM" uses the LLM's saved Chrome profile; it is ticked and
                          locked for the LLMs that only work signed in (LOGIN_REQUIRED). When
                          the site is logged out, the run waits for you to sign in in its
                          browser window (the session shows the tip in that page).
                          (💾 Save preset / 📂 Load preset store the whole form in gui/presets.json;
                          every preset belongs to a group (default "misc", the test presets
                          "test"), shown as collapsible folders in the Load window;
                          Save preset offers the name and group of the preset loaded last;
                          Claude only: a Normal / Project switch - project mode runs the task
                          in a new chat inside a claude.ai project, after syncing files to it)
           - LLM name  -> every saved conversation title (log/*/meta.json)
           - a title   -> its ask / answer history as a chat (log/<session>/history.json)
           - Show log  -> every run started from the GUI (log/gui_runs/<id>.json), newest
                          first; a row opens that run's full console output (<id>.log)
           - Tutorial  -> the how-to page

The folders typed into the form (or picked with the 📂 buttons, which open the file explorer
of the machine running this script) are paths on that machine.
"""
import asyncio
import importlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import gradio as gr

# This file lives in <project>/gui/, so the project root is one level up. Put it on
# sys.path (the prompt presets and sessions import llm.*, agents.*, local.*) and use
# absolute log paths, so the GUI works whatever the working directory is.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from local.ignore_rules import IgnoreRules, parse_ignore_text  # noqa: E402  (needs sys.path)
from local.reply_protocol import ReplyProtocol                 # noqa: E402

try:                                    # gui/ as a package (python -m gui.gui) ...
    from gui.tutorial import tutorial_html                     # noqa: E402
except ImportError:                     # ... or run as a script (gui/ is sys.path[0])
    from tutorial import tutorial_html                         # noqa: E402

LOG_ROOT = PROJECT_ROOT / "log"  # the sessions write log/<time>/ under the project root
LOGO_PATH = PROJECT_ROOT / "local" / "media" / "img" / "logo.svg"

# Console output of every run started from the GUI: <id>.log (the text, appended while
# the run goes) and <id>.json (LLM, task, folders, result, duration). It has no
# meta.json, so the AI-records lists never show it.
RUN_LOG_DIR = LOG_ROOT / "gui_runs"
RUN_LOG_VIEW_CHARS = 400_000   # the log viewer shows at most this many (last) characters

# The agents' test folder: never copied from the input root, whatever the Ignore list says.
ALWAYS_IGNORE = (".autotest",)

# GUI name -> class name stored under "bot" in log/<session>/meta.json
LLMS = {"ChatGPT": "ChatGPTSession", "Claude": "ClaudeSession", "Gemini": "GeminiSession",
        "DeepSeek": "DeepSeekSession"}

# LLMs that only work signed in: their "Login to LLM" box is ticked and locked, and every
# run (and chat delete) uses the saved Chrome profile, so a logged-out site always makes
# the run wait for a sign-in instead of running as a guest.
LOGIN_REQUIRED = frozenset({"Claude", "DeepSeek"})


# GUI name -> path segment that precedes the conversation id in a chat URL
# (chatgpt.com/c/<id>, claude.ai/chat/<id>, gemini.google.com/app/<id>,
# chat.deepseek.com/a/chat/s/<id>).
CHAT_URL_MARKERS = {"ChatGPT": "/c/", "Claude": "/chat/", "Gemini": "/app/",
                    "DeepSeek": "/chat/s/"}

# Chrome remote-debugging ports of the Gemini and DeepSeek persistent profiles. ChatGPT
# uses 9222 and Claude 9223, so a Chrome left over from one LLM never answers for
# another (DeepSeekSession's own default, 9224, is Gemini's here, so it gets 9225).
GEMINI_DEBUG_PORT = 9224
DEEPSEEK_DEBUG_PORT = 9225

# Remote-debugging ports of the bots' persistent-login Chrome windows (ChatGPT, Claude,
# Gemini, DeepSeek): ⏻ Quit closes the Chrome processes started with one of them, nothing else.
BOT_DEBUG_PORTS = (9222, 9223, GEMINI_DEBUG_PORT, DEEPSEEK_DEBUG_PORT)
QUIT_WAIT = 10            # seconds ⏻ Quit waits for a running job to stop before forcing it
QUIT_EXIT_DELAY = 1.5     # seconds between Quit's answer to the page and the process exit

# Ignore field defaults. COMMON_IGNORES is in every run: version control, editors, OS
# files, and the caches / dependency folders / compiled artefacts of every language -
# names that are never project source, so they are safe to skip whatever the folder
# holds. LANGUAGE_IGNORES adds, per language found in the input root (agent kind -> entries),
# the output names that can also be real source folders elsewhere (build, bin, out,
# target, vendor, packages, *.log ...), so they are only skipped where that language
# uses them. Syntax: local/ignore_rules.py (names / globs at any depth, paths with "/"
# relative to a folder).
COMMON_IGNORES = (
    # version control, editors, OS
    ".git", ".hg", ".svn", ".idea", ".vscode", ".vs", ".DS_Store", "Thumbs.db",
    ".history", "*.swp",
    # Python
    "__pycache__", "*.pyc", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".tox", ".nox", "*.egg-info", ".ipynb_checkpoints",
    # JavaScript / web
    "node_modules", ".next", ".nuxt", ".parcel-cache", ".turbo", ".svelte-kit", "coverage",
    ".cache",
    # C / C++
    "cmake-build-*", "CMakeFiles", "*.o", "*.obj",
    # Java / Kotlin
    ".gradle", "*.class",
    # C# / .NET
    ".nuget", "TestResults",
    # Lean
    ".lake", "lake-packages",
    # LaTeX
    "*.aux", "*.synctex.gz", "*.fdb_latexmk", "*.fls", "_minted-*",
)
LANGUAGE_IGNORES = {
    "python": ("build", "dist"),
    "cpp": ("build", "out"),
    "javascript": ("dist", "build"),
    "web": ("dist", "build"),
    "java": ("out", "target", "build", ".mvn", "bin"),
    "csharp": ("bin", "obj", "packages"),
    "go": ("build", "bin", "vendor"),
    "lean": ("build",),
    "latex": ("*.log", "*.out", "*.toc", "*.bbl", "*.blg"),
    "markdown": ("build", "dist", "site", "_site", ".obsidian"),
    "text": ("build", "dist"),
}

# Folders never entered while the input root is scanned for its languages, and how many
# files are looked at at most (so a huge folder never stalls the form).
SCAN_SKIP = tuple(dict.fromkeys(
    COMMON_IGNORES + tuple(e for v in LANGUAGE_IGNORES.values() for e in v if "*" not in e)))
SCAN_LIMIT = 3000

# Stored as the Ignore field's "auto value" when a preset fills the field: never equal to
# the field, so a loaded list is treated as edited and never replaced automatically.
IGNORE_EDITED = ["\u0000edited"]

# Chips offered in the Include / Ignore pickers' lists (any other pattern can be typed:
# type it and press Enter). Every value they hold is added to the list too.
INCLUDE_SUGGESTIONS = ("src/", "docs/", "tests/", "*.py", "*.js", "*.ts", "*.html", "*.css",
                       "*.java", "*.cs", "*.cpp", "*.hpp", "*.go", "*.lean", "*.tex", "*.md",
                       "*.txt", "*.json")
IGNORE_SUGGESTIONS = tuple(dict.fromkeys(
    COMMON_IGNORES + tuple(e for v in LANGUAGE_IGNORES.values() for e in v)))

# Results of deleting one remote chat (delete_remote_chats).
CHAT_DELETED, CHAT_ERROR = "deleted", "error"

# Claude run modes (the switch is shown only when Claude is selected).
NORMAL_MODE, PROJECT_MODE = "Normal", "Project"
MODES = [NORMAL_MODE, PROJECT_MODE]

# Seconds the server waits before swapping the form fields after a mode switch, so the
# swap lands while the card is edge-on (half of the 0.7 s flip in FLIP_JS / APP_CSS).
FLIP_SWAP_DELAY = 0.3

# Seconds "Load preset" waits, after switching the form to the Claude project card for a
# project-mode preset, before it fills the fields in: the whole 0.7 s flip, so the
# preset's values appear on the card's project face.
PRESET_INJECT_DELAY = 0.7

# Height (rows) of the multi-line Task and Agent prompt boxes. A Gradio textbox of one
# row submits on Enter; with two or more rows Enter starts a new line, as expected.
TASK_LINES = 3
PROMPT_LINES = 3

INPUT_HINT = ("**Input root folder** (required; created empty if it does not exist): the project. Include / Ignore patterns are "
              "matched inside it, its file tree is sent with the prompt, and the agent is "
              "picked from the file types they leave visible (an empty folder: its structure is "
              "sent as nothing and the LLM first lists the files it will create; their types pick "
              "the agent). **Output folder** (empty = the root): every file is "
              "created or changed here. Same as the root = edited in place; otherwise the root's "
              "files (minus Ignore) are copied in first, never overwriting what is already "
              "there. Every version of a changed file is kept in the run's file history: "
              "`python -m local.file_history log/<time> list` / `restore <file> <version>`.")

IGNORE_HINT = ("\n\n**Include** (blue chips) and **Ignore** (red chips) take gitignore-style "
               "patterns: type one and press Enter, × removes it. A name or glob (`src/`, "
               "`*.py`, `.venv`) matches at any depth; a path with `/` (`data/raw`, "
               "`docs/*.md`) is relative to the root folder. **Include** (empty = "
               "everything): the LLM only sees matching files - file tree, pasted files, "
               "extra-file requests; all files are still built and tested. **Ignore**: files "
               "and folders the run leaves alone - never copied, shown, sent, checkpointed or "
               "synced; it wins over Include. Its defaults follow the languages found in the "
               "root (refreshed when you leave the root field, unless you edited the list; ↺ "
               "restores them). ▾ / ▸ collapses the whole input group to one summary line.")

DOCKER_HINT = ("\n\n**Run in Docker**: every build, program and test runs in a container "
               "built from the project's `docker/` folder (language version and packages, "
               "written by the LLM; rebuilt only when it changes). The web agent's browser "
               "runs in the Playwright image. Needs a working `docker` for your user.")

PROJECT_HINT = ("**Project mode** - *Project name* is the claude.ai project. On Run the bot "
                "looks for a project with exactly that name and opens it (or creates it when "
                "there is none), uploads the *Files to sync* to its project files (new or "
                "changed files only), then starts a **new chat inside the project** with the "
                "task. Files to sync: one pattern per line or comma-separated, relative to the "
                "output folder - `src/`, `*.py`, `docs/*.md`, `!tests/`, `re:<regex>`. Empty = "
                "sync nothing. **Leave the task empty to only sync** the files (the button "
                "becomes *Sync files*; no chat is started).\n\n")


# ===========================================================================
# Interface language (English / 中文)
# ===========================================================================

LANG_CHOICES = [("English", "en"), ("中文", "zh")]    # (shown, code) for the language picker
DEFAULT_LANG = "en"
SETTINGS_FILE = Path(__file__).resolve().parent / "settings.json"   # remembers the language

INPUT_HINT_ZH = ("**输入根文件夹**（必填；不存在时会新建一个空文件夹）：项目本身。包含/忽略模式在其中匹配，其文件树随提示发送，智能体根据"
                 "包含/忽略后可见的文件类型选择（空文件夹时结构显示为空，LLM 先列出要创建的文件，并按这些文件的类型选择智能体）。**输出文件夹**"
                 "（留空 = 根文件夹）：所有文件都在这里创建或修改。与根相同即原地修改；否则先把根中的文件"
                 "（去掉忽略项）复制进来，绝不覆盖已有内容。每个被修改文件的所有版本都保存在本次运行的"
                 "文件历史中：`python -m local.file_history log/<time> list` / "
                 "`restore <file> <version>`。")

IGNORE_HINT_ZH = ("\n\n**包含**（蓝色标签）和**忽略**（红色标签）使用 gitignore 风格的模式：输入一个后按 "
                  "Enter，点 × 删除。名称或通配符（`src/`、`*.py`、`.venv`）在任意深度匹配；含 `/` 的路径"
                  "（`data/raw`、`docs/*.md`）相对于根文件夹。**包含**（留空 = 全部）：LLM 只看到匹配的"
                  "文件 - 文件树、粘贴的文件、额外文件请求；所有文件仍会被构建和测试。**忽略**：运行时"
                  "不处理的文件和文件夹 - 不复制、不显示、不发送、不做检查点、不同步；它优先于包含。其默认"
                  "列表按根文件夹中发现的语言生成（离开根文件夹输入框时刷新，除非你已修改；↺ 可恢复"
                  "默认）。▾ / ▸ 可把整个输入组折叠成一行摘要。")

DOCKER_HINT_ZH = ("\n\n**在 Docker 中运行**：所有构建、程序和测试都在一个由项目 `docker/` 文件夹"
                  "（语言版本和软件包，由 LLM 编写；只在其变化时重新构建）构建的容器中运行。Web 智能体"
                  "的浏览器在 Playwright 镜像中运行。需要当前用户可以使用 `docker`。")

PROJECT_HINT_ZH = ("**项目模式** - *项目名称* 即 claude.ai 项目。点击运行时，机器人会查找同名项目并"
                   "打开（没有则新建），把 *同步到项目的文件* 上传到项目文件中（只传新增或修改过的"
                   "文件），然后在**项目内新建对话**执行任务。同步文件：每行一个模式或用逗号分隔，"
                   "相对于输出文件夹 - `src/`、`*.py`、`docs/*.md`、`!tests/`、`re:<regex>`。"
                   "留空 = 不同步。**任务留空则只同步文件**（按钮变为 *同步文件*，不会开始对话）。\n\n")

# key -> {language code -> text}; {name} placeholders are filled by t().
I18N: dict[str, dict[str, str]] = {
    # left bar / top bar
    "app_title": {"en": "## Agent Console", "zh": "## 智能体控制台"},
    "new_run": {"en": "＋ New run", "zh": "＋ 新建运行"},
    "records_label": {"en": "🤖 AI records", "zh": "🤖 AI 记录"},
    "show_log": {"en": "📜 Show log", "zh": "📜 查看日志"},
    "tutorial": {"en": "📖 Tutorial", "zh": "📖 教程"},
    "lang_label": {"en": "Language", "zh": "语言"},
    # run form
    "head_normal": {"en": "## New run", "zh": "## 新建运行"},
    "head_project": {"en": "## New run · Claude project", "zh": "## 新建运行 · Claude 项目"},
    "save_preset": {"en": "💾 Save preset", "zh": "💾 保存预设"},
    "load_preset": {"en": "📂 Load preset", "zh": "📂 加载预设"},
    "preset_name": {"en": "Preset name", "zh": "预设名称"},
    "preset_name_ph": {"en": "e.g. my_project python", "zh": "例如 my_project python"},
    "preset_group": {"en": "Group", "zh": "分组"},
    "preset_group_info": {"en": "pick a group or type a new one · default: misc",
                          "zh": "选择分组或输入新分组 · 默认：misc"},
    "save": {"en": "Save", "zh": "保存"},
    "cancel": {"en": "Cancel", "zh": "取消"},
    "llm": {"en": "LLM", "zh": "模型"},
    "mode": {"en": "Claude mode", "zh": "Claude 模式"},
    "mode_normal": {"en": "Normal", "zh": "普通"},
    "mode_project": {"en": "Project", "zh": "项目"},
    "task": {"en": "Task", "zh": "任务"},
    "task_ph": {"en": "What should the agent create or change?",
                "zh": "希望智能体创建或修改什么？"},
    "root": {"en": "Input root folder (required)", "zh": "输入根文件夹（必填）"},
    "root_ph": {"en": "the project folder (created empty if missing); Include / Ignore are matched inside it",
                "zh": "项目文件夹（不存在则新建空文件夹）；包含/忽略在其中匹配"},
    "inputs_summary": {"en": "**Input** · 📁 `{root}` · {inc} include · {ign} ignore",
                       "zh": "**输入** · 📁 `{root}` · 包含 {inc} 项 · 忽略 {ign} 项"},
    "inputs_none": {"en": "(no root folder yet)", "zh": "（尚未选择根文件夹）"},
    "include": {"en": "↳ Include (only these, gitignore style)",
                "zh": "↳ 包含（只看这些，gitignore 风格）"},
    "include_ph": {"en": "type a pattern and press Enter, e.g. src/, *.py · empty = everything",
                   "zh": "输入模式后按 Enter，例如 src/、*.py · 留空 = 全部"},
    "ignore": {"en": "↳ Ignore (files / folders inside the root folder)",
               "zh": "↳ 忽略（根文件夹中的文件/文件夹）"},
    "ignore_ph": {"en": "type a pattern and press Enter, e.g. .venv, *.log, data/raw/ · "
                        "empty = ignore nothing",
                  "zh": "输入模式后按 Enter，例如 .venv、*.log、data/raw/ · 留空 = 不忽略"},
    "output": {"en": "Output folder (optional)", "zh": "输出文件夹（可选）"},
    "output_ph": {"en": "empty = the input root folder (edited in place); else the root is "
                        "copied in first (never overwriting)",
                  "zh": "留空 = 输入根文件夹（原地修改）；否则先复制根文件夹（不覆盖）"},
    "title": {"en": "Title (optional)", "zh": "标题（可选）"},
    "title_ph": {"en": "chat title, default: output folder name",
                 "zh": "对话标题，默认：输出文件夹名"},
    "project_name": {"en": "Project name (required)", "zh": "项目名称（必填）"},
    "project_name_ph": {"en": "claude.ai project: opened if it exists, else created",
                        "zh": "claude.ai 项目：存在则打开，否则新建"},
    "sync": {"en": "Files to sync to the project", "zh": "同步到项目的文件"},
    "sync_ph": {"en": "one pattern per line or comma-separated, relative to the output "
                      "folder\ne.g. src/\n*.md\n!tests/",
                "zh": "每行一个模式或用逗号分隔，相对于输出文件夹\n例如 src/\n*.md\n!tests/"},
    "prompt": {"en": "Agent prompt (every language)", "zh": "智能体提示词（所有语言）"},
    "reset_prompt": {"en": "Reset prompt to preset", "zh": "恢复默认提示词"},
    "login": {"en": "Login to LLM", "zh": "登录 LLM"},
    "login_forced": {"en": "Login to LLM (required for {llm})",
                     "zh": "登录 LLM（{llm} 必须登录）"},
    "headless": {"en": "Headless", "zh": "无头模式"},
    "delete_chat": {"en": "Delete chat when finished", "zh": "完成后删除对话"},
    "docker": {"en": "Run in Docker", "zh": "在 Docker 中运行"},
    "rounds": {"en": "Max rounds", "zh": "最大轮数"},
    "retries": {"en": "Retries", "zh": "重试次数"},
    "run": {"en": "Run", "zh": "运行"},
    "sync_btn": {"en": "🔄 Sync files", "zh": "🔄 同步文件"},
    "stop": {"en": "Stop", "zh": "停止"},
    "quit": {"en": "⏻ Quit", "zh": "⏻ 退出"},
    "quit_ask": {"en": "**Quit Agent Console?** This stops any run in progress, closes the "
                       "bots' Chrome windows and shuts the app down.",
                 "zh": "**退出智能体控制台？** 这会停止正在进行的运行、关闭机器人的 Chrome 窗口并关闭应用。"},
    "quit_yes": {"en": "⏻ Yes, quit", "zh": "⏻ 确认退出"},
    "idle": {"en": "Idle", "zh": "空闲"},
    "log": {"en": "Log", "zh": "日志"},
    # history / chat pages
    "hist_heading": {"en": "## {llm} history", "zh": "## {llm} 历史记录"},
    "hist_sub": {"en": "{chats} conversation(s) and {syncs} project sync(s) - click a title to "
                       "open it, click the ☐ cell to tick it for deletion, or use Select all.",
                 "zh": "{chats} 个对话，{syncs} 次项目同步 - 点击标题打开，点击 ☐ 单元格勾选以"
                       "删除，或使用全选。"},
    "hist_empty": {"en": "No saved {llm} conversations yet - start one from **New run**.",
                   "zh": "还没有保存的 {llm} 对话 - 从**新建运行**开始。"},
    "select_all": {"en": "☑ Select all", "zh": "☑ 全选"},
    "unselect_all": {"en": "☐ Unselect all", "zh": "☐ 取消全选"},
    "delete_sel": {"en": "🗑 Delete selected ({n})", "zh": "🗑 删除所选（{n}）"},
    "confirm_delete": {"en": "Confirm delete", "zh": "确认删除"},
    "force": {"en": "Delete the log even if the remote chat can't be deleted",
              "zh": "即使无法删除远程对话也删除日志"},
    "refresh": {"en": "Refresh", "zh": "刷新"},
    "back": {"en": "← Back", "zh": "← 返回"},
    "conversation": {"en": "Conversation", "zh": "对话"},
    "rounds_n": {"en": "{n} round(s)", "zh": "{n} 轮"},
    "tick_first": {"en": "Tick one or more rows first (click the ☐ cell or Select all).",
                   "zh": "请先勾选一行或多行（点击 ☐ 单元格或全选）。"},
    "ask_delete": {"en": "Delete **{n}** item(s)? Conversations also have their {llm} chat "
                         "deleted; the {syncs} project-sync log(s) are only removed locally. "
                         "The log folders are removed and this cannot be undone.\n\n{titles}",
                   "zh": "删除 **{n}** 项？对话会同时删除其 {llm} 远程对话；{syncs} 个项目同步"
                         "日志只在本地删除。日志文件夹将被删除，且无法撤销。\n\n{titles}"},
    # run-log history page (📜 Show log)
    "logs_heading": {"en": "## Run logs", "zh": "## 运行日志"},
    "logs_sub": {"en": "{n} run(s), newest first - click a row to read its console output. "
                       "Saved in `{dir}`.",
                 "zh": "{n} 次运行，最新在前 - 点击一行查看其控制台输出。保存在 `{dir}`。"},
    "logs_empty": {"en": "No run logs yet - the console output of every run started from "
                         "**New run** is saved here.",
                   "zh": "还没有运行日志 - 从**新建运行**启动的每次运行的控制台输出都会保存在这里。"},
    "log_view_none": {"en": "Click a run above to read its log.",
                      "zh": "点击上方的一次运行查看其日志。"},
    "log_view_head": {"en": "### {task}\n{started} · {llm} · {result}\n\n`{path}`",
                      "zh": "### {task}\n{started} · {llm} · {result}\n\n`{path}`"},
    "log_running": {"en": "⏳ running…", "zh": "⏳ 运行中…"},
    "log_interrupted": {"en": "⏹️ interrupted (the app closed during the run)",
                        "zh": "⏹️ 已中断（运行期间应用已关闭）"},
    "log_detached": {"en": "The page stopped following the run; anything it printed "
                           "afterwards is not in this log.",
                     "zh": "页面已停止跟踪该运行；之后的输出不在此日志中。"},
    "log_sync_task": {"en": "🔄 sync to {project}", "zh": "🔄 同步到 {project}"},
    "log_delete": {"en": "🗑 Delete this log", "zh": "🗑 删除此日志"},
    "log_delete_ask": {"en": "Delete the log of **{title}** ({started})? This cannot be undone.",
                       "zh": "删除 **{title}**（{started}）的日志？此操作无法撤销。"},
    "log_deleted": {"en": "🗑 Deleted the log of **{title}**.",
                    "zh": "🗑 已删除 **{title}** 的日志。"},
    "log_delete_err": {"en": "⚠️ Could not delete every file of the log of **{title}**.",
                       "zh": "⚠️ 无法删除 **{title}** 日志的全部文件。"},
    "log_pick_first": {"en": "⚠️ Open a log first (click its row).",
                       "zh": "⚠️ 请先打开一个日志（点击其所在行）。"},
    "log_running_nodelete": {"en": "⚠️ This run is still going - stop it before deleting "
                                   "its log.",
                             "zh": "⚠️ 该运行仍在进行 - 请先停止再删除其日志。"},
    "log_missing": {"en": "(the log file can no longer be read)",
                    "zh": "（日志文件已无法读取）"},
    "log_cut": {"en": "[… the first {n} characters are not shown …]",
                "zh": "[… 前 {n} 个字符未显示 …]"},
    # presets
    "load_preset_head": {"en": "### Load preset", "zh": "### 加载预设"},
    "preset_list": {"en": "Saved presets by group - click a group to open or close it, pick a "
                          "preset to fill in the New run form.",
                    "zh": "按分组列出的预设 - 点击分组展开或收起，选择一个预设填入新建运行表单。"},
    "preset_group_head": {"en": "📁 {group} ({n})", "zh": "📁 {group}（{n}）"},
    "close": {"en": "Close", "zh": "关闭"},
    "no_presets": {"en": "No presets saved yet - fill in the form and press **💾 Save preset**.",
                   "zh": "还没有保存的预设 - 填写表单后点击 **💾 保存预设**。"},
    "preset_gone": {"en": "⚠️ Preset **{name}** no longer exists.",
                    "zh": "⚠️ 预设 **{name}** 已不存在。"},
    "preset_loaded": {"en": "📂 Loaded preset **{name}**.", "zh": "📂 已加载预设 **{name}**。"},
    "preset_need_name": {"en": "⚠️ Enter a preset name.", "zh": "⚠️ 请输入预设名称。"},
    "preset_save_err": {"en": "⚠️ Could not save the preset: {exc}", "zh": "⚠️ 无法保存预设：{exc}"},
    "preset_saved": {"en": "💾 Saved preset **{name}** in group **{group}**.",
                     "zh": "💾 已保存预设 **{name}**（分组 **{group}**）。"},
    "preset_updated": {"en": "💾 Updated preset **{name}** in group **{group}**.",
                       "zh": "💾 已更新预设 **{name}**（分组 **{group}**）。"},
    "preset_del_label": {"en": "Delete presets (pick one or more)", "zh": "删除预设（可多选）"},
    "preset_del_btn": {"en": "🗑 Delete", "zh": "🗑 删除"},
    "preset_del_pick_first": {"en": "⚠️ Pick the preset(s) to delete first.",
                              "zh": "⚠️ 请先选择要删除的预设。"},
    "preset_deleted": {"en": "🗑 Deleted {n} preset(s): {names}.",
                       "zh": "🗑 已删除 {n} 个预设：{names}。"},
    "preset_del_err": {"en": "⚠️ Could not delete the preset(s): {exc}",
                       "zh": "⚠️ 无法删除预设：{exc}"},
    "preset_del_ask": {"en": "Delete **{n}** preset(s): {names}? This cannot be undone.",
                       "zh": "删除 **{n}** 个预设：{names}？此操作无法撤销。"},
    # run status
    "running": {"en": "⏳ Running with {where}…", "zh": "⏳ 正在运行：{where}…"},
    "where_project": {"en": ", project **{project}**, {n} sync pattern(s)",
                      "zh": "，项目 **{project}**，{n} 个同步模式"},
    "where_docker": {"en": ", in Docker", "zh": "，在 Docker 中"},
    "agent_auto": {"en": "agent chosen by the LLM", "zh": "由 LLM 选择智能体"},
    "syncing": {"en": "⏳ Syncing {n} pattern(s) to project **{project}**…",
                "zh": "⏳ 正在同步 {n} 个模式到项目 **{project}**…"},
    "already_running": {"en": "⚠️ A run is already in progress.", "zh": "⚠️ 已有任务在运行。"},
    "nothing_running": {"en": "Nothing is running.", "zh": "没有正在运行的任务。"},
    "stopping": {"en": "Stopping…", "zh": "正在停止…"},
    "done_success": {"en": "Finished: success.", "zh": "完成：成功。"},
    "done_unresolved": {"en": "Finished: not resolved (see the log).",
                        "zh": "完成：未解决（见日志）。"},
    "synced": {"en": "Synced to project '{project}': {counts}.",
               "zh": "已同步到项目“{project}”：{counts}。"},
    "nothing_matched": {"en": "nothing matched", "zh": "没有匹配的文件"},
    "count_updated": {"en": "{n} updated", "zh": "{n} 个已更新"},
    "count_unchanged": {"en": "{n} unchanged", "zh": "{n} 个未变"},
    "count_missing": {"en": "{n} missing", "zh": "{n} 个缺失"},
    "count_unsupported": {"en": "{n} unsupported", "zh": "{n} 个不支持"},
    "stopped": {"en": "Stopped.", "zh": "已停止。"},
    "browser_gone": {"en": "Stopped: {reason}.", "zh": "已停止：{reason}。"},
    "stop_forcing": {"en": "Stopping now - closing the run's browser…",
                     "zh": "正在强制停止 - 关闭本次运行的浏览器…"},
    "stopped_forced": {"en": "Stopped (forced: the run did not react to Stop in time; it is "
                             "left to finish in the background).",
                       "zh": "已停止（强制：运行未及时响应停止，将在后台自行结束）。"},
    "failed": {"en": "Failed: {exc}", "zh": "失败：{exc}"},
    # form validation (build_cfg)
    "err_project_name": {"en": "Enter the Claude project name (project mode).",
                         "zh": "请输入 Claude 项目名称（项目模式）。"},
    "err_nothing": {"en": "Nothing to do: describe the task, or list the files to sync "
                          "(project mode with an empty task only syncs files).",
                    "zh": "无事可做：请填写任务，或列出要同步的文件（项目模式下任务留空则只同步"
                          "文件）。"},
    "err_task": {"en": "Describe the task.", "zh": "请填写任务。"},
    "err_root_required": {"en": "Choose the input root folder (it is required).",
                          "zh": "请选择输入根文件夹（必填）。"},
    "err_root_file": {"en": "The input root folder is a file, not a folder: {path}",
                      "zh": "输入根文件夹是一个文件，不是文件夹：{path}"},
    "err_root_create": {"en": "Could not create the input root folder {path}: {exc}",
                        "zh": "无法创建输入根文件夹 {path}：{exc}"},
    "err_output_inside": {"en": "The output folder must not be inside the input root folder "
                                "(it may be the root itself, to edit in place).",
                          "zh": "输出文件夹不能位于输入根文件夹内（但可以就是根文件夹本身，即原地修改）。"},
    "err_output_file": {"en": "The output folder is a file: {path}",
                        "zh": "输出文件夹是一个文件：{path}"},
}


def t(lang: str | None, key: str, **kw) -> str:
    """
    Inputs: lang (str | None) - "en" or "zh" (anything else = DEFAULT_LANG); key (str) - an
    I18N key; kw - values for the text's {placeholders}.
    Output: str - the text in that language (English when it has no translation; the key
    itself for an unknown key).
    """
    texts = I18N.get(key)
    if texts is None:
        return key
    text = texts.get(lang or DEFAULT_LANG) or texts[DEFAULT_LANG]
    return text.format(**kw) if kw else text


def load_lang() -> str:
    """
    Inputs: none.
    Output: str - the language saved in gui/settings.json, or DEFAULT_LANG when there is
    none (or it is unreadable / not offered).
    """
    try:
        lang = json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get("lang")
    except (OSError, json.JSONDecodeError, AttributeError):
        return DEFAULT_LANG
    return lang if lang in {code for _, code in LANG_CHOICES} else DEFAULT_LANG


def save_lang(lang: str) -> None:
    """
    Inputs: lang (str) - language code picked in the GUI.
    Output: None. Stores it in gui/settings.json (keeping other keys) so the next start
    uses it; write errors are printed, never raised.
    """
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    data["lang"] = lang
    try:
        SETTINGS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        print(f"[GUI] Could not save the language setting: {exc}")


def mode_choices(lang: str) -> list[tuple[str, str]]:
    """
    Inputs: lang (str). Output: list[(label, value)] - the Normal / Project switch choices
    with translated labels (the values stay NORMAL_MODE / PROJECT_MODE).
    """
    return [(t(lang, "mode_normal"), NORMAL_MODE), (t(lang, "mode_project"), PROJECT_MODE)]


# ===========================================================================
# "Login to LLM": the box and the LLMs that need it
# ===========================================================================

def needs_login(llm: str | None) -> bool:
    """
    Inputs: llm (str | None) - an LLM name from LLMS.
    Output: bool - True when that LLM only works signed in (LOGIN_REQUIRED): its "Login to
    LLM" box is forced on.
    """
    return llm in LOGIN_REQUIRED


def login_update(llm: str | None, lang: str = DEFAULT_LANG) -> dict:
    """
    Inputs: llm (str | None) - the selected LLM; lang (str) - interface language.
    Output: gr.update for the "Login to LLM" box: ticked, locked and labelled "(required
    for <LLM>)" for a LOGIN_REQUIRED LLM; otherwise clickable with the plain label (its
    tick is left as it is).
    """
    if needs_login(llm):
        return gr.update(value=True, interactive=False, label=t(lang, "login_forced", llm=llm))
    return gr.update(interactive=True, label=t(lang, "login"))

# The run in progress: its worker thread, event loop, task and bot; when Stop was
# pressed (time.monotonic()); the thread given up on by a forced stop; and the id of
# its run log (log/gui_runs/<id>.*).
JOB: dict = {"thread": None, "loop": None, "task": None, "bot": None,
             "stop_requested": None, "abandoned": None, "run_log": None}

BROWSER_POLL_SEC = 1.0    # how often a run checks that its browser window is still there
BOT_STOP_TIMEOUT = 15     # seconds bot.stop() may take (a dead browser can hang it)
STOP_FORCE_AFTER = 15     # seconds after Stop before a run that ignores it is abandoned


# ===========================================================================
# Look and feel: mode switch + horizontal flip of the run card
# ===========================================================================

APP_CSS = """
#console-css { display: none !important; }

/* ---- Include / Ignore lists: sub-rows of the input root, shown as chips with a × ---- */
#include-row, #ignore-row { padding-left: 28px !important; margin-top: -6px; }
#inputs-summary { align-self: center; padding: 4px 8px; opacity: .85; }
#include-chips .token {
  background: #2563eb !important; border-color: #2563eb !important; color: #fff !important;
  border-radius: 999px !important;
}
#ignore-chips .token {
  background: #dc2626 !important; border-color: #dc2626 !important; color: #fff !important;
  border-radius: 999px !important;
}
#include-chips .token *, #ignore-chips .token * { color: #fff !important; fill: #fff !important; }
#include-chips .token-remove, #ignore-chips .token-remove { margin-left: 4px; opacity: .85; }
#include-chips .token-remove:hover, #ignore-chips .token-remove:hover { opacity: 1; }

/* ---- Normal / Project pill switch ---- */
#mode-switch { flex-grow: 0 !important; min-width: 230px !important; }
#mode-switch .wrap {
  display: inline-flex !important; flex-wrap: nowrap !important; gap: 0 !important;
  padding: 3px !important; border-radius: 999px !important;
  background: var(--background-fill-secondary) !important;
  border: 1px solid var(--border-color-primary) !important;
}
#mode-switch label {
  margin: 0 !important; padding: 6px 18px !important; border: none !important;
  border-radius: 999px !important; background: transparent !important;
  box-shadow: none !important; cursor: pointer; font-weight: 600;
  color: var(--body-text-color-subdued) !important;
  transition: background .35s ease, color .35s ease, box-shadow .35s ease, transform .2s ease;
}
#mode-switch label:hover { transform: translateY(-1px); }
#mode-switch label input { position: absolute; opacity: 0; width: 0; height: 0; pointer-events: none; }
#mode-switch label:first-child:has(input:checked) {
  background: var(--neutral-700) !important; color: #fff !important;
  box-shadow: 0 2px 8px rgba(0,0,0,.25) !important;
}
#mode-switch label:last-child:has(input:checked) {
  background: linear-gradient(135deg, #e8906f, #c96442) !important; color: #fff !important;
  box-shadow: 0 3px 12px rgba(201,100,66,.5) !important;
}

/* ---- the run card that flips ---- */
#run-card {
  position: relative; padding: 12px; border-radius: 16px;
  transform-origin: 50% 50%; will-change: transform;
  transition: box-shadow .5s ease, background .5s ease;
}
#run-card.is-project {
  background: linear-gradient(135deg, rgba(217,119,87,.10), rgba(217,119,87,0) 55%);
  box-shadow: 0 0 0 1.5px rgba(217,119,87,.85), 0 14px 36px -14px rgba(201,100,66,.6);
}
#run-card.is-project::before {
  content: "CLAUDE PROJECT"; position: absolute; top: 10px; right: 14px; z-index: 2;
  padding: 3px 10px; border-radius: 999px; font: 700 10px/1.4 system-ui, sans-serif;
  letter-spacing: .14em; color: #fff; pointer-events: none;
  background: linear-gradient(135deg, #e8906f, #c96442);
  box-shadow: 0 2px 8px rgba(201,100,66,.45);
}
#run-card::after {
  content: ""; position: absolute; inset: 0; border-radius: inherit; pointer-events: none;
  opacity: 0; background-size: 260% 100%;
  background-image: linear-gradient(105deg, transparent 38%, rgba(255,255,255,.38) 50%, transparent 62%);
}
#run-card.flip-anim { animation: run-card-flip .7s both; }
#run-card.flip-anim::after { animation: run-card-shine .7s ease-out both; }

@keyframes run-card-flip {
  0%    { transform: perspective(1600px) rotateY(0deg) scale(1);
          animation-timing-function: cubic-bezier(.55,0,.9,.45); }
  49.9% { transform: perspective(1600px) rotateY(calc(var(--flip-dir, 1) * 90deg)) scale(.96);
          opacity: .5; }
  50%   { transform: perspective(1600px) rotateY(calc(var(--flip-dir, 1) * -90deg)) scale(.96);
          opacity: .5; animation-timing-function: cubic-bezier(.2,1.3,.4,1); }
  100%  { transform: perspective(1600px) rotateY(0deg) scale(1); opacity: 1; }
}
@keyframes run-card-shine {
  0%   { opacity: 0; background-position: 110% 0; }
  45%  { opacity: 1; }
  100% { opacity: 0; background-position: -30% 0; }
}
@media (prefers-reduced-motion: reduce) {
  #run-card.flip-anim, #run-card.flip-anim::after { animation: none; }
}
"""

# Runs in the browser on every mode change (before the server update). Flips the run card
# around its vertical axis - towards the right into project mode, back to the left into
# normal mode - and swaps the card's project styling when it is edge-on. Returns the
# inputs unchanged so the Python handler receives them.
FLIP_JS = """
(mode, lang) => {
  const card = document.getElementById('run-card');
  if (card) {
    const toProject = mode === 'Project';
    if (card.classList.contains('is-project') !== toProject) {
      card.classList.remove('flip-anim');
      void card.offsetWidth;                       // restart the animation
      card.style.setProperty('--flip-dir', toProject ? '1' : '-1');
      card.classList.add('flip-anim');
      clearTimeout(card.__flipTimer);
      card.__flipTimer = setTimeout(() => card.classList.toggle('is-project', toProject), 350);
      card.addEventListener('animationend', () => card.classList.remove('flip-anim'), {once: true});
    }
  }
  return [mode, lang];
}
"""


# Language picker: a compact dropdown pinned to the right of the top bar. The left bar's
# collapsible "AI records" section and the "Show log" / "Tutorial" buttons under it.
LANG_CSS = """
#top-bar { align-items: center; margin-bottom: -6px; }
#lang-pick { max-width: 170px !important; margin-left: auto; }
#quit-btn { margin-top: 18px; }
#records-acc { margin-top: 6px; }
#records-acc button.lg, #records-acc button.md, #records-acc button.sm { width: 100%; }
#logs-btn, #tutorial-btn { margin-top: 4px; }
"""


# ===========================================================================
# Data helpers
# ===========================================================================

def fmt_time(raw: str) -> str:
    """
    Inputs: raw (str) - session folder name, "%Y%m%d_%H%M%S".
    Output: str - "YYYY-MM-DD HH:MM:SS", or raw unchanged if it does not parse.
    """
    try:
        return datetime.strptime(raw, "%Y%m%d_%H%M%S").strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return str(raw)


def sync_title(meta: dict) -> str:
    """
    Inputs: meta (dict) - meta.json of a project-sync run.
    Output: str - table title, e.g. "Project sync (dry run): 3 updated, 12 unchanged".
    """
    result = meta.get("sync_result") or {}
    counts = ", ".join(f"{len(result[k])} {k}" for k in ("updated", "unchanged", "missing")
                       if result.get(k))
    head = "Project sync" + (" (dry run)" if meta.get("dry_run") else "")
    return f"{head}: {counts}" if counts else head


def load_sessions(bot_class: str) -> list[dict]:
    """
    Inputs: bot_class (str) - "ChatGPTSession", "ClaudeSession", "GeminiSession" or
    "DeepSeekSession" (the "bot" field of meta.json).
    Output: list[dict] - newest first, each {"title", "time", "rounds", "dir", "history",
    "url", "kind", "status"} (paths as str). kind is "chat" for a log/<session>/ with a
    history.json, "sync" for a project-sync run (meta.json "pipeline" == "sync"; it may
    have no history.json). log/<chat title>/meta.json files holding only a conversation
    id are skipped (they name no bot).
    """
    sessions = []
    if not LOG_ROOT.is_dir():
        return sessions

    for meta_path in LOG_ROOT.glob("*/meta.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(meta, dict) or meta.get("bot") != bot_class:
            continue
        history = meta_path.with_name("history.json")
        is_sync = meta.get("pipeline") == "sync"
        if not history.is_file() and not is_sync:
            continue

        started = str(meta.get("chat_start_time") or meta_path.parent.name)
        sessions.append({
            "title": meta.get("chat_title") or (sync_title(meta) if is_sync else started),
            "time": started,
            "rounds": meta.get("round_idx", meta.get("rounds", 0)),   # older logs: "rounds"
            "dir": str(meta_path.parent),
            "history": str(history),
            "url": meta.get("url"),
            "kind": "sync" if is_sync else "chat",
            "status": meta.get("status", ""),
        })

    sessions.sort(key=lambda s: s["time"], reverse=True)
    return sessions


def sync_summary(session: dict) -> str:
    """
    Inputs: session (dict) - a load_sessions() entry of kind "sync".
    Output: str - markdown summary of its meta.json: status, project, every non-empty
    result list (updated, unchanged, missing, ...) and the error, if any.
    """
    try:
        meta = json.loads((Path(session["dir"]) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "**Project sync** - its meta.json can no longer be read."

    result = meta.get("sync_result") or {}
    lines = [f"**Project sync** - {meta.get('status', '?')}"
             + (" (dry run, nothing was uploaded)" if meta.get("dry_run") else ""),
             f"Project: {meta.get('project_url') or meta.get('url') or '(the page that was open)'}",
             ""]
    for key in ("updated", "unchanged", "missing", "unsupported", "upload_failed",
                "skipped", "deleted", "delete_failed"):
        items = result.get(key)
        if items:
            lines.append(f"- **{key}** ({len(items)}): " + ", ".join(f"`{x}`" for x in items))
    if meta.get("error"):
        lines += ["", "**Error:**", "```", str(meta["error"]), "```"]
    return "\n".join(lines)


def load_history(path: str) -> list[dict]:
    """
    Inputs: path (str) - a history.json file.
    Output: list[dict] - the {"round", "ask", "answer"} entries ([] if unreadable).
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [m for m in data if isinstance(m, dict)] if isinstance(data, list) else []


# ===========================================================================
# Run logs (log/gui_runs/): the console output of every run started from the GUI
# ===========================================================================

# Result icon of a finished run (run_ui) -> the status stored in its run log.
ICON_STATUS = {"✅": "success", "⚠️": "unresolved", "⏹️": "stopped", "❌": "failed"}


def new_run_log_id() -> str:
    """
    Inputs: none.
    Output: str - an unused run-log id: the current time "%Y%m%d_%H%M%S", plus "_2",
    "_3", ... when a log with that id already exists.
    """
    base = datetime.now().strftime("%Y%m%d_%H%M%S")
    stamp, n = base, 1
    while (RUN_LOG_DIR / f"{stamp}.json").exists() or (RUN_LOG_DIR / f"{stamp}.log").exists():
        n += 1
        stamp = f"{base}_{n}"
    return stamp


class RunLog:
    """
    One GUI run's saved console output: log/gui_runs/<id>.log (the text, appended while
    the run goes, so it survives a crash) and log/gui_runs/<id>.json (what was run and
    how it ended). Write errors are printed once and then ignored: a log that cannot be
    written never stops a run.
    """

    def __init__(self, cfg: dict):
        """
        Inputs: cfg (dict) - the run's validated form values (build_cfg).
        Output: None. Creates both files, the .json with status "running".
        """
        self.id = new_run_log_id()
        self.log_path = RUN_LOG_DIR / f"{self.id}.log"
        self.meta_path = RUN_LOG_DIR / f"{self.id}.json"
        self.started = time.time()
        self.ok = True
        self.meta = {
            "id": self.id,
            "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "started_ts": self.started,
            "finished": None,
            "seconds": None,
            "llm": cfg.get("llm", ""),
            "task": cfg.get("task", ""),
            "kind": cfg.get("kind"),
            "root": str(cfg.get("root", "")),
            "output": str(cfg.get("output", "")),
            "project": cfg.get("project"),
            "sync_only": bool(cfg.get("sync_only")),
            "docker": bool(cfg.get("docker")),
            "status": "running",
            "result": "",
            "pid": os.getpid(),
        }
        try:
            RUN_LOG_DIR.mkdir(parents=True, exist_ok=True)
            first = (cfg.get("task") or "").strip().splitlines()
            self.log_path.write_text(
                f"[GUI] {self.meta['started']} · {self.meta['llm']} · "
                f"{first[0] if first else self.meta['project'] or ''}\n", encoding="utf-8")
            self._write_meta()
        except OSError as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        """
        Inputs: exc (Exception) - why the log could not be written.
        Output: None. Prints it to the real console (not into the run's own log) and stops
        writing this log.
        """
        if self.ok:
            print(f"[GUI] Could not write the run log {self.log_path}: {exc}",
                  file=sys.__stderr__)
        self.ok = False

    def _write_meta(self) -> None:
        """
        Inputs: none.
        Output: None. Rewrites <id>.json atomically (temp file + rename). Raises OSError.
        """
        tmp = self.meta_path.with_name(self.meta_path.name + ".tmp")
        tmp.write_text(json.dumps(self.meta, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.meta_path)

    def append(self, text: str) -> None:
        """
        Inputs: text (str) - console output the run just printed.
        Output: None. Appends it to <id>.log.
        """
        if not self.ok or not text:
            return
        try:
            with self.log_path.open("a", encoding="utf-8", errors="replace") as f:
                f.write(text)
        except OSError as exc:
            self._fail(exc)

    def finish(self, status: str, result: str) -> None:
        """
        Inputs: status (str) - "success", "unresolved", "stopped", "failed" or "detached";
        result (str) - the status line the GUI showed, e.g. "✅ Finished: success.".
        Output: None. Appends the result to <id>.log and records it, the end time and the
        duration in <id>.json.
        """
        self.append(f"\n[GUI] {result}\n")
        if not self.ok:
            return
        self.meta.update(status=status, result=result,
                         finished=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                         seconds=round(time.time() - self.started, 1))
        try:
            self._write_meta()
        except OSError as exc:
            self._fail(exc)


def load_run_logs() -> list[dict]:
    """
    Inputs: none.
    Output: list[dict] - every run log in RUN_LOG_DIR, newest first: the <id>.json fields
    plus "meta_path" and "log_path" (str). Unreadable files are skipped.
    """
    logs = []
    if not RUN_LOG_DIR.is_dir():
        return logs
    for meta_path in RUN_LOG_DIR.glob("*.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(meta, dict):
            continue
        logs.append({**meta, "id": str(meta.get("id") or meta_path.stem),
                     "meta_path": str(meta_path),
                     "log_path": str(meta_path.with_suffix(".log"))})
    logs.sort(key=lambda e: e["id"], reverse=True)
    return logs


def find_run_log(logs, log_id) -> dict | None:
    """
    Inputs: logs (list[dict] | None) - load_run_logs() entries; log_id (str | None).
    Output: dict | None - the entry with that id, or None.
    """
    return next((e for e in logs or [] if e.get("id") == log_id), None) if log_id else None


def run_log_state(entry: dict) -> str:
    """
    Inputs: entry (dict) - a load_run_logs() entry.
    Output: str - its status; "running" only while it is the log of this app's current
    run (run_ui closes it with RunLog.finish however the run ends), "interrupted" for a
    log left "running" by an earlier app process (closed or crashed mid-run).
    """
    status = str(entry.get("status") or "?")
    if status == "running" and JOB.get("run_log") != entry.get("id"):
        return "interrupted"
    return status


def fmt_duration(seconds) -> str:
    """
    Inputs: seconds (float | int | None).
    Output: str - e.g. "42s", "3m 05s", "1h 07m"; "" for None.
    """
    if seconds is None:
        return ""
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s" if m else f"{s}s"


def run_log_task(entry: dict, lang: str = DEFAULT_LANG, width: int = 90) -> str:
    """
    Inputs: entry (dict) - a load_run_logs() entry; lang (str); width (int) - most
    characters kept.
    Output: str - the first line of its task (cut to width), or "🔄 sync to <project>"
    for a sync-only run.
    """
    lines = str(entry.get("task") or "").strip().splitlines()
    text = lines[0].strip() if lines else ""
    if not text:
        text = (t(lang, "log_sync_task", project=entry.get("project"))
                if entry.get("project") else "-")
    return text if len(text) <= width else text[:width - 1] + "…"


def run_log_result(entry: dict, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: entry (dict) - a load_run_logs() entry; lang (str).
    Output: str - the result shown for it: "⏳ running…", "⏹️ interrupted …" or the
    status line the run ended with.
    """
    state = run_log_state(entry)
    if state == "running":
        return t(lang, "log_running")
    if state == "interrupted":
        return t(lang, "log_interrupted")
    return str(entry.get("result") or state)


def run_log_rows(logs: list[dict], lang: str = DEFAULT_LANG) -> list[list]:
    """
    Inputs: logs (list[dict]) - load_run_logs() entries; lang (str).
    Output: list[list] - table rows [started, LLM, task, result, duration, id]. The id
    stays at index 5 (open_log reads it there). A running log's duration counts up.
    """
    rows = []
    for e in logs:
        seconds = e.get("seconds")
        if run_log_state(e) == "running" and e.get("started_ts"):
            seconds = time.time() - float(e["started_ts"])
        rows.append([e.get("started", ""), e.get("llm", ""), run_log_task(e, lang),
                     run_log_result(e, lang), fmt_duration(seconds), e["id"]])
    return rows


def read_run_log(entry: dict | None, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: entry (dict | None) - a load_run_logs() entry; lang (str).
    Output: str - its console output (the last RUN_LOG_VIEW_CHARS characters, with a note
    when the start is cut); "" for None, a note when the file cannot be read.
    """
    if not entry:
        return ""
    try:
        text = Path(entry["log_path"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return t(lang, "log_missing")
    if len(text) > RUN_LOG_VIEW_CHARS:
        text = (t(lang, "log_cut", n=len(text) - RUN_LOG_VIEW_CHARS) + "\n"
                + text[-RUN_LOG_VIEW_CHARS:])
    return text


def run_log_head(entry: dict | None, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: entry (dict | None) - the opened run log; lang (str).
    Output: str - markdown heading of the log viewer: task, start time, LLM, result and
    the .log file's path; the "click a run" note when nothing is opened.
    """
    if not entry:
        return t(lang, "log_view_none")
    return t(lang, "log_view_head", task=run_log_task(entry, lang, width=200),
             started=entry.get("started", ""), llm=entry.get("llm", ""),
             result=run_log_result(entry, lang), path=entry["log_path"])


def delete_run_log(entry: dict) -> bool:
    """
    Inputs: entry (dict) - a load_run_logs() entry (not the running one).
    Output: bool - True when both its files are gone. Only files directly inside
    RUN_LOG_DIR are removed.
    """
    root, ok = RUN_LOG_DIR.resolve(), True
    for key in ("meta_path", "log_path"):
        path = Path(entry[key]).resolve()
        if path.parent != root:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            ok = False
    return ok


# ===========================================================================
# Agent prompt (one protocol for every language)
# ===========================================================================

# The all-language prompt with the docker/ folder rule (llm/protocols/docker_protocol.py).
COMBINED_SOURCE = ("llm.protocols.docker_protocol", "COMBINED_AGENT_PROMPT")

# The prompts the GUI used to offer (the per-language ones, and the all-language one
# without the docker/ rule): a preset or field that still holds one of them (unedited)
# is replaced by the current combined prompt.
OLD_PROMPT_SOURCES = (
    ("llm.protocols.protocol_mixin", "COMBINED_AGENT_PROMPT"),
    ("llm.protocols.python_protocol", "PYTHON_AGENT_PROMPT"),
    ("llm.protocols.cpp_protocol", "CPP_AGENT_PROMPT"),
    ("llm.protocols.csharp_protocol", "CSHARP_AGENT_PROMPT"),
    ("llm.protocols.lean_protocol", "LEAN_AGENT_PROMPT"),
    ("llm.protocols.latex_protocol", "LATEX_AGENT_PROMPT"),
    ("llm.protocols.java_protocol", "JAVA_AGENT_PROMPT"),
    ("llm.protocols.js_protocol", "JS_AGENT_PROMPT"),
    ("llm.protocols.web_protocol", "WEB_AGENT_PROMPT"),
    ("llm.protocols.go_protocol", "GO_AGENT_PROMPT"),
    ("llm.protocols.text_doc_protocol", "MARKDOWN_AGENT_PROMPT"),
    ("llm.protocols.text_doc_protocol", "TEXT_AGENT_PROMPT"),
)


def load_prompt(module: str, attr: str) -> str:
    """
    Inputs: module (str) - a protocol module; attr (str) - the prompt's name in it.
    Output: str - the prompt text; "" (with a message) when it cannot be imported.
    """
    try:
        return getattr(importlib.import_module(module), attr, "") or ""
    except Exception as exc:
        print(f"[GUI] Could not load the prompt {module}.{attr}: {exc}")
        return ""


PROMPT_EN = load_prompt(*COMBINED_SOURCE)
PROMPT_ZH = load_prompt(COMBINED_SOURCE[0], COMBINED_SOURCE[1] + "_ZH")
OLD_PROMPTS = {p.strip() for module, attr in OLD_PROMPT_SOURCES
               for p in (load_prompt(module, attr), load_prompt(module, attr + "_ZH")) if p}


def default_prompt(lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: lang (str) - interface language.
    Output: str - the combined all-language prompt in that language (the ### headers and
    other reply-format keywords stay English in both); English when no Chinese one exists.
    """
    return PROMPT_ZH if lang == "zh" and PROMPT_ZH else PROMPT_EN


def is_default_prompt(prompt: str | None) -> bool:
    """
    Inputs: prompt (str | None) - the Agent prompt field (or a preset's prompt).
    Output: bool - True when it is empty, the combined prompt in either language, or one
    of the old presets - i.e. it may be replaced without losing edits.
    """
    text = (prompt or "").strip()
    return not text or text in {PROMPT_EN.strip(), PROMPT_ZH.strip()} or text in OLD_PROMPTS


# ===========================================================================
# Input root / output folders, agent choice and Ignore defaults
# ===========================================================================

def clean_path(text: str | None) -> str:
    """
    Inputs: text (str | None) - a path typed or pasted into a form field.
    Output: str - stripped of whitespace and the quotes Windows adds to "Copy as path".
    """
    return (text or "").strip().strip('"').strip("'").strip()


def parse_inputs(text: str | None) -> list[str]:
    """
    Inputs: text (str | None) - an older preset's Inputs field: paths separated by new
    lines or commas (only read by migrate_preset).
    Output: list[str] - the cleaned, non-empty paths in order, duplicates removed.
    """
    paths = []
    for line in (text or "").splitlines():
        paths += [clean_path(p) for p in line.split(",") if clean_path(p)]
    return list(dict.fromkeys(paths))


def folder_dir(text: str | None) -> Path | None:
    """
    Inputs: text (str | None) - a folder field (the input root).
    Output: Path | None - the folder, resolved, when the field names an existing folder;
    None otherwise (empty field, missing folder or a file).
    """
    if not clean_path(text):
        return None
    out = Path(clean_path(text)).expanduser().resolve()
    return out if out.is_dir() else None


def scan_files(folder: Path | None, rules: IgnoreRules | None = None,
               limit: int = SCAN_LIMIT) -> list[str]:
    """
    Inputs: folder (Path | None) - the input root (None = nothing to scan); rules
    (IgnoreRules | None) - which files count (None = everything outside SCAN_SKIP);
    limit (int) - most files looked at.
    Output: list[str] - file names found under the folder (ignored folders are not
    entered, Include applied), used to tell which languages the folder holds.
    """
    if folder is None:
        return []
    rules, names = rules if rules is not None else IgnoreRules(SCAN_SKIP), []
    for rel in rules.iter_files(folder):
        names.append(rel.name)
        if len(names) >= limit:
            break
    return names


def guess_kind(folder: Path | None, ignore=None, include=None) -> str | None:
    """
    Inputs: folder (Path | None) - the input root; ignore (list[str] | None) - the
    Ignore list (None = SCAN_SKIP); include (list[str] | None) - the Include list (empty
    / None = everything).
    Output: str|None - the agent kind for the run, from the types of the files the LLM
    will see there (ReplyProtocol.kind_for_paths); None when no known type is found (an
    empty or new folder: the LLM first lists the files it will create, and their types pick it).
    """
    rules = IgnoreRules(SCAN_SKIP if ignore is None else ignore, include=include or ())
    return ReplyProtocol.kind_for_paths(scan_files(folder, rules))


def main_tex(folder: Path | None, ignore=None, include=None) -> str | None:
    """
    Inputs: folder (Path | None) - the input root; ignore, include (list[str] | None)
    - the Ignore / Include lists (as in guess_kind).
    Output: str | None - the LaTeX agent's target, relative to the folder (posix): the
    first visible .tex file holding \\documentclass, else the first visible .tex file
    (shallowest first); None when there is none (the agent then creates one).
    """
    if folder is None:
        return None
    rules = IgnoreRules(SCAN_SKIP if ignore is None else ignore, include=include or ())
    texs = sorted((rel for rel in rules.iter_files(folder) if rel.suffix.lower() == ".tex"),
                  key=lambda r: (len(r.parts), r.as_posix()))[:200]
    for rel in texs:
        try:
            if "\\documentclass" in (folder / rel).read_text(encoding="utf-8", errors="ignore"):
                return rel.as_posix()
        except OSError:
            continue
    return texs[0].as_posix() if texs else None


def input_kinds(root_s: str | None) -> set[str]:
    """
    Inputs: root_s (str | None) - the Input root folder field.
    Output: set[str] - every agent kind whose files appear in that folder (empty when
    it does not exist or is not given).
    """
    names = scan_files(folder_dir(root_s))
    return {k for k in map(ReplyProtocol.agent_kind_for_path, names) if k}


def default_ignore_list(kinds) -> list[str]:
    """
    Inputs: kinds (Iterable[str]) - agent kinds found in the input root.
    Output: list[str] - COMMON_IGNORES followed by every kind's LANGUAGE_IGNORES (no
    duplicates, kinds in a fixed order).
    """
    entries = list(COMMON_IGNORES)
    for kind in LANGUAGE_IGNORES:
        if kind in set(kinds):
            entries += LANGUAGE_IGNORES[kind]
    return list(dict.fromkeys(entries))


def default_ignore(kinds=()) -> list[str]:
    """
    Inputs: kinds (Iterable[str]) - agent kinds found in the input root.
    Output: list[str] - the Ignore chips for them (default_ignore_list).
    """
    return default_ignore_list(kinds)


def chip_values(value) -> list[str]:
    """
    Inputs: value (list[str] | str | None) - an Include / Ignore picker's value (a list of
    chips), or an older preset's comma-separated text.
    Output: list[str] - the patterns, one per entry (a chip holding "a, b" gives two),
    stripped, without empty ones or duplicates.
    """
    return parse_ignore_text(value)


def chips_update(value, suggestions) -> dict:
    """
    Inputs: value (list[str] | str | None) - the chips to show; suggestions
    (Iterable[str]) - the picker's offered entries.
    Output: gr.update - the picker set to those chips, its list offering the suggestions
    plus every chip (a typed custom pattern stays selectable).
    """
    chips = chip_values(value)
    return gr.update(value=chips, choices=list(dict.fromkeys([*suggestions, *chips])))


def inputs_summary(root_s: str | None, include, ignore, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: root_s (str | None) - the Input root folder field; include, ignore (list[str]
    | str | None) - the Include / Ignore chips; lang (str) - interface language.
    Output: str - the one-line markdown shown in place of the input group when it is
    collapsed: the root folder and how many Include / Ignore patterns it has.
    """
    root = clean_path(root_s) or t(lang, "inputs_none")
    return t(lang, "inputs_summary", root=root, inc=len(chip_values(include)),
             ign=len(chip_values(ignore)))


def seed_output(src: Path, dst: Path, ignore: list[str] | None = None) -> None:
    """
    Inputs: src (Path) - the input root; dst (Path) - the output folder (not src and not
    inside it); ignore (list[str] | None) - the Ignore list (local/ignore_rules.py
    syntax); None = SCAN_SKIP.
    Output: None. Creates dst and copies every file of src that dst lacks, skipping the
    ignored files and folders (ignored folders are not even entered) and ALWAYS_IGNORE.
    Never overwrites, so earlier output edits survive a re-run. Include is not applied:
    every file is copied so the project still builds.
    """
    rules = IgnoreRules([*(SCAN_SKIP if ignore is None else ignore), *ALWAYS_IGNORE])
    dst.mkdir(parents=True, exist_ok=True)
    for rel in rules.iter_files(src, include=False):
        f, out = src / rel, dst / rel
        if not f.is_file() or out.exists():
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, out)


def is_project_mode(llm: str, mode: str) -> bool:
    """
    Inputs: llm (str) - selected LLM; mode (str) - NORMAL_MODE or PROJECT_MODE.
    Output: bool - True only for Claude in project mode (other LLMs have no projects).
    """
    return llm == "Claude" and mode == PROJECT_MODE


def is_sync_only(llm: str, mode: str, task: str | None) -> bool:
    """
    Inputs: llm (str); mode (str); task (str | None) - the Task field.
    Output: bool - True for Claude project mode with an empty task: Run then only syncs
    the files to the project (no chat).
    """
    return is_project_mode(llm, mode) and not (task or "").strip()


def form_hint(mode: str = NORMAL_MODE, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: mode (str) - current Claude mode; lang (str) - interface language.
    Output: str - the form's hint (root / output folders, Include / Ignore, then Run in
    Docker), preceded by the project-mode hint in project mode, in that language.
    """
    zh = lang == "zh"
    project = (PROJECT_HINT_ZH if zh else PROJECT_HINT) if mode == PROJECT_MODE else ""
    return (project + (INPUT_HINT_ZH if zh else INPUT_HINT) + (IGNORE_HINT_ZH if zh else IGNORE_HINT)
            + (DOCKER_HINT_ZH if zh else DOCKER_HINT))


def parse_sync_patterns(text: str | None) -> list[str]:
    """
    Inputs: text (str | None) - the "Files to sync" field: patterns separated by new lines
    or commas (a line starting with "re:" or "!re:" is one regex and is never split).
    Output: list[str] - the stripped, non-empty patterns in order (quotes from "Copy as
    path" removed).
    """
    patterns = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [line] if line.startswith(("re:", "!re:")) else line.split(",")
        patterns += [clean_path(p) for p in parts if clean_path(p)]
    return patterns


def sync_ignores(ignore: list[str] | None, default_names) -> tuple[list[str] | None, list[str]]:
    """
    Inputs: ignore (list[str] | None) - the run's Ignore list (cfg["ignore"]; None = not
    given); default_names (Iterable[str]) - the session's SYNC_SKIP_NAMES.
    Output: (exclude, skip_paths) for a project sync: exclude = default_names plus the
    Ignore list's names/globs (None when ignore is None: keep the session default);
    skip_paths = the Ignore list's paths, root-anchored ("/data/raw"). Sync always keeps
    its own build/cache defaults on top of the Ignore list.
    """
    if ignore is None:
        return None, []
    rules = IgnoreRules(ignore)
    return sorted(set(default_names) | set(rules.names)), [f"/{p}" for p in rules.paths]


# ===========================================================================
# Form presets (gui/presets.json)
# ===========================================================================

PRESETS_FILE = Path(__file__).resolve().parent / "presets.json"

# Every New-run form field a preset stores, in the order of build_ui()'s preset_inputs.
PRESET_FIELDS = ("llm", "task", "root", "output", "title", "prompt", "login", "headless",
                 "delete_chat", "rounds", "retries", "mode", "sync", "ignore", "include",
                 "docker")

# Chip fields (lists of patterns) among PRESET_FIELDS -> the picker's suggestions.
CHIP_FIELDS = {"ignore": IGNORE_SUGGESTIONS, "include": INCLUDE_SUGGESTIONS}

# Preset groups (the "group" field of a preset): a preset saved without one is in
# DEFAULT_PRESET_GROUP, except the test presets (names starting with TEST_PRESET_PREFIX,
# from gui/presets.default.json), which are in TEST_PRESET_GROUP. setup.sh writes the
# same groups into gui/presets.json.
DEFAULT_PRESET_GROUP = "misc"
TEST_PRESET_GROUP = "test"
TEST_PRESET_PREFIX = "test_"

# Centred overlay window for "Load preset" (the box-shadow dims the page behind it).
PRESET_MODAL_CSS = """
#preset-modal {
    position: fixed !important; top: 50%; left: 50%; transform: translate(-50%, -50%);
    z-index: 1000; width: min(600px, 92vw) !important; max-height: 80vh; overflow-y: auto;
    padding: 16px; border-radius: 12px; background: var(--background-fill-primary);
    box-shadow: 0 0 0 100vmax rgba(0, 0, 0, .45), 0 12px 40px rgba(0, 0, 0, .35);
}
#preset-modal .preset-group { margin-bottom: 6px; }
"""


def load_presets() -> dict[str, dict]:
    """
    Inputs: none.
    Output: dict[str, dict] - preset name -> saved form values (+ "saved_at", "group");
    {} if presets.json is missing or unreadable.
    """
    try:
        data = json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    presets = data.get("presets") if isinstance(data, dict) else None
    if not isinstance(presets, dict):
        return {}
    return {str(name): v for name, v in presets.items() if isinstance(v, dict)}


def write_presets(presets: dict[str, dict]) -> None:
    """
    Inputs: presets (dict[str, dict]) - every preset to keep.
    Output: None. Rewrites presets.json atomically (temp file + rename), so a crash
    mid-write never leaves a half-written file. Raises OSError if it cannot be written.
    """
    PRESETS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PRESETS_FILE.with_name(PRESETS_FILE.name + ".tmp")
    tmp.write_text(json.dumps({"presets": presets}, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, PRESETS_FILE)


def clean_group(text: str | None) -> str:
    """
    Inputs: text (str | None) - a group name typed or picked in the Save bar.
    Output: str - the name with its whitespace collapsed; DEFAULT_PRESET_GROUP when empty.
    """
    return " ".join(str(text or "").split()) or DEFAULT_PRESET_GROUP


def preset_group(name: str, preset: dict | None) -> str:
    """
    Inputs: name (str) - the preset's name; preset (dict | None) - its saved values.
    Output: str - its group: the saved "group" field, else TEST_PRESET_GROUP for a test
    preset (name starting with TEST_PRESET_PREFIX), else DEFAULT_PRESET_GROUP.
    """
    saved = " ".join(str((preset or {}).get("group") or "").split())
    if saved:
        return saved
    return TEST_PRESET_GROUP if str(name).startswith(TEST_PRESET_PREFIX) else DEFAULT_PRESET_GROUP


def preset_groups(presets: dict[str, dict]) -> list[str]:
    """
    Inputs: presets (dict[str, dict]) - from load_presets().
    Output: list[str] - every group holding a preset: DEFAULT_PRESET_GROUP first, then the
    others alphabetically (case-insensitive).
    """
    groups = {preset_group(n, p) for n, p in presets.items()}
    rest = sorted(groups - {DEFAULT_PRESET_GROUP}, key=str.lower)
    return ([DEFAULT_PRESET_GROUP] if DEFAULT_PRESET_GROUP in groups else []) + rest


def group_choices(presets: dict[str, dict]) -> list[str]:
    """
    Inputs: presets (dict[str, dict]) - from load_presets().
    Output: list[str] - the groups offered by the Save bar's Group picker: the existing
    ones plus DEFAULT_PRESET_GROUP and TEST_PRESET_GROUP (a new one can be typed).
    """
    return list(dict.fromkeys([DEFAULT_PRESET_GROUP, *preset_groups(presets),
                               TEST_PRESET_GROUP]))


def preset_values(*values) -> dict:
    """
    Inputs: values - the form values in PRESET_FIELDS order.
    Output: dict - field -> JSON-safe value: the root and output paths cleaned (as typed,
    not resolved), texts as str, Include / Ignore as lists of patterns, checkboxes as bool,
    rounds/retries as int, mode one of MODES. "login" is always True for a
    LOGIN_REQUIRED LLM.
    """
    out = dict(zip(PRESET_FIELDS, values))
    out["root"], out["output"] = clean_path(out["root"]), clean_path(out["output"])
    for key in ("llm", "task", "title", "prompt", "sync"):
        out[key] = out[key] or ""
    for key in CHIP_FIELDS:
        out[key] = chip_values(out[key])
    for key in ("login", "headless", "delete_chat", "docker"):
        out[key] = bool(out.get(key))
    out["login"] = out["login"] or needs_login(out["llm"])
    out["rounds"] = int(out["rounds"] or 1)
    out["retries"] = int(out["retries"] or 0)
    out["mode"] = out["mode"] if out["mode"] in MODES else NORMAL_MODE
    return out


def save_preset(name: str, *values, group: str | None = None,
                lang: str = DEFAULT_LANG) -> tuple[bool, str]:
    """
    Inputs: name (str) - preset name; values - the form values in PRESET_FIELDS order;
    group (str | None) - the preset's group (None = keep the group it already has, else
    the default for its name: preset_group); lang (str) - language of the message.
    Output: (ok, message) - ok is False if the name is empty or the file can't be written.
    A preset with the same name is overwritten (and moved to the given group).
    """
    name = (name or "").strip()
    if not name:
        return False, t(lang, "preset_need_name")
    presets = load_presets()
    existed = name in presets
    group = clean_group(group) if group is not None else preset_group(name, presets.get(name))
    presets[name] = {**preset_values(*values), "group": group,
                     "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        write_presets(presets)
    except OSError as exc:
        return False, t(lang, "preset_save_err", exc=exc)
    return True, t(lang, "preset_updated" if existed else "preset_saved", name=name, group=group)


def delete_presets(names, lang: str = DEFAULT_LANG) -> tuple[bool, str]:
    """
    Inputs: names (list[str] | None) - presets to delete; lang (str) - language of the
    message.
    Output: (ok, message) - ok is False when nothing was picked or presets.json cannot be
    written (then nothing is deleted). Removes every named preset that still exists and
    rewrites presets.json once (write_presets, atomic); names already gone are ignored.
    """
    names = [n for n in (names or []) if n]
    if not names:
        return False, t(lang, "preset_del_pick_first")
    presets = load_presets()
    gone = [n for n in names if n in presets]
    for name in gone:
        del presets[name]
    if gone:
        try:
            write_presets(presets)
        except OSError as exc:
            return False, t(lang, "preset_del_err", exc=exc)
    return True, t(lang, "preset_deleted", n=len(gone),
                   names=", ".join(f"**{n}**" for n in gone) or "-")


def preset_names(presets: dict[str, dict]) -> list[str]:
    """
    Inputs: presets (dict[str, dict]) - from load_presets().
    Output: list[str] - the preset names, newest first (the order of preset_choices).
    """
    return [name for _, name in preset_choices(presets)]


def preset_choices(presets: dict[str, dict]) -> list[tuple[str, str]]:
    """
    Inputs: presets (dict[str, dict]) - from load_presets() (all, or one group's).
    Output: list[(label, name)] - Radio choices, newest first; the label also shows the
    LLM (plus "project" for Claude project mode, "docker" for a Docker run), the input
    root (an older preset without one: its first input or its output folder) and when
    the preset was saved.
    """
    ordered = sorted(presets.items(), key=lambda kv: str(kv[1].get("saved_at", "")),
                     reverse=True)
    choices = []
    for name, p in ordered:
        project = " · project" if is_project_mode(p.get("llm", ""), p.get("mode", "")) else ""
        docker = " · docker" if p.get("docker") else ""
        first = (clean_path(p.get("root")) or clean_path(p.get("input"))
                 or (parse_inputs(p.get("inputs")) or [clean_path(p.get("output")) or "?"])[0])
        choices.append((f"{name}  ·  {p.get('llm', '?')}{project}{docker}  ·  "
                        f"{Path(first).name or first}  ·  saved {p.get('saved_at', '?')}", name))
    return choices


def grouped_preset_choices(presets: dict[str, dict]) -> list[list]:
    """
    Inputs: presets (dict[str, dict]) - from load_presets().
    Output: list[[group, [[label, name], ...]]] - one entry per group (preset_groups
    order), its presets as Radio choices newest first (preset_choices). Lists, not
    tuples, so the value survives a gr.State round trip unchanged.
    """
    out = []
    for group in preset_groups(presets):
        members = {n: p for n, p in presets.items() if preset_group(n, p) == group}
        out.append([group, [[label, name] for label, name in preset_choices(members)]])
    return out


def preset_del_choices(presets: dict[str, dict]) -> list[tuple[str, str]]:
    """
    Inputs: presets (dict[str, dict]) - from load_presets().
    Output: list[(label, name)] - the Delete picker's choices, "<group> / <name>", grouped
    in preset_groups order, newest first inside a group.
    """
    return [(f"{group} / {name}", name) for group, items in grouped_preset_choices(presets)
            for _, name in items]


def preset_view_data(presets: dict[str, dict], last: str | None = None) -> dict:
    """
    Inputs: presets (dict[str, dict]) - from load_presets(); last (str | None) - the
    preset loaded or saved last.
    Output: dict - what the Load window's group list renders: {"groups":
    grouped_preset_choices, "open": the group shown open (the last preset's, else
    DEFAULT_PRESET_GROUP, else the first one), "nonce": a timestamp, so every opening of
    the window re-renders it with nothing selected}.
    """
    groups = grouped_preset_choices(presets)
    names = [g for g, _ in groups]
    if last and last in presets:
        open_group = preset_group(last, presets[last])
    else:
        open_group = DEFAULT_PRESET_GROUP if DEFAULT_PRESET_GROUP in names else (names or [""])[0]
    return {"groups": groups, "open": open_group, "nonce": time.time()}


def migrate_preset(preset: dict, lang: str = DEFAULT_LANG) -> dict:
    """
    Inputs: preset (dict) - one saved preset, maybe from an older GUI; lang (str).
    Output: dict - a copy in the current fields. A preset without "root" gets one: the
    first old input (the Inputs list or the "input" folder; a file gives its folder),
    its output kept as it was (empty = in place, as before); with no old input, the
    output folder becomes the root and the output is emptied (in place, as that GUI
    did). The old "inputs" / "input" / "file" fields are dropped. An unedited old prompt
    (per-language, or the all-language one without the docker/ rule) becomes the
    combined prompt in that language, an Ignore list saved as comma-separated text
    becomes a list of chips, and a missing Include list becomes empty (everything).
    A preset without "docker" keeps the box as it is. A preset for a LOGIN_REQUIRED LLM
    always gets "login" True (an older one may have saved it off).
    """
    p = dict(preset)
    if isinstance(p.get("ignore"), str):
        p["ignore"] = chip_values(p["ignore"])
    p["include"] = chip_values(p.get("include"))
    old = parse_inputs(p.pop("inputs", None)) + [x for x in (clean_path(p.pop("input", None)),) if x]
    p.pop("file", None)
    if not clean_path(p.get("root")):
        if old:
            first = Path(old[0]).expanduser()
            p["root"] = str(first.parent if first.suffix and not first.is_dir() else first)
        elif clean_path(p.get("output")):
            p["root"], p["output"] = clean_path(p.get("output")), ""
    if "prompt" in p and is_default_prompt(p.get("prompt")):
        p["prompt"] = default_prompt(lang)
    if needs_login(p.get("llm")):
        p["login"] = True
    return p


def preset_updates(preset: dict, lang: str = DEFAULT_LANG) -> tuple[list, object, str]:
    """
    Inputs: preset (dict) - one saved preset; lang (str) - language of the hint.
    Output: (updates, hint, ignore_auto) - one gr.update per PRESET_FIELDS entry (a field
    the preset lacks, or an LLM / mode the GUI no longer offers, is left unchanged; a
    missing Ignore list becomes the default for the preset's root folder; the "Login to
    LLM" box also gets its locked / clickable state for the preset's LLM), the hint
    update, and the Ignore field's new "auto value": the filled-in default, or
    IGNORE_EDITED when the preset brought its own list (so it is never replaced
    automatically).
    """
    p = migrate_preset(preset, lang)
    auto = IGNORE_EDITED
    if p.get("ignore") is None:
        p["ignore"] = auto = default_ignore(input_kinds(p.get("root")))
    llm_ok = p.get("llm") in LLMS
    updates = []
    for key in PRESET_FIELDS:
        value = p.get(key)
        if key == "login" and llm_ok:
            box = login_update(p["llm"], lang)
            if value is not None and not needs_login(p["llm"]):
                box["value"] = bool(value)
            updates.append(box)
        elif (value is None or (key == "llm" and value not in LLMS)
                or (key == "mode" and value not in MODES)):
            updates.append(gr.update())
        elif key in CHIP_FIELDS:
            updates.append(chips_update(value, CHIP_FIELDS[key]))
        else:
            updates.append(gr.update(value=value))
    mode = p.get("mode") if p.get("mode") in MODES else NORMAL_MODE
    return updates, gr.update(value=form_hint(mode, lang)), auto


def preset_is_project(preset: dict | None) -> bool:
    """
    Inputs: preset (dict | None) - one saved preset (maybe from an older GUI), or None
    when it no longer exists.
    Output: bool - True when it was saved in Claude project mode (LLM "Claude", mode
    "Project"): loading it switches the form to the Claude project card first.
    """
    return bool(preset) and is_project_mode(preset.get("llm", ""), preset.get("mode", ""))


# ===========================================================================
# Folder / file pickers
# ===========================================================================

def logo_html(size: int = 72) -> str:
    """
    Inputs: size (int) - logo width and height in pixels.
    Output: str - HTML that shows local/media/img/logo.svg inline, centred; "" if the
    file is missing or unreadable (the sidebar then just shows the title).
    """
    try:
        svg = LOGO_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""
    svg = svg.replace('width="64" height="64"', f'width="{size}" height="{size}"', 1)
    return f'<div style="display:flex;justify-content:center;padding:6px 0 0">{svg}</div>'


_PICKER_CODE = r"""
import os, sys
import tkinter as tk
from tkinter import filedialog

kind, init = sys.argv[1], sys.argv[2]
init = init if init and os.path.isdir(init) else os.path.expanduser("~")
root = tk.Tk()
root.withdraw()
try:
    root.attributes("-topmost", True)
except Exception:
    pass
if kind == "dir":
    path = filedialog.askdirectory(initialdir=init, title="Select a folder", mustexist=False)
else:
    path = filedialog.askopenfilename(initialdir=init, title="Select a file")
root.destroy()
print(path or "")
"""


def pick_path(kind: str, start: str = "") -> tuple[str, str | None]:
    """
    Inputs: kind (str) - "dir" (folder) or "file"; start (str) - folder the dialog opens in
    (a missing folder falls back to the home folder).
    Output: (path, error) - the chosen path ("" if the dialog was cancelled) and None, or ("",
    reason) if the file explorer could not be opened (no display, tkinter missing). The dialog
    runs in a separate Python process: tkinter must own its main thread, which Gradio's worker
    threads are not. It opens on the machine running this script.
    """
    try:
        proc = subprocess.run([sys.executable, "-c", _PICKER_CODE, kind, start],
                              capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", f"Could not open the file explorer: {exc}"
    if proc.returncode != 0:
        reason = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "unknown error"
        return "", f"Could not open the file explorer: {reason}"
    return proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "", None


def browse_folder(current: str):
    """
    Inputs: current (str) - the text now in the folder field.
    Output: gr.update - the chosen folder, or no change if cancelled / unavailable (a warning
    explains the latter). The dialog opens in the current folder.
    """
    current = clean_path(current)
    start = str(Path(current).expanduser()) if current else ""
    path, error = pick_path("dir", start)
    if error:
        gr.Warning(error)
        return gr.update()
    return gr.update(value=path) if path else gr.update()


# ===========================================================================
# Running a pipeline
# ===========================================================================

# Playwright's call log repeats an action's arguments: fill("<the whole prompt>").
# The argument ends at '")' followed by the next call-log line or the end of the text
# (a '")' inside the prompt itself, e.g. in code, does not end it).
_LONG_ARG = re.compile(
    r'(\b(?:fill|type|insert_text|press_sequentially)\(")(.*?)("\))(?=[ \t]*(?:\n\s*- |\n?\Z))',
    re.S)


def short_error(exc: BaseException, keep: int = 80) -> str:
    """
    Inputs: exc (BaseException) - the caught error; keep (int) - characters kept of
    each long text argument in Playwright's call log.
    Output: str - str(exc) with every fill("...") / type("...") argument cut to `keep`
    characters plus its length, so prompts and file contents are not printed.
    """
    def cut(m: re.Match) -> str:
        """
        Inputs: m (re.Match) - one fill("...") call found in the call log.
        Output: str - the same call with its text argument shortened.
        """
        arg = m.group(2)
        if len(arg) <= keep:
            return m.group(0)
        head = " ".join(arg[:keep].split())
        return f'{m.group(1)}{head}… [{len(arg)} chars]{m.group(3)}'
    return _LONG_ARG.sub(cut, str(exc))


class QueueWriter:
    """File-like object that forwards everything printed to a queue (and to the real stream)."""

    def __init__(self, events: queue.Queue, original):
        """
        Inputs: events (queue.Queue) - receives the text; original - stream to tee to (or None).
        Output: None.
        """
        self.events = events
        self.original = original

    def write(self, text: str) -> int:
        """
        Inputs: text (str).
        Output: int - number of characters accepted.
        """
        if text:
            self.events.put(text)
            if self.original is not None:
                try:
                    self.original.write(text)
                except Exception:
                    pass
        return len(text)

    def flush(self) -> None:
        """
        Inputs: none.
        Output: None.
        """
        if self.original is not None:
            try:
                self.original.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        """
        Inputs: none.
        Output: bool - always False.
        """
        return False


def make_bot(cfg: dict):
    """
    Inputs: cfg (dict) - validated form values ("llm" is "ChatGPT", "Claude", "Gemini" or
    "DeepSeek"; "login" (bool) - use the LLM's saved Chrome profile, always on for a
    LOGIN_REQUIRED LLM; optional "project" (str|None) and "sync" (list[str]) for Claude
    project mode, "ignore" (list[str]|None) - the Ignore list, also applied to the project
    sync, and "docker" (bool) - run every build and test in Docker).
    Output: ChatGPTSession | ClaudeSession | GeminiSession | DeepSeekSession configured from
    the form (bot.run_in_docker set from "docker"). Imported lazily so the GUI starts without
    playwright installed. Raises ValueError for an unknown LLM name. In project mode the
    chat title is built from the project name (run_job sets the sync root, the output folder).
    With the login on, the session waits for a sign-in when its site is logged out.
    """
    skill = cfg["prompt"] or None
    llm = cfg["llm"]
    login = bool(cfg.get("login")) or needs_login(llm)
    if llm == "ChatGPT":
        from llm.session.chatgpt_session import ChatGPTSession
        bot = ChatGPTSession(headless=cfg["headless"], login_to_chatgpt=login, agent_skill=skill)
    elif llm == "Claude":
        from llm.session.claude_session import ClaudeSession
        exclude, skip_paths = sync_ignores(cfg.get("ignore"), ClaudeSession.SYNC_SKIP_NAMES)
        sync = list(cfg.get("sync") or [])
        if sync:                        # ignored paths are removed from what the patterns pick
            sync += [f"!{p}" for p in skip_paths]
        # claude.ai has no guest mode either: the login is always on (LOGIN_REQUIRED).
        bot = ClaudeSession(headless=cfg["headless"], login_to_claude=login,
                            agent_skill=skill, project_name=cfg.get("project"),
                            project_sync=sync, project_sync_exclude=exclude)
    elif llm == "Gemini":
        from llm.session.gemini_session import GeminiSession
        # Gemini can run signed out: with the login off it opens a fresh browser and
        # never checks the sign-in; with it on, a logged-out profile makes it wait.
        bot = GeminiSession(headless=cfg["headless"], login_to_gemini=login,
                            agent_skill=skill, debug_port=GEMINI_DEBUG_PORT)
    elif llm == "DeepSeek":
        from llm.session.deepseek_session import DeepSeekSession
        # DeepSeek has no guest mode: the login is always on (LOGIN_REQUIRED), so a
        # logged-out profile makes the run wait for a sign-in (and fail when headless).
        bot = DeepSeekSession(headless=cfg["headless"], login_to_deepseek=login,
                              agent_skill=skill, debug_port=DEEPSEEK_DEBUG_PORT)
    else:
        raise ValueError(f"Unknown LLM: {llm!r} (expected one of {list(LLMS)})")
    bot.max_retries = cfg["retries"]
    bot.run_in_docker = bool(cfg.get("docker"))
    name = cfg.get("project") or cfg["title"]
    if name:
        bot.chat_title = f"[{bot.__class__.__name__} autobot]: {name}"
    return bot


def prepare_output(cfg: dict) -> Path:
    """
    Inputs: cfg (dict) - validated form values (cfg["root"], cfg["output"], cfg["ignore"]).
    Output: Path - the folder the run works in (cfg["output"]). When it is the root,
    nothing is copied (edited in place); otherwise the root's files minus the Ignore list
    are copied in first with seed_output (nothing overwritten).
    """
    root, dst = cfg["root"], cfg["output"]
    if dst != root:
        seed_output(root, dst, cfg.get("ignore"))
    return dst


class BrowserGone(Exception):
    """A run stopped because its browser window was closed, crashed or lost its connection."""


def browser_problem(bot) -> str | None:
    """
    Inputs: bot - a ChatSession (or None).
    Output: str | None - why the bot's browser can no longer be used ("the browser window
    was closed or crashed", "the chat tab was closed"), or None while it is fine, not
    started yet, or stopped on purpose (bot.stop()).
    """
    if bot is None or not getattr(bot, "running", True):
        return None
    try:
        browser = getattr(bot, "browser", None)
        if browser is not None and not browser.is_connected():
            return "the browser window was closed or crashed"
        page = getattr(bot, "page", None)
        if page is not None and page.is_closed():
            return "the chat tab was closed"
    except Exception as exc:                 # the driver itself is gone
        return f"the browser no longer answers ({exc.__class__.__name__})"
    return None


async def watch_browser(bot, work: asyncio.Task, state: dict) -> None:
    """
    Inputs: bot - the run's session; work (asyncio.Task) - the run, cancelled when the
    browser goes away; state (dict) - receives "reason" (str) when it does.
    Output: None. Every BROWSER_POLL_SEC, until work is done: hooks a "crash" listener on
    the bot's current page (an "Aw, Snap" tab stays open but is dead) and checks
    browser_problem(bot). On a problem it prints it, stores it and cancels work, so a
    closed or crashed window ends the run at once instead of leaving it waiting for an
    answer that never comes.
    """
    hooked = None
    while not work.done():
        page = getattr(bot, "page", None)
        if page is not None and page is not hooked:
            try:
                page.on("crash", lambda *_, p=page: state.__setitem__("crashed", p))
            except Exception:
                pass
            hooked = page
        reason = ("the chat tab crashed" if page is not None and state.get("crashed") is page
                  else browser_problem(bot))
        if reason:
            state["reason"] = reason
            print(f"\n[GUI] Stopping the run: {reason}.")
            work.cancel()
            return
        await asyncio.sleep(BROWSER_POLL_SEC)


async def guarded(bot, coro):
    """
    Inputs: bot - the session coro drives; coro - the run's work (bot.run(...), a sync).
    Output: what coro returns. Runs coro with watch_browser beside it. Raises BrowserGone
    (with the reason) when the browser window was closed or crashed - whether the watcher
    cancelled the work or the work failed on it first (e.g. Playwright's "Target closed"
    or ensure_running's "page is closed"). Stop (cancelling the caller) still raises
    CancelledError, and other errors pass through unchanged.
    """
    state: dict = {}
    work = asyncio.ensure_future(coro)
    watch = asyncio.create_task(watch_browser(bot, work, state))
    try:
        return await work
    except asyncio.CancelledError:
        if state.get("reason"):              # cancelled by watch_browser, not by Stop
            raise BrowserGone(state["reason"]) from None
        raise
    except Exception as exc:
        reason = state.get("reason") or browser_problem(bot)
        if reason:
            raise BrowserGone(reason) from exc
        raise
    finally:
        watch.cancel()


def note_browser_gone(bot, reason: str) -> None:
    """
    Inputs: bot - the run's session; reason (str) - why its browser went away.
    Output: None. Corrects log/<time>/meta.json, where the cancelled pipeline recorded
    "cancelled (stopped by the user)": status "fail", error "stopped: <reason>" (the
    progress fields are kept). Never raises.
    """
    try:
        bot.run_status = {**bot.run_status, "status": "fail", "error": f"stopped: {reason}"}
        bot._write_session_meta()
    except Exception as exc:
        print(f"[GUI] Could not record why the run stopped: {exc}")


async def stop_bot(bot) -> None:
    """
    Inputs: bot - a session. Output: None. Calls bot.stop(), but gives up after
    BOT_STOP_TIMEOUT seconds (closing a browser that died can hang); errors are printed,
    never raised. Clears JOB["bot"] when it is this bot.
    """
    try:
        await asyncio.wait_for(bot.stop(), BOT_STOP_TIMEOUT)
    except asyncio.TimeoutError:
        print(f"[GUI] The browser did not close within {BOT_STOP_TIMEOUT}s; leaving it.")
    except Exception as exc:
        print(f"[GUI] Error while stopping the bot: {exc}")
    if JOB.get("bot") is bot:
        JOB["bot"] = None


async def run_job(cfg: dict) -> str:
    """
    Inputs: cfg (dict) - validated form values.
    Output: (ok, message) - ok (bool) whether the run succeeded, message (str) a one-line
    result. prepare_output() first (the root is copied into a separate output folder),
    then runs the unified pipeline in the output folder: bot.run with the agent picked
    from the root's visible file types
    (cfg["kind"]; None = the LLM is asked), cfg["target"] (LaTeX: the main .tex file,
    else None), the Ignore list (exclude=...) and the Include list (include=...: the
    only files the LLM sees; empty = all). Every file change is kept in the run's file
    history. Always stops the bot (also when cancelled). In Claude project mode the
    files to sync are taken relative to the output folder. The run is guarded: a browser
    window that is closed or crashes ends it with BrowserGone (recorded in meta.json).
    """
    if cfg.get("sync_only"):
        return await sync_job(cfg)
    lang = cfg.get("lang", DEFAULT_LANG)
    ignore = cfg.get("ignore")
    dst = prepare_output(cfg)
    bot = make_bot(cfg)
    JOB["bot"] = bot
    try:
        if cfg.get("project"):
            bot.project_sync_root = dst
        ok = await guarded(bot, bot.run(
            task=cfg["task"], target_filename=cfg["target"], folder_name=dst,
            agent=cfg["kind"], exclude=ignore, include=cfg.get("include") or None,
            max_rounds=cfg["rounds"], del_chat_after_finish=cfg["delete_chat"],
        ))
        return bool(ok), t(lang, "done_success" if ok else "done_unresolved")
    except BrowserGone as exc:
        note_browser_gone(bot, str(exc))
        raise
    finally:
        await stop_bot(bot)


async def sync_job(cfg: dict) -> str:
    """
    Inputs: cfg (dict) - validated form values of a Claude project-mode run with an empty
    task (cfg["sync_only"]).
    Output: (ok, message) - ok (bool) is False when sync_project_files recorded a failure
    (files missing / not listed after upload); message (str) is one line, e.g.
    "Synced to project 'x': 3 updated, 12 unchanged." plus the reason when not ok.
    prepare_output() first (as a task run would), logs in, finds
    the project by name (creates it when none exists), then uploads the files to sync
    (new or changed ones only, relative to the output folder) through sync_project_files,
    so the run is logged as a "sync" entry in the Claude history. No chat is started.
    Files of the Ignore list (cfg["ignore"]) are not copied or synced. Always stops the bot.
    Guarded like run_job: a closed or crashed browser window raises BrowserGone.
    """
    dst = prepare_output(cfg)
    bot = make_bot(cfg)
    JOB["bot"] = bot
    bot.chat_title = None                    # history titles it "Project sync: ..."
    exclude, skip_paths = sync_ignores(cfg.get("ignore"), bot.SYNC_SKIP_NAMES)
    # With no patterns, open_project_chat only finds/creates the project; the logged
    # sync below then does the upload.
    patterns, bot.project_sync = list(cfg["sync"]), []

    async def work():
        """Inputs: none. Output: dict - sync_project_files' result, after logging in."""
        await bot._initialize_provider()
        return await bot.sync_project_files(
            patterns, root=dst, project_url=bot.project_url, exclude=exclude,
            skip_paths=[*bot.SYNC_SKIP_PATHS, *skip_paths])

    try:
        result = await guarded(bot, work())
    except BrowserGone as exc:
        note_browser_gone(bot, str(exc))
        raise
    finally:
        await stop_bot(bot)

    lang = cfg.get("lang", DEFAULT_LANG)
    counts = ", ".join(t(lang, f"count_{k}", n=len(result[k]))
                       for k in ("updated", "unchanged", "missing", "unsupported") if result.get(k))
    # sync_project_files records "fail" for missing / not-uploaded / undeleted files.
    ok = bot.run_status.get("status") == "success"
    msg = t(lang, "synced", project=cfg["project"], counts=counts or t(lang, "nothing_matched"))
    if not ok:
        msg += " " + bot.error_summary(bot.run_status.get("error", ""))
    return ok, msg


def build_cfg(llm, task, root_s, output_s, title, prompt, login, headless, delete_chat,
              rounds, retries, mode=NORMAL_MODE, sync_s="", lang=DEFAULT_LANG,
              ignore_s=None, include_s=None, docker=False):
    """
    Inputs: the form values (str / bool / number); root_s (str) - the Input root folder
    field (the project; Include / Ignore are matched inside it); output_s (str) - the
    Output folder field (empty = the root); login (bool) - the "Login to LLM" box (always
    on for a LOGIN_REQUIRED LLM); mode (str) - NORMAL_MODE or PROJECT_MODE (only
    used for Claude); sync_s (str) - the "Files to sync" field; lang (str) - language of
    the error messages (stored as cfg["lang"]); ignore_s (list[str] | str | None) - the
    Ignore chips (None = not given: the agents' own defaults); include_s (list[str] | str
    | None) - the Include chips (empty / None = everything); docker (bool) - the "Run in
    Docker" box.
    Output: (cfg, error) - cfg is a dict for run_job() and error is None, or cfg is None
    and error explains what is wrong. The root is required; a root that does not exist
    yet is created, empty, once every other check passed (a file there is an error);
    the output folder may be the root (in place) or lie outside it, never inside
    it (the copy would copy itself). cfg["kind"] is the agent picked from the file types
    the LLM will see in the root (guess_kind with Ignore / Include; None = the LLM is
    asked) and cfg["target"] the main .tex file for LaTeX (main_tex, relative - the same
    path in the output folder), else None. A task is always required, except in Claude
    project mode: there the title field is the project name and is required
    (cfg["project"]), and an empty task means sync only (cfg["sync_only"]), which then
    needs a pattern to sync. cfg["ignore"] is the Ignore list ([] = ignore nothing; None
    when ignore_s is None), cfg["include"] the Include list ([] = everything),
    cfg["docker"] the Docker box.
    """
    task, prompt = (task or "").strip(), (prompt or "").strip()

    project = None
    if is_project_mode(llm, mode):
        project = " ".join((title or "").split())
        if not project:
            return None, t(lang, "err_project_name")
    sync_only = bool(project) and not task
    if sync_only and not parse_sync_patterns(sync_s):
        return None, t(lang, "err_nothing")
    if not task and not sync_only:
        return None, t(lang, "err_task")

    root_s = clean_path(root_s)
    if not root_s:
        return None, t(lang, "err_root_required")
    root = Path(root_s).expanduser().resolve()
    if root.exists() and not root.is_dir():
        return None, t(lang, "err_root_file", path=root)
    output_s = clean_path(output_s)
    dst = Path(output_s).expanduser().resolve() if output_s else root
    if dst.exists() and not dst.is_dir():
        return None, t(lang, "err_output_file", path=dst)
    if dst != root and root in dst.parents:
        return None, t(lang, "err_output_inside")
    # A root that does not exist yet is created (only now, after every other check
    # passed) and used as an empty project: the LLM is then asked which files to create.
    if not root.exists():
        try:
            root.mkdir(parents=True)
        except OSError as exc:
            return None, t(lang, "err_root_create", path=root, exc=exc)
        print(f"[GUI] Created the input root folder (empty): {root}")

    ignore = None if ignore_s is None else chip_values(ignore_s)
    include = chip_values(include_s)
    kind = guess_kind(root, ignore, include)
    target = main_tex(root, ignore, include) if kind == "latex" else None

    return {
        "llm": llm, "task": task, "root": root, "output": dst,
        "kind": kind, "target": target, "prompt": prompt,
        "title": (title or "").strip(),
        "login": bool(login) or needs_login(llm), "headless": bool(headless),
        "delete_chat": bool(delete_chat),
        "rounds": int(rounds or 1), "retries": int(retries or 0),
        "project": project,
        "sync": parse_sync_patterns(sync_s) if project else [],
        "sync_only": sync_only,
        "ignore": ignore,
        "include": include,
        "docker": bool(docker),
        "lang": lang,
    }, None


def run_ui(llm, task, root_s, output_s, title, prompt, login, headless, delete_chat,
           rounds, retries, mode=NORMAL_MODE, sync_s="", lang=DEFAULT_LANG,
           ignore_s=None, ignore_auto=None, include_s=None, docker=False):
    """
    Inputs: the form values (as in build_cfg; lang also sets the language of the status
    line); ignore_auto (list[str] | None) - the Ignore picker's last automatic value:
    when the picker still holds it (not edited), the defaults are worked out again from
    the root folder now, so a run started right after typing the root gets its
    languages' list; include_s (list[str] | None) - the Include chips; docker (bool) -
    the "Run in Docker" box.
    Output: generator of (log text, status text) - streams the captured console output
    while the pipeline runs in a background thread, then yields the final result. The
    whole output and the result are also saved as a run log (RunLog, log/gui_runs/),
    listed by 📜 Show log.
    """
    if (ignore_s is not None and ignore_auto is not None
            and chip_values(ignore_s) == chip_values(ignore_auto)):
        ignore_s = default_ignore(input_kinds(root_s))
    cfg, error = build_cfg(llm, task, root_s, output_s, title, prompt, login, headless,
                           delete_chat, rounds, retries, mode, sync_s, lang, ignore_s,
                           include_s, docker)
    if error:
        yield "", f"⚠️ {error}"
        return

    if job_running():
        yield "", t(lang, "already_running")
        return

    where = f"{llm} ({cfg['kind'] or t(lang, 'agent_auto')})"
    if cfg["project"]:
        where += t(lang, "where_project", project=cfg["project"], n=len(cfg["sync"]))
    if cfg["docker"]:
        where += t(lang, "where_docker")
    running = (t(lang, "syncing", n=len(cfg["sync"]), project=cfg["project"])
               if cfg["sync_only"] else t(lang, "running", where=where))

    events: queue.Queue = queue.Queue()
    # icon: ✅ success, ⚠️ finished but not resolved, ⏹️ stopped, ❌ error.
    result = {"msg": "Done.", "icon": "✅"}

    def worker() -> None:
        """Inputs: none. Output: None. Thread body: runs run_job() on its own event loop."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        task_ = loop.create_task(run_job(cfg))
        JOB["loop"], JOB["task"] = loop, task_
        try:
            ok, result["msg"] = loop.run_until_complete(task_)
            result["icon"] = "✅" if ok else "⚠️"
        except asyncio.CancelledError:
            result["msg"], result["icon"] = t(lang, "stopped"), "⏹️"
        except BrowserGone as exc:
            result["msg"], result["icon"] = t(lang, "browser_gone", reason=exc), "⏹️"
        except Exception as exc:
            # The traceback with a shortened message: Playwright's call log would
            # otherwise repeat the whole prompt (every pasted file) twice.
            kind = type(exc).__qualname__
            if type(exc).__module__ != "builtins":
                kind = f"{type(exc).__module__}.{kind}"
            print("Traceback (most recent call last):\n"
                  + "".join(traceback.format_tb(exc.__traceback__))
                  + f"{kind}: {short_error(exc)}", file=sys.stderr)
            result["msg"], result["icon"] = t(lang, "failed", exc=short_error(exc)), "❌"
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            if JOB["thread"] is threading.current_thread():   # not after a forced stop
                JOB["loop"] = JOB["task"] = None

    run_log = RunLog(cfg)
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout = QueueWriter(events, old_out)
    sys.stderr = QueueWriter(events, old_err)
    thread = threading.Thread(target=worker, daemon=True)
    JOB.update(thread=thread, loop=None, task=None, bot=None,
               stop_requested=None, abandoned=None, run_log=run_log.id)
    log = ""
    try:
        thread.start()
        yield "", running
        while (thread.is_alive() or not events.empty()) and JOB["abandoned"] is not thread:
            chunk = ""
            try:
                while True:
                    chunk += events.get_nowait()
            except queue.Empty:
                pass
            if chunk:
                run_log.append(chunk)
                log = (log + chunk)[-200_000:]
                yield log, running
            time.sleep(0.4)
    finally:
        sys.stdout, sys.stderr = old_out, old_err
        if JOB["abandoned"] is thread:            # forced stop: free the GUI for a new run
            JOB.update(thread=None, loop=None, task=None, bot=None)
            result["msg"], result["icon"] = t(lang, "stopped_forced"), "⏹️"
            run_log.finish("stopped", f"{result['icon']} {result['msg']}")
        elif thread.is_alive():                   # the page went away mid-run
            run_log.finish("detached", f"⏹️ {t(lang, 'log_detached')}")
        else:
            run_log.finish(ICON_STATUS.get(result["icon"], "failed"),
                           f"{result['icon']} {result['msg']}")
    yield log, f"{result['icon']} {result['msg']}"


def job_running() -> bool:
    """
    Inputs: none. Output: bool - True while a run's worker thread is alive and has not
    been given up on by a forced stop (an abandoned thread no longer blocks new runs).
    """
    thread = JOB["thread"]
    return thread is not None and thread.is_alive() and JOB["abandoned"] is not thread


def force_stop(thread: threading.Thread | None = None) -> None:
    """
    Inputs: thread (Thread | None) - act only while this is still the running job's
    thread (the delayed check after Stop); None = whatever runs now (Stop pressed twice).
    Output: None. For a run that ignores Stop - stuck in a blocking call, or waiting on a
    browser that no longer answers: cancels its task again, terminates the Chrome the bot
    started (so its pending browser calls fail) and marks the thread abandoned, so
    run_ui stops waiting, shows "Stopped (forced)" and a new run can start. The old
    thread ends by itself once its blocking call returns.
    """
    current = JOB["thread"]
    if (current is None or not current.is_alive() or JOB["abandoned"] is current
            or (thread is not None and current is not thread)):
        return
    print("\n[GUI] The run did not stop in time - closing its browser and abandoning it.")
    loop, task, bot = JOB["loop"], JOB["task"], JOB["bot"]
    if loop is not None and task is not None:
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:
            pass
    proc = getattr(bot, "chrome_process", None)
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass
    JOB["abandoned"] = current


def stop_ui(lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: lang (str) - language of the status text.
    Output: str - status text. First press: cancels the running pipeline (the bot is shut
    down by run_job()) and, if the run is still going STOP_FORCE_AFTER seconds later,
    force-stops it (force_stop). Pressing Stop again while it is stopping forces it at
    once. Works the same when the run's browser window was closed or crashed.
    """
    thread = JOB["thread"]
    if not job_running():
        return t(lang, "nothing_running")
    if JOB["stop_requested"] is not None:     # second press: do not wait any longer
        force_stop()
        return t(lang, "stop_forcing")
    JOB["stop_requested"] = time.monotonic()
    loop, task = JOB["loop"], JOB["task"]
    if loop is not None and task is not None:
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:                  # the loop just closed: the run is ending
            pass
    timer = threading.Timer(STOP_FORCE_AFTER, force_stop, args=(thread,))
    timer.daemon = True
    timer.start()
    return t(lang, "stopping")


# ===========================================================================
# ⏻ Quit
# ===========================================================================

# Runs in the browser after "⏻ Yes, quit" got its answer from the server (which exits a
# moment later): replaces the page with a goodbye note, so it does not just show
# connection errors, and tries to close the tab. Only the language is passed in: no
# value has to travel from the browser to the server for Quit to work.
GOODBYE_JS = """
(lang) => {
  const zh = lang === 'zh';
  document.title = zh ? '智能体控制台 - 已退出' : 'Agent Console - closed';
  document.body.innerHTML =
    '<div style="font:16px/1.6 system-ui,sans-serif;max-width:520px;margin:18vh auto;' +
    'text-align:center;padding:0 16px"><div style="font-size:46px">⏻</div><h2>' +
    (zh ? '智能体控制台已退出' : 'Agent Console has quit') + '</h2><p>' +
    (zh ? '可以关闭此标签页了。再次打开：双击桌面图标，或运行 ./run.sh。'
        : 'You can close this tab. To start it again, double-click the desktop icon or run ./run.sh.') +
    '</p></div>';
  setTimeout(() => window.close(), 400);
  return [];
}
"""


def close_bot_browsers() -> int:
    """
    Inputs: none.
    Output: int - how many Chrome processes were asked to quit. Sends SIGTERM (Chrome then
    closes normally and keeps its profile, so the logins stay) to every process started
    with one of the BOT_DEBUG_PORTS as --remote-debugging-port: the bots' persistent-login
    windows. Your own Chrome windows are not touched. Does nothing where pgrep is missing.
    """
    pids: set[int] = set()
    for port in BOT_DEBUG_PORTS:
        try:
            out = subprocess.run(["pgrep", "-f", "--", f"--remote-debugging-port={port}( |$)"],
                                 capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            return 0
        pids |= {int(p) for p in out.split() if p.isdigit()}
    pids.discard(os.getpid())
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    return len(pids)


def quit_app() -> None:
    """
    Inputs: none.
    Output: None. Shuts Agent Console down: stops the run in progress (Stop, then a forced
    stop when it has not ended after QUIT_WAIT seconds), closes the bots' Chrome windows
    (close_bot_browsers) and ends this process QUIT_EXIT_DELAY seconds later, so the
    page still gets its answer. run.sh then removes its pid / port files.
    """
    print("[GUI] Quit requested.", flush=True)
    thread = JOB["thread"]
    if job_running():
        print("[GUI] Quit: stopping the run in progress...")
        stop_ui()
        thread.join(QUIT_WAIT)
        if thread.is_alive():
            force_stop()
            thread.join(3)
    closed = close_bot_browsers()
    print(f"[GUI] Quit: closed {closed} bot Chrome window(s); shutting down.")
    timer = threading.Timer(QUIT_EXIT_DELAY, os._exit, args=(0,))
    timer.daemon = False                     # must fire even though it is the last thread
    timer.start()


def quit_ui() -> dict:
    """
    Inputs: none (the user clicked "⏻ Yes, quit").
    Output: gr.update - hides the quit question. Quits the app (quit_app): the process
    ends QUIT_EXIT_DELAY seconds later, after this answer reached the page.
    """
    quit_app()
    return gr.update(visible=False)


def _same_chat(saved_url: str, current_url: str) -> bool:
    """
    Inputs: saved_url (str) - chat URL from meta.json; current_url (str) - where the
    browser ended up after opening it.
    Output: bool - True if both have the same path (the chat still exists); False when
    the site redirected elsewhere (e.g. to its home page because the chat is gone).
    """
    return urlparse(saved_url).path.rstrip("/") == urlparse(current_url).path.rstrip("/")


async def delete_remote_chats(llm: str, urls: list[str], login: bool,
                              headless: bool) -> dict[str, tuple[str, str]]:
    """
    Inputs: llm (str) - "ChatGPT", "Claude", "Gemini" or "DeepSeek"; urls (list[str]) -
    chat URLs saved in meta.json (duplicates are visited once); login, headless (bool) -
    same meaning as in the run form (the login is forced on for a LOGIN_REQUIRED LLM).
    Output: dict[str, tuple[str, str]] - url -> (state, detail), state one of
      CHAT_DELETED - the chat was deleted (detail "")
      CHAT_ERROR   - it was not deleted; detail is the error text (a saved URL that
                     redirects elsewhere is reported as "chat not found ...")
    Starts ONE bot (one browser window), visits each URL in turn, deletes the open chat
    from Recents and closes the browser at the end. A failing URL is recorded and the
    rest of the batch continues; if the browser cannot be started, every URL gets
    CHAT_ERROR with that reason.
    """
    results: dict[str, tuple[str, str]] = {}
    unique = list(dict.fromkeys(urls))
    if not unique:
        return results

    bot = None
    try:
        bot = make_bot({"llm": llm, "prompt": "", "login": login, "headless": headless,
                        "retries": 0, "title": ""})
        await bot._initialize_provider()
    except Exception as exc:
        for url in unique:
            results[url] = (CHAT_ERROR, f"could not start the browser: {exc}")
        unique = []

    try:
        for url in unique:
            try:
                await bot.page.goto(url, wait_until="domcontentloaded")
                await bot.page.wait_for_timeout(2000)
                if not _same_chat(url, bot.page.url):
                    results[url] = (CHAT_ERROR, f"chat not found: the saved URL now "
                                                f"opens {bot.page.url}")
                    continue
                await bot.delete_current_chat_from_recents()
                results[url] = (CHAT_DELETED, "")
            except Exception as exc:
                results[url] = (CHAT_ERROR, str(exc) or exc.__class__.__name__)
    finally:
        if bot is not None:
            try:
                await bot.stop()
            except Exception as exc:
                print(f"[GUI] Error while stopping the bot: {exc}")
    return results


def remove_session_logs(session: dict, marker: str) -> None:
    """
    Inputs: session (dict) - an entry of load_sessions(); marker (str) - the LLM's
    CHAT_URL_MARKERS entry ("/c/", "/chat/", "/app/" or "/chat/s/").
    Output: None. Deletes log/<session>/ and, if its urlid matches this chat, the
    log/<chat title>/ resume token, so the deleted chat is never resumed by mistake.
    Nothing outside LOG_ROOT is touched.
    """
    root = LOG_ROOT.resolve()
    session_dir = Path(session["dir"]).resolve()
    if root in session_dir.parents:
        shutil.rmtree(session_dir, ignore_errors=True)

    url = session.get("url") or ""
    if marker not in url:
        return
    urlid = url.split(marker, 1)[1].split("/", 1)[0].split("?", 1)[0]
    try:
        token_dir = (LOG_ROOT / str(session["title"])).resolve()
        meta = token_dir / "meta.json"
        if (root in token_dir.parents and meta.is_file()
                and json.loads(meta.read_text(encoding="utf-8")).get("urlid") == urlid):
            shutil.rmtree(token_dir, ignore_errors=True)
    except (OSError, ValueError):
        pass


def delete_sessions(sessions, login, headless, force) -> str:
    """
    Inputs: sessions (list[dict] | None) - load_sessions() entries, each plus "llm" (all the
    same LLM); login, headless (bool) - browser settings from the run form; force (bool) -
    remove a log even if its remote chat could not be deleted.
    Output: str - status message, one line per session. All remote chats are deleted in ONE
    browser window (delete_remote_chats), then each session's local log is removed unless its
    remote delete failed (also when the chat could not be found) and force is off.
    Project-sync entries have no chat: only their log folder is removed, no browser is
    opened for them and the project's remote files are never touched.
    """
    if not sessions:
        return ""
    if job_running():
        return "⚠️ A run is in progress - wait for it to finish (or press Stop) before deleting."

    llm = sessions[0]["llm"]
    marker = CHAT_URL_MARKERS[llm]
    urls = [s["url"] for s in sessions
            if s.get("kind") != "sync" and marker in (s.get("url") or "")]

    results: dict[str, tuple[str, str]] = {}
    if urls:
        try:
            results = asyncio.run(delete_remote_chats(llm, urls, login, headless))
        except Exception as exc:  # e.g. the event loop itself failed
            results = {u: (CHAT_ERROR, str(exc)) for u in urls}

    lines = []
    for s in sessions:
        url = s.get("url") or ""
        state, detail = results.get(url, (CHAT_ERROR, "not attempted"))
        if s.get("kind") == "sync":
            note = "project-sync log removed (the project's files were not touched)"
        elif marker not in url:
            note = "no chat URL was saved for this session, so only the log was removed"
        elif state == CHAT_DELETED:
            note = f"the {llm} chat was deleted"
        elif not force:
            lines.append(f"❌ **{s['title']}**: could not delete the {llm} chat "
                         f"({detail}). The log was kept - tick the checkbox below "
                         "to remove it anyway.")
            continue
        else:
            note = (f"the {llm} chat could NOT be deleted ({detail}); "
                    "the log was removed anyway")
        remove_session_logs(s, marker)
        lines.append(f"🗑️ Deleted **{s['title']}**: {note}.")
    return "\n\n".join(lines)


# ===========================================================================
# Chat rendering
# ===========================================================================

def make_chatbot():
    """
    Inputs: none.
    Output: (gr.Chatbot, bool) - the chat component and whether it uses the
    {"role","content"} message format (older Gradio versions fall back to pairs).
    """
    base = dict(label="Conversation", height=680)
    # Newest-API-last: each Gradio version accepts a different set of arguments.
    variants = (
        {"type": "messages", "show_copy_button": True},  # Gradio 4.4x / 5
        {"type": "messages"},
        {"buttons": ["copy", "copy_all"]},               # Gradio 6
        {},
    )
    for extra in variants:
        try:
            return gr.Chatbot(**base, **extra), True
        except TypeError:
            continue
    return gr.Chatbot(), True


def history_rows(sessions: list[dict], selected: list[str]) -> list[list]:
    """
    Inputs: sessions (list[dict]) - entries of load_sessions(); selected (list[str]) -
    session folder names ticked for deletion.
    Output: list[list] - table rows [tick, title, started, rounds, folder name, type,
    status], where the tick is "☑" for selected sessions and "☐" for the others and type
    is "chat" or "sync". The folder name stays at index 4 (open_chat reads it there).
    """
    return [["☑" if Path(s["dir"]).name in selected else "☐", s["title"],
             fmt_time(s["time"]), s["rounds"], Path(s["dir"]).name,
             s.get("kind", "chat"), s.get("status", "")] for s in sessions]


def select_all_label(sessions: list[dict], selected: list[str], lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: sessions (list[dict]) - rows listed; selected (list[str]) - ticked folder names;
    lang (str) - language of the label.
    Output: str - "☐ Unselect all" when every listed session is ticked, else "☑ Select all".
    """
    names = {Path(s["dir"]).name for s in sessions}
    return t(lang, "unselect_all" if names and names <= set(selected) else "select_all")


def to_chat(history: list[dict], messages_format: bool) -> list:
    """
    Inputs: history (list[dict]) - {"round","ask","answer"} entries; messages_format (bool).
    Output: list - chat messages, one user bubble then one assistant bubble per round.
    """
    chat = []
    for m in history:
        ask, answer = str(m.get("ask", "")), str(m.get("answer", ""))
        if messages_format:
            chat.append({"role": "user", "content": ask})
            chat.append({"role": "assistant", "content": answer})
        else:
            chat.append((ask, answer))
    return chat


def session_chat(session: dict, messages_format: bool) -> list:
    """
    Inputs: session (dict) - a load_sessions() entry; messages_format (bool).
    Output: list - chat messages to show: for a project sync, one assistant bubble with
    its summary first; then the session's history.json rounds (if any).
    """
    chat = []
    if session.get("kind") == "sync":
        summary = sync_summary(session)
        chat.append({"role": "assistant", "content": summary} if messages_format
                    else (None, summary))
    return chat + to_chat(load_history(session["history"]), messages_format)


# ===========================================================================
# UI
# ===========================================================================

def build_ui() -> gr.Blocks:
    """
    Inputs: none.
    Output: gr.Blocks - the complete app (left bar + switchable centre pages, language
    picker at the top right). Every text starts in the language saved in
    gui/settings.json; picking another language re-labels the whole page at once.
    """
    chatbot, messages_format = make_chatbot()
    lang0 = load_lang()
    ignore0 = default_ignore()

    def T(key: str, **kw) -> str:
        """Inputs: key (str), kw - placeholders. Output: str - key's text in the start language."""
        return t(lang0, key, **kw)

    def pages(form: bool, hist: bool, chat: bool, logs: bool = False,
              tutorial: bool = False) -> tuple:
        """
        Inputs: five bools - which centre page to show (New run, AI records list, chat,
        run logs, tutorial).
        Output: tuple of gr.update() showing only the chosen centre page.
        """
        return (gr.update(visible=form), gr.update(visible=hist), gr.update(visible=chat),
                gr.update(visible=logs), gr.update(visible=tutorial))

    with gr.Blocks(title="LLM Agent Console") as demo:
        # Styles injected as a hidden HTML block: works on every Gradio version (Gradio 6
        # moved Blocks(css=...) to launch()).
        gr.HTML(f"<style>{APP_CSS}{PRESET_MODAL_CSS}{LANG_CSS}</style>", elem_id="console-css")

        sessions_state = gr.State([])
        llm_state = gr.State("ChatGPT")
        session_state = gr.State(None)
        pending_state = gr.State(None)
        selected_state = gr.State([])  # session folder names ticked for deletion
        paths_open = gr.State(True)
        inputs_open = gr.State(True)  # the input group (root, Include, Ignore) is shown
        prompt_open = gr.State(True)
        ignore_auto = gr.State(ignore0)  # the Ignore field's last automatic value
        preset_switch = gr.State(False)  # loading a preset just flipped the card to project mode
        last_preset = gr.State("")       # name of the preset loaded (or saved) last
        preset_view = gr.State(None)     # the Load window's groups (preset_view_data)
        logs_state = gr.State([])        # run logs listed on the 📜 Show log page
        log_open_state = gr.State(None)  # id of the run log opened in its viewer

        # ---------------- top bar: language picker on the right ----------------
        with gr.Row(equal_height=True, elem_id="top-bar"):
            with gr.Column(scale=1):
                pass
            lang_in = gr.Dropdown(LANG_CHOICES, value=lang0, label=T("lang_label"),
                                  scale=0, min_width=150, interactive=True, elem_id="lang-pick")

        with gr.Row(equal_height=False):
            # ---------------- left bar ----------------
            with gr.Column(scale=1, min_width=210):
                logo = logo_html()
                if logo:
                    gr.HTML(logo)
                app_title_md = gr.Markdown(T("app_title"))
                new_btn = gr.Button(T("new_run"), variant="primary")
                # AI records: one button per LLM; the section folds away with its header.
                with gr.Accordion(T("records_label"), open=True,
                                  elem_id="records-acc") as records_acc:
                    llm_btns = {name: gr.Button(name) for name in LLMS}
                logs_btn = gr.Button(T("show_log"), elem_id="logs-btn")
                tutorial_btn = gr.Button(T("tutorial"), elem_id="tutorial-btn")
                quit_btn = gr.Button(T("quit"), variant="stop", size="sm", elem_id="quit-btn")
                # Shown by ⏻ Quit: the question and its answers, all in the page (no
                # browser dialog), so "Yes" goes straight to the server.
                with gr.Column(visible=False) as quit_box:
                    quit_ask_md = gr.Markdown(T("quit_ask"))
                    with gr.Row():
                        quit_yes_btn = gr.Button(T("quit_yes"), variant="stop", size="sm")
                        quit_no_btn = gr.Button(T("cancel"), size="sm")

            # ---------------- centre ----------------
            with gr.Column(scale=5):
                # ---- page 1: new run ----
                with gr.Group(visible=True) as form_page:
                    form_head = gr.Markdown(T("head_normal"))
                    with gr.Row():
                        save_preset_btn = gr.Button(T("save_preset"), size="sm", scale=0)
                        load_preset_btn = gr.Button(T("load_preset"), size="sm", scale=0)
                    # Shown by "Save preset": type a name, pick (or type) a group, then
                    # Save (or press Enter in the name).
                    with gr.Row(visible=False) as preset_name_row:
                        preset_name_in = gr.Textbox(label=T("preset_name"), lines=1, max_lines=1,
                                                    scale=3, placeholder=T("preset_name_ph"))
                        preset_group_in = gr.Dropdown(
                            choices=[DEFAULT_PRESET_GROUP, TEST_PRESET_GROUP],
                            value=DEFAULT_PRESET_GROUP, allow_custom_value=True,
                            label=T("preset_group"), info=T("preset_group_info"), scale=2)
                        preset_save_ok = gr.Button(T("save"), variant="primary", size="sm",
                                                   scale=0, min_width=80)
                        preset_save_cancel = gr.Button(T("cancel"), size="sm", scale=0,
                                                       min_width=80)
                    preset_status = gr.Markdown("")
                    with gr.Row():
                        llm_in = gr.Radio(list(LLMS), value="ChatGPT", label=T("llm"))
                        mode_in = gr.Radio(mode_choices(lang0), value=NORMAL_MODE, label=T("mode"),
                                           visible=False, elem_id="mode-switch")
                    with gr.Column(elem_id="run-card"):
                        # lines >= 2: Enter adds a new line (a 1-line box submits on Enter).
                        task_in = gr.Textbox(label=T("task"), lines=TASK_LINES, max_lines=15,
                                             placeholder=T("task_ph"))
                        with gr.Row():
                            paths_btn = gr.Button("▾", size="sm", scale=0, min_width=44)
                            with gr.Column(visible=True) as paths_box:
                                # The input group (root + its Include / Ignore) collapses with
                                # its own ▾ button to one summary line (inputs_md).
                                with gr.Row():
                                    inputs_btn = gr.Button("▾", size="sm", scale=0, min_width=44)
                                    inputs_md = gr.Markdown(inputs_summary("", [], ignore0, lang0),
                                                            visible=False, elem_id="inputs-summary")
                                    with gr.Column(visible=True) as inputs_box:
                                        with gr.Row():
                                            root_in = gr.Textbox(label=T("root"), lines=1,
                                                                 max_lines=4, scale=4,
                                                                 placeholder=T("root_ph"))
                                            root_browse = gr.Button("📂", size="sm", scale=0,
                                                                    min_width=44)
                                        # Sub-rows of the root, as chips with a ×: what the LLM
                                        # sees (Include, blue) and what the run leaves alone
                                        # (Ignore, red); both are matched inside the root.
                                        with gr.Row(elem_id="include-row"):
                                            include_in = gr.Dropdown(
                                                choices=list(INCLUDE_SUGGESTIONS), value=[],
                                                multiselect=True, allow_custom_value=True,
                                                label=T("include"), info=T("include_ph"), scale=4,
                                                elem_id="include-chips")
                                            include_clear = gr.Button("✕", size="sm", scale=0,
                                                                      min_width=44)
                                        with gr.Row(elem_id="ignore-row"):
                                            ignore_in = gr.Dropdown(
                                                choices=list(dict.fromkeys(
                                                    [*IGNORE_SUGGESTIONS, *ignore0])),
                                                value=ignore0, multiselect=True,
                                                allow_custom_value=True, label=T("ignore"),
                                                info=T("ignore_ph"), scale=4,
                                                elem_id="ignore-chips")
                                            ignore_reset = gr.Button("↺", size="sm", scale=0,
                                                                     min_width=44)
                                # Where the run works: empty = the root (in place).
                                with gr.Row():
                                    output_in = gr.Textbox(label=T("output"), lines=1, max_lines=4,
                                                           scale=4, placeholder=T("output_ph"))
                                    output_browse = gr.Button("📂", size="sm", scale=0, min_width=44)
                                title_in = gr.Textbox(label=T("title"), lines=1, max_lines=4,
                                                      placeholder=T("title_ph"))
                                sync_in = gr.Textbox(label=T("sync"), lines=3, max_lines=12,
                                                     visible=False, placeholder=T("sync_ph"))
                                hint = gr.Markdown(form_hint(NORMAL_MODE, lang0))
                        with gr.Row():
                            prompt_btn = gr.Button("▾", size="sm", scale=0, min_width=44)
                            with gr.Column(visible=True) as prompt_box:
                                prompt_in = gr.Textbox(label=T("prompt"), lines=PROMPT_LINES,
                                                       max_lines=20, value=default_prompt(lang0))
                                reset_btn = gr.Button(T("reset_prompt"), size="sm")
                    with gr.Row():
                        # "Login to LLM": the form starts on ChatGPT, which may run without
                        # it; on_llm_login locks it on for the LOGIN_REQUIRED LLMs.
                        login_in = gr.Checkbox(value=True, label=T("login"))
                        headless_in = gr.Checkbox(value=False, label=T("headless"))
                        delete_in = gr.Checkbox(value=False, label=T("delete_chat"))
                        docker_in = gr.Checkbox(value=False, label=T("docker"))
                        rounds_in = gr.Number(value=3, precision=0, minimum=1, label=T("rounds"))
                        retries_in = gr.Number(value=6, precision=0, minimum=0, label=T("retries"))
                    with gr.Row():
                        run_btn = gr.Button(T("run"), variant="primary")
                        stop_btn = gr.Button(T("stop"), variant="stop")
                    status = gr.Markdown(T("idle"))
                    log_out = gr.Textbox(label=T("log"), lines=14, max_lines=14,
                                         interactive=False, autoscroll=True)

                # ---- page 2: titles of one LLM ----
                with gr.Group(visible=False) as hist_page:
                    hist_title = gr.Markdown(T("hist_heading", llm=""))
                    hist_sub = gr.Markdown("")
                    # Select all / Delete / Confirm / Cancel sit side by side ABOVE the table.
                    with gr.Row():
                        sel_all_btn = gr.Button(T("select_all"), size="sm", scale=0)
                        del_btn = gr.Button(T("delete_sel", n=0), variant="stop",
                                            size="sm", scale=0)
                        confirm_btn = gr.Button(T("confirm_delete"), variant="stop",
                                                size="sm", scale=0, visible=False)
                        cancel_btn = gr.Button(T("cancel"), size="sm", scale=0, visible=False)
                    confirm_md = gr.Markdown("")
                    force_in = gr.Checkbox(value=False, label=T("force"))
                    del_status = gr.Markdown("")
                    hist_df = gr.Dataframe(
                        headers=["Del", "Title", "Started", "Rounds", "Session", "Type",
                                 "Status"],
                        datatype=["str", "str", "str", "number", "str", "str", "str"],
                        value=[], interactive=False, wrap=True,
                    )
                    hist_refresh = gr.Button(T("refresh"), size="sm")

                # ---- page 3: chat ----
                with gr.Group(visible=False) as chat_page:
                    with gr.Row():
                        back_btn = gr.Button(T("back"), size="sm", scale=0)
                        chat_refresh = gr.Button(T("refresh"), size="sm", scale=0)
                    chat_title = gr.Markdown("")
                    chatbot.render()

                # ---- page 4: run logs (📜 Show log) ----
                with gr.Group(visible=False) as logs_page:
                    logs_title = gr.Markdown(T("logs_heading"))
                    logs_sub = gr.Markdown("")
                    with gr.Row():
                        logs_refresh = gr.Button(T("refresh"), size="sm", scale=0)
                        log_del_btn = gr.Button(T("log_delete"), variant="stop", size="sm",
                                                scale=0)
                        log_del_yes = gr.Button(T("confirm_delete"), variant="stop", size="sm",
                                                scale=0, visible=False)
                        log_del_no = gr.Button(T("cancel"), size="sm", scale=0, visible=False)
                    log_del_md = gr.Markdown("")
                    logs_df = gr.Dataframe(
                        headers=["Started", "LLM", "Task", "Result", "Duration", "Log"],
                        datatype=["str"] * 6, value=[], interactive=False, wrap=True,
                    )
                    log_view_head = gr.Markdown(T("log_view_none"))
                    log_view = gr.Textbox(label=T("log"), lines=22, max_lines=22,
                                          interactive=False, autoscroll=True)

                # ---- page 5: tutorial (📖 Tutorial; gui/tutorial.py) ----
                with gr.Column(visible=False) as tutorial_page:
                    tutorial_view = gr.HTML(tutorial_html(lang0))

        # ---- "Load preset" window: floats over the page (PRESET_MODAL_CSS) ----
        with gr.Column(visible=False, elem_id="preset-modal", variant="panel") as preset_modal:
            load_head_md = gr.Markdown(T("load_preset_head"))
            preset_note = gr.Markdown("")
            preset_list_md = gr.Markdown(T("preset_list"))

            # One collapsible folder per group, each with its presets as a Radio. Rebuilt
            # whenever preset_view changes (every opening of the window, every delete) or
            # the language does. The handlers it wires (config_for_preset, apply_preset)
            # are defined further down in build_ui; they exist by the time this runs.
            @gr.render(inputs=[preset_view, lang_in],
                       triggers=[preset_view.change, lang_in.change])
            def render_preset_groups(view, lang):
                """
                Inputs: view (dict | None) - preset_view_data(); lang (str).
                Output: None. Builds one gr.Accordion per group (open: view["open"]) holding
                a Radio of its presets; picking one loads it like before: config_for_preset
                (switch to the Claude project card when needed), then apply_preset.
                """
                if not view or not view.get("groups"):
                    return
                for group, items in view["groups"]:
                    with gr.Accordion(t(lang, "preset_group_head", group=group, n=len(items)),
                                      open=group == view.get("open"),
                                      elem_classes=["preset-group"]):
                        pick = gr.Radio(choices=[(label, name) for label, name in items],
                                        value=None, show_label=False, container=False)
                    pick.input(
                        config_for_preset, inputs=[pick, llm_in, mode_in, lang_in],
                        outputs=[preset_modal, llm_in, mode_in, sync_in, title_in, form_head,
                                 hint, preset_switch],
                    ).then(
                        apply_preset,
                        inputs=[pick, lang_in, ignore_auto, last_preset, preset_switch],
                        outputs=[preset_modal, preset_note] + preset_inputs
                        + [hint, preset_status, ignore_auto, last_preset],
                    )

            with gr.Row():
                preset_del_pick = gr.Dropdown(choices=[], value=[], multiselect=True,
                                              label=T("preset_del_label"), scale=4)
                preset_del_btn = gr.Button(T("preset_del_btn"), variant="stop", size="sm",
                                           scale=0, min_width=110)
            # Shown by 🗑 Delete: which presets go, Confirm / Cancel (no browser dialog).
            with gr.Row(visible=False) as preset_del_row:
                preset_del_ask_md = gr.Markdown("")
                preset_del_yes = gr.Button(T("confirm_delete"), variant="stop", size="sm",
                                           scale=0, min_width=130)
                preset_del_no = gr.Button(T("cancel"), size="sm", scale=0, min_width=90)
            preset_close = gr.Button(T("close"), size="sm")

        page_outputs = [form_page, hist_page, chat_page, logs_page, tutorial_page]

        # ---------------- small text helpers (language-aware) ----------------
        def title_update(lang: str, mode: str):
            """
            Inputs: lang (str); mode (str).
            Output: gr.update for the Title field: "Project name (required)" in project
            mode, "Title (optional)" otherwise, with the matching placeholder.
            """
            if mode == PROJECT_MODE:
                return gr.update(label=t(lang, "project_name"),
                                 placeholder=t(lang, "project_name_ph"))
            return gr.update(label=t(lang, "title"), placeholder=t(lang, "title_ph"))

        def run_btn_update(lang: str, llm: str, mode: str, task: str):
            """
            Inputs: lang, llm, mode, task (str) - current form values.
            Output: gr.update for the run button: "🔄 Sync files" in Claude project mode
            with an empty task (Run then only syncs), "Run" otherwise.
            """
            return gr.update(value=t(lang, "sync_btn" if is_sync_only(llm, mode, task) else "run"))

        def hist_sub_text(lang: str, llm: str, sessions: list[dict]) -> str:
            """
            Inputs: lang (str); llm (str); sessions (list[dict]) - rows listed.
            Output: str - the history page's subtitle (counts, or the empty-list note).
            """
            if not sessions:
                return t(lang, "hist_empty", llm=llm)
            n_sync = sum(1 for s in sessions if s.get("kind") == "sync")
            return t(lang, "hist_sub", chats=len(sessions) - n_sync, syncs=n_sync)

        def logs_sub_text(lang: str, logs: list[dict]) -> str:
            """
            Inputs: lang (str); logs (list[dict]) - run logs listed.
            Output: str - the run-log page's subtitle (count and folder, or the empty note).
            """
            if not logs:
                return t(lang, "logs_empty")
            return t(lang, "logs_sub", n=len(logs), dir=RUN_LOG_DIR)

        # ---------------- language ----------------
        def apply_lang(lang, llm, mode, task, prompt, hist_llm, sessions, selected,
                       logs, open_log_id):
            """
            Inputs: lang (str) - newly picked language; llm, mode, task (str) - form values
            (they decide the mode-dependent texts); prompt (str) - the Agent prompt field;
            hist_llm (str), sessions (list[dict]), selected (list[str]) - the history
            page's state; logs (list[dict]), open_log_id (str | None) - the run-log page's
            state.
            Output: dict component -> update re-labelling every page in that language
            (values the user typed are kept; the Agent prompt switches to the preset in
            the new language only while it still holds an unedited preset). Saves the
            choice to gui/settings.json. The Load window's group folders re-render by
            themselves (render_preset_groups listens to the language too).
            """
            save_lang(lang)
            L = lambda key, **kw: t(lang, key, **kw)
            sessions, selected, logs = sessions or [], selected or [], logs or []
            return {
                lang_in: gr.update(label=L("lang_label")),
                app_title_md: L("app_title"),
                new_btn: gr.update(value=L("new_run")),
                records_acc: gr.update(label=L("records_label")),
                logs_btn: gr.update(value=L("show_log")),
                tutorial_btn: gr.update(value=L("tutorial")),
                tutorial_view: tutorial_html(lang),
                form_head: L("head_project" if mode == PROJECT_MODE else "head_normal"),
                save_preset_btn: gr.update(value=L("save_preset")),
                load_preset_btn: gr.update(value=L("load_preset")),
                preset_name_in: gr.update(label=L("preset_name"), placeholder=L("preset_name_ph")),
                preset_group_in: gr.update(label=L("preset_group"), info=L("preset_group_info")),
                preset_save_ok: gr.update(value=L("save")),
                preset_save_cancel: gr.update(value=L("cancel")),
                llm_in: gr.update(label=L("llm")),
                mode_in: gr.update(label=L("mode"), choices=mode_choices(lang)),
                task_in: gr.update(label=L("task"), placeholder=L("task_ph")),
                root_in: gr.update(label=L("root"), placeholder=L("root_ph")),
                include_in: gr.update(label=L("include"), info=L("include_ph")),
                ignore_in: gr.update(label=L("ignore"), info=L("ignore_ph")),
                output_in: gr.update(label=L("output"), placeholder=L("output_ph")),
                title_in: title_update(lang, mode),
                sync_in: gr.update(label=L("sync"), placeholder=L("sync_ph")),
                hint: form_hint(mode, lang),
                prompt_in: (gr.update(label=L("prompt"), value=default_prompt(lang))
                            if is_default_prompt(prompt)
                            else gr.update(label=L("prompt"))),
                reset_btn: gr.update(value=L("reset_prompt")),
                login_in: login_update(llm, lang),
                headless_in: gr.update(label=L("headless")),
                delete_in: gr.update(label=L("delete_chat")),
                docker_in: gr.update(label=L("docker")),
                rounds_in: gr.update(label=L("rounds")),
                retries_in: gr.update(label=L("retries")),
                run_btn: run_btn_update(lang, llm, mode, task),
                stop_btn: gr.update(value=L("stop")),
                quit_btn: gr.update(value=L("quit")),
                log_out: gr.update(label=L("log")),
                hist_title: L("hist_heading", llm=hist_llm),
                hist_sub: hist_sub_text(lang, hist_llm, sessions),
                sel_all_btn: gr.update(value=select_all_label(sessions, selected, lang)),
                del_btn: gr.update(value=L("delete_sel", n=len(selected))),
                confirm_btn: gr.update(value=L("confirm_delete")),
                cancel_btn: gr.update(value=L("cancel")),
                force_in: gr.update(label=L("force")),
                hist_refresh: gr.update(value=L("refresh")),
                back_btn: gr.update(value=L("back")),
                chat_refresh: gr.update(value=L("refresh")),
                chatbot: gr.update(label=L("conversation")),
                logs_title: L("logs_heading"),
                logs_sub: logs_sub_text(lang, logs),
                logs_refresh: gr.update(value=L("refresh")),
                log_del_btn: gr.update(value=L("log_delete")),
                log_del_yes: gr.update(value=L("confirm_delete")),
                log_del_no: gr.update(value=L("cancel")),
                log_view_head: run_log_head(find_run_log(logs, open_log_id), lang),
                log_view: gr.update(label=L("log")),
                load_head_md: L("load_preset_head"),
                preset_list_md: L("preset_list"),
                preset_close: gr.update(value=L("close")),
                preset_del_pick: gr.update(label=L("preset_del_label")),
                preset_del_btn: gr.update(value=L("preset_del_btn")),
                preset_del_yes: gr.update(value=L("confirm_delete")),
                preset_del_no: gr.update(value=L("cancel")),
                quit_ask_md: L("quit_ask"),
                quit_yes_btn: gr.update(value=L("quit_yes")),
                quit_no_btn: gr.update(value=L("cancel")),
            }

        lang_outputs = [lang_in, app_title_md, new_btn, records_acc, logs_btn, tutorial_btn,
                        tutorial_view, form_head, save_preset_btn,
                        load_preset_btn, preset_name_in, preset_group_in, preset_save_ok,
                        preset_save_cancel,
                        llm_in, mode_in, task_in, root_in, output_in, include_in, ignore_in,
                        title_in,
                        sync_in, hint, prompt_in, reset_btn, login_in, headless_in, delete_in,
                        docker_in,
                        rounds_in, retries_in, run_btn, stop_btn, log_out, hist_title,
                        hist_sub, sel_all_btn, del_btn, confirm_btn, cancel_btn, force_in,
                        hist_refresh, back_btn, chat_refresh, chatbot, logs_title, logs_sub,
                        logs_refresh, log_del_btn, log_del_yes, log_del_no, log_view_head,
                        log_view, load_head_md,
                        preset_list_md, preset_close, quit_btn, preset_del_pick, preset_del_btn,
                        preset_del_yes, preset_del_no, quit_ask_md, quit_yes_btn, quit_no_btn]
        lang_in.change(apply_lang,
                       inputs=[lang_in, llm_in, mode_in, task_in, prompt_in,
                               llm_state, sessions_state, selected_state,
                               logs_state, log_open_state],
                       outputs=lang_outputs)

        # ---------------- navigation ----------------
        def go_form():
            """Inputs: none. Output: page visibility updates showing the New run page."""
            return pages(True, False, False)

        def go_tutorial():
            """Inputs: none. Output: page visibility updates showing the Tutorial page."""
            return pages(False, False, False, False, True)

        def go_history(llm: str, lang: str = DEFAULT_LANG):
            """
            Inputs: llm (str) - "ChatGPT", "Claude", "Gemini" or "DeepSeek"; lang (str) -
            language.
            Output: page updates + heading, subtitle, title table rows, session list, llm,
            cleared selection, Delete/Confirm/Cancel/Select-all button states, cleared
            confirmation text and pending list.
            """
            sessions = load_sessions(LLMS[llm])
            # Selection and any pending confirmation are reset every time the list is rebuilt.
            return (*pages(False, True, False), t(lang, "hist_heading", llm=llm),
                    hist_sub_text(lang, llm, sessions),
                    history_rows(sessions, []), sessions, llm,
                    [], gr.update(value=t(lang, "delete_sel", n=0)),
                    gr.update(visible=False), gr.update(visible=False), "", None,
                    gr.update(value=select_all_label(sessions, [], lang)))

        hist_outputs = page_outputs + [hist_title, hist_sub, hist_df, sessions_state, llm_state,
                                       selected_state, del_btn, confirm_btn, cancel_btn,
                                       confirm_md, pending_state, sel_all_btn]

        def open_chat(sessions, llm, selected, lang, evt: gr.SelectData):
            """
            Inputs: sessions (list[dict]) - rows currently listed; llm (str);
            selected (list[str]) - folder names ticked for deletion; lang (str);
            evt (gr.SelectData) - the clicked table cell.
            Output: page updates + chat heading, chat messages, opened session, table rows,
            selection, the Delete button label and the Select-all button label. Clicking the
            ☐/☑ cell toggles that row's tick; clicking anywhere else on the row opens the
            conversation.
            """
            row = getattr(evt, "row_value", None)
            session = None
            if row and len(row) >= 5:
                session = next((s for s in sessions if Path(s["dir"]).name == row[4]), None)
            if session is None:
                idx = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
                session = sessions[idx] if 0 <= idx < len(sessions) else None
            # table, selection, Delete button, Select-all button unchanged
            keep = (gr.update(), selected, gr.update(), gr.update())
            if session is None:
                return (*pages(False, True, False), gr.update(), gr.update(), gr.update(), *keep)

            col = evt.index[1] if isinstance(evt.index, (list, tuple)) and len(evt.index) > 1 else 1
            # The tick cell: detect it by column OR by its value, whichever this Gradio version gives.
            if col == 0 or getattr(evt, "value", None) in ("☐", "☑"):
                name = Path(session["dir"]).name
                selected = ([n for n in selected if n != name] if name in selected
                            else list(selected) + [name])
                return (*pages(False, True, False), gr.update(), gr.update(), gr.update(),
                        history_rows(sessions, selected), selected,
                        gr.update(value=t(lang, "delete_sel", n=len(selected))),
                        gr.update(value=select_all_label(sessions, selected, lang)))

            heading = (f"### {session['title']}\n"
                       f"{fmt_time(session['time'])} · {t(lang, 'rounds_n', n=session['rounds'])}"
                       f" · `{session['dir']}`")
            chat = session_chat(session, messages_format)
            return (*pages(False, False, True), heading, chat, session, *keep)

        def toggle_select_all(sessions, selected, lang):
            """
            Inputs: sessions (list[dict]) - rows listed; selected (list[str]) - ticked
            folder names; lang (str).
            Output: table rows, new selection, Delete button label, Select-all button label.
            Ticks every listed session, or clears the ticks when all are already ticked.
            """
            names = [Path(s["dir"]).name for s in sessions]
            new = [] if names and set(names) <= set(selected) else names
            return (history_rows(sessions, new), new,
                    gr.update(value=t(lang, "delete_sel", n=len(new))),
                    gr.update(value=select_all_label(sessions, new, lang)))

        def refresh_chat(session):
            """
            Inputs: session (dict | None) - the open conversation.
            Output: chat messages re-read from history.json (a run may still be adding rounds).
            """
            if not session:
                return gr.update()
            return session_chat(session, messages_format)

        def reset_prompt(lang: str):
            """Inputs: lang (str). Output: str - the combined prompt in that language."""
            return default_prompt(lang)

        def refresh_ignore(root_s: str, ignore: list, auto: list):
            """
            Inputs: root_s (str) - the Input root folder field; ignore (list[str]) - the
            Ignore chips; auto (list[str]) - their last automatic value.
            Output: (Ignore picker update, new auto value). While the picker still holds
            the automatic value (the user has not added or removed a chip), it gets the
            default chips for the languages found in the root now; an edited list is left
            alone.
            """
            if chip_values(ignore) != chip_values(auto):
                return gr.update(), auto
            new = default_ignore(input_kinds(root_s))
            return chips_update(new, IGNORE_SUGGESTIONS), new

        def reset_ignore(root_s: str):
            """
            Inputs: root_s (str) - the Input root folder field.
            Output: (Ignore picker update, new auto value) - the default chips for the
            languages found in the root; the list counts as unedited again.
            """
            new = default_ignore(input_kinds(root_s))
            return chips_update(new, IGNORE_SUGGESTIONS), new

        def clear_include():
            """Inputs: none. Output: gr.update - the Include picker emptied (= everything)."""
            return chips_update([], INCLUDE_SUGGESTIONS)

        def on_llm_change(llm: str, mode: str):
            """
            Inputs: llm (str) - newly selected LLM; mode (str) - current Claude mode.
            Output: gr.update for the mode switch: shown (its value untouched, so a preset
            that sets LLM and mode together keeps its mode) for Claude; hidden and reset to
            Normal for the others, which flips the card back.
            """
            if llm == "Claude":
                return gr.update(visible=True)
            return gr.update(visible=False, value=NORMAL_MODE)

        def on_llm_login(llm: str, lang: str):
            """
            Inputs: llm (str) - newly selected LLM; lang (str).
            Output: gr.update for the "Login to LLM" box (login_update): ticked and locked
            for Claude / DeepSeek (LOGIN_REQUIRED), clickable again for ChatGPT / Gemini.
            """
            return login_update(llm, lang)

        def on_mode_change(mode: str, lang: str):
            """
            Inputs: mode (str) - NORMAL_MODE or PROJECT_MODE; lang (str).
            Output: updates for the sync field (shown in project mode), the title field
            (label becomes "Project name (required)"), the form heading and the hint.
            Waits FLIP_SWAP_DELAY first so the fields change while FLIP_JS has the card
            edge-on.
            """
            time.sleep(FLIP_SWAP_DELAY)
            project = mode == PROJECT_MODE
            head = t(lang, "head_project" if project else "head_normal")
            return (gr.update(visible=project), title_update(lang, mode), head,
                    form_hint(mode, lang))

        new_btn.click(go_form, outputs=page_outputs)
        tutorial_btn.click(go_tutorial, outputs=page_outputs)
        for name, btn in llm_btns.items():
            btn.click(lambda lang, n=name: go_history(n, lang), inputs=lang_in,
                      outputs=hist_outputs)
        hist_refresh.click(go_history, inputs=[llm_state, lang_in], outputs=hist_outputs)
        back_btn.click(go_history, inputs=[llm_state, lang_in], outputs=hist_outputs)
        hist_df.select(open_chat, inputs=[sessions_state, llm_state, selected_state, lang_in],
                       outputs=page_outputs + [chat_title, chatbot, session_state,
                                               hist_df, selected_state, del_btn, sel_all_btn])
        sel_all_btn.click(toggle_select_all, inputs=[sessions_state, selected_state, lang_in],
                          outputs=[hist_df, selected_state, del_btn, sel_all_btn])

        def ask_delete(sessions, llm, selected, lang):
            """
            Inputs: sessions (list[dict]) - rows listed; llm (str); selected (list[str]) -
            ticked folder names; lang (str).
            Output: Confirm button, Cancel button, confirmation text, pending sessions, status.
            Shows the Confirm/Cancel buttons next to Delete; nothing is deleted yet.
            """
            chosen = [{**s, "llm": llm} for s in sessions if Path(s["dir"]).name in selected]
            if not chosen:
                return (gr.update(visible=False), gr.update(visible=False), "", None,
                        t(lang, "tick_first"))
            titles = "\n".join(f"- {s['title']} ({fmt_time(s['time'])}, {s.get('kind', 'chat')})"
                               for s in chosen)
            n_sync = sum(1 for s in chosen if s.get("kind") == "sync")
            ask = t(lang, "ask_delete", n=len(chosen), llm=llm, syncs=n_sync, titles=titles)
            return gr.update(visible=True), gr.update(visible=True), ask, chosen, ""

        def cancel_delete():
            """Inputs: none. Output: hides Confirm/Cancel, clears the text and pending list."""
            return gr.update(visible=False), gr.update(visible=False), "", None

        def confirm_delete(pending, llm, login, headless, force, lang):
            """
            Inputs: pending (list[dict] | None) - sessions chosen in ask_delete(); llm (str);
            login, headless, force (bool) - browser settings and the force checkbox; lang (str).
            Output: refreshed title table (via go_history, which also clears the selection and
            hides Confirm/Cancel) plus a status message listing each deletion's result.
            """
            message = delete_sessions(pending, login, headless, force)
            return (*go_history(llm, lang), message)

        del_btn.click(ask_delete, inputs=[sessions_state, llm_state, selected_state, lang_in],
                      outputs=[confirm_btn, cancel_btn, confirm_md, pending_state, del_status])
        cancel_btn.click(cancel_delete,
                         outputs=[confirm_btn, cancel_btn, confirm_md, pending_state])
        confirm_btn.click(confirm_delete,
                          inputs=[pending_state, llm_state, login_in, headless_in, force_in,
                                  lang_in],
                          outputs=hist_outputs + [del_status])
        chat_refresh.click(refresh_chat, inputs=session_state, outputs=chatbot)

        # ---------------- 📜 Show log: the run-log history ----------------
        def go_logs(lang: str, open_id: str | None = None, note: str = ""):
            """
            Inputs: lang (str); open_id (str | None) - the run log open in the viewer (it is
            re-read, so a running log shows its newest output); note (str) - message shown
            under the buttons.
            Output: page updates (the run-log page) + subtitle, table rows, the log list,
            hidden Confirm / Cancel, the note, the open log's id (None when it is gone),
            the viewer's heading and text.
            """
            logs = load_run_logs()
            entry = find_run_log(logs, open_id)
            return (*pages(False, False, False, True), logs_sub_text(lang, logs),
                    run_log_rows(logs, lang), logs,
                    gr.update(visible=False), gr.update(visible=False), note,
                    entry["id"] if entry else None, run_log_head(entry, lang),
                    read_run_log(entry, lang))

        logs_outputs = page_outputs + [logs_sub, logs_df, logs_state, log_del_yes, log_del_no,
                                       log_del_md, log_open_state, log_view_head, log_view]

        def open_log(logs, lang, evt: gr.SelectData):
            """
            Inputs: logs (list[dict]) - run logs listed; lang (str); evt (gr.SelectData) -
            the clicked table cell.
            Output: (open log id, viewer heading, viewer text, Confirm, Cancel, note) - the
            clicked run's log opened in the viewer (any pending delete question is closed).
            """
            hide = gr.update(visible=False)
            row = getattr(evt, "row_value", None)
            entry = find_run_log(logs, row[5]) if row and len(row) >= 6 else None
            if entry is None:
                idx = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
                entry = logs[idx] if isinstance(idx, int) and 0 <= idx < len(logs) else None
            if entry is None:
                return gr.update(), gr.update(), gr.update(), hide, hide, ""
            return (entry["id"], run_log_head(entry, lang), read_run_log(entry, lang),
                    hide, hide, "")

        def ask_delete_log(logs, open_id, lang):
            """
            Inputs: logs (list[dict]); open_id (str | None) - the opened log; lang (str).
            Output: (Confirm, Cancel, note) - Confirm / Cancel shown with the question, or
            hidden with the reason when no log is open or it belongs to the running run.
            Nothing is deleted yet.
            """
            hide, show = gr.update(visible=False), gr.update(visible=True)
            entry = find_run_log(logs, open_id)
            if entry is None:
                return hide, hide, t(lang, "log_pick_first")
            if run_log_state(entry) == "running":
                return hide, hide, t(lang, "log_running_nodelete")
            return show, show, t(lang, "log_delete_ask", title=run_log_task(entry, lang),
                                 started=entry.get("started", ""))

        def do_delete_log(logs, open_id, lang):
            """
            Inputs: logs (list[dict]); open_id (str | None) - the opened log (Confirm was
            clicked); lang (str).
            Output: go_logs() updates - the list re-read after deleting the log's two files
            (delete_run_log), the viewer cleared, a note saying what happened.
            """
            entry = find_run_log(logs, open_id)
            if entry is None:
                return go_logs(lang, None, t(lang, "log_pick_first"))
            if run_log_state(entry) == "running":
                return go_logs(lang, open_id, t(lang, "log_running_nodelete"))
            key = "log_deleted" if delete_run_log(entry) else "log_delete_err"
            return go_logs(lang, None, t(lang, key, title=run_log_task(entry, lang)))

        logs_btn.click(go_logs, inputs=[lang_in, log_open_state], outputs=logs_outputs)
        logs_refresh.click(go_logs, inputs=[lang_in, log_open_state], outputs=logs_outputs)
        logs_df.select(open_log, inputs=[logs_state, lang_in],
                       outputs=[log_open_state, log_view_head, log_view, log_del_yes,
                                log_del_no, log_del_md])
        log_del_btn.click(ask_delete_log, inputs=[logs_state, log_open_state, lang_in],
                          outputs=[log_del_yes, log_del_no, log_del_md])
        log_del_yes.click(do_delete_log, inputs=[logs_state, log_open_state, lang_in],
                          outputs=logs_outputs)
        log_del_no.click(lambda: (gr.update(visible=False), gr.update(visible=False), ""),
                         outputs=[log_del_yes, log_del_no, log_del_md])

        reset_btn.click(reset_prompt, inputs=lang_in, outputs=prompt_in)

        # ---- root / output pickers, and the Ignore defaults that follow the root ----
        ignore_refresh = dict(fn=refresh_ignore,
                              inputs=[root_in, ignore_in, ignore_auto],
                              outputs=[ignore_in, ignore_auto])
        root_in.blur(**ignore_refresh)
        root_browse.click(browse_folder, inputs=root_in,
                          outputs=root_in).then(**ignore_refresh)
        output_browse.click(browse_folder, inputs=output_in, outputs=output_in)
        ignore_reset.click(reset_ignore, inputs=root_in,
                           outputs=[ignore_in, ignore_auto])

        # ---- collapse / expand the input group (root, Include, Ignore) ----
        def toggle_inputs(is_open: bool, root_s: str, include: list, ignore: list, lang: str):
            """
            Inputs: is_open (bool) - whether the input group is shown; root_s (str), include,
            ignore (list[str]) - its values; lang (str).
            Output: (new open flag, group visibility, summary line update, new arrow). A
            collapsed group is replaced by one line naming the root and its pattern counts.
            """
            now_open = not is_open
            return (now_open, gr.update(visible=now_open),
                    gr.update(visible=not now_open,
                              value=inputs_summary(root_s, include, ignore, lang)),
                    gr.update(value="▾" if now_open else "▸"))

        def refresh_summary(root_s: str, include: list, ignore: list, lang: str):
            """
            Inputs: root_s (str), include, ignore (list[str]) - the input group's values;
            lang (str).
            Output: gr.update - the collapsed summary line re-written (it stays current when
            a preset or the language changes the group while it is collapsed).
            """
            return gr.update(value=inputs_summary(root_s, include, ignore, lang))

        inputs_btn.click(toggle_inputs, inputs=[inputs_open, root_in, include_in, ignore_in, lang_in],
                         outputs=[inputs_open, inputs_box, inputs_md, inputs_btn])
        for field in (root_in, include_in, ignore_in, lang_in):
            field.change(refresh_summary, inputs=[root_in, include_in, ignore_in, lang_in],
                         outputs=inputs_md, show_progress="hidden")
        include_clear.click(clear_include, outputs=include_in)

        # ---------------- presets ----------------
        preset_inputs = [llm_in, task_in, root_in, output_in, title_in, prompt_in, login_in,
                         headless_in, delete_in, rounds_in, retries_in, mode_in, sync_in,
                         ignore_in, include_in, docker_in]

        def open_save_preset(last: str, title: str):
            """
            Inputs: last (str) - the name of the preset loaded (or saved) last in this page;
            title (str) - the Title / Project name field.
            Output: name bar shown, its prefilled name, the Group picker (every existing
            group offered, set to the last preset's group, else "misc") and a cleared preset
            status. The name is the last preset's (so Save updates it in one click), else
            the title, else empty.
            """
            presets = load_presets()
            last = (last or "").strip()
            name = last or (title or "").strip()
            group = (preset_group(last, presets[last]) if last in presets
                     else DEFAULT_PRESET_GROUP)
            return (gr.update(visible=True), gr.update(value=name),
                    gr.update(choices=group_choices(presets), value=group), "")

        def do_save_preset(name: str, group: str, lang: str, last: str, *values):
            """
            Inputs: name (str) - typed preset name; group (str) - picked or typed group
            (empty = "misc"); lang (str); last (str) - the current last-preset name;
            values - the form values (preset_inputs).
            Output: name bar visibility (hidden after a successful save, kept open on an
            error so the name can be fixed), the status message and the new last-preset
            name (the saved name on success, else unchanged).
            """
            ok, message = save_preset(name, *values, group=clean_group(group), lang=lang)
            return gr.update(visible=not ok), message, ((name or "").strip() if ok else last)

        def cancel_save_preset():
            """Inputs: none. Output: name bar hidden, cleared preset status."""
            return gr.update(visible=False), ""

        def open_load_preset(lang: str, last: str):
            """
            Inputs: lang (str); last (str) - the preset loaded or saved last.
            Output: the preset window shown, its note (when nothing is saved yet), the
            group folders to render (preset_view_data: the last preset's group open, nothing
            selected) and the Delete picker offering every preset as "<group> / <name>"
            (nothing picked).
            """
            presets = load_presets()
            note = "" if presets else t(lang, "no_presets")
            return (gr.update(visible=True), note, preset_view_data(presets, last),
                    gr.update(choices=preset_del_choices(presets), value=[]))

        def ask_delete_presets(names: list, lang: str):
            """
            Inputs: names (list[str]) - the presets picked in the Delete picker; lang (str).
            Output: (confirm row, its question, window note). With nothing picked the row
            stays hidden and the note says to pick first; otherwise the row shows which
            presets would be deleted, with Confirm / Cancel. Nothing is deleted yet.
            """
            names = [n for n in (names or []) if n]
            if not names:
                return gr.update(visible=False), "", t(lang, "preset_del_pick_first")
            ask = t(lang, "preset_del_ask", n=len(names),
                    names=", ".join(f"**{n}**" for n in names))
            return gr.update(visible=True), ask, ""

        def do_delete_presets(names: list, lang: str, last: str):
            """
            Inputs: names (list[str]) - the presets picked for deletion (Confirm was
            clicked); lang (str); last (str) - the current last-preset name.
            Output: (window note, group folders, Delete picker, confirm row, last-preset
            name). Deletes them (delete_presets), refreshes both lists from presets.json,
            hides the confirm row; the note says what happened (or that nothing is left).
            The last-preset name is forgotten when that preset was deleted.
            """
            done, message = delete_presets(names, lang)
            presets = load_presets()
            if done and not presets:
                message += "\n\n" + t(lang, "no_presets")
            if last and last not in presets:
                last = ""
            return (message, preset_view_data(presets, last),
                    gr.update(choices=preset_del_choices(presets), value=[] if done else names),
                    gr.update(visible=False), last)

        def config_for_preset(name: str, llm: str, mode: str, lang: str):
            """
            Inputs: name (str) - the preset picked in the window; llm, mode (str) - the
            form's current LLM and Claude mode; lang (str).
            Output: (window, LLM radio, mode switch, sync field, title field, form heading,
            hint, switched) - step 1 of loading a preset. For a Claude project-mode preset
            (preset_is_project) the form is first switched to the Claude project card, as
            if Claude and Project had been clicked: LLM = Claude, the mode switch shown and
            set to Project (its change event flips the card with FLIP_JS), "Files to sync"
            shown, the title relabelled "Project name", the project heading and hint; the
            window closes so the flip can be seen. switched (bool) is True when the form was
            not in project mode yet (apply_preset then waits for the flip). Any other preset,
            or one that no longer exists, changes nothing here: apply_preset loads it as usual.
            """
            preset = load_presets().get(name or "")
            if not preset_is_project(preset):
                return (*[gr.update()] * 7, False)
            switched = not is_project_mode(llm, mode)
            return (gr.update(visible=False), gr.update(value="Claude"),
                    gr.update(visible=True, value=PROJECT_MODE), gr.update(visible=True),
                    title_update(lang, PROJECT_MODE), t(lang, "head_project"),
                    gr.update(value=form_hint(PROJECT_MODE, lang)), switched)

        def apply_preset(name: str, lang: str, auto: str, last: str, switched: bool = False):
            """
            Inputs: name (str) - the preset picked in the window; lang (str); auto (str) -
            the Ignore field's current automatic value; last (str) - the current
            last-preset name; switched (bool) - config_for_preset has just flipped the form
            to the Claude project card.
            Output: window visibility, window note, one update per form field, the hint,
            the preset status, the Ignore field's new automatic value and the new
            last-preset name (this preset's) - step 2 of loading a preset: fills the New run
            form (older presets are migrated, see migrate_preset) and closes the window.
            After a switch it first waits PRESET_INJECT_DELAY, so the values land on the
            card's project face; a normal preset is filled at once (a form in project mode
            flips back through the LLM / mode change events). If the preset was removed
            from presets.json meanwhile, nothing changes and the window note says so.
            """
            preset = load_presets().get(name or "")
            if preset is None:
                return (gr.update(), t(lang, "preset_gone", name=name),
                        *[gr.update()] * (len(preset_inputs) + 2), auto, last)
            if switched:
                time.sleep(PRESET_INJECT_DELAY)
            updates, hint_update, new_auto = preset_updates(preset, lang)
            return (gr.update(visible=False), "", *updates, hint_update,
                    t(lang, "preset_loaded", name=name), new_auto, name)

        def close_load_preset():
            """Inputs: none. Output: the preset window hidden."""
            return gr.update(visible=False)

        save_preset_btn.click(open_save_preset, inputs=[last_preset, title_in],
                              outputs=[preset_name_row, preset_name_in, preset_group_in,
                                       preset_status])
        for trigger in (preset_save_ok.click, preset_name_in.submit):
            trigger(do_save_preset,
                    inputs=[preset_name_in, preset_group_in, lang_in, last_preset] + preset_inputs,
                    outputs=[preset_name_row, preset_status, last_preset])
        preset_save_cancel.click(cancel_save_preset, outputs=[preset_name_row, preset_status])

        # Opening the window sets preset_view, which re-renders the group folders
        # (render_preset_groups); picking a preset there loads it in two steps:
        # 1. config_for_preset switches the form to the Claude project card when the
        # preset needs it, 2. apply_preset injects the preset's values.
        load_preset_btn.click(open_load_preset, inputs=[lang_in, last_preset],
                              outputs=[preset_modal, preset_note, preset_view, preset_del_pick])
        preset_close.click(close_load_preset, outputs=preset_modal)
        # 🗑 Delete: confirm in the browser, then delete and refresh the window's lists.
        preset_del_btn.click(ask_delete_presets, inputs=[preset_del_pick, lang_in],
                             outputs=[preset_del_row, preset_del_ask_md, preset_note])
        preset_del_yes.click(do_delete_presets, inputs=[preset_del_pick, lang_in, last_preset],
                             outputs=[preset_note, preset_view, preset_del_pick, preset_del_row,
                                      last_preset])
        preset_del_no.click(lambda: gr.update(visible=False), outputs=preset_del_row)

        # ---- Claude Normal / Project switch (+ horizontal flip of the run card) ----
        llm_in.change(on_llm_change, inputs=[llm_in, mode_in], outputs=mode_in)
        # ---- "Login to LLM": locked on for the LLMs that only work signed in ----
        llm_in.change(on_llm_login, inputs=[llm_in, lang_in], outputs=login_in,
                      show_progress="hidden")
        # FLIP_JS passes its inputs through unchanged, so it takes both.
        mode_in.change(on_mode_change, inputs=[mode_in, lang_in],
                       outputs=[sync_in, title_in, form_head, hint], js=FLIP_JS)

        def run_label(llm: str, mode: str, task: str, lang: str):
            """
            Inputs: llm, mode, task, lang (str) - current form values.
            Output: gr.update for the run button (see run_btn_update).
            """
            return run_btn_update(lang, llm, mode, task)

        # Also fires when a preset fills these fields.
        for field in (task_in, mode_in, llm_in):
            field.change(run_label, inputs=[llm_in, mode_in, task_in, lang_in], outputs=run_btn,
                         show_progress="hidden")

        def toggle(is_open: bool):
            """
            Inputs: is_open (bool) - whether the section is currently shown.
            Output: (new open flag, visibility update for the section, new arrow on the button).
            """
            return (not is_open, gr.update(visible=not is_open),
                    gr.update(value="▾" if not is_open else "▸"))

        paths_btn.click(toggle, inputs=paths_open, outputs=[paths_open, paths_box, paths_btn])
        prompt_btn.click(toggle, inputs=prompt_open, outputs=[prompt_open, prompt_box, prompt_btn])

        run_btn.click(
            run_ui,
            inputs=[llm_in, task_in, root_in, output_in, title_in, prompt_in, login_in,
                    headless_in, delete_in, rounds_in, retries_in, mode_in, sync_in, lang_in,
                    ignore_in, ignore_auto, include_in, docker_in],
            outputs=[log_out, status],
        )
        stop_btn.click(stop_ui, inputs=lang_in, outputs=status)
        # ⏻ Quit: show the question; "Yes, quit" shuts the server down, then the page
        # says goodbye; Cancel hides the question again.
        quit_btn.click(lambda: gr.update(visible=True), outputs=quit_box)
        quit_no_btn.click(lambda: gr.update(visible=False), outputs=quit_box)
        quit_yes_btn.click(quit_ui, outputs=quit_box).then(
            fn=None, inputs=lang_in, outputs=None, js=GOODBYE_JS)

    return demo

if __name__ == "__main__":
    # Work from the project root (one level above gui/): the sessions write their logs
    # to the relative folder "log/", which must be the same one LOG_ROOT lists.
    os.chdir(PROJECT_ROOT)
    build_ui().queue().launch(
        inbrowser=True,
        favicon_path=str(LOGO_PATH) if LOGO_PATH.is_file() else None,
    )
