"""
gradio_gui.py - Gradio front end for the LLM agent pipelines.

Run from the project root:   pip install "gradio>=5" && python gradio_gui.py

Top right: ⚙️ Settings - a small panel with the language (English / 中文), the font size
           and the font style of the whole page (built-in styles or font files dropped in
           gui/fonts/: gui/appearance.py), all remembered in gui/settings.json.
Left bar : "New run", the collapsible "Session records" section (one button per LLM:
           ChatGPT / Claude / Gemini / DeepSeek) and, under it, "📖 Tutorial" (a text
           tutorial with a worked example and what every tab is for: gui/tutorial.py).
Centre   : - New run   -> LLM, task, input root folder (+ its Include / Ignore / Test files; the
                          whole input group collapses with its ▾ button), output folder (empty
                          = the root, edited in place; every version is kept in the file
                          history), agent prompt, live log. "＋ Add task" under the task adds
                          more tasks: they run in order in the first task's chat, each after
                          the one before succeeded. There is no agent choice: every
                          file is edited and checked by the agent of its type
                          (agents/multi_agent.py), and the prompt (one protocol for every
                          language, with the docker/ folder rule) covers whatever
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
           - LLM name  -> every saved session (log/<chat title>/<session>/session_meta.json)
           - a session -> the whole history of its chat title as a chat
                          (log/<chat title>/history.jsonl), shown from where it starts
           - 🔍 detail -> a session's session_meta.json and its title's meta.json as a
                          Key / Value table (← Back returns)
           - Tutorial  -> the how-to page (in the font picked in ⚙️ Settings)

The folders typed into the form (or picked with the 📂 buttons, which open the file explorer
of the machine running this script) are paths on that machine.
"""
import asyncio
import atexit
import contextvars
import importlib
import json
import os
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

import gradio as gr

# This file lives in <project>/gui/, so the project root is one level up. Put it on
# sys.path (the prompt presets and sessions import llm.*, agents.*, local.*) and use
# absolute log paths, so the GUI works whatever the working directory is.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from local.ignore_rules import IgnoreRules, parse_ignore_text  # noqa: E402  (needs sys.path)
from local.reply_protocol import ReplyProtocol                 # noqa: E402
from local.docker_env import (DEFAULT_VERSIONS, IMAGE_KINDS,   # noqa: E402
                              LABELS as DOCKER_LABELS, VERSION_RE)

try:                                    # gui/ as a package (python -m gui.gui) ...
    from gui.appearance import (FONT_SIZES, FONTS_DIR, app_font_css,       # noqa: E402
                                clean_font, font_style_choices)
    from gui.tutorial import tutorial_html                     # noqa: E402
except ImportError:                     # ... or run as a script (gui/ is sys.path[0])
    from appearance import (FONT_SIZES, FONTS_DIR, app_font_css,           # noqa: E402
                            clean_font, font_style_choices)
    from tutorial import tutorial_html                         # noqa: E402

# The sessions write log/<chat title>/ under the project root: meta.json and
# history.jsonl shared by the title, and one <time>_<task>/ folder per session holding
# its session_meta.json (llm/session/llm_session.py, "Chat-history logging").
LOG_ROOT = PROJECT_ROOT / "log"
TITLE_META_NAME = "meta.json"
SESSION_META_NAME = "session_meta.json"
HISTORY_NAME = "history.jsonl"
LOGO_PATH = PROJECT_ROOT / "local" / "media" / "img" / "logo.svg"

# Console output of every run started from the GUI: <id>.log (the text, appended while
# the run goes) and <id>.json (LLM, task, folders, result, duration). It has no
# meta.json, so the AI-records lists never show it.
RUN_LOG_DIR = LOG_ROOT / "gui_runs"
RUN_LOG_VIEW_CHARS = 400_000   # the log viewer shows at most this many (last) characters

# The agents' test folder: never copied from the input root, whatever the Ignore list says.
ALWAYS_IGNORE = (".autotest",)

# GUI name -> class name stored under "bot" in log/<chat title>/meta.json
LLMS = {"ChatGPT": "ChatGPTSession", "Claude": "ClaudeSession", "Gemini": "GeminiSession",
        "DeepSeek": "DeepSeekSession", "Local": "LocalSession"}

# LLMs that only work signed in: their "Login to LLM" box is ticked and locked, and every
# run (and chat delete) uses the saved Chrome profile, so a logged-out site always makes
# the run wait for a sign-in instead of running as a guest.
LOGIN_REQUIRED = frozenset({"Claude", "DeepSeek"})


# GUI name -> (module, class) of its session. The chat-URL rules (what a chat address
# looks like, its id) live in the session class (CHAT_ID_RE, chat_id_from_url), so the
# GUI asks the class instead of keeping a copy of them.
SESSION_CLASSES = {
    "ChatGPT": ("llm.session.chatgpt_session", "ChatGPTSession"),
    "Claude": ("llm.session.claude_session", "ClaudeSession"),
    "Gemini": ("llm.session.gemini_session", "GeminiSession"),
    "DeepSeek": ("llm.session.deepseek_session", "DeepSeekSession"),
    # A local LLM over its OpenAI-compatible API (no browser): LOCAL_LLM_URL,
    # LOCAL_LLM_MODEL, LOCAL_LLM_API_KEY (llm/session/local_session.py).
    "Local": ("llm.session.local_session", "LocalSession"),
}


def session_class(llm: str):
    """
    Inputs: llm (str) - "ChatGPT", "Claude", "Gemini" or "DeepSeek".
    Output: type - its session class (ChatSession subclass), imported on first use so the
    GUI starts without playwright installed. Raises KeyError for an unknown LLM.
    """
    module, name = SESSION_CLASSES[llm]
    return getattr(importlib.import_module(module), name)

# Chrome remote-debugging ports of the Gemini and DeepSeek persistent profiles. ChatGPT
# uses 9222 and Claude 9223, so a Chrome left over from one LLM never answers for
# another (the sessions' own defaults are the same: Gemini 9224, DeepSeek 9225). Runs of
# the SAME LLM share its Chrome, each in its own tab (ChatSession._CHROME_SHARE).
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

# Test files: the project's own programs every check runs after the LLM's tests (each
# must exit with code 0); the same defaults as local/runner.py DEFAULT_TEST_FILES. A name
# matches at any depth, a path with "/" is relative to the output folder. For a language
# with none of them, its agent runs the program it finds by itself.
DEFAULT_TEST_FILES = ("main.py", "main.js", "index.js", "index.html", "main.cpp",
                      "Main.java", "main.go", "Program.cs", "Main.lean")
TEST_FILE_SUGGESTIONS = tuple(dict.fromkeys(
    DEFAULT_TEST_FILES + ("app.py", "cli.py", "__main__.py", "run.py", "src/main.py",
                          "server.js", "app.js", "Main.cs", "index.htm")))

# Results of deleting one remote chat (delete_remote_chats).
CHAT_DELETED, CHAT_ERROR = "deleted", "error"
# Most sessions whose chats are deleted at the same time, one browser tab each
# (delete_remote_chats); the others wait for a free tab.
DELETE_TABS_MAX = 4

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
              "matched inside it and its file tree is sent with the prompt. No agent is "
              "picked: every file is edited and checked by the agent of its type, so a "
              "project may mix languages and documents. **Output folder** (empty = the root): every file is "
              "created or changed here. Same as the root = edited in place; otherwise the root's "
              "files (minus Ignore) are copied in first, never overwriting what is already "
              "there. Every version of a changed file is kept in the run's file history: "
              "`python -m local.file_history log/<chat title>/<session> list` / `restore <file> <version>`.")

IGNORE_HINT = ("\n\n**Include** (blue chips) and **Ignore** (red chips) take gitignore-style "
               "patterns: type one and press Enter, × removes it. A name or glob (`src/`, "
               "`*.py`, `.venv`) matches at any depth; a path with `/` (`data/raw`, "
               "`docs/*.md`) is relative to the root folder. **Include** (empty = "
               "everything): the LLM only sees matching files - file tree, pasted files, "
               "extra-file requests; all files are still built and tested. **Ignore**: files "
               "and folders the run leaves alone - never copied, shown, sent, checkpointed or "
               "synced; it wins over Include. Its defaults follow the languages found in the "
               "root (refreshed when you leave the root field, unless you edited the list; ↺ "
               "restores them). **Test files** (green chips): the project's own programs "
               "every check runs after the LLM's tests - each must run to the end without "
               "an error; a name matches at any depth (`main.py`), a path with `/` is "
               "relative to the root; for a language with none of them the check runs the "
               "program it finds by itself (↺ restores the defaults). ▾ / ▸ collapses the "
               "whole input group to one summary line.")

DOCKER_HINT = ("\n\n**Run in Docker**: every build, program and test runs in a container "
               "built from the project's `docker/` folder (language version and system "
               "packages, written by the LLM; rebuilt only when they change). Python and "
               "Node packages are installed into a cache folder when a check starts, so "
               "projects that differ only in their packages share one image. **Runtime "
               "version**: *Auto* takes every version from `docker/`; *Manual* sets them "
               "here, one row per language (✓ adds a row, ✕ removes one), and they win over "
               "`docker/`. The web agent's browser runs in the Playwright image. Needs a "
               "working `docker` for your user.")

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
SETTINGS_FILE = Path(__file__).resolve().parent / "settings.json"   # language, tutorial font

INPUT_HINT_ZH = ("**输入根文件夹**（必填；不存在时会新建一个空文件夹）：项目本身。包含/忽略模式在其中匹配，其文件树随提示发送。不预先选择"
                 "智能体：每个文件都由其类型对应的智能体修改和检查，因此一个项目可以混合多种语言和文档。**输出文件夹**"
                 "（留空 = 根文件夹）：所有文件都在这里创建或修改。与根相同即原地修改；否则先把根中的文件"
                 "（去掉忽略项）复制进来，绝不覆盖已有内容。每个被修改文件的所有版本都保存在本次运行的"
                 "文件历史中：`python -m local.file_history log/<chat title>/<session> list` / "
                 "`restore <file> <version>`。")

IGNORE_HINT_ZH = ("\n\n**包含**（蓝色标签）和**忽略**（红色标签）使用 gitignore 风格的模式：输入一个后按 "
                  "Enter，点 × 删除。名称或通配符（`src/`、`*.py`、`.venv`）在任意深度匹配；含 `/` 的路径"
                  "（`data/raw`、`docs/*.md`）相对于根文件夹。**包含**（留空 = 全部）：LLM 只看到匹配的"
                  "文件 - 文件树、粘贴的文件、额外文件请求；所有文件仍会被构建和测试。**忽略**：运行时"
                  "不处理的文件和文件夹 - 不复制、不显示、不发送、不做检查点、不同步；它优先于包含。其默认"
                  "列表按根文件夹中发现的语言生成（离开根文件夹输入框时刷新，除非你已修改；↺ 可恢复"
                  "默认）。**测试文件**（绿色标签）：每次检查在 LLM 的测试之后运行的项目自身程序 - "
                  "每个都必须无错误地运行结束；名称在任意深度匹配（`main.py`），含 `/` 的路径相对于"
                  "根文件夹；某种语言一个都没有时，检查会运行它自己找到的程序（↺ 恢复默认）。"
                  "▾ / ▸ 可把整个输入组折叠成一行摘要。")

DOCKER_HINT_ZH = ("\n\n**在 Docker 中运行**：所有构建、程序和测试都在一个由项目 `docker/` 文件夹"
                  "（语言版本和系统软件包，由 LLM 编写；只在其变化时重新构建）构建的容器中运行。"
                  "Python 和 Node 软件包在检查开始时安装到缓存文件夹中，因此只有软件包不同的项目共用"
                  "同一个镜像。**运行时版本**：*自动* 从 `docker/` 读取所有版本；*手动* 在这里设置，"
                  "每种语言一行（✓ 添加一行，✕ 删除一行），并优先于 `docker/`。Web 智能体的浏览器在 "
                  "Playwright 镜像中运行。需要当前用户可以使用 `docker`。")

PROJECT_HINT_ZH = ("**项目模式** - *项目名称* 即 claude.ai 项目。点击运行时，机器人会查找同名项目并"
                   "打开（没有则新建），把 *同步到项目的文件* 上传到项目文件中（只传新增或修改过的"
                   "文件），然后在**项目内新建对话**执行任务。同步文件：每行一个模式或用逗号分隔，"
                   "相对于输出文件夹 - `src/`、`*.py`、`docs/*.md`、`!tests/`、`re:<regex>`。"
                   "留空 = 不同步。**任务留空则只同步文件**（按钮变为 *同步文件*，不会开始对话）。\n\n")

# key -> {language code -> text}; {name} placeholders are filled by t().
I18N: dict[str, dict[str, str]] = {
    # left bar / top bar
    "app_title": {"en": "## Cadence", "zh": "## Cadence"},
    "new_run": {"en": "＋ New run", "zh": "＋ 新建运行"},
    "records_label": {"en": "🤖 Session records", "zh": "🤖 会话记录"},
    "tutorial": {"en": "📖 Tutorial", "zh": "📖 教程"},
    "settings": {"en": "⚙️ Settings", "zh": "⚙️ 设置"},
    "settings_head": {"en": "### ⚙️ Settings", "zh": "### ⚙️ 设置"},
    "font_size": {"en": "Font size (px)", "zh": "字号（px）"},
    "font_style": {"en": "Font style", "zh": "字体"},
    "font_note": {"en": "Font files (.woff2 .woff .ttf .otf) put in `{dir}` are listed as "
                        "📁 *name* the next time this panel opens; its README.md lists free "
                        "fonts to download.",
                  "zh": "放进 `{dir}` 的字体文件（.woff2 .woff .ttf .otf）会在下次打开本面板时以 "
                        "📁 *名称* 列出；该文件夹的 README.md 列出了可免费下载的字体。"},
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
    # more tasks, run one after the other in the first task's chat
    "add_task": {"en": "＋ Add task", "zh": "＋ 添加任务"},
    "task_n": {"en": "Task {n} (runs after task {prev} succeeds, same chat)",
               "zh": "任务 {n}（任务 {prev} 成功后在同一对话中运行）"},
    "where_tasks": {"en": ", {n} tasks in one chat", "zh": "，同一对话中的 {n} 个任务"},
    "done_chain": {"en": "Finished: success - all {n} tasks.",
                   "zh": "完成：成功 - 全部 {n} 个任务。"},
    "chain_unresolved": {"en": "Task {i}/{n} was not resolved (see the log); {left} later "
                               "task(s) were not run.",
                         "zh": "任务 {i}/{n} 未解决（见日志）；之后的 {left} 个任务未运行。"},
    "chain_no_url": {"en": "Task {i}/{n} succeeded, but its chat has no address to resume; "
                           "{left} later task(s) were not run.",
                     "zh": "任务 {i}/{n} 成功，但其对话没有可恢复的地址；之后的 {left} 个任务未运行。"},
    "err_chain_first": {"en": "Fill in the first task before the added ones.",
                        "zh": "请先填写第一个任务，再添加后续任务。"},
    "err_chain_login": {"en": "Several tasks need \"Login to LLM\": a signed-out chat cannot "
                              "be resumed.",
                        "zh": "多个任务需要勾选“登录 LLM”：未登录的对话无法恢复。"},
    "root": {"en": "Input root folder (required)", "zh": "输入根文件夹（必填）"},
    "root_ph": {"en": "the project folder (created empty if missing); Include / Ignore are matched inside it",
                "zh": "项目文件夹（不存在则新建空文件夹）；包含/忽略在其中匹配"},
    "inputs_summary": {"en": "**Input** · 📁 `{root}` · {inc} include · {ign} ignore · "
                             "{tst} test files",
                       "zh": "**输入** · 📁 `{root}` · 包含 {inc} 项 · 忽略 {ign} 项 · "
                             "测试文件 {tst} 个"},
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
    "test_files": {"en": "↳ Test files (programs every check runs after the LLM's tests)",
                   "zh": "↳ 测试文件（每次检查在 LLM 的测试之后运行的程序）"},
    "test_files_ph": {"en": "type a file name or path and press Enter, e.g. main.py, src/cli.py "
                            "· ↺ restores the defaults",
                      "zh": "输入文件名或路径后按 Enter，例如 main.py、src/cli.py · ↺ 恢复默认"},
    "output": {"en": "Output folder (optional)", "zh": "输出文件夹（可选）"},
    "output_ph": {"en": "empty = the input root folder (edited in place); else the root is "
                        "copied in first (never overwriting)",
                  "zh": "留空 = 输入根文件夹（原地修改）；否则先复制根文件夹（不覆盖）"},
    "title": {"en": "Title (optional)", "zh": "标题（可选）"},
    "local_url": {"en": "Local server URL", "zh": "本地服务器地址"},
    "local_url_ph": {"en": "empty = LOCAL_LLM_URL, else http://localhost:11434/v1 (Ollama); "
                           "LM Studio: http://localhost:1234/v1",
                     "zh": "留空 = LOCAL_LLM_URL，否则 http://localhost:11434/v1（Ollama）；"
                           "LM Studio：http://localhost:1234/v1"},
    "local_model": {"en": "Model name", "zh": "模型名称"},
    "local_model_ph": {"en": "empty = LOCAL_LLM_MODEL, else the server's first model",
                       "zh": "留空 = LOCAL_LLM_MODEL，否则用服务器的第一个模型"},
    "title_ph": {"en": "chat title, default: output folder name",
                 "zh": "对话标题，默认：输出文件夹名"},
    "project_name": {"en": "Project name (required)", "zh": "项目名称（必填）"},
    "project_name_ph": {"en": "claude.ai project: opened if it exists, else created",
                        "zh": "claude.ai 项目：存在则打开，否则新建"},
    "sync": {"en": "Files to sync to the project", "zh": "同步到项目的文件"},
    "sync_ph": {"en": "one pattern per line or comma-separated, relative to the output "
                      "folder\ne.g. src/\n*.md\n!tests/",
                "zh": "每行一个模式或用逗号分隔，相对于输出文件夹\n例如 src/\n*.md\n!tests/"},
    "prompt": {"en": "Initial Agent prompt", "zh": "初始智能体提示词"},
    "reset_prompt": {"en": "Reset prompt to preset", "zh": "恢复默认提示词"},
    "login": {"en": "Login to LLM", "zh": "登录 LLM"},
    "login_forced": {"en": "Login to LLM (required for {llm})",
                     "zh": "登录 LLM（{llm} 必须登录）"},
    "headless": {"en": "Headless", "zh": "无头模式"},
    "delete_chat": {"en": "Delete chat when finished", "zh": "完成后删除对话"},
    "docker": {"en": "Run in Docker", "zh": "在 Docker 中运行"},
    "docker_vmode": {"en": "Runtime version", "zh": "运行时版本"},
    "vmode_auto": {"en": "Auto", "zh": "自动"},
    "vmode_manual": {"en": "Manual", "zh": "手动"},
    "ver_lang": {"en": "Language", "zh": "语言"},
    "ver_value": {"en": "Version", "zh": "版本"},
    "ver_ph": {"en": "e.g. 3.12", "zh": "例如 3.12"},
    "ver_need": {"en": "Pick a language and type its version first.",
                 "zh": "请先选择语言并输入版本。"},
    "ver_bad": {"en": "{value} is not a version (e.g. {example}).",
                "zh": "{value} 不是有效的版本（例如 {example}）。"},
    "ver_dup": {"en": "{name} already has a version - remove that row first.",
                "zh": "{name} 已经设置了版本 - 请先删除那一行。"},
    "err_docker_version": {"en": "Runtime version: {value} is not a version for {name} "
                                 "(e.g. {example}).",
                           "zh": "运行时版本：{value} 不是有效的 {name} 版本（例如 {example}）。"},
    "err_docker_dup": {"en": "Runtime version: {name} is set twice.",
                       "zh": "运行时版本：{name} 设置了两次。"},
    "retries": {"en": "Retries", "zh": "重试次数"},
    "run": {"en": "Run", "zh": "运行"},
    "sync_btn": {"en": "🔄 Sync files", "zh": "🔄 同步文件"},
    "stop": {"en": "Stop", "zh": "停止"},
    "quit": {"en": "⏻ Quit", "zh": "⏻ 退出"},
    "quit_ask": {"en": "**Quit Cadence?** This stops any run in progress, closes the "
                       "bots' Chrome windows and shuts the app down.",
                 "zh": "**退出 Cadence？** 这会停止正在进行的运行、关闭机器人的 Chrome 窗口并关闭应用。"},
    "quit_yes": {"en": "⏻ Yes, quit", "zh": "⏻ 确认退出"},
    "idle": {"en": "Idle", "zh": "空闲"},
    "log": {"en": "Log", "zh": "日志"},
    # live logs of the runs (one collapsible panel per run, newest first)
    "run_and_more": {"en": " and more", "zh": " 等"},
    "run_started": {"en": "▶ Started **{title}** ({where}) - its live log is below.",
                    "zh": "▶ 已开始 **{title}**（{where}）- 实时日志在下方。"},
    "run_busy_output": {"en": "The output folder {path} overlaps the output folder {other} "
                              "of the run **{title}** (the same folder, or one inside the "
                              "other) - both runs would change the same files. Wait for it "
                              "or pick another folder.",
                        "zh": "输出文件夹 {path} 与运行 **{title}** 的输出文件夹 {other} 重叠（同一文件夹，"
                              "或一个在另一个之中）- 两个运行会修改同一批文件。请等待其结束或换一个文件夹。"},
    "run_busy_out_in": {"en": "The output folder {path} overlaps the input root folder "
                              "{other} of the run **{title}** (the same folder, or one "
                              "inside the other) - this run would change the files that "
                              "run reads. Wait for it or pick another folder.",
                        "zh": "输出文件夹 {path} 与运行 **{title}** 的输入根文件夹 {other} 重叠（同一文件夹，"
                              "或一个在另一个之中）- 本次运行会修改那个运行读取的文件。请等待其结束或换一个文件夹。"},
    "run_busy_in_out": {"en": "The input root folder {path} overlaps the output folder "
                              "{other} of the run **{title}** (the same folder, or one "
                              "inside the other) - this run would read files that run is "
                              "still changing. Wait for it or pick another folder.",
                        "zh": "输入根文件夹 {path} 与运行 **{title}** 的输出文件夹 {other} 重叠（同一文件夹，"
                              "或一个在另一个之中）- 本次运行会读取那个运行仍在修改的文件。请等待其结束或换一个文件夹。"},
    "run_busy_title": {"en": "The run **{title}** already uses the {llm} chat '{name}' - "
                             "give this run another title.",
                       "zh": "运行 **{title}** 已在使用 {llm} 对话“{name}” - 请给本次运行换一个标题。"},
    "stopping_all": {"en": "Stopping {n} run(s)…", "zh": "正在停止 {n} 个运行…"},
    "run_dismiss": {"en": "remove this finished run from the list",
                    "zh": "从列表中移除这个已结束的运行"},
    # history / chat pages
    "hist_heading": {"en": "## {llm} history", "zh": "## {llm} 历史记录"},
    "hist_sub": {"en": "{chats} session(s) and {syncs} project sync(s) - click a row to open "
                       "its title's whole chat at that session, click the ☐ cell to tick its "
                       "title for deletion (a title is deleted with all its sessions), or "
                       "use Select all.",
                 "zh": "{chats} 个会话，{syncs} 次项目同步 - 点击一行打开该标题的完整对话并定位到该会话，"
                       "点击 ☐ 单元格勾选其标题以删除（删除标题会删除其所有会话），或使用全选。"},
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
    "see_detail": {"en": "🔍 See detail", "zh": "🔍 查看详情"},
    "meta_heading": {"en": "### {title}\n{started} · `{path}`",
                     "zh": "### {title}\n{started} · `{path}`"},
    "meta_missing": {"en": "(its meta.json can no longer be read)",
                     "zh": "（其 meta.json 已无法读取）"},
    "tick_first": {"en": "Tick one or more rows first (click the ☐ cell or Select all).",
                   "zh": "请先勾选一行或多行（点击 ☐ 单元格或全选）。"},
    "ask_delete": {"en": "Delete **{n}** title(s)? Each title folder goes as a whole: "
                         "every session in it (session meta, file history, run logs), its "
                         "shared meta.json (resume token) and its whole history.jsonl. "
                         "Conversations also have every {llm} chat of the title deleted; the "
                         "{syncs} project-sync log(s) are only removed locally. This cannot be "
                         "undone.\n\n{titles}",
                   "zh": "删除 **{n}** 个标题？每个标题文件夹会被整体删除：其中的所有会话（会话 meta、"
                         "文件历史、运行日志）、共享的 meta.json（恢复标记）和完整的 history.jsonl。"
                         "对话会同时删除该标题的所有 {llm} 远程对话；{syncs} 个项目同步日志只在本地删除。"
                         "此操作无法撤销。\n\n{titles}"},
    "session_mark": {"en": "⏱ **Session** `{name}` · {started}",
                     "zh": "⏱ **Session** `{name}` · {started}"},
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
    "preset_list": {"en": "Saved presets by group - click a group to open or close it, click a "
                          "preset to fill in the New run form. The red ✕ deletes a preset, "
                          "**move** puts it in another group.",
                    "zh": "按分组列出的预设 - 点击分组展开或收起，点击一个预设填入新建运行表单。"
                          "红色 ✕ 删除预设，**移动** 把它放到另一个分组。"},
    "preset_group_head": {"en": "📁 {group} ({n})", "zh": "📁 {group}（{n}）"},
    "close": {"en": "Close", "zh": "关闭"},
    "preset_move_btn": {"en": "move", "zh": "移动"},
    "preset_move_head": {"en": "### Move **{name}**\nNow in **{group}** - pick the group to move "
                               "it to, or type a new one.",
                         "zh": "### 移动 **{name}**\n当前分组 **{group}** - 选择目标分组，或输入新分组。"},
    "preset_move_current": {"en": "  (current)", "zh": "（当前）"},
    "preset_move_new": {"en": "New group", "zh": "新分组"},
    "preset_move_new_btn": {"en": "Move", "zh": "移动"},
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
    "preset_del_label": {"en": "Presets to delete or move (pick one or more)",
                         "zh": "要删除或移动的预设（可多选）"},
    "preset_mv_group": {"en": "Move to group", "zh": "移动到分组"},
    "preset_mv_group_info": {"en": "pick a group or type a new one",
                             "zh": "选择分组或输入新分组"},
    "preset_mv_btn": {"en": "📁 Move", "zh": "📁 移动"},
    "preset_mv_pick_first": {"en": "⚠️ Pick the preset(s) to move first.",
                             "zh": "⚠️ 请先选择要移动的预设。"},
    "preset_moved": {"en": "📁 Moved {n} preset(s) to group **{group}**: {names}.",
                     "zh": "📁 已将 {n} 个预设移动到分组 **{group}**：{names}。"},
    "preset_mv_err": {"en": "⚠️ Could not move the preset(s): {exc}",
                      "zh": "⚠️ 无法移动预设：{exc}"},
    "preset_del_btn": {"en": "🗑 Delete", "zh": "🗑 删除"},
    "preset_del_pick_first": {"en": "⚠️ Pick the preset(s) to delete first.",
                              "zh": "⚠️ 请先选择要删除的预设。"},
    "preset_deleted": {"en": "🗑 Deleted {n} preset(s): {names}.",
                       "zh": "🗑 已删除 {n} 个预设：{names}。"},
    "preset_del_err": {"en": "⚠️ Could not delete the preset(s): {exc}",
                       "zh": "⚠️ 无法删除预设：{exc}"},
    "preset_del_ask": {"en": "Delete **{n}** preset(s): {names}? This cannot be undone.",
                       "zh": "删除 **{n}** 个预设：{names}？此操作无法撤销。"},
    "preset_autosave_reserved": {
        "en": "⚠️ **autosave** is kept by the app (one record, written when the app closes "
              "and when you load another preset) - pick another name and group.",
        "zh": "⚠️ **autosave** 由应用自动维护（只保存一条，在关闭应用和加载其他预设时写入）"
              "- 请换一个名称和分组。"},
    # run status
    "running": {"en": "⏳ Running with {where}…", "zh": "⏳ 正在运行：{where}…"},
    "where_project": {"en": ", project **{project}**, {n} sync pattern(s)",
                      "zh": "，项目 **{project}**，{n} 个同步模式"},
    "where_docker": {"en": ", in Docker", "zh": "，在 Docker 中"},
    "where_versions": {"en": " ({versions})", "zh": "（{versions}）"},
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


def load_font() -> tuple[int, str]:
    """
    Inputs: none.
    Output: (size, style) - the page's font size (px) and font-style key saved in
    gui/settings.json under "font" (or the older "tutorial_font"); the defaults
    (gui/appearance.py) when there is none, it cannot be read, or its font file is gone.
    """
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        saved = data.get("font") or data.get("tutorial_font")
    except (OSError, json.JSONDecodeError, AttributeError):
        saved = None
    saved = saved if isinstance(saved, dict) else {}
    return clean_font(saved.get("size"), saved.get("style"))


def save_font(size, style) -> None:
    """
    Inputs: size (int | float) - font size in px; style (str) - a font-style key.
    Output: None. Stores them (cleaned: clean_font) in gui/settings.json under "font",
    keeping the other keys; write errors are printed, never raised.
    """
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    size, style = clean_font(size, style)
    data["font"] = {"size": size, "style": style}
    data.pop("tutorial_font", None)
    try:
        SETTINGS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        print(f"[GUI] Could not save the font setting: {exc}")


# ⚙️ Settings: the button at the right end of the top bar and the panel it opens, floating
# under it. #font-css holds the page's font <style> (app_font_css) and is never shown.
SETTINGS_CSS = """
#font-css { display: none !important; }
#settings-btn { flex-grow: 0 !important; margin-left: auto; white-space: nowrap; }
#settings-panel {
    position: fixed !important; top: 60px; right: 18px; z-index: 1001;
    width: min(440px, 94vw) !important; max-height: 80vh; overflow-y: auto;
    padding: 14px; border-radius: 12px; background: var(--background-fill-primary);
    box-shadow: 0 12px 40px rgba(0, 0, 0, .35);
}
"""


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


# ===========================================================================
# "Run in Docker" > "Runtime version": Auto / Manual and the version rows
# ===========================================================================

# Auto takes every runtime version from the project's docker/ folder; Manual sets them in
# the form, one row per language, and they win over docker/<lang>-version.txt
# (cfg["docker_versions"] -> bot.docker_versions -> local/docker_env.read_spec). The rows
# live in the docker_rows state as [kind, version, done]: a row is done (locked, with a
# ✕) once its ✓ was clicked, and there is always one open row at the end.
VMODE_AUTO, VMODE_MANUAL = "auto", "manual"
VMODES = (VMODE_AUTO, VMODE_MANUAL)


def vmode_choices(lang: str) -> list[tuple[str, str]]:
    """
    Inputs: lang (str). Output: list[(label, value)] - the Auto / Manual switch choices
    with translated labels (the values stay VMODE_AUTO / VMODE_MANUAL).
    """
    return [(t(lang, "vmode_auto"), VMODE_AUTO), (t(lang, "vmode_manual"), VMODE_MANUAL)]


def version_lang_choices() -> list[tuple[str, str]]:
    """
    Inputs: none.
    Output: list[(label, kind)] - the languages a version row can set: every language
    with a Docker image (docker_env.IMAGE_KINDS), labelled "Python", "C#", ...
    """
    return [(DOCKER_LABELS.get(k, k), k) for k in IMAGE_KINDS]


def version_rows(value) -> list[list]:
    """
    Inputs: value - the docker_rows state, or a preset's "docker_versions" ([kind,
    version] pairs, maybe from an older GUI or None).
    Output: list[list] - clean rows [kind | None, version (str), done (bool)]: an
    unknown language becomes None, whitespace is removed from the version, a pair
    without the flag counts as done when both are filled, a row can only be done when
    both are filled; one open (not done) row is added at the end when the last is done.
    """
    rows = []
    for row in value if isinstance(value, (list, tuple)) else []:
        if not isinstance(row, (list, tuple)) or not row:
            continue
        kind = row[0] if row[0] in IMAGE_KINDS else None
        ver = "".join(str(row[1] if len(row) > 1 and row[1] is not None else "").split())
        done = bool(row[2]) if len(row) > 2 else True
        rows.append([kind, ver, done and bool(kind and ver)])
    if not rows or rows[-1][2]:
        rows.append([None, "", False])
    return rows


def version_pairs(value) -> list[list[str]]:
    """
    Inputs: value - the docker_rows state (or a preset's pairs).
    Output: list[[kind, version]] - every row with both a language and a version, done
    or not (a row typed but not ✓-ed still counts), in order. What a preset stores.
    """
    return [[kind, ver] for kind, ver, _ in version_rows(value) if kind and ver]


def versions_from_rows(value, lang: str = DEFAULT_LANG) -> tuple[dict, str | None]:
    """
    Inputs: value - the docker_rows state; lang (str) - language of the error.
    Output: (versions, error) - {kind: version} for the run and None, or ({}, the reason)
    when a version is not one (docker_env.VERSION_RE) or a language is set twice.
    """
    out: dict[str, str] = {}
    for kind, ver in version_pairs(value):
        label = DOCKER_LABELS.get(kind, kind)
        if not VERSION_RE.match(ver):
            return {}, t(lang, "err_docker_version", name=label, value=ver,
                         example=DEFAULT_VERSIONS.get(kind, "1.0"))
        if kind in out:
            return {}, t(lang, "err_docker_dup", name=label)
        out[kind] = ver
    return out, None


def set_version_row(rows, i: int, col: int, value) -> list[list]:
    """
    Inputs: rows - the docker_rows state; i (int) - a row; col (int) - 0 = language,
    1 = version; value - what was picked / typed.
    Output: list[list] - the rows with that cell set (a done row is left alone). Called
    on every keystroke, so it never re-draws the rows (that would take the focus away).
    """
    rows = version_rows(rows)
    if 0 <= i < len(rows) and not rows[i][2]:
        rows[i][col] = (value if value in IMAGE_KINDS else None) if col == 0 else \
            "".join(str(value or "").split())
    return rows


def confirm_version_row(rows, view, i: int, kind, ver, lang: str = DEFAULT_LANG):
    """
    Inputs: rows - the docker_rows state; view (int) - the docker_rows_view counter; i
    (int) - the row whose ✓ was clicked; kind, ver - its language and version as shown
    now; lang (str).
    Output: (rows, view) - the row locked (done) and a new open row added, view + 1 so
    the rows are re-drawn; with a warning and no re-draw when the language or version is
    missing, the version is not one, or the language is already in a done row.
    """
    rows = version_rows(rows)
    ver = "".join(str(ver or "").split())
    if not 0 <= i < len(rows):
        return rows, view
    rows[i][0], rows[i][1] = (kind if kind in IMAGE_KINDS else None), ver
    if not rows[i][0] or not ver:
        gr.Warning(t(lang, "ver_need"))
        return rows, view
    if not VERSION_RE.match(ver):
        gr.Warning(t(lang, "ver_bad", value=ver, example=DEFAULT_VERSIONS.get(kind, "1.0")))
        return rows, view
    if any(r[0] == kind and r[2] for j, r in enumerate(rows) if j != i):
        gr.Warning(t(lang, "ver_dup", name=DOCKER_LABELS.get(kind, kind)))
        return rows, view
    rows[i][2] = True
    return version_rows(rows), (view or 0) + 1


def remove_version_row(rows, view, i: int):
    """
    Inputs: rows - the docker_rows state; view (int) - the re-draw counter; i (int) -
    the row whose ✕ was clicked.
    Output: (rows, view + 1) - that row removed (an open row is kept at the end).
    """
    rows = version_rows(rows)
    if 0 <= i < len(rows):
        del rows[i]
    return version_rows(rows), (view or 0) + 1


def docker_visibility(docker: bool, vmode: str):
    """
    Inputs: docker (bool) - the "Run in Docker" box; vmode (str) - the Runtime version
    switch.
    Output: (switch, version rows) visibility updates: the switch only when Docker is
    ticked, the rows only when it is also set to Manual.
    """
    return (gr.update(visible=bool(docker)),
            gr.update(visible=bool(docker) and vmode == VMODE_MANUAL))


# ===========================================================================
# More tasks ("＋ Add task"): run after the first one, in its chat
# ===========================================================================
# The extra boxes live in the more_tasks state (list[str], blank ones included while the
# form is edited); only the filled ones are run and stored in presets.

def task_rows(value) -> list[str]:
    """
    Inputs: value - the more_tasks state, or a preset's "more_tasks" (maybe None).
    Output: list[str] - a new list with one text per extra task box.
    """
    return [str(x or "") for x in value] if isinstance(value, (list, tuple)) else []


def filled_tasks(value) -> list[str]:
    """
    Inputs: value - as in task_rows.
    Output: list[str] - the non-blank extra tasks, stripped, in order.
    """
    return [x.strip() for x in task_rows(value) if x.strip()]


def sync_extra_tasks(*texts) -> list[str]:
    """
    Inputs: texts (str) - what every added task box holds now, in order.
    Output: list[str] - the new more_tasks state (never re-draws, so typing keeps focus).
    """
    return task_rows(texts)


def add_extra_task(view, *texts):
    """
    Inputs: view (int) - the re-draw counter; texts (str) - what every added task box
    holds now, read from the page so a late or lost keystroke event cannot drop text.
    Output: (rows, view + 1) - those texts plus one empty box at the end.
    """
    return [*task_rows(texts), ""], (view or 0) + 1


def remove_extra_task(view, i: int, *texts):
    """
    Inputs: view (int) - the re-draw counter; i (int) - the box whose ✕ was clicked;
    texts (str) - what every added task box holds now.
    Output: (rows, view + 1) - the texts without that box.
    """
    rows = task_rows(texts)
    if 0 <= i < len(rows):
        del rows[i]
    return rows, (view or 0) + 1


# Every run started from the page since the app started, by run id (= its run-log id),
# until it is removed from the list (✕ on a finished run). Several runs may go at the
# same time: each has its own worker thread and event loop, its own bot and browser tab
# (runs of the same LLM share that LLM's Chrome, ChatSession._CHROME_SHARE) and its own
# live log. A run is a dict: id, cfg, lang, title, llm, where, thread, loop, task, bot,
# stop_requested (time.monotonic() of the first Stop), abandoned (forced stop), done,
# status (the result line once done), log (the newest RUN_LOG_KEEP characters of its
# console output), rev (+1 per change of log/status), open (its panel is expanded),
# run_log (RunLog: the whole output on disk), lock.
RUNS: dict[str, dict] = {}
RUNS_LOCK = threading.RLock()
# The run the code now running works for. Set in the run's worker thread before its event
# loop starts; asyncio copies it into every task and asyncio.to_thread call of that run,
# so whatever the run prints lands in its own live log (RunRouter), never in another's.
CURRENT_RUN: contextvars.ContextVar = contextvars.ContextVar("current_run", default=None)
RUN_LOG_KEEP = 200_000    # characters of a run's live log kept in memory (the file has all)
RUN_TITLE_CHARS = 20      # a live log's title: the task's first 20 characters + " and more"
RUN_POLL_SEC = 1.0        # how often the page refreshes the live logs and the run list

BROWSER_POLL_SEC = 1.0    # how often a run checks that its browser window is still there
BOT_STOP_TIMEOUT = 15     # seconds bot.stop() may take (a dead browser can hang it)
STOP_FORCE_AFTER = 15     # seconds after Stop before a run that ignores it is abandoned


# ===========================================================================
# Look and feel: mode switch + horizontal flip of the run card
# ===========================================================================

APP_CSS = """
#console-css { display: none !important; }

/* ---- the conversation page: a prompt is shown in a code block (ask_markdown), so its
   lines wrap instead of scrolling sideways; their indentation is kept ---- */
#chat-view pre, #chat-view pre code {
  white-space: pre-wrap !important; word-break: break-word; overflow-wrap: anywhere;
}

/* ---- Include / Ignore / Test files: sub-rows of the input root, chips with a × ---- */
#include-row, #ignore-row, #tests-row { padding-left: 28px !important; margin-top: -6px; }
#inputs-summary { align-self: center; padding: 4px 8px; opacity: .85; }
#include-chips .token {
  background: #2563eb !important; border-color: #2563eb !important; color: #fff !important;
  border-radius: 999px !important;
}
#ignore-chips .token {
  background: #dc2626 !important; border-color: #dc2626 !important; color: #fff !important;
  border-radius: 999px !important;
}
#tests-chips .token {
  background: #16a34a !important; border-color: #16a34a !important; color: #fff !important;
  border-radius: 999px !important;
}
#include-chips .token *, #ignore-chips .token *, #tests-chips .token * {
  color: #fff !important; fill: #fff !important;
}
#include-chips .token-remove, #ignore-chips .token-remove, #tests-chips .token-remove {
  margin-left: 4px; opacity: .85;
}
#include-chips .token-remove:hover, #ignore-chips .token-remove:hover,
#tests-chips .token-remove:hover { opacity: 1; }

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
/* live logs: one panel per run, stacked; ▾ / ▸ + title on one row */
.run-panel { margin-top: 8px; }
.run-head { align-items: center !important; flex-wrap: nowrap !important; gap: 8px; }
.run-head .run-title { flex: 1 1 auto; min-width: 0; }
.run-head .run-title p { margin: 0 !important; white-space: nowrap; overflow: hidden;
                         text-overflow: ellipsis; }
"""

# The options row: Retries and the browser boxes on the left, the Docker
# settings on the right (a thin line between them); the version rows are compact, the
# ✓ / ✕ button sits at the bottom of its row, level with the fields.
DOCKER_CSS = """
#docker-box { border-left: 1px solid var(--border-color-primary); padding-left: 12px !important; }
#docker-vmode .wrap { flex-wrap: nowrap !important; }
#docker-versions .docker-ver-row { align-items: flex-end !important; flex-wrap: nowrap !important;
                                   gap: 6px !important; margin-bottom: 4px; }
#docker-versions .docker-ver-btn { flex: none !important; width: 40px !important;
                                   min-width: 40px !important; margin-bottom: 4px; }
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


def session_chat_urls(meta: dict) -> list[str]:
    """
    Inputs: meta (dict) - a session's session_meta.json.
    Output: list[str] - every chat URL of that run: meta["chat_urls"] (oldest first) plus
    meta["url"] when it is not in that list, no duplicates, no empty values.
    """
    urls = meta.get("chat_urls") if isinstance(meta.get("chat_urls"), list) else []
    return [str(u) for u in dict.fromkeys([*urls, meta.get("url")]) if u]


def session_status(meta: dict, folder: Path) -> str:
    """
    Inputs: meta (dict) - a session's session_meta.json; folder (Path) - its folder.
    Output: str - meta["status"] ("" when missing). "running" is kept only while it is
    one of this app's active runs (its bot writes that folder); any other "running" was left by
    a run that ended without recording a result (the app was closed or crashed) and is
    shown as "interrupted", as on the run-log page (run_log_state).
    """
    status = str(meta.get("status") or "")
    if status != "running":
        return status
    try:
        current = Path(folder).resolve() in active_session_dirs()
    except Exception:
        current = False
    return status if current else "interrupted"


def read_json(path: Path) -> dict:
    """
    Inputs: path (Path) - a JSON file.
    Output: dict - its object; {} when it is missing, unreadable or not an object.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_sessions(bot_class: str) -> list[dict]:
    """
    Inputs: bot_class (str) - "ChatGPTSession", "ClaudeSession", "GeminiSession" or
    "DeepSeekSession" (the "bot" field of the title's meta.json).
    Output: list[dict] - one entry per session folder log/<chat title>/<session>/, newest
    first, each {"title", "time", "rounds", "dir" (the session folder), "title_dir",
    "key" ("<title folder>/<session folder>", unique), "session" (the session folder's
    name), "history" (the title's history.jsonl), "url", "urls", "kind", "status"} (paths
    as str). kind is "chat" for a session that logged at least one exchange
    (session_meta.json "exchanges"), "sync" for a project-sync run ("pipeline" ==
    "sync"; it has no exchange); other sessions (stopped before their first exchange)
    are skipped. "urls" is every chat URL the session used (session_meta.json
    "chat_urls"), oldest first, with "url" added when missing. "status" is
    session_status(): a "running" left by a run that is not going any more becomes
    "interrupted".
    """
    sessions = []
    if not LOG_ROOT.is_dir():
        return sessions

    titles: dict[Path, dict] = {}
    for meta_path in LOG_ROOT.glob(f"*/*/{SESSION_META_NAME}"):
        folder, title_dir = meta_path.parent, meta_path.parent.parent
        meta = read_json(meta_path)
        if not meta:
            continue
        if title_dir not in titles:
            titles[title_dir] = read_json(title_dir / TITLE_META_NAME)
        title_meta = titles[title_dir]
        if (title_meta.get("bot") or meta.get("bot")) != bot_class:
            continue
        is_sync = meta.get("pipeline") == "sync"
        if not is_sync and not meta.get("exchanges"):
            continue

        started = str(meta.get("chat_start_time") or folder.name)
        sessions.append({
            "title": (title_meta.get("chat_title")
                      or (sync_title(meta) if is_sync else title_dir.name)),
            "time": started,
            "rounds": meta.get("round_idx", 0),
            "dir": str(folder),
            "title_dir": str(title_dir),
            "key": f"{title_dir.name}/{folder.name}",
            "session": folder.name,
            "history": str(title_dir / HISTORY_NAME),
            "url": meta.get("url"),
            "urls": session_chat_urls(meta),
            "kind": "sync" if is_sync else "chat",
            "status": session_status(meta, folder),
        })

    return group_by_title(sessions)


def group_by_title(sessions: list[dict]) -> list[dict]:
    """
    Inputs: sessions (list[dict]) - load_sessions() entries.
    Output: list[dict] - the same entries arranged by chat title: the title whose
    newest session is newest comes first, and each title's sessions follow one
    another, newest first, so history_rows can show the title once per block.
    """
    newest: dict[str, str] = {}
    for s in sessions:
        key = s.get("title_dir") or s["dir"]
        newest[key] = max(newest.get(key, ""), str(s["time"]))
    return sorted(sessions, key=lambda s: (newest[s.get("title_dir") or s["dir"]],
                                           s.get("title_dir") or s["dir"], str(s["time"])),
                  reverse=True)


def sync_summary(session: dict) -> str:
    """
    Inputs: session (dict) - a load_sessions() entry of kind "sync".
    Output: str - markdown summary of its session_meta.json: status, project, every non-empty
    result list (updated, unchanged, missing, ...) and the error, if any.
    """
    meta = read_json(Path(session["dir"]) / SESSION_META_NAME)
    if not meta:
        return "**Project sync** - its session_meta.json can no longer be read."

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
    Inputs: path (str) - a history.jsonl file (one JSON object per line, appended once
    per exchange).
    Output: list[dict] - the {"round", "ask", "answer"} entries in file order ([] if the
    file cannot be read). A line that is not a JSON object is skipped, e.g. the last one
    when a crash cut it off or a run is writing it right now.
    """
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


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
        self._fh = None                   # <id>.log, open for appending while the run goes
        self.closed = False               # finish() was called: later output is dropped
        self.meta = {
            "id": self.id,
            "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "started_ts": self.started,
            "finished": None,
            "seconds": None,
            "llm": cfg.get("llm", ""),
            "task": cfg.get("task", ""),
            "more_tasks": list(cfg.get("more_tasks") or []),
            "root": str(cfg.get("root", "")),
            "output": str(cfg.get("output", "")),
            "project": cfg.get("project"),
            "sync_only": bool(cfg.get("sync_only")),
            "docker": bool(cfg.get("docker")),
            "docker_versions": dict(cfg.get("docker_versions") or {}),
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
        first, self.ok = self.ok, False   # set first: a failing print must not loop
        if first:
            try:
                print(f"[GUI] Could not write the run log {self.log_path}: {exc}",
                      file=sys.__stderr__)
            except Exception:             # the console itself can be on the full disk
                pass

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
        Output: None. Appends it to <id>.log (kept open, line-buffered, so every line is
        on disk at once). Ignored after finish().
        """
        if not self.ok or not text or self.closed:
            return
        try:
            if self._fh is None:
                self._fh = self.log_path.open("a", encoding="utf-8", errors="replace",
                                              buffering=1)
            self._fh.write(text)
        except OSError as exc:
            self._fail(exc)

    def finish(self, status: str, result: str) -> None:
        """
        Inputs: status (str) - "success", "unresolved", "stopped", "failed" or "detached";
        result (str) - the status line the GUI showed, e.g. "✅ Finished: success.".
        Output: None. Appends the result to <id>.log and records it, the end time and the
        duration in <id>.json, then closes <id>.log. Only the first call counts.
        """
        if self.closed:
            return
        self.append(f"\n[GUI] {result}\n")
        self.closed = True
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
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
    # Newest first by start time: ids sort as text, so "<time>_10" would come before
    # "<time>_9" (runs started in the same second); the id only breaks ties.
    logs.sort(key=lambda e: (_start_ts(e), e["id"]), reverse=True)
    return logs


def _start_ts(entry: dict) -> float:
    """
    Inputs: entry (dict) - a run log's <id>.json fields.
    Output: float - its "started_ts" (seconds since the epoch); for an older log without
    it, the time parsed from its id ("%Y%m%d_%H%M%S", a "_N" suffix ignored); 0.0 when
    neither can be read.
    """
    try:
        return float(entry["started_ts"])
    except (KeyError, TypeError, ValueError):
        pass
    try:
        return datetime.strptime(str(entry.get("id", ""))[:15], "%Y%m%d_%H%M%S").timestamp()
    except ValueError:
        return 0.0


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
    if status == "running" and entry.get("id") not in active_run_ids():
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
# Input root / output folders and Ignore defaults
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


def inputs_summary(root_s: str | None, include, ignore, lang: str = DEFAULT_LANG,
                   tests=None) -> str:
    """
    Inputs: root_s (str | None) - the Input root folder field; include, ignore (list[str]
    | str | None) - the Include / Ignore chips; lang (str) - interface language; tests
    (list[str] | str | None) - the Test files chips.
    Output: str - the one-line markdown shown in place of the input group when it is
    collapsed: the root folder and how many Include / Ignore / Test files patterns it has.
    """
    root = clean_path(root_s) or t(lang, "inputs_none")
    return t(lang, "inputs_summary", root=root, inc=len(chip_values(include)),
             ign=len(chip_values(ignore)), tst=len(chip_values(tests)))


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
                 "delete_chat", "retries", "mode", "sync", "ignore", "include",
                 "docker", "docker_vmode", "docker_versions", "test_files", "more_tasks",
                 "local_url", "local_model")

# Chip fields (lists of patterns) among PRESET_FIELDS -> the picker's suggestions.
CHIP_FIELDS = {"ignore": IGNORE_SUGGESTIONS, "include": INCLUDE_SUGGESTIONS,
               "test_files": TEST_FILE_SUGGESTIONS}

# Preset groups (the "group" field of a preset): a preset saved without one is in
# DEFAULT_PRESET_GROUP, except the test presets (names starting with TEST_PRESET_PREFIX,
# from gui/presets.default.json), which are in TEST_PRESET_GROUP. setup.sh writes the
# same groups into gui/presets.json.
DEFAULT_PRESET_GROUP = "misc"
TEST_PRESET_GROUP = "test"
TEST_PRESET_PREFIX = "test_"

# The autosave group holds exactly one preset, AUTOSAVE_NAME: the New run form as it was
# when the app shut down, or just before another preset was loaded (autosave_form).
AUTOSAVE_GROUP = "autosave"
AUTOSAVE_NAME = "autosave"

# Centred overlay windows: "Load preset" and, in front of it, its "Move" window (the
# box-shadow dims the page behind each). A ✕ at the upper right closes each one. Every
# preset is a record card: click it to load it; its red ✕ (upper right) deletes it and its
# "move" (lower right) opens the Move window.
PRESET_MODAL_CSS = """
#preset-modal, #preset-move-modal {
    position: fixed !important; top: 50%; left: 50%; transform: translate(-50%, -50%);
    overflow-y: auto; border-radius: 12px; background: var(--background-fill-primary);
}
#preset-modal {
    z-index: 1000; width: min(600px, 92vw) !important; max-height: 80vh; padding: 16px;
    box-shadow: 0 0 0 100vmax rgba(0, 0, 0, .45), 0 12px 40px rgba(0, 0, 0, .35);
}
#preset-move-modal {
    z-index: 1100; width: min(380px, 88vw) !important; max-height: 70vh; padding: 14px;
    box-shadow: 0 0 0 100vmax rgba(0, 0, 0, .25), 0 12px 40px rgba(0, 0, 0, .45);
}
#preset-close, #preset-move-close {
    position: absolute !important; top: 10px; right: 12px; z-index: 5;
    width: 30px !important; min-width: 30px !important; height: 30px; padding: 0 !important;
    flex: none !important; border-radius: 8px !important; font-size: 16px; line-height: 1;
}
#preset-modal .preset-group { margin-bottom: 6px; }
#preset-modal .preset-card {
    position: relative; margin-bottom: 6px; overflow: visible; padding: 0 !important;
    border: none !important; background: transparent !important;
}
#preset-modal .preset-card .preset-load {
    width: 100%; min-height: 66px; justify-content: flex-start; align-items: flex-start;
    text-align: left; white-space: normal; font-weight: 500;
    padding: 10px 46px 30px 12px !important; border-radius: 10px !important;
    border: 1px solid var(--border-color-primary) !important;
    background: var(--background-fill-secondary) !important;
}
#preset-modal .preset-card .preset-del {
    position: absolute !important; top: 6px; right: 6px; z-index: 2;
    width: 26px !important; min-width: 26px !important; height: 26px; padding: 0 !important;
    flex: none !important; border-radius: 6px !important; line-height: 1;
    background: #dc2626 !important; border-color: #dc2626 !important; color: #fff !important;
}
#preset-modal .preset-card .preset-del:hover { background: #b91c1c !important; }
#preset-modal .preset-card .preset-move {
    position: absolute !important; bottom: 6px; right: 6px; z-index: 2;
    width: auto !important; min-width: 0 !important; flex: none !important;
    padding: 2px 10px !important; font-size: 12px; border-radius: 6px !important;
    border: 1px solid var(--border-color-primary) !important;
    background: var(--background-fill-primary) !important;
}
#preset-move-groups .wrap { flex-direction: column; gap: 6px; }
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
    retries as int, mode one of MODES. "login" is always True for a
    LOGIN_REQUIRED LLM.
    """
    out = dict(zip(PRESET_FIELDS, values))
    out["root"], out["output"] = clean_path(out["root"]), clean_path(out["output"])
    for key in ("llm", "task", "title", "prompt", "sync"):
        out[key] = out[key] or ""
    for key in ("local_url", "local_model"):        # the Local LLM's server and model
        out[key] = (out.get(key) or "").strip()
    for key in CHIP_FIELDS:
        out[key] = chip_values(out[key])
    for key in ("login", "headless", "delete_chat", "docker"):
        out[key] = bool(out.get(key))
    out["login"] = out["login"] or needs_login(out["llm"])
    out["retries"] = int(out["retries"] or 0)
    out["mode"] = out["mode"] if out["mode"] in MODES else NORMAL_MODE
    out["docker_vmode"] = out["docker_vmode"] if out["docker_vmode"] in VMODES else VMODE_AUTO
    out["docker_versions"] = version_pairs(out["docker_versions"])
    out["more_tasks"] = filled_tasks(out.get("more_tasks"))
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
    if name == AUTOSAVE_NAME or (group is not None and clean_group(group) == AUTOSAVE_GROUP):
        return False, t(lang, "preset_autosave_reserved")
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


def move_presets(names, group: str | None, lang: str = DEFAULT_LANG) -> tuple[bool, str]:
    """
    Inputs: names (list[str] | None) - presets to move; group (str | None) - the group
    to put them in (cleaned by clean_group: empty = DEFAULT_PRESET_GROUP; a new name
    makes a new group); lang (str) - language of the message.
    Output: (ok, message) - ok is False when nothing was picked or presets.json cannot be
    written (then nothing moves). Sets the "group" of every named preset that still
    exists and rewrites presets.json once (write_presets, atomic); the presets keep
    their values and "saved_at". Names already gone are ignored.
    """
    names = [n for n in (names or []) if n]
    if not names:
        return False, t(lang, "preset_mv_pick_first")
    group = clean_group(group)
    if group == AUTOSAVE_GROUP:
        return False, t(lang, "preset_autosave_reserved")
    presets = load_presets()
    moved = [n for n in names if n in presets]
    for name in moved:
        presets[name] = {**presets[name], "group": group}
    if moved:
        try:
            write_presets(presets)
        except OSError as exc:
            return False, t(lang, "preset_mv_err", exc=exc)
    return True, t(lang, "preset_moved", n=len(moved), group=group,
                   names=", ".join(f"**{n}**" for n in moved) or "-")


# The New run form as last seen by the server (remember_form, on every field change):
# the page cannot be asked for its values while the app shuts down.
FORM_SNAPSHOT: dict = {}
FORM_SNAPSHOT_LOCK = threading.Lock()
AUTOSAVE_LOCK = threading.Lock()      # one writer of presets.json for the autosave
_EXIT_AUTOSAVED = False               # autosave_on_exit already ran


def remember_form(*values) -> None:
    """
    Inputs: values - the form values in PRESET_FIELDS order.
    Output: None. Stores them (preset_values) as FORM_SNAPSHOT, what autosave_on_exit
    writes. Bad values are ignored, so a half-typed field never raises.
    """
    try:
        snap = preset_values(*values)
    except Exception:
        return
    with FORM_SNAPSHOT_LOCK:
        FORM_SNAPSHOT.clear()
        FORM_SNAPSHOT.update(snap)


def write_autosave(values: dict) -> bool:
    """
    Inputs: values (dict) - preset_values() output.
    Output: bool - True when presets.json was written. Replaces whatever the autosave group
    held (and any preset named AUTOSAVE_NAME) with one preset AUTOSAVE_NAME holding
    values, so the group never has more than one record. Errors are printed, never raised.
    """
    with AUTOSAVE_LOCK:
        presets = {n: p for n, p in load_presets().items()
                   if n != AUTOSAVE_NAME and preset_group(n, p) != AUTOSAVE_GROUP}
        presets[AUTOSAVE_NAME] = {**values, "group": AUTOSAVE_GROUP,
                                  "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        try:
            write_presets(presets)
        except OSError as exc:
            print(f"[GUI] Could not write the autosave preset: {exc}")
            return False
    return True


def autosave_form(*values) -> bool:
    """
    Inputs: values - the form values in PRESET_FIELDS order.
    Output: bool - write_autosave's result. Also refreshes FORM_SNAPSHOT.
    """
    remember_form(*values)
    with FORM_SNAPSHOT_LOCK:
        snap = dict(FORM_SNAPSHOT)
    return bool(snap) and write_autosave(snap)


def autosave_before_load(name: str, *values) -> None:
    """
    Inputs: name (str) - the preset just picked in the Load window; values - the form
    values (preset_inputs) still on the page.
    Output: None. Saves the form into the autosave group before the picked preset
    replaces it. Skipped when the pick is the autosave itself (saving first would
    overwrite the very record being loaded) or no longer exists.
    """
    if name and name != AUTOSAVE_NAME and name in load_presets():
        autosave_form(*values)


def autosave_on_exit() -> None:
    """
    Inputs: none.
    Output: None. Writes FORM_SNAPSHOT as the autosave preset, once per process (Quit,
    signal handler and atexit may all call it). Nothing when the page never sent its form.
    """
    global _EXIT_AUTOSAVED
    if _EXIT_AUTOSAVED:
        return
    _EXIT_AUTOSAVED = True
    with FORM_SNAPSHOT_LOCK:
        snap = dict(FORM_SNAPSHOT)
    if snap and write_autosave(snap):
        print("[GUI] Saved the form as preset 'autosave'.", flush=True)


def install_exit_autosave() -> None:
    """
    Inputs: none (call from the main thread, before launch).
    Output: None. Runs autosave_on_exit at a normal exit / Ctrl+C (atexit) and on SIGTERM
    (run.sh stop), SIGHUP (terminal closed) and SIGBREAK (Windows console closed), then
    ends the process as that signal would have. A kill -9 or Windows TerminateProcess
    cannot be caught: nothing is saved then.
    """
    atexit.register(autosave_on_exit)

    def handler(signum, frame):
        """
        Inputs: signum (int), frame - from the signal module.
        Output: never returns: autosaves, then exits with 128 + signum.
        """
        autosave_on_exit()
        os._exit(128 + signum)

    for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass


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
    p["more_tasks"] = filled_tasks(p.get("more_tasks"))
    # A preset saved before the Test files existed gets the defaults.
    p["test_files"] = (list(DEFAULT_TEST_FILES) if p.get("test_files") is None
                       else chip_values(p["test_files"]))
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
        elif key == "prompt":                 # shown only: always the current protocol
            updates.append(gr.update(value=default_prompt(lang)))
        elif (value is None or (key == "llm" and value not in LLMS)
                or (key == "mode" and value not in MODES)):
            updates.append(gr.update())
        elif key == "more_tasks":             # the more_tasks state takes the list itself
            updates.append(task_rows(value))
        elif key in CHIP_FIELDS:
            updates.append(chips_update(value, CHIP_FIELDS[key]))
        elif key == "docker_versions":        # the docker_rows state takes the rows as they are
            updates.append(version_rows(value))
        elif key == "docker_vmode":
            updates.append(gr.update(value=value if value in VMODES else VMODE_AUTO))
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


class RunRouter:
    """
    Stands in for sys.stdout / sys.stderr for the whole app: text printed while working
    for a run (CURRENT_RUN set: the run's thread, its asyncio tasks and asyncio.to_thread
    calls) goes to that run's live log and run log; everything is also written to the real
    stream (the console), as before. So several runs can print at the same time without
    their logs mixing. Other attributes (encoding, fileno, ...) are the real stream's.
    """

    def __init__(self, original):
        """
        Inputs: original - the real stream (sys.stdout or sys.stderr when installed).
        Output: None.
        """
        self.original = original

    def write(self, text: str) -> int:
        """
        Inputs: text (str).
        Output: int - number of characters accepted.
        """
        if text:
            run = CURRENT_RUN.get()
            if run is not None:
                run_append(run, text)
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

    def __getattr__(self, name):
        """Inputs: name (str). Output: the real stream's attribute of that name."""
        return getattr(self.original, name)


def install_run_router() -> None:
    """
    Inputs: none.
    Output: None. Puts a RunRouter in front of sys.stdout and sys.stderr, once (it stays:
    text printed outside a run only goes to the console, as before).
    """
    if not isinstance(sys.stdout, RunRouter):
        sys.stdout = RunRouter(sys.stdout)
    if not isinstance(sys.stderr, RunRouter):
        sys.stderr = RunRouter(sys.stderr)


def run_append(run: dict, text: str) -> None:
    """
    Inputs: run (dict) - a RUNS entry; text (str) - output it printed.
    Output: None. Adds the text to its live log (the newest RUN_LOG_KEEP characters are
    kept) and to its run log file.
    """
    with run["lock"]:
        run["log"] = (run["log"] + text)[-RUN_LOG_KEEP:]
        run["rev"] += 1
        run["run_log"].append(text)


def set_run_bot(bot) -> None:
    """
    Inputs: bot - the session the current run just made (None when it is stopped).
    Output: None. Stores it in the current run (CURRENT_RUN), so Stop and the history page
    can find it. Does nothing outside a run.
    """
    run = CURRENT_RUN.get()
    if run is not None:
        run["bot"] = bot
        if bot is not None:
            link_run_log(run, bot)


def link_run_log(run: dict, bot) -> None:
    """
    Inputs: run (dict) - a RUNS entry; bot - the session it just made.
    Output: None. Stores the bot's log folder (resolved) as "session_dir" in the run's
    log/gui_runs/<id>.json, so deleting that session record also deletes this run log
    (remove_session_run_logs). Never raises.
    """
    run_log = run["run_log"]
    try:
        run_log.meta["session_dir"] = str(Path(bot.session_dir).resolve())
        if run_log.ok and not run_log.closed:
            run_log._write_meta()
    except Exception:
        pass


def active_runs() -> list[dict]:
    """Inputs: none. Output: list[dict] - the runs still going (not done), oldest first."""
    with RUNS_LOCK:
        return [r for r in RUNS.values() if not r["done"]]


def active_run_ids() -> set[str]:
    """Inputs: none. Output: set[str] - ids (= run-log ids) of the runs still going."""
    return {r["id"] for r in active_runs()}


def active_session_dirs() -> set[Path]:
    """
    Inputs: none.
    Output: set[Path] - the log folders (resolved) of the sessions of the runs still going.
    """
    dirs = set()
    for r in active_runs():
        bot = r.get("bot")
        try:
            if bot is not None:
                dirs.add(Path(bot.session_dir).resolve())
        except Exception:
            pass
    return dirs


def run_title(task: str | None, project: str | None, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: task (str | None) - the run's task; project (str | None) - its Claude project
    (a sync-only run has no task); lang (str).
    Output: str - the live log's title: the task on one line, cut to its first
    RUN_TITLE_CHARS characters + " and more" when longer; "🔄 sync to <project>" for a
    sync-only run.
    """
    text = " ".join((task or "").split())
    if not text:
        return t(lang, "log_sync_task", project=project) if project else "-"
    if len(text) > RUN_TITLE_CHARS:
        return text[:RUN_TITLE_CHARS] + t(lang, "run_and_more")
    return text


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
    elif llm == "Local":
        from llm.session.local_session import LocalSession
        # No browser: login / headless are ignored. Server and model come from the
        # cfg when given, else LOCAL_LLM_URL / LOCAL_LLM_MODEL.
        bot = LocalSession(base_url=cfg.get("local_url") or None,
                           model=cfg.get("local_model") or None, agent_skill=skill)
    else:
        raise ValueError(f"Unknown LLM: {llm!r} (expected one of {list(LLMS)})")
    bot.max_retries = cfg["retries"]
    bot.run_in_docker = bool(cfg.get("docker"))
    # Runtime version: Manual - {kind: version}, used instead of docker/<lang>-version.txt.
    bot.docker_versions = dict(cfg.get("docker_versions") or {})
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
    Output: None. Corrects <session>/session_meta.json, where the cancelled pipeline recorded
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
    never raised. Clears the current run's bot when it is this bot.
    """
    try:
        await asyncio.wait_for(bot.stop(), BOT_STOP_TIMEOUT)
    except asyncio.TimeoutError:
        print(f"[GUI] The browser did not close within {BOT_STOP_TIMEOUT}s; leaving it.")
    except Exception as exc:
        print(f"[GUI] Error while stopping the bot: {exc}")
    run = CURRENT_RUN.get()
    if run is not None and run.get("bot") is bot:
        run["bot"] = None


def chat_url_of(bot) -> str | None:
    """
    Inputs: bot - a session whose run just ended (its browser may still be open).
    Output: str | None - the address of the chat it ended in: the open page, else the
    URL of its last exchange, else the newest URL it recorded; None when none of them
    is a chat URL.
    """
    page = getattr(bot, "page", None)
    try:
        current = page.url if page is not None and not page.is_closed() else None
    except Exception:
        current = None
    recorded = list(getattr(bot, "chat_urls", None) or [])
    for url in (current, getattr(bot, "_last_chat_url", None), *reversed(recorded)):
        if url and bot.is_chat_url(url):
            return url
    return None


async def run_task(cfg: dict, task: str, dst: Path, resume_url: str | None = None,
                   chat_urls=(), last: bool = True):
    """
    Inputs: cfg (dict) - validated form values; task (str) - the task to run; dst (Path) -
    the prepared output folder; resume_url (str | None) - the chat to continue (a later
    task of a chain; the run fails when it cannot be opened); chat_urls (list[str]) -
    the chats the earlier tasks used; last (bool) - no task follows.
    Output: (ok, url, chat_urls) - whether bot.run succeeded; the chat the next task
    resumes (None when last, not ok or unknown); every chat used so far. With "Delete
    chat when finished" the chat is deleted only when the chain ends here: after the
    last task, or after one that was not resolved. Always stops the bot. A closed or
    crashed browser window raises BrowserGone (recorded in meta.json).
    """
    bot = make_bot(cfg)
    set_run_bot(bot)
    try:
        if cfg.get("project"):
            bot.project_sync_root = dst
        extra = {}
        if resume_url:
            bot.resume_required = True           # never go on in some other chat
            bot.chat_urls = list(chat_urls)      # so a delete removes all of them
            extra["resume_url"] = resume_url
        ok = await guarded(bot, bot.run(
            task=task, folder_name=dst, test_files=cfg.get("test_files"),
            exclude=cfg.get("ignore"), include=cfg.get("include") or None,
            del_chat_after_finish=cfg["delete_chat"] and last, **extra,
        ))
        url = chat_url_of(bot) if ok and not last else None
        if cfg["delete_chat"] and not ok and not last:
            await guarded(bot, bot.delete_current_chat())
        return bool(ok), url, list(getattr(bot, "chat_urls", None) or [])
    except BrowserGone as exc:
        note_browser_gone(bot, str(exc))
        raise
    finally:
        await stop_bot(bot)


async def run_job(cfg: dict) -> str:
    """
    Inputs: cfg (dict) - validated form values.
    Output: (ok, message) - ok (bool) whether the run succeeded, message (str) a one-line
    result. prepare_output() first (the root is copied into a separate output folder),
    then runs the unified pipeline in the output folder: bot.run (no agent is chosen:
    every file is edited and checked by the agent of its type), the Ignore list
    (exclude=...) and the Include list (include=...: the
    only files the LLM sees; empty = all). Every file change is kept in the run's file
    history. cfg["task"] runs first, then every task of cfg["more_tasks"], each in a new
    session that resumes the chat of the one before (run_task); the chain stops at the
    first task that does not succeed (or on Stop / an error). In Claude project mode the
    files to sync are taken relative to the output folder. The run is guarded: a browser
    window that is closed or crashes ends it with BrowserGone (recorded in meta.json).
    """
    if cfg.get("sync_only"):
        return await sync_job(cfg)
    lang = cfg.get("lang", DEFAULT_LANG)
    dst = prepare_output(cfg)
    tasks = [cfg["task"], *(cfg.get("more_tasks") or [])]
    total, url, chat_urls = len(tasks), None, []
    for number, task in enumerate(tasks, 1):
        run = CURRENT_RUN.get()
        if run is not None and run.get("stop_requested") is not None:
            raise asyncio.CancelledError
        if total > 1:
            print(f"\n[GUI] ===== Task {number}/{total}: {task.strip().splitlines()[0]} =====")
        try:
            ok, url, chat_urls = await run_task(cfg, task, dst, url, chat_urls,
                                                last=number == total)
        except BaseException:
            if total > 1:
                print(f"\n[GUI] Task {number}/{total} did not finish; "
                      f"{total - number} later task(s) not run.")
            raise
        if total == 1:
            return ok, t(lang, "done_success" if ok else "done_unresolved")
        if not ok:
            return False, t(lang, "chain_unresolved", i=number, n=total, left=total - number)
        print(f"\n[GUI] Task {number}/{total} finished: success.")
        if number < total and not url:
            return False, t(lang, "chain_no_url", i=number, n=total, left=total - number)
    return True, t(lang, "done_chain", n=total)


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
    set_run_bot(bot)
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
              retries, mode=NORMAL_MODE, sync_s="", lang=DEFAULT_LANG,
              ignore_s=None, include_s=None, docker=False, docker_vmode=VMODE_AUTO,
              docker_rows=None, test_files_s=None, more_tasks=None,
              local_url="", local_model=""):
    """
    Inputs: local_url, local_model (str) - the Local LLM's server URL and model name
    (cfg["local_url"] / cfg["local_model"]; empty = LOCAL_LLM_URL / LOCAL_LLM_MODEL, then
    the session defaults); the form values (str / bool / number); root_s (str) - the Input root folder
    field (the project; Include / Ignore are matched inside it); output_s (str) - the
    Output folder field (empty = the root); login (bool) - the "Login to LLM" box (always
    on for a LOGIN_REQUIRED LLM); mode (str) - NORMAL_MODE or PROJECT_MODE (only
    used for Claude); sync_s (str) - the "Files to sync" field; lang (str) - language of
    the error messages (stored as cfg["lang"]); ignore_s (list[str] | str | None) - the
    Ignore chips (None = not given: the agents' own defaults); include_s (list[str] | str
    | None) - the Include chips (empty / None = everything); docker (bool) - the "Run in
    Docker" box; docker_vmode (str) - its Runtime version switch (VMODE_AUTO /
    VMODE_MANUAL); docker_rows - the version rows (the docker_rows state); test_files_s
    (list[str] | str | None) - the Test files chips (None = DEFAULT_TEST_FILES), stored
    as cfg["test_files"].
    Output: (cfg, error) - cfg is a dict for run_job() and error is None, or cfg is None
    and error explains what is wrong. The root is required; a root that does not exist
    yet is created, empty, once every other check passed (a file there is an error);
    the output folder may be the root (in place) or lie outside it, never inside
    it (the copy would copy itself). No agent is picked here: during the run every
    file is edited and checked by the agent of its type. A task is always required, except in Claude
    project mode: there the title field is the project name and is required
    (cfg["project"]), and an empty task means sync only (cfg["sync_only"]), which then
    needs a pattern to sync. cfg["ignore"] is the Ignore list ([] = ignore nothing; None
    when ignore_s is None), cfg["include"] the Include list ([] = everything),
    cfg["docker"] the Docker box, cfg["docker_versions"] the {kind: version} of the
    Manual rows ({} for Auto, without Docker or with no row filled; a version that is not
    one, or a language set twice, is an error). more_tasks (list[str] | None) - the added
    task boxes; the filled ones are cfg["more_tasks"] and need a first task and the login.
    """
    task, prompt = (task or "").strip(), (prompt or "").strip()
    more = filled_tasks(more_tasks)
    if more and not task:
        return None, t(lang, "err_chain_first")
    if more and not (login or needs_login(llm) or llm == "Local"):
        return None, t(lang, "err_chain_login")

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
    # passed) and used as an empty project: the LLM then creates the files it needs.
    if not root.exists():
        try:
            root.mkdir(parents=True)
        except OSError as exc:
            return None, t(lang, "err_root_create", path=root, exc=exc)
        print(f"[GUI] Created the input root folder (empty): {root}")

    ignore = None if ignore_s is None else chip_values(ignore_s)
    include = chip_values(include_s)
    test_files = (list(DEFAULT_TEST_FILES) if test_files_s is None
                  else chip_values(test_files_s))
    versions = {}
    if docker and docker_vmode == VMODE_MANUAL:
        versions, error = versions_from_rows(docker_rows, lang)
        if error:
            return None, error

    return {
        "llm": llm, "task": task, "root": root, "output": dst,
        "more_tasks": more,
        "prompt": prompt,
        "title": (title or "").strip(),
        "login": bool(login) or needs_login(llm), "headless": bool(headless),
        "delete_chat": bool(delete_chat),
        "retries": int(retries or 0),
        "project": project,
        "sync": parse_sync_patterns(sync_s) if project else [],
        "sync_only": sync_only,
        "ignore": ignore,
        "include": include,
        "test_files": test_files,
        "docker": bool(docker),
        "docker_versions": versions,
        "local_url": (local_url or "").strip(),
        "local_model": (local_model or "").strip(),
        "lang": lang,
    }, None


def folders_overlap(a, b) -> bool:
    """
    Inputs: a, b (str | Path) - two folders (resolved, as build_cfg stores them).
    Output: bool - True when they are the same folder or one lies inside the other.
    """
    a, b = Path(a), Path(b)
    return a == b or a in b.parents or b in a.parents


def active_folders() -> list[dict]:
    """
    Inputs: none.
    Output: list[dict] - the folders of every run still going, oldest first:
    {"run": the RUNS entry, "title": its live-log title, "root": its input root (Path),
    "output": its output folder (Path; the root itself for an in-place run)}. Built from
    RUNS each time, so a run leaves the list the moment it is done.
    """
    return [{"run": r, "title": r["title"], "root": Path(r["cfg"]["root"]),
             "output": Path(r["cfg"]["output"])} for r in active_runs()]


def run_clash(cfg: dict, lang: str = DEFAULT_LANG) -> str | None:
    """
    Inputs: cfg (dict) - a validated run (build_cfg); lang (str).
    Output: str | None - why it cannot start next to the runs already going
    (active_folders), checked in this order against each of them, where "overlap" means
    the same folder or one inside the other (folders_overlap):
      1. its output folder overlaps that run's input root (it would change files that run
         reads);
      2. its input root overlaps that run's output folder (it would read files that run
         is still changing);
      3. its output folder overlaps that run's output folder (both would change the same
         files);
    or it uses the same chat of the same LLM (same title or project name: the same resume
    token, so both would write into one chat). None when it may start.
    """
    name = cfg.get("project") or cfg.get("title")
    new_in, new_out = Path(cfg["root"]), Path(cfg["output"])
    for busy in active_folders():
        run, other = busy["run"], busy["run"]["cfg"]
        if folders_overlap(new_out, busy["root"]):
            return t(lang, "run_busy_out_in", path=new_out, other=busy["root"],
                     title=busy["title"])
        if folders_overlap(new_in, busy["output"]):
            return t(lang, "run_busy_in_out", path=new_in, other=busy["output"],
                     title=busy["title"])
        if folders_overlap(new_out, busy["output"]):
            return t(lang, "run_busy_output", path=new_out, other=busy["output"],
                     title=busy["title"])
        if name and other["llm"] == cfg["llm"] and (other.get("project")
                                                     or other.get("title")) == name:
            return t(lang, "run_busy_title", title=run["title"], llm=cfg["llm"], name=name)
    return None


def start_run(llm, task, root_s, output_s, title, prompt, login, headless, delete_chat,
              retries, mode=NORMAL_MODE, sync_s="", lang=DEFAULT_LANG,
              ignore_s=None, ignore_auto=None, include_s=None, docker=False,
              docker_vmode=VMODE_AUTO, docker_rows=None, test_files_s=None,
              more_tasks=None, local_url="", local_model=""):
    """
    Inputs: the form values (as in build_cfg; more_tasks - the added task boxes; lang also
    sets the language of the run's
    texts); ignore_auto (list[str] | None) - the Ignore picker's last automatic value:
    when the picker still holds it (not edited), the defaults are worked out again from
    the root folder now, so a run started right after typing the root gets its
    languages' list; include_s (list[str] | None) - the Include chips; docker (bool) -
    the "Run in Docker" box; docker_vmode (str), docker_rows - its Runtime version
    switch and version rows (build_cfg).
    Output: (status text, run ids) - the run is started in a background thread (its own
    event loop, bot and browser tab) and listed as a live log (run_ids()); other runs may
    already be going. Refused, with the reason, when the form is not valid or the run
    clashes with one that is going (run_clash). The whole output and the result are also
    saved as a run log (RunLog, log/gui_runs/), listed by 📜 Show log.
    """
    if (ignore_s is not None and ignore_auto is not None
            and chip_values(ignore_s) == chip_values(ignore_auto)):
        ignore_s = default_ignore(input_kinds(root_s))
    cfg, error = build_cfg(llm, task, root_s, output_s, title, prompt, login, headless,
                           delete_chat, retries, mode, sync_s, lang, ignore_s,
                           include_s, docker, docker_vmode, docker_rows, test_files_s,
                           more_tasks, local_url, local_model)
    if error:
        return f"⚠️ {error}", run_ids()
    # The clash check and the listing of the new run in RUNS happen under one hold of
    # RUNS_LOCK, so two runs started at the same moment can never both pass the check.
    with RUNS_LOCK:
        clash = run_clash(cfg, lang)
        if clash:
            return f"⚠️ {clash}", run_ids()
        run = register_run(cfg, llm, lang)
    run["thread"].start()
    return t(lang, "run_started", title=run["title"], where=run["where"]), run_ids()


def register_run(cfg: dict, llm: str, lang: str = DEFAULT_LANG) -> dict:
    """
    Inputs: cfg (dict) - a validated run (build_cfg) that passed run_clash; llm (str) -
    the GUI name of its LLM; lang (str).
    Output: dict - the new RUNS entry, already listed in RUNS (so active_folders sees its
    folders at once), with its worker thread made but not started. Call it while holding
    RUNS_LOCK, right after run_clash.
    """
    where = llm
    if cfg["project"]:
        where += t(lang, "where_project", project=cfg["project"], n=len(cfg["sync"]))
    if cfg["more_tasks"]:
        where += t(lang, "where_tasks", n=len(cfg["more_tasks"]) + 1)
    if cfg["docker"]:
        where += t(lang, "where_docker")
    if cfg["docker_versions"]:
        where += t(lang, "where_versions", versions=", ".join(
            f"{DOCKER_LABELS.get(k, k)} {v}" for k, v in cfg["docker_versions"].items()))

    install_run_router()
    run_log = RunLog(cfg)
    run = {"id": run_log.id, "cfg": cfg, "lang": lang, "llm": llm,
           "title": run_title(cfg["task"], cfg.get("project"), lang), "where": where,
           "thread": None, "loop": None, "task": None, "bot": None,
           "stop_requested": None, "abandoned": False, "done": False, "status": "",
           "started": time.time(), "log": "", "rev": 0, "open": True,
           "run_log": run_log, "lock": threading.RLock()}
    run["thread"] = threading.Thread(target=run_worker, args=(run,), daemon=True,
                                     name=f"run-{run['id']}")
    with RUNS_LOCK:
        RUNS[run["id"]] = run
    return run


def run_worker(run: dict) -> None:
    """
    Inputs: run (dict) - a RUNS entry.
    Output: None. Thread body: marks the thread as working for the run (CURRENT_RUN, so
    its output goes to the run's own log), runs run_job() on its own event loop and
    records how it ended (finish_run): ✅ success, ⚠️ finished but not resolved,
    ⏹️ stopped, ❌ error.
    """
    CURRENT_RUN.set(run)
    lang = run["lang"]
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    task_ = loop.create_task(run_job(run["cfg"]))
    run["loop"], run["task"] = loop, task_
    # Start from failure: if anything below raises before a branch sets the result
    # (e.g. printing on a full disk), the run must not be reported as a success.
    icon, msg = "❌", t(lang, "failed", exc="the run ended without a result")
    try:
        ok, msg = loop.run_until_complete(task_)
        icon = "✅" if ok else "⚠️"
    except asyncio.CancelledError:
        icon, msg = "⏹️", t(lang, "stopped")
    except BrowserGone as exc:
        icon, msg = "⏹️", t(lang, "browser_gone", reason=exc)
    except Exception as exc:
        icon, msg = "❌", t(lang, "failed", exc=short_error(exc))
        # The traceback with a shortened message: Playwright's call log would
        # otherwise repeat the whole prompt (every pasted file) twice.
        kind = type(exc).__qualname__
        if type(exc).__module__ != "builtins":
            kind = f"{type(exc).__module__}.{kind}"
        try:
            print("Traceback (most recent call last):\n"
                  + "".join(traceback.format_tb(exc.__traceback__))
                  + f"{kind}: {short_error(exc)}", file=sys.stderr)
        except Exception:                 # e.g. disk full: logging must not change the result
            pass
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:
            pass
        loop.close()
        run["loop"] = run["task"] = None
        finish_run(run, icon, msg)


def finish_run(run: dict, icon: str, msg: str) -> None:
    """
    Inputs: run (dict); icon (str) - "✅", "⚠️", "⏹️" or "❌"; msg (str) - the result.
    Output: None. Marks the run done with that result (shown in its panel's title row),
    adds it to the live log and closes its run log. Only the first call counts (a forced
    stop finishes a run before its thread ends).
    """
    line = f"{icon} {msg}"
    with run["lock"]:
        if run["done"]:
            return
        run["done"], run["status"] = True, line
        run["log"] = (run["log"] + f"\n[GUI] {line}\n")[-RUN_LOG_KEEP:]
        run["rev"] += 1
    try:
        run["run_log"].finish(ICON_STATUS.get(icon, "failed"), line)
    except Exception:                     # the panel already shows the result
        pass


def job_running() -> bool:
    """
    Inputs: none. Output: bool - True while at least one run is going (a run given up on
    by a forced stop no longer counts).
    """
    return bool(active_runs())


def force_stop_run(run: dict) -> None:
    """
    Inputs: run (dict) - a RUNS entry.
    Output: None. For a run that ignores Stop - stuck in a blocking call, or waiting on a
    browser that no longer answers: cancels its task again, terminates the Chrome its bot
    started when no other run works in that Chrome (bot.chrome_in_use_by_others: a shared
    Chrome is left alone, so the other runs go on), and finishes the run as "Stopped
    (forced)", so its panel shows the end and its output folder is free again. The old
    thread ends by itself once its blocking call returns. Nothing for a finished run.
    """
    if run["done"]:
        return
    run_append(run, "\n[GUI] The run did not stop in time - closing its browser and "
                    "abandoning it.\n")
    loop, task, bot = run.get("loop"), run.get("task"), run.get("bot")
    if loop is not None and task is not None:
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:
            pass
    shared = False
    try:
        shared = bool(bot is not None and bot.chrome_in_use_by_others())
    except Exception:
        pass
    proc = getattr(bot, "chrome_process", None)
    if proc is not None and not shared and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass
    run["abandoned"] = True
    finish_run(run, "⏹️", t(run["lang"], "stopped_forced"))


def stop_run(run_id: str, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: run_id (str) - a RUNS id; lang (str) - language of the status text.
    Output: str - status text. First press: cancels that run (its bot is shut down by
    run_job()) and, if it is still going STOP_FORCE_AFTER seconds later, force-stops it
    (force_stop_run). Pressing Stop again while it is stopping forces it at once. The
    other runs are not touched.
    """
    run = RUNS.get(run_id)
    if run is None or run["done"]:
        return t(lang, "nothing_running")
    if run["stop_requested"] is not None:     # second press: do not wait any longer
        force_stop_run(run)
        return t(lang, "stop_forcing")
    run["stop_requested"] = time.monotonic()
    loop, task = run.get("loop"), run.get("task")
    if loop is not None and task is not None:
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:                  # the loop just closed: the run is ending
            pass
    timer = threading.Timer(STOP_FORCE_AFTER, force_stop_run, args=(run,))
    timer.daemon = True
    timer.start()
    return t(lang, "stopping")


def stop_ui(lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: lang (str) - language of the status text.
    Output: str - status text. The form's Stop: stops every run going (stop_run for each;
    pressed again, it forces them). Each live log also has its own Stop.
    """
    runs = active_runs()
    if not runs:
        return t(lang, "nothing_running")
    for run in runs:
        stop_run(run["id"], lang)
    return t(lang, "stopping_all", n=len(runs))


def run_ids() -> list[str]:
    """Inputs: none. Output: list[str] - ids of the runs listed as live logs, newest first."""
    with RUNS_LOCK:
        return sorted(RUNS, key=lambda rid: RUNS[rid]["started"], reverse=True)


def sync_run_ids(current):
    """
    Inputs: current (list[str] | None) - the ids this page lists now.
    Output: the new id list when runs were started or removed elsewhere (another tab, or
    before the page was reloaded), so the live logs are re-drawn; otherwise nothing
    changes (gr.skip, or the same list on a Gradio without it).
    """
    ids = run_ids()
    if ids == list(current or []):
        skip = getattr(gr, "skip", None)
        return skip() if skip else current
    return ids


def dismiss_run(run_id: str) -> list[str]:
    """
    Inputs: run_id (str).
    Output: list[str] - the new id list. Removes a FINISHED run from the live logs (its
    run log stays on 📜 Show log); a run still going is kept.
    """
    with RUNS_LOCK:
        run = RUNS.get(run_id)
        if run is not None and run["done"]:
            del RUNS[run_id]
    return run_ids()


def run_log_text(run: dict) -> str:
    """Inputs: run (dict). Output: str - its live log as shown (newest RUN_LOG_KEEP chars)."""
    with run["lock"]:
        return run["log"]


def run_head_text(run: dict, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: run (dict); lang (str).
    Output: str - the markdown of its panel's title row: the title (run_title), where it
    runs (LLM, project, Docker), its state (⏳ running… or the result line) and how long
    it has been running / it ran.
    """
    with run["lock"]:
        done, status = run["done"], run["status"]
    state = status if done else t(lang, "log_running")
    seconds = (run["run_log"].meta.get("seconds") if done else None)
    if seconds is None:
        seconds = time.time() - run["started"]
    return f"**{run['title']}** · {run['where']} · {state} · {fmt_duration(seconds)}"


def run_tick(run_id: str, lang: str, seen: dict):
    """
    Inputs: run_id (str); lang (str); seen (dict) - {"rev"}: what this panel shows now.
    Output: (log box, title row, Stop, ✕, timer) updates for one panel: the log only when
    it changed and the panel is open, the title every time (the time counts up), Stop
    hidden and ✕ shown once the run ended, and the timer switched off then.
    """
    run = RUNS.get(run_id)
    if run is None:
        return gr.update(), gr.update(), gr.update(), gr.update(), gr.Timer(active=False)
    box = gr.update()
    if run["open"] and run["rev"] != seen.get("rev"):
        with run["lock"]:
            seen["rev"], text = run["rev"], run["log"]
        box = gr.update(value=text)
    done = run["done"]
    return (box, run_head_text(run, lang), gr.update(visible=not done),
            gr.update(visible=done), gr.Timer(active=not done))


def toggle_run(run_id: str, seen: dict):
    """
    Inputs: run_id (str); seen (dict) - the panel's {"rev"}.
    Output: (arrow, log section, log box) updates: folds or unfolds the run's log. The
    choice is kept with the run, so a re-drawn panel stays as it was; an unfolded log
    gets the newest text at once.
    """
    run = RUNS.get(run_id)
    if run is None:
        return gr.update(), gr.update(), gr.update()
    run["open"] = not run["open"]
    if not run["open"]:
        return gr.update(value="▸"), gr.update(visible=False), gr.update()
    with run["lock"]:
        seen["rev"], text = run["rev"], run["log"]
    return gr.update(value="▾"), gr.update(visible=True), gr.update(value=text)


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
  document.title = zh ? 'Cadence - 已退出' : 'Cadence - closed';
  document.body.innerHTML =
    '<div style="font:16px/1.6 system-ui,sans-serif;max-width:520px;margin:18vh auto;' +
    'text-align:center;padding:0 16px"><div style="font-size:46px">⏻</div><h2>' +
    (zh ? 'Cadence 已退出' : 'Cadence has quit') + '</h2><p>' +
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
    Output: None. Shuts Cadence down: stops the run in progress (Stop, then a forced
    stop when it has not ended after QUIT_WAIT seconds), closes the bots' Chrome windows
    (close_bot_browsers) and ends this process QUIT_EXIT_DELAY seconds later, so the
    page still gets its answer. run.sh then removes its pid / port files.
    """
    print("[GUI] Quit requested.", flush=True)
    runs = active_runs()
    if runs:
        print(f"[GUI] Quit: stopping {len(runs)} run(s) in progress...")
        stop_ui()
        deadline = time.monotonic() + QUIT_WAIT
        for run in runs:
            run["thread"].join(max(0.0, deadline - time.monotonic()))
        for run in runs:
            if run["thread"].is_alive():
                force_stop_run(run)
                run["thread"].join(3)
    autosave_on_exit()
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


async def _delete_in_tab(bot, urls: list[str]) -> dict[str, tuple[str, str]]:
    """
    Inputs: bot - a session whose page is its own tab; urls (list[str]) - the chat URLs
    of ONE saved session, deleted one after the other in that tab.
    Output: dict[str, tuple[str, str]] - url -> (CHAT_DELETED, "") or (CHAT_ERROR,
    detail). Each URL is opened with the session's own check (bot._goto_and_check:
    waits CHECK_REDIRECT_TIMEOUT_MS, then compares the path); a URL that redirects
    elsewhere is "chat not found". A failing URL is recorded and the next one is tried.
    Never raises.
    """
    results: dict[str, tuple[str, str]] = {}
    for url in urls:
        try:
            if not await bot._goto_and_check(url):
                results[url] = (CHAT_ERROR, f"chat not found: the saved URL now "
                                            f"opens {bot.page.url}")
                continue
            await bot.delete_current_chat_from_recents()
            results[url] = (CHAT_DELETED, "")
        except Exception as exc:
            results[url] = (CHAT_ERROR, str(exc) or exc.__class__.__name__)
    return results


async def _tab_bot(parent, cfg: dict):
    """
    Inputs: parent - a started session (its browser is open); cfg (dict) - make_bot
    values for the same LLM.
    Output: a new session of that LLM that works in a NEW TAB of parent's browser: it
    shares parent's browser and context (it starts no browser of its own) and gets
    focus emulation, so its clicks work while the tab is in the background. Close it
    with _close_tab_bot, never with stop() (that would close the shared browser).
    """
    bot = make_bot(cfg)
    try:                                     # its reserved log folder is never used
        Path(bot.session_dir).rmdir()
    except OSError:
        pass
    bot.browser, bot.context = parent.browser, parent.context
    bot.page = await parent.context.new_page()
    await bot._focus_page(parent.context, bot.page)
    return bot


async def _close_tab_bot(bot) -> None:
    """Inputs: bot - a session made by _tab_bot. Output: None. Closes its tab only."""
    bot.running = False
    try:
        if bot.page is not None and not bot.page.is_closed():
            await bot.page.close()
    except Exception:
        pass
    bot.page = bot.browser = bot.context = None


async def delete_remote_chats(llm: str, groups: list[list[str]], login: bool,
                              headless: bool) -> dict[str, tuple[str, str]]:
    """
    Inputs: llm (str) - "ChatGPT", "Claude", "Gemini" or "DeepSeek"; groups
    (list[list[str]]) - the chat URLs to delete, one list per saved session (a URL that
    is in an earlier list is skipped); login, headless (bool) - same meaning as in the
    run form (the login is forced on for a LOGIN_REQUIRED LLM).
    Output: dict[str, tuple[str, str]] - url -> (state, detail), state one of
      CHAT_DELETED - the chat was deleted (detail "")
      CHAT_ERROR   - it was not deleted; detail is the error text (a saved URL that
                     redirects elsewhere is reported as "chat not found ...")
    Starts ONE browser and gives every session its own tab (the first session uses the
    bot's own tab, the others _tab_bot), so all the sessions are deleted AT THE SAME
    TIME; inside one tab its chats go one after the other (_delete_in_tab). At most
    DELETE_TABS_MAX tabs work at once, the rest wait for a free slot. Each tab is closed
    when its session is done, the browser at the end. If the browser cannot be started,
    every URL gets CHAT_ERROR with that reason.
    """
    seen: set[str] = set()
    work: list[list[str]] = []
    for urls in groups:
        mine = [u for u in dict.fromkeys(urls) if u and u not in seen]
        seen.update(mine)
        if mine:
            work.append(mine)
    results: dict[str, tuple[str, str]] = {}
    if not work:
        return results

    cfg = {"llm": llm, "prompt": "", "login": login, "headless": headless,
           "retries": 0, "title": ""}
    try:
        bot = make_bot(cfg)
    except Exception as exc:
        return {u: (CHAT_ERROR, f"could not start the browser: {exc}")
                for urls in work for u in urls}
    try:
        try:
            await bot._initialize_provider()
        except Exception as exc:
            return {u: (CHAT_ERROR, f"could not start the browser: {exc}")
                    for urls in work for u in urls}

        if len(work) > 1:
            print(f"[GUI] Deleting the chats of {len(work)} sessions, one tab each "
                  f"(at most {DELETE_TABS_MAX} at a time).")
        slots = asyncio.Semaphore(DELETE_TABS_MAX)
        own_tab_used = False

        async def one(urls: list[str]) -> dict[str, tuple[str, str]]:
            """
            Inputs: urls (list[str]) - one session's chats.
            Output: dict - _delete_in_tab's result, in the bot's own tab (the first
            session to get a slot) or in a new tab (_tab_bot), closed afterwards.
            """
            nonlocal own_tab_used
            async with slots:
                if not own_tab_used:
                    own_tab_used = True
                    return await _delete_in_tab(bot, urls)
                try:
                    tab = await _tab_bot(bot, cfg)
                except Exception as exc:
                    return {u: (CHAT_ERROR, f"could not open a tab: {exc}") for u in urls}
                try:
                    return await _delete_in_tab(tab, urls)
                finally:
                    await _close_tab_bot(tab)

        for part in await asyncio.gather(*(one(urls) for urls in work)):
            results.update(part)
    finally:
        try:
            await bot.stop()
        except Exception as exc:
            print(f"[GUI] Error while stopping the bot: {exc}")
    return results


def remove_title_logs(title_dir: str | Path) -> bool:
    """
    Inputs: title_dir (str|Path) - a chat title's log folder, log/<chat title>/.
    Output: bool - True when it is gone. The title is always deleted as a whole: its
    meta.json (the resume token), its history.jsonl and every session folder in it,
    plus every run log of those sessions (remove_session_run_logs). Only a folder
    directly inside LOG_ROOT is touched.
    """
    root = LOG_ROOT.resolve()
    folder = Path(title_dir).resolve()
    if folder.parent != root:
        return False
    remove_session_run_logs(folder)
    shutil.rmtree(folder, ignore_errors=True)
    return not folder.exists()


def remove_session_run_logs(title_dir: Path) -> int:
    """
    Inputs: title_dir (Path) - a chat title's log folder, resolved.
    Output: int - how many run logs were deleted: every log/gui_runs/<id>.json (+ .log)
    whose "session_dir" is a session folder inside it, except the log of a run still
    going. Older run logs (written before runs recorded their folder) are not linked and
    stay.
    """
    gone = 0
    for entry in load_run_logs():
        linked = entry.get("session_dir")
        if not linked or run_log_state(entry) == "running":
            continue
        try:
            inside = title_dir in Path(linked).resolve().parents
        except (OSError, ValueError):
            inside = False
        if inside and delete_run_log(entry):
            gone += 1
    return gone


def title_groups(sessions: list[dict]) -> list[dict]:
    """
    Inputs: sessions (list[dict]) - load_sessions() entries (each may carry "llm").
    Output: list[dict] - one entry per chat title folder, in the order first seen:
    {"title", "title_dir", "sessions" (its entries), "kind" ("sync" when every session
    is a project sync, else "chat"), "urls" (every chat URL of its sessions and of the
    title's meta.json "chat_urls", oldest first, no duplicates)}.
    """
    groups: dict[str, dict] = {}
    for s in sessions or []:
        g = groups.setdefault(s["title_dir"], {"title": s["title"], "title_dir": s["title_dir"],
                                               "sessions": [], "urls": []})
        g["sessions"].append(s)
        g["urls"] += [*(s.get("urls") or []), s.get("url") or ""]
    for g in groups.values():
        shared = read_json(Path(g["title_dir"]) / TITLE_META_NAME).get("chat_urls")
        g["urls"] = [u for u in dict.fromkeys([*(shared if isinstance(shared, list) else []),
                                               *g["urls"]]) if u]
        g["kind"] = ("sync" if all(s.get("kind") == "sync" for s in g["sessions"])
                     else "chat")
    return list(groups.values())


def delete_sessions(sessions, login, headless, force) -> str:
    """
    Inputs: sessions (list[dict] | None) - load_sessions() entries, each plus "llm" (all the
    same LLM): every listed session of the titles to delete; login, headless (bool) -
    browser settings from the run form; force (bool) - remove a title's logs even if one
    of its remote chats could not be deleted.
    Output: str - status message, one line per title. A title is only ever deleted as a
    whole (title_groups): all its remote chats are deleted in ONE browser window, one tab
    per title, the titles at the same time (delete_remote_chats) - EVERY chat any of its
    sessions used (a chat that was full was replaced by a new one) - then its whole log
    folder log/<chat title>/ is removed (remove_title_logs) unless one of its remote
    deletes failed (also when a chat could not be found) and force is off. Which URLs are
    chats of this LLM is decided by its session class (is_chat_url).
    Project-sync titles have no chat: only their log folder is removed, no browser is
    opened for them and the project's remote files are never touched.
    """
    if not sessions:
        return ""
    if job_running():
        return "⚠️ A run is in progress - wait for it to finish (or press Stop) before deleting."

    llm = sessions[0]["llm"]
    session_cls = session_class(llm)
    titles = title_groups(sessions)

    def chats(g: dict) -> list[str]:
        """Inputs: g (dict) - a title group. Output: list[str] - its chat URLs of this LLM."""
        if g.get("kind") == "sync":
            return []
        return [u for u in g["urls"] if session_cls.is_chat_url(u)]

    groups = [chats(g) for g in titles]         # one browser tab per title
    urls = list(dict.fromkeys(u for g in groups for u in g))

    results: dict[str, tuple[str, str]] = {}
    if urls:
        try:
            results = asyncio.run(delete_remote_chats(llm, groups, login, headless))
        except Exception as exc:  # e.g. the event loop itself failed
            results = {u: (CHAT_ERROR, str(exc)) for u in urls}

    lines = []
    for g in titles:
        mine = chats(g)
        failed = [(u, results.get(u, (CHAT_ERROR, "not attempted"))[1]) for u in mine
                  if results.get(u, (CHAT_ERROR, ""))[0] != CHAT_DELETED]
        detail = "; ".join(f"{u}: {d}" if len(mine) > 1 else d for u, d in failed)
        what = f"{len(mine)} {llm} chats" if len(mine) > 1 else f"{llm} chat"
        n = len(g["sessions"])
        if g.get("kind") == "sync":
            note = "project-sync log removed (the project's files were not touched)"
        elif not mine:
            note = "no chat URL was saved for this title, so only the logs were removed"
        elif not failed:
            note = f"the {what} {'were' if len(mine) > 1 else 'was'} deleted"
        elif not force:
            which = (f"{len(failed)} of its {what}" if len(mine) > 1 else f"the {what}")
            lines.append(f"❌ **{g['title']}**: could not delete {which} ({detail}). "
                         "The logs were kept - tick the checkbox below to remove them anyway.")
            continue
        else:
            which = (f"{len(failed)} of its {what}" if len(mine) > 1 else f"the {what}")
            note = f"{which} could NOT be deleted ({detail}); the logs were removed anyway"
        if not remove_title_logs(g["title_dir"]):
            note += f"; its folder {g['title_dir']} could not be removed completely"
        lines.append(f"🗑️ Deleted **{g['title']}** ({n} session(s)): {note}.")
    return "\n\n".join(lines)


# ===========================================================================
# Chat rendering
# ===========================================================================

def make_chatbot():
    """
    Inputs: none.
    Output: (gr.Chatbot, bool) - the chat component and whether it uses the
    {"role","content"} message format (older Gradio versions fall back to pairs).
    elem_id "chat-view" lets APP_CSS wrap the long lines of the prompts' code blocks.
    """
    base = dict(label="Conversation", height=680, elem_id="chat-view")
    # Newest-API-last: each Gradio version accepts a different set of arguments. No
    # autoscroll (where the version has it): an opened chat is scrolled to the start of
    # its session (SCROLL_TO_SESSION_JS), not to its end.
    plain = (
        {"type": "messages", "show_copy_button": True},  # Gradio 4.4x / 5
        {"type": "messages"},
        {"buttons": ["copy", "copy_all"]},               # Gradio 6
    )
    variants = (*({**v, "autoscroll": False} for v in plain), *plain, {})
    for extra in variants:
        try:
            return gr.Chatbot(**base, **extra), True
        except TypeError:
            continue
    return gr.Chatbot(), True


# The ⏪ Restore page (its texts, diff view and handlers): gui/history_view.py.
try:                                    # gui/ as a package (python -m gui.gui) ...
    from gui import history_view
except ImportError:                     # ... or run as a script (gui/ is sys.path[0])
    import history_view


# Column of the records table holding "🔍 See detail" (open_chat opens the meta page).
DETAIL_COL = 7
# Column holding "⏪ Restore" (gui/history_view.py opens the Restore page).
RESTORE_COL = 8


def title_key(session: dict) -> str:
    """
    Inputs: session (dict) - a load_sessions() entry.
    Output: str - its chat title folder's name: what a tick selects (a title is deleted
    as a whole, with every session in it).
    """
    return Path(session.get("title_dir") or session["dir"]).name


def history_rows(sessions: list[dict], selected: list[str],
                 lang: str = DEFAULT_LANG) -> list[list]:
    """
    Inputs: sessions (list[dict]) - entries of load_sessions(); selected (list[str]) -
    title folder names ticked for deletion (title_key); lang (str) - language of the
    detail cell.
    Output: list[list] - table rows [tick, title, started, rounds, session key, type,
    status, "🔍 See detail", "⏪ Restore"], one block per chat title (sessions arranged
    by group_by_title): the title and the tick are shown on the block's first row only
    (the tick is "☑" for a selected title, "☐" otherwise; ticking any row of the block
    ticks the title), the later rows of the block leave both cells empty. The session
    key is "<title folder>/<session folder>" and type is "chat" or "sync" (a sync has no
    Restore cell). The key stays at index 4 (open_chat and the Restore page read it
    there), the detail cell at DETAIL_COL, the Restore cell at RESTORE_COL.
    """
    detail = t(lang, "see_detail")
    restore = history_view.tr(lang, "cell")
    first = {}
    for i, s in enumerate(sessions):
        first.setdefault(title_key(s), i)
    return [[("☑" if title_key(s) in selected else "☐") if first[title_key(s)] == i else "",
             s["title"] if first[title_key(s)] == i else "",
             fmt_time(s["time"]), s["rounds"], s.get("key", Path(s["dir"]).name),
             s.get("kind", "chat"), s.get("status", ""), detail,
             "" if s.get("kind") == "sync" else restore] for i, s in enumerate(sessions)]


def meta_rows(session: dict, lang: str = DEFAULT_LANG) -> list[list[str]]:
    """
    Inputs: session (dict) - a load_sessions() entry; lang (str).
    Output: list[[key, value]] - its session_meta.json, one row per key in file order,
    then a "── meta.json (shared by the title) ──" row and the title's meta.json the same
    way; a value that is not a string (list, dict, number, bool, null) is shown as JSON.
    A file that cannot be read gets one row with a note.
    """
    def rows(path: Path) -> list[list[str]]:
        """Inputs: path (Path) - a meta file. Output: list[[key, value]] - its rows."""
        meta = read_json(path)
        if not meta:
            return [[path.name, t(lang, "meta_missing")]]
        return [[str(k), v if isinstance(v, str)
                 else json.dumps(v, ensure_ascii=False, indent=1)] for k, v in meta.items()]

    title_dir = Path(session.get("title_dir") or Path(session["dir"]).parent)
    return (rows(Path(session["dir"]) / SESSION_META_NAME)
            + [[f"── {TITLE_META_NAME} (shared by the title) ──", ""]]
            + rows(title_dir / TITLE_META_NAME))


def meta_heading(session: dict, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: session (dict) - a load_sessions() entry; lang (str).
    Output: str - markdown heading of the meta page: title, start time, session_meta.json
    path.
    """
    return t(lang, "meta_heading", title=session["title"], started=fmt_time(session["time"]),
             path=Path(session["dir"]) / SESSION_META_NAME)


def select_all_label(sessions: list[dict], selected: list[str], lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: sessions (list[dict]) - rows listed; selected (list[str]) - ticked folder names;
    lang (str) - language of the label.
    Output: str - "☐ Unselect all" when every listed title is ticked, else "☑ Select all".
    """
    names = {title_key(s) for s in sessions}
    return t(lang, "unselect_all" if names and names <= set(selected) else "select_all")


def ask_markdown(ask: str) -> str:
    """
    Inputs: ask (str) - one prompt exactly as it was sent (history.jsonl "ask").
    Output: str - the prompt inside one fenced text block, so the chat shows it verbatim:
    a prompt is plain text (pasted files, folder trees, tracebacks), and rendered as
    Markdown its indentation was lost (leading spaces dropped, 4-space lines turned into
    stray code blocks, "#" / "*" lines turned into headings / lists). The fence is longer
    than any backtick run starting a line of the prompt, so a ``` inside it (code
    windows in the protocol, a pasted Markdown file) can never close the block early. An
    empty prompt is returned as it is.
    """
    if not ask.strip():
        return ask
    runs = [len(line.lstrip()) - len(line.lstrip().lstrip("`"))
            for line in ask.splitlines()]
    fence = "`" * max(3, max(runs, default=0) + 1)
    return f"{fence}text\n{ask.rstrip(chr(10))}\n{fence}"


def session_marker(name: str, lang: str = DEFAULT_LANG) -> str:
    """
    Inputs: name (str) - a session folder name; lang (str).
    Output: str - the text the chat's session-start bubble shows (as plain text, once
    rendered): SCROLL_TO_SESSION_JS looks for it to scroll there.
    """
    return f"⏱ Session {name}"


def to_chat(history: list[dict], messages_format: bool, lang: str = DEFAULT_LANG) -> list:
    """
    Inputs: history (list[dict]) - a title's history.jsonl entries: {"type": "session",
    "session", "time", "task"} where a session starts, {"session", "round", "ask",
    "answer"} per exchange (older logs: exchanges only); messages_format (bool); lang (str).
    Output: list - chat messages: one assistant bubble where each session starts
    ("⏱ Session <folder> · <start time>" and its task's first line; also when an exchange
    belongs to a session whose start line is missing), then one user bubble and one
    assistant bubble per exchange. The prompt (user bubble) is shown verbatim
    (ask_markdown); the reply stays Markdown (its code windows are fenced already).
    """
    chat, last = [], None

    def mark(m: dict) -> None:
        """Inputs: m (dict) - a session's start line (or an exchange). Output: None."""
        name = str(m.get("session") or "")
        task = " ".join(str(m.get("task") or "").split())
        text = t(lang, "session_mark", name=name, started=fmt_time(m.get("time") or ""))
        if task:
            text += f"\n\n> {task[:200]}"
        chat.append({"role": "assistant", "content": text} if messages_format
                    else (None, text))

    for m in history:
        name = m.get("session")
        if m.get("type") == "session":
            if name and name != last:
                mark(m)
                last = name
            continue
        if name and name != last:
            mark({"session": name, "time": name[:15]})
            last = name
        ask, answer = ask_markdown(str(m.get("ask", ""))), str(m.get("answer", ""))
        if messages_format:
            chat.append({"role": "user", "content": ask})
            chat.append({"role": "assistant", "content": answer})
        else:
            chat.append((ask, answer))
    return chat


def session_chat(session: dict, messages_format: bool, lang: str = DEFAULT_LANG) -> list:
    """
    Inputs: session (dict) - a load_sessions() entry; messages_format (bool); lang (str).
    Output: list - chat messages to show: for a project sync, one assistant bubble with
    its summary first; then the WHOLE history.jsonl of the session's chat title, every
    session of it (to_chat), so the view can be scrolled to where this session starts
    (session_marker / SCROLL_TO_SESSION_JS).
    """
    chat = []
    if session.get("kind") == "sync":
        summary = sync_summary(session)
        chat.append({"role": "assistant", "content": summary} if messages_format
                    else (None, summary))
    return chat + to_chat(load_history(session["history"]), messages_format, lang)


# Scrolls the chat view (#chat-view) to the bubble holding the marker it is given
# (session_marker): the start of the session that was opened. Gradio fills the chat
# after this runs, so it looks again a few times. An empty marker does nothing.
SCROLL_TO_SESSION_JS = """
(marker) => {
  if (!marker) return;
  const find = () => {
    const root = document.querySelector('#chat-view');
    if (!root) return null;
    const hits = [...root.querySelectorAll('*')]
      .filter((el) => (el.textContent || '').includes(marker));
    return hits.length ? hits[hits.length - 1] : null;
  };
  let tries = 0, seen = 0;
  const go = () => {
    const hit = find();
    if (hit) {
      hit.scrollIntoView({block: 'start'});
      seen += 1;
    }
    tries += 1;
    if (seen < 2 && tries < 20) setTimeout(go, 250);
  };
  setTimeout(go, 200);
}
"""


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
    font_size0, font_style0 = load_font()

    def T(key: str, **kw) -> str:
        """Inputs: key (str), kw - placeholders. Output: str - key's text in the start language."""
        return t(lang0, key, **kw)

    def pages(form: bool, hist: bool, chat: bool, meta: bool = False,
              tutorial: bool = False, restore: bool = False) -> tuple:
        """
        Inputs: six bools - which centre page to show (New run, Session records list,
        chat, session meta, tutorial, ⏪ Restore).
        Output: tuple of gr.update() showing only the chosen centre page.
        """
        return (gr.update(visible=form), gr.update(visible=hist), gr.update(visible=chat),
                gr.update(visible=meta), gr.update(visible=tutorial),
                gr.update(visible=restore))

    with gr.Blocks(title="Cadence") as demo:
        # Styles injected as a hidden HTML block: works on every Gradio version (Gradio 6
        # moved Blocks(css=...) to launch()).
        gr.HTML(f"<style>{APP_CSS}{PRESET_MODAL_CSS}{LANG_CSS}{SETTINGS_CSS}{DOCKER_CSS}</style>",
                elem_id="console-css")
        # The font picked in ⚙️ Settings, for the whole page (re-written when it changes).
        font_css = gr.HTML(app_font_css(font_size0, font_style0), elem_id="font-css")

        sessions_state = gr.State([])
        llm_state = gr.State("ChatGPT")
        session_state = gr.State(None)
        pending_state = gr.State(None)
        selected_state = gr.State([])  # chat title folder names ticked for deletion
        paths_open = gr.State(True)
        inputs_open = gr.State(True)  # the input group (root, Include, Ignore) is shown
        prompt_open = gr.State(True)
        ignore_auto = gr.State(ignore0)  # the Ignore field's last automatic value
        preset_switch = gr.State(False)  # loading a preset just flipped the card to project mode
        last_preset = gr.State("")       # name of the preset loaded (or saved) last
        preset_view = gr.State(None)     # the Load window's groups (preset_view_data)
        preset_pending = gr.State([])    # the preset whose ✕ was clicked (awaits Confirm)
        preset_move_name = gr.State("")  # the preset the Move window moves
        runs_ids = gr.State([])          # ids of the runs listed as live logs (newest first)
        docker_rows = gr.State(version_rows([]))   # Runtime version rows [kind, version, done]
        docker_rows_view = gr.State(0)   # +1 = re-draw the version rows (not on every key)
        more_tasks = gr.State([])        # the added task boxes' texts (list[str])
        more_tasks_view = gr.State(0)    # +1 = re-draw those boxes (not on every key)

        # ---------------- top bar: language picker on the right ----------------
        with gr.Row(equal_height=True, elem_id="top-bar"):
            with gr.Column(scale=1):
                pass
            settings_btn = gr.Button(T("settings"), size="sm", scale=0, min_width=120,
                                     elem_id="settings-btn")
        settings_open = gr.State(False)
        # Opened by ⚙️ Settings: language and font of the whole page, all remembered.
        with gr.Column(visible=False, elem_id="settings-panel",
                       variant="panel") as settings_panel:
            settings_head_md = gr.Markdown(T("settings_head"))
            lang_in = gr.Dropdown(LANG_CHOICES, value=lang0, label=T("lang_label"),
                                  interactive=True)
            font_size_in = gr.Slider(minimum=FONT_SIZES[0], maximum=FONT_SIZES[2], step=1,
                                     value=font_size0, label=T("font_size"))
            font_style_in = gr.Dropdown(font_style_choices(lang0), value=font_style0,
                                        label=T("font_style"), interactive=True)
            font_note_md = gr.Markdown(T("font_note", dir=FONTS_DIR))
            settings_close = gr.Button(T("close"), size="sm")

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
                    # Local LLM only: its server and model (shown when "Local" is picked).
                    with gr.Row(visible=False) as local_box:
                        local_url_in = gr.Textbox(label=T("local_url"), lines=1, max_lines=1,
                                                  scale=3, placeholder=T("local_url_ph"))
                        local_model_in = gr.Textbox(label=T("local_model"), lines=1,
                                                    max_lines=1, scale=2,
                                                    placeholder=T("local_model_ph"))
                    with gr.Column(elem_id="run-card"):
                        # lines >= 2: Enter adds a new line (a 1-line box submits on Enter).
                        task_in = gr.Textbox(label=T("task"), lines=TASK_LINES, max_lines=15,
                                             placeholder=T("task_ph"))

                        # Tasks 2, 3, ...: each runs after the one before succeeded, in the
                        # same chat. Re-drawn only on ＋ / ✕, a loaded preset and a
                        # language change, so typing never loses the focus.
                        @gr.render(inputs=[more_tasks, lang_in],
                                   triggers=[more_tasks_view.change, lang_in.change,
                                             demo.load])
                        def render_more_tasks(rows, lang):
                            """
                            Inputs: rows - the more_tasks state; lang (str).
                            Output: None. Builds one task box with a ✕ per added task, and
                            wires them and ＋ to read every box's current text.
                            """
                            boxes, removes = [], []
                            for i, text in enumerate(task_rows(rows)):
                                with gr.Row(equal_height=False):
                                    boxes.append(gr.Textbox(
                                        value=text, label=t(lang, "task_n", n=i + 2, prev=i + 1),
                                        lines=TASK_LINES, max_lines=15, scale=1,
                                        placeholder=t(lang, "task_ph"), interactive=True))
                                    removes.append(gr.Button("✕", size="sm", scale=0,
                                                             min_width=44))
                            for i, (box, remove) in enumerate(zip(boxes, removes)):
                                gr.on([box.input, box.blur], sync_extra_tasks,
                                      inputs=boxes, outputs=more_tasks,
                                      concurrency_id="more_tasks", show_progress="hidden")
                                remove.click(lambda v, *x, i=i: remove_extra_task(v, i, *x),
                                             inputs=[more_tasks_view, *boxes],
                                             outputs=[more_tasks, more_tasks_view],
                                             concurrency_id="more_tasks", show_progress="hidden")
                            # Wired here because its inputs are the boxes just drawn.
                            add_task_btn.click(add_extra_task,
                                               inputs=[more_tasks_view, *boxes],
                                               outputs=[more_tasks, more_tasks_view],
                                               concurrency_id="more_tasks",
                                               show_progress="hidden")

                        add_task_btn = gr.Button(T("add_task"), size="sm")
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
                                        # The Test files (green chips): programs every check
                                        # runs after the LLM's tests; ↺ restores the defaults.
                                        with gr.Row(elem_id="tests-row"):
                                            tests_in = gr.Dropdown(
                                                choices=list(TEST_FILE_SUGGESTIONS),
                                                value=list(DEFAULT_TEST_FILES),
                                                multiselect=True, allow_custom_value=True,
                                                label=T("test_files"), info=T("test_files_ph"),
                                                scale=4, elem_id="tests-chips")
                                            tests_reset = gr.Button("↺", size="sm", scale=0,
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
                                # Shown only: the protocol sent when a chat starts.
                                prompt_in = gr.Textbox(label=T("prompt"), lines=PROMPT_LINES,
                                                       max_lines=20, value=default_prompt(lang0),
                                                       interactive=False)
                    # Options: Retries and the browser boxes on the left; the
                    # whole right part is Docker: "Run in Docker", under it (when ticked) the
                    # Runtime version switch and, for Manual, one row per language.
                    with gr.Row(equal_height=False, elem_id="options-row"):
                        with gr.Column(scale=3, min_width=360):
                            with gr.Row(equal_height=True):
                                retries_in = gr.Number(value=6, precision=0, minimum=0,
                                                       label=T("retries"), min_width=90)
                                # "Login to LLM": the form starts on ChatGPT, which may run
                                # without it; on_llm_login locks it on for LOGIN_REQUIRED LLMs.
                                login_in = gr.Checkbox(value=True, label=T("login"))
                                headless_in = gr.Checkbox(value=False, label=T("headless"))
                                delete_in = gr.Checkbox(value=False, label=T("delete_chat"))
                        with gr.Column(scale=2, min_width=300, elem_id="docker-box"):
                            docker_in = gr.Checkbox(value=False, label=T("docker"))
                            docker_vmode_in = gr.Radio(vmode_choices(lang0), value=VMODE_AUTO,
                                                       label=T("docker_vmode"), visible=False,
                                                       elem_id="docker-vmode")
                            with gr.Column(visible=False, elem_id="docker-versions") as docker_ver_box:
                                # One row per language: language, version and ✓ (adds the
                                # row, opens a new one) or ✕ (removes a done row). Re-drawn
                                # only on ✓ / ✕, a loaded preset and a language change, so
                                # typing never loses the focus.
                                @gr.render(inputs=[docker_rows, lang_in],
                                           triggers=[docker_rows_view.change, lang_in.change,
                                                     demo.load])
                                def render_versions(rows, lang):
                                    """
                                    Inputs: rows - the docker_rows state; lang (str).
                                    Output: None. Builds the version rows (version_rows):
                                    the first one with labels, a done row locked with a ✕.
                                    """
                                    for i, (kind, ver, done) in enumerate(version_rows(rows)):
                                        with gr.Row(elem_classes=["docker-ver-row"]):
                                            pick = gr.Dropdown(
                                                version_lang_choices(), value=kind,
                                                label=t(lang, "ver_lang"), show_label=i == 0,
                                                interactive=not done, scale=3, min_width=120)
                                            text = gr.Textbox(
                                                value=ver, label=t(lang, "ver_value"),
                                                show_label=i == 0, max_lines=1,
                                                placeholder=t(lang, "ver_ph"),
                                                interactive=not done, scale=2, min_width=80)
                                            btn = gr.Button("✕" if done else "✓", size="sm",
                                                            variant="secondary" if done
                                                            else "primary", scale=0,
                                                            min_width=40,
                                                            elem_classes=["docker-ver-btn"])
                                        if done:
                                            btn.click(lambda r, v, i=i: remove_version_row(r, v, i),
                                                      inputs=[docker_rows, docker_rows_view],
                                                      outputs=[docker_rows, docker_rows_view],
                                                      concurrency_id="docker_rows",
                                                      show_progress="hidden")
                                            continue
                                        pick.input(lambda r, x, i=i: set_version_row(r, i, 0, x),
                                                   inputs=[docker_rows, pick], outputs=docker_rows,
                                                   concurrency_id="docker_rows",
                                                   show_progress="hidden")
                                        text.input(lambda r, x, i=i: set_version_row(r, i, 1, x),
                                                   inputs=[docker_rows, text], outputs=docker_rows,
                                                   concurrency_id="docker_rows",
                                                   show_progress="hidden")
                                        for go in (btn.click, text.submit):
                                            go(lambda r, v, k, x, lg, i=i:
                                               confirm_version_row(r, v, i, k, x, lg),
                                               inputs=[docker_rows, docker_rows_view, pick, text,
                                                       lang_in],
                                               outputs=[docker_rows, docker_rows_view],
                                               concurrency_id="docker_rows",
                                               show_progress="hidden")
                    with gr.Row():
                        run_btn = gr.Button(T("run"), variant="primary")
                        stop_btn = gr.Button(T("stop"), variant="stop")
                    status = gr.Markdown(T("idle"))

                    # One collapsible live log per run, stacked newest first: ▾ / ▸ and
                    # the run's title on one row, Stop (or ✕ once it ended) at its end.
                    # Re-drawn when a run starts or is removed (runs_ids) and when the
                    # language changes; each panel refreshes itself every RUN_POLL_SEC.
                    @gr.render(inputs=[runs_ids, lang_in],
                               triggers=[runs_ids.change, lang_in.change, demo.load])
                    def render_runs(ids, lang):
                        """
                        Inputs: ids (list[str]) - runs to show (run_ids()); lang (str).
                        Output: None. Builds one panel per run that still exists: a head
                        row (arrow, title with LLM / state / time, Stop or ✕) and its log,
                        shown or folded as the run's "open" flag says; a timer per
                        running panel re-reads the log (only when it changed and the panel
                        is open) and stops once the run has ended.
                        """
                        for run_id in ids or []:
                            run = RUNS.get(run_id)
                            if run is None:
                                continue
                            seen = {"rev": run["rev"]}     # what this panel shows now
                            with gr.Column(variant="panel", elem_classes=["run-panel"]):
                                with gr.Row(equal_height=True, elem_classes=["run-head"]):
                                    arrow = gr.Button("▾" if run["open"] else "▸", size="sm",
                                                      scale=0, min_width=44)
                                    head = gr.Markdown(run_head_text(run, lang),
                                                       elem_classes=["run-title"])
                                    stop_one = gr.Button(t(lang, "stop"), variant="stop",
                                                         size="sm", scale=0, min_width=80,
                                                         visible=not run["done"])
                                    dismiss = gr.Button("✕", size="sm", scale=0, min_width=44,
                                                        visible=run["done"])
                                with gr.Column(visible=run["open"]) as body:
                                    box = gr.Textbox(value=run_log_text(run), show_label=False,
                                                     lines=14, max_lines=14,
                                                     interactive=False, autoscroll=True)
                            timer = gr.Timer(RUN_POLL_SEC, active=not run["done"])
                            timer.tick(lambda rid=run_id, lg=lang, sn=seen: run_tick(rid, lg, sn),
                                       outputs=[box, head, stop_one, dismiss, timer],
                                       show_progress="hidden")
                            arrow.click(lambda rid=run_id, sn=seen: toggle_run(rid, sn),
                                        outputs=[arrow, body, box], show_progress="hidden")
                            stop_one.click(lambda rid=run_id, lg=lang: stop_run(rid, lg),
                                           outputs=status)
                            dismiss.click(lambda rid=run_id: dismiss_run(rid),
                                          outputs=runs_ids)

                    # Picks up runs started (or removed) from another tab, or before
                    # the page was reloaded.
                    runs_timer = gr.Timer(RUN_POLL_SEC * 2)
                    runs_timer.tick(sync_run_ids, inputs=runs_ids, outputs=runs_ids,
                                    show_progress="hidden")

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
                                 "Status", "Detail", "Restore"],
                        datatype=["str", "str", "str", "number", "str", "str", "str", "str",
                                  "str"],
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
                    # The opened session's start bubble (session_marker), for
                    # SCROLL_TO_SESSION_JS; "" = no scroll.
                    chat_marker = gr.Textbox(value="", visible=False)

                # ---- page 4: a session's meta.json (🔍 See detail in the records table) ----
                with gr.Group(visible=False) as meta_page:
                    with gr.Row():
                        meta_back_btn = gr.Button(T("back"), size="sm", scale=0)
                    meta_title = gr.Markdown("")
                    meta_df = gr.Dataframe(headers=["Key", "Value"], datatype=["str", "str"],
                                           value=[], interactive=False, wrap=True)

                # ---- page 5: tutorial (📖 Tutorial; gui/tutorial.py) ----
                with gr.Column(visible=False) as tutorial_page:
                    tutorial_view = gr.HTML(tutorial_html(lang0, font_size0, font_style0))

                # ---- page 6: ⏪ Restore - a session's rounds and their diffs ----
                # (the "⏪ Restore" cell of the records table; gui/history_view.py)
                with gr.Column(visible=False) as restore_page:
                    restore_ui = history_view.build(lang0)

        # ---- "Load preset" window: floats over the page (PRESET_MODAL_CSS) ----
        with gr.Column(visible=False, elem_id="preset-modal", variant="panel") as preset_modal:
            # ✕ at the window's upper right closes it (placed by PRESET_MODAL_CSS).
            preset_close = gr.Button("✕", size="sm", min_width=0, elem_id="preset-close")
            load_head_md = gr.Markdown(T("load_preset_head"))
            preset_note = gr.Markdown("")
            # Shown by a record's ✕: which preset goes, Confirm / Cancel (no browser dialog).
            with gr.Row(visible=False) as preset_del_row:
                preset_del_ask_md = gr.Markdown("")
                preset_del_yes = gr.Button(T("confirm_delete"), variant="stop", size="sm",
                                           scale=0, min_width=130)
                preset_del_no = gr.Button(T("cancel"), size="sm", scale=0, min_width=90)
            preset_list_md = gr.Markdown(T("preset_list"))

            # One collapsible folder per group, each preset in it a record card. Rebuilt
            # whenever preset_view changes (every opening of the window, every delete or
            # move) or the language does. The handlers it wires (config_for_preset,
            # apply_preset, ask_delete_one, open_move) are defined further down in
            # build_ui; they exist by the time this runs.
            @gr.render(inputs=[preset_view, lang_in],
                       triggers=[preset_view.change, lang_in.change])
            def render_preset_groups(view, lang):
                """
                Inputs: view (dict | None) - preset_view_data(); lang (str).
                Output: None. Builds one gr.Accordion per group (open: view["open"]); every
                preset in it is a record card. Clicking the card loads the preset:
                autosave_before_load, config_for_preset (switch to the Claude project card
                when needed), then apply_preset. The red ✕ at the card's upper right asks
                to delete it (ask_delete_one, Confirm / Cancel above the list); "move" at
                its lower right opens the Move window (open_move). The autosave record has
                no "move": the app keeps it in its own group.
                """
                if not view or not view.get("groups"):
                    return

                for group, items in view["groups"]:
                    with gr.Accordion(t(lang, "preset_group_head", group=group, n=len(items)),
                                      open=group == view.get("open"),
                                      elem_classes=["preset-group"]):
                        for label, name in items:
                            with gr.Group(elem_classes=["preset-card"]):
                                load = gr.Button(label, size="sm", elem_classes=["preset-load"])
                                remove = gr.Button("✕", size="sm", min_width=0,
                                                   elem_classes=["preset-del"])
                                move = (gr.Button(t(lang, "preset_move_btn"), size="sm",
                                                  min_width=0, elem_classes=["preset-move"])
                                        if group != AUTOSAVE_GROUP else None)
                            picked = gr.State(name)
                            load.click(
                                autosave_before_load, inputs=[picked] + preset_inputs,
                                outputs=None, show_progress="hidden",
                            ).then(
                                config_for_preset, inputs=[picked, llm_in, mode_in, lang_in],
                                outputs=[preset_modal, llm_in, mode_in, sync_in, title_in,
                                         form_head, hint, preset_switch],
                            ).then(
                                apply_preset,
                                inputs=[picked, lang_in, ignore_auto, last_preset,
                                        preset_switch],
                                outputs=[preset_modal, preset_note] + preset_inputs
                                + [hint, preset_status, ignore_auto, last_preset],
                            ).then(
                                lambda d, m, v, w: (*docker_visibility(d, m), (v or 0) + 1,
                                                    (w or 0) + 1),
                                inputs=[docker_in, docker_vmode_in, docker_rows_view,
                                        more_tasks_view],
                                outputs=[docker_vmode_in, docker_ver_box, docker_rows_view,
                                         more_tasks_view],
                                show_progress="hidden",
                            )
                            remove.click(ask_delete_one, inputs=[picked, lang_in],
                                         outputs=[preset_pending, preset_del_row,
                                                  preset_del_ask_md, preset_note],
                                         show_progress="hidden")
                            if move is not None:
                                move.click(open_move, inputs=[picked, lang_in],
                                           outputs=[preset_move_name, preset_move_modal,
                                                    preset_move_md, preset_move_pick,
                                                    preset_move_new_in],
                                           show_progress="hidden")

        # ---- "Move" window: opened by a record's "move", in front of the Load window ----
        with gr.Column(visible=False, elem_id="preset-move-modal",
                       variant="panel") as preset_move_modal:
            preset_move_close = gr.Button("✕", size="sm", min_width=0,
                                          elem_id="preset-move-close")
            preset_move_md = gr.Markdown("")
            # Every group except autosave; picking one moves the preset there at once.
            preset_move_pick = gr.Radio(choices=[], value=None, show_label=False,
                                        container=False, elem_id="preset-move-groups")
            with gr.Row():
                preset_move_new_in = gr.Textbox(label=T("preset_move_new"), lines=1,
                                                max_lines=1, scale=3)
                preset_move_new_btn = gr.Button(T("preset_move_new_btn"), size="sm",
                                                scale=0, min_width=80)

        page_outputs = [form_page, hist_page, chat_page, meta_page, tutorial_page,
                        restore_page]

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
                       font_size=None, font_style=None):
            """
            Inputs: lang (str) - newly picked language; llm, mode, task (str) - form values
            (they decide the mode-dependent texts); prompt (str) - the Agent prompt field;
            hist_llm (str), sessions (list[dict]), selected (list[str]) - the history
            page's state; font_size, font_style - the font picked in ⚙️ Settings (kept as it is;
            the Tutorial page is re-rendered in the new language with it).
            Output: dict component -> update re-labelling every page in that language
            (values the user typed are kept; the Agent prompt switches to the preset in
            the new language only while it still holds an unedited preset). Saves the
            choice to gui/settings.json. The Load window's group folders re-render by
            themselves (render_preset_groups listens to the language too).
            """
            save_lang(lang)
            L = lambda key, **kw: t(lang, key, **kw)
            sessions, selected = sessions or [], selected or []
            return {
                lang_in: gr.update(label=L("lang_label")),
                app_title_md: L("app_title"),
                new_btn: gr.update(value=L("new_run")),
                records_acc: gr.update(label=L("records_label")),
                tutorial_btn: gr.update(value=L("tutorial")),
                tutorial_view: tutorial_html(lang, font_size, font_style),
                settings_btn: gr.update(value=L("settings")),
                settings_head_md: L("settings_head"),
                font_size_in: gr.update(label=L("font_size")),
                font_style_in: gr.update(label=L("font_style"),
                                         choices=font_style_choices(lang),
                                         value=clean_font(font_size, font_style)[1]),
                font_note_md: L("font_note", dir=FONTS_DIR),
                settings_close: gr.update(value=L("close")),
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
                add_task_btn: gr.update(value=L("add_task")),
                root_in: gr.update(label=L("root"), placeholder=L("root_ph")),
                include_in: gr.update(label=L("include"), info=L("include_ph")),
                ignore_in: gr.update(label=L("ignore"), info=L("ignore_ph")),
                tests_in: gr.update(label=L("test_files"), info=L("test_files_ph")),
                output_in: gr.update(label=L("output"), placeholder=L("output_ph")),
                title_in: title_update(lang, mode),
                sync_in: gr.update(label=L("sync"), placeholder=L("sync_ph")),
                hint: form_hint(mode, lang),
                prompt_in: gr.update(label=L("prompt"), value=default_prompt(lang)),
                login_in: login_update(llm, lang),
                headless_in: gr.update(label=L("headless")),
                delete_in: gr.update(label=L("delete_chat")),
                docker_in: gr.update(label=L("docker")),
                local_url_in: gr.update(label=L("local_url"), placeholder=L("local_url_ph")),
                local_model_in: gr.update(label=L("local_model"),
                                          placeholder=L("local_model_ph")),
                docker_vmode_in: gr.update(label=L("docker_vmode"), choices=vmode_choices(lang)),
                retries_in: gr.update(label=L("retries")),
                run_btn: run_btn_update(lang, llm, mode, task),
                stop_btn: gr.update(value=L("stop")),
                quit_btn: gr.update(value=L("quit")),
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
                meta_back_btn: gr.update(value=L("back")),
                load_head_md: L("load_preset_head"),
                preset_list_md: L("preset_list"),
                preset_move_new_in: gr.update(label=L("preset_move_new")),
                preset_move_new_btn: gr.update(value=L("preset_move_new_btn")),
                preset_del_yes: gr.update(value=L("confirm_delete")),
                preset_del_no: gr.update(value=L("cancel")),
                quit_ask_md: L("quit_ask"),
                quit_yes_btn: gr.update(value=L("quit_yes")),
                quit_no_btn: gr.update(value=L("cancel")),
            }

        lang_outputs = [lang_in, app_title_md, new_btn, records_acc, tutorial_btn,
                        tutorial_view, settings_btn, settings_head_md, font_size_in,
                        font_style_in, font_note_md, settings_close, form_head, save_preset_btn,
                        load_preset_btn, preset_name_in, preset_group_in, preset_save_ok,
                        preset_save_cancel,
                        llm_in, mode_in, task_in, add_task_btn, root_in, output_in, include_in,
                        ignore_in, tests_in, title_in,
                        sync_in, hint, prompt_in, login_in, headless_in, delete_in,
                        docker_in, docker_vmode_in, local_url_in, local_model_in,
                        retries_in, run_btn, stop_btn, hist_title,
                        hist_sub, sel_all_btn, del_btn, confirm_btn, cancel_btn, force_in,
                        hist_refresh, back_btn, chat_refresh, chatbot, meta_back_btn,
                        load_head_md,
                        preset_list_md, quit_btn, preset_move_new_in, preset_move_new_btn,
                        preset_del_yes, preset_del_no, quit_ask_md, quit_yes_btn, quit_no_btn]
        lang_in.change(apply_lang,
                       inputs=[lang_in, llm_in, mode_in, task_in, prompt_in,
                               llm_state, sessions_state, selected_state,
                               font_size_in, font_style_in],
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
                    history_rows(sessions, [], lang), sessions, llm,
                    [], gr.update(value=t(lang, "delete_sel", n=0)),
                    gr.update(visible=False), gr.update(visible=False), "", None,
                    gr.update(value=select_all_label(sessions, [], lang)))

        hist_outputs = page_outputs + [hist_title, hist_sub, hist_df, sessions_state, llm_state,
                                       selected_state, del_btn, confirm_btn, cancel_btn,
                                       confirm_md, pending_state, sel_all_btn]

        def open_chat(sessions, llm, selected, lang, evt: gr.SelectData):
            """
            Inputs: sessions (list[dict]) - rows currently listed; llm (str);
            selected (list[str]) - title folder names ticked for deletion; lang (str);
            evt (gr.SelectData) - the clicked table cell.
            Output: page updates + chat heading, chat messages, opened session, table rows,
            selection, the Delete button label, the Select-all button label, the meta page's
            heading and table, and the chat marker (session_marker; "" unless a chat is
            opened). Clicking the ☐/☑ cell toggles the tick of that row's TITLE (every
            session of it: a title is deleted as a whole), the "🔍 See detail" cell
            (DETAIL_COL) shows the session's session_meta.json and its title's meta.json;
            clicking anywhere else on the row opens the whole chat of its title, scrolled
            to where this session starts (SCROLL_TO_SESSION_JS, chained after this).
            """
            row = getattr(evt, "row_value", None)
            session = None
            if row and len(row) >= 5:
                session = next((s for s in sessions
                                if s.get("key", Path(s["dir"]).name) == row[4]), None)
            if session is None:
                idx = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
                session = sessions[idx] if 0 <= idx < len(sessions) else None
            # table, selection, Delete button, Select-all button, meta page unchanged
            keep = (gr.update(), selected, gr.update(), gr.update(), gr.update(), gr.update())
            if session is None:
                return (*pages(False, True, False), gr.update(), gr.update(), gr.update(),
                        *keep, "")

            col = evt.index[1] if isinstance(evt.index, (list, tuple)) and len(evt.index) > 1 else 1
            if col == RESTORE_COL or getattr(evt, "value", None) in history_view.cell_texts():
                # the ⏪ Restore cell: history_view.wire opens that page, nothing changes here
                return (*[gr.update()] * len(page_outputs), gr.update(), gr.update(),
                        gr.update(), *keep, "")
            if col == DETAIL_COL or getattr(evt, "value", None) == t(lang, "see_detail"):
                return (*pages(False, False, False, True), gr.update(), gr.update(), session,
                        gr.update(), selected, gr.update(), gr.update(),
                        meta_heading(session, lang), meta_rows(session, lang), "")
            # The tick cell: detect it by column OR by its value, whichever this Gradio version gives.
            if col == 0 or getattr(evt, "value", None) in ("☐", "☑"):
                name = title_key(session)
                selected = ([n for n in selected if n != name] if name in selected
                            else list(selected) + [name])
                return (*pages(False, True, False), gr.update(), gr.update(), gr.update(),
                        history_rows(sessions, selected, lang), selected,
                        gr.update(value=t(lang, "delete_sel", n=len(selected))),
                        gr.update(value=select_all_label(sessions, selected, lang)),
                        gr.update(), gr.update(), "")

            heading = (f"### {session['title']}\n"
                       f"{fmt_time(session['time'])} · {t(lang, 'rounds_n', n=session['rounds'])}"
                       f" · `{session.get('title_dir') or session['dir']}`")
            chat = session_chat(session, messages_format, lang)
            marker = (session_marker(session.get("session") or Path(session["dir"]).name)
                      if session.get("kind") != "sync" else "")
            return (*pages(False, False, True), heading, chat, session, *keep, marker)

        def toggle_select_all(sessions, selected, lang):
            """
            Inputs: sessions (list[dict]) - rows listed; selected (list[str]) - ticked
            title folder names; lang (str).
            Output: table rows, new selection, Delete button label, Select-all button label.
            Ticks every listed title, or clears the ticks when all are already ticked.
            """
            names = list(dict.fromkeys(title_key(s) for s in sessions))
            new = [] if names and set(names) <= set(selected) else names
            return (history_rows(sessions, new, lang), new,
                    gr.update(value=t(lang, "delete_sel", n=len(new))),
                    gr.update(value=select_all_label(sessions, new, lang)))

        def refresh_chat(session, lang):
            """
            Inputs: session (dict | None) - the open conversation; lang (str).
            Output: chat messages re-read from history.jsonl (a run may still be adding rounds).
            """
            if not session:
                return gr.update()
            return session_chat(session, messages_format, lang)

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

        # ---------------- ⚙️ Settings: language (above) and font ----------------
        def toggle_settings(is_open: bool, style: str, lang: str):
            """
            Inputs: is_open (bool) - whether the Settings panel is shown; style (str) - the
            picked font style; lang (str).
            Output: (new open flag, panel visibility, Font style list). Opening the panel
            re-reads gui/fonts/, so font files added meanwhile are offered.
            """
            now_open = not is_open
            styles = (gr.update(choices=font_style_choices(lang),
                                value=clean_font(None, style)[1]) if now_open else gr.update())
            return now_open, gr.update(visible=now_open), styles

        def set_font(size, style, lang: str):
            """
            Inputs: size (int | float) - the Font size slider; style (str) - the Font style
            list; lang (str).
            Output: (page font <style>, Tutorial page) - both re-rendered with that font.
            The choice is saved in gui/settings.json (save_font).
            """
            save_font(size, style)
            return app_font_css(size, style), tutorial_html(lang, size, style)

        settings_btn.click(toggle_settings, inputs=[settings_open, font_style_in, lang_in],
                           outputs=[settings_open, settings_panel, font_style_in])
        settings_close.click(lambda: (False, gr.update(visible=False)),
                             outputs=[settings_open, settings_panel])
        for control in (font_size_in, font_style_in):
            control.change(set_font, inputs=[font_size_in, font_style_in, lang_in],
                           outputs=[font_css, tutorial_view], show_progress="hidden")
        for name, btn in llm_btns.items():
            btn.click(lambda lang, n=name: go_history(n, lang), inputs=lang_in,
                      outputs=hist_outputs)
        hist_refresh.click(go_history, inputs=[llm_state, lang_in], outputs=hist_outputs)
        back_btn.click(go_history, inputs=[llm_state, lang_in], outputs=hist_outputs)
        hist_df.select(open_chat, inputs=[sessions_state, llm_state, selected_state, lang_in],
                       outputs=page_outputs + [chat_title, chatbot, session_state,
                                               hist_df, selected_state, del_btn, sel_all_btn,
                                               meta_title, meta_df, chat_marker]
                       ).then(None, inputs=chat_marker, outputs=None, js=SCROLL_TO_SESSION_JS)
        sel_all_btn.click(toggle_select_all, inputs=[sessions_state, selected_state, lang_in],
                          outputs=[hist_df, selected_state, del_btn, sel_all_btn])

        def ask_delete(sessions, llm, selected, lang):
            """
            Inputs: sessions (list[dict]) - rows listed; llm (str); selected (list[str]) -
            ticked title folder names; lang (str).
            Output: Confirm button, Cancel button, confirmation text, pending sessions (every
            listed session of the ticked titles), status. Shows the Confirm/Cancel buttons
            next to Delete; nothing is deleted yet.
            """
            chosen = [{**s, "llm": llm} for s in sessions if title_key(s) in selected]
            if not chosen:
                return (gr.update(visible=False), gr.update(visible=False), "", None,
                        t(lang, "tick_first"))
            groups = title_groups(chosen)
            titles = "\n".join(
                f"- {g['title']} ({len(g['sessions'])} session(s), {g['kind']}, "
                f"`{Path(g['title_dir']).name}`)" for g in groups)
            n_sync = sum(1 for g in groups if g.get("kind") == "sync")
            ask = t(lang, "ask_delete", n=len(groups), llm=llm, syncs=n_sync, titles=titles)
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
        chat_refresh.click(refresh_chat, inputs=[session_state, lang_in], outputs=chatbot)

        # ---------------- 🔍 See detail: ← Back returns to the records list ----------------
        meta_back_btn.click(go_history, inputs=[llm_state, lang_in], outputs=hist_outputs)

        # ---- ⏪ Restore: a session's rounds, their diffs and the restore (history_view) ----
        history_view.wire(
            restore_ui, hist_df=hist_df, sessions_state=sessions_state, llm_state=llm_state,
            lang_in=lang_in, page_outputs=page_outputs,
            show_page=lambda: pages(False, False, False, False, False, True),
            back_outputs=hist_outputs, go_back=go_history, restore_col=RESTORE_COL,
            busy=lambda folder: folder in active_session_dirs(), fmt_time=fmt_time)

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
        tests_reset.click(lambda: chips_update(DEFAULT_TEST_FILES, TEST_FILE_SUGGESTIONS),
                          outputs=tests_in)

        # ---- collapse / expand the input group (root, Include, Ignore, Test files) ----
        def toggle_inputs(is_open: bool, root_s: str, include: list, ignore: list, lang: str,
                          tests: list | None = None):
            """
            Inputs: is_open (bool) - whether the input group is shown; root_s (str), include,
            ignore (list[str]) - its values; lang (str); tests (list[str] | None) - the
            Test files chips.
            Output: (new open flag, group visibility, summary line update, new arrow). A
            collapsed group is replaced by one line naming the root and its pattern counts.
            """
            now_open = not is_open
            return (now_open, gr.update(visible=now_open),
                    gr.update(visible=not now_open,
                              value=inputs_summary(root_s, include, ignore, lang, tests)),
                    gr.update(value="▾" if now_open else "▸"))

        def refresh_summary(root_s: str, include: list, ignore: list, lang: str,
                            tests: list | None = None):
            """
            Inputs: root_s (str), include, ignore (list[str]) - the input group's values;
            lang (str); tests (list[str] | None) - the Test files chips.
            Output: gr.update - the collapsed summary line re-written (it stays current when
            a preset or the language changes the group while it is collapsed).
            """
            return gr.update(value=inputs_summary(root_s, include, ignore, lang, tests))

        inputs_btn.click(toggle_inputs,
                         inputs=[inputs_open, root_in, include_in, ignore_in, lang_in, tests_in],
                         outputs=[inputs_open, inputs_box, inputs_md, inputs_btn])
        for field in (root_in, include_in, ignore_in, lang_in, tests_in):
            field.change(refresh_summary,
                         inputs=[root_in, include_in, ignore_in, lang_in, tests_in],
                         outputs=inputs_md, show_progress="hidden")
        include_clear.click(clear_include, outputs=include_in)

        # ---------------- presets ----------------
        preset_inputs = [llm_in, task_in, root_in, output_in, title_in, prompt_in, login_in,
                         headless_in, delete_in, retries_in, mode_in, sync_in,
                         ignore_in, include_in, docker_in, docker_vmode_in, docker_rows,
                         tests_in, more_tasks, local_url_in, local_model_in]

        # "Run in Docker" shows the Runtime version switch; Manual shows the version rows.
        for control in (docker_in, docker_vmode_in):
            control.change(docker_visibility, inputs=[docker_in, docker_vmode_in],
                           outputs=[docker_vmode_in, docker_ver_box], show_progress="hidden")

        # The server's copy of the form (FORM_SNAPSHOT), written as the autosave preset
        # when the app shuts down: filled when the page loads, refreshed on every change.
        for field in preset_inputs:
            field.change(remember_form, inputs=preset_inputs, outputs=None,
                         show_progress="hidden", queue=False)
        demo.load(remember_form, inputs=preset_inputs, outputs=None, queue=False)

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
            if last == AUTOSAVE_NAME:          # reserved: save a loaded autosave under a new name
                last = ""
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

        def move_groups(presets: dict[str, dict]) -> list[str]:
            """
            Inputs: presets (dict[str, dict]) - from load_presets().
            Output: list[str] - the groups the Move window offers: group_choices() without
            AUTOSAVE_GROUP (the app keeps that group for its own record).
            """
            return [g for g in group_choices(presets) if g != AUTOSAVE_GROUP]

        def open_load_preset(lang: str, last: str):
            """
            Inputs: lang (str); last (str) - the preset loaded or saved last.
            Output: the preset window shown, its note (when nothing is saved yet), the
            group folders to render (preset_view_data: the last preset's group open), the
            delete question closed, no preset pending deletion and the Move window hidden.
            """
            presets = load_presets()
            note = "" if presets else t(lang, "no_presets")
            return (gr.update(visible=True), note, preset_view_data(presets, last),
                    gr.update(visible=False), [], gr.update(visible=False))

        def ask_delete_one(name: str, lang: str):
            """
            Inputs: name (str) - the preset whose red ✕ was clicked; lang (str).
            Output: (pending names, confirm row, its question, window note) - "Delete
            **name**?" with Confirm / Cancel shown above the list. Nothing is deleted yet.
            """
            return ([name], gr.update(visible=True),
                    t(lang, "preset_del_ask", n=1, names=f"**{name}**"), "")

        def do_delete_presets(names: list, lang: str, last: str):
            """
            Inputs: names (list[str]) - the presets pending deletion (Confirm was clicked);
            lang (str); last (str) - the current last-preset name.
            Output: (window note, group folders, confirm row, pending names, last-preset
            name). Deletes them (delete_presets), re-reads presets.json, hides the confirm
            row and clears the pending list; the note says what happened (or that nothing
            is left). The last-preset name is forgotten when that preset was deleted.
            """
            done, message = delete_presets(names, lang)
            presets = load_presets()
            if done and not presets:
                message += "\n\n" + t(lang, "no_presets")
            if last and last not in presets:
                last = ""
            return (message, preset_view_data(presets, last), gr.update(visible=False),
                    [], last)

        def open_move(name: str, lang: str):
            """
            Inputs: name (str) - the preset whose "move" was clicked; lang (str).
            Output: (preset to move, Move window shown, its heading, the group list - every
            group except autosave (move_groups), the current one marked, nothing picked -
            and the new-group field emptied).
            """
            presets = load_presets()
            current = preset_group(name, presets.get(name))
            choices = [(g + (t(lang, "preset_move_current") if g == current else ""), g)
                       for g in move_groups(presets)]
            return (name, gr.update(visible=True),
                    t(lang, "preset_move_head", name=name, group=current),
                    gr.update(choices=choices, value=None), gr.update(value=""))

        def do_move_one(name: str, group: str, lang: str):
            """
            Inputs: name (str) - the preset to move; group (str) - the group picked in the
            Move window, or typed as a new one; lang (str).
            Output: (window note, group folders, Move window, group list, new-group field).
            Moves it (move_presets). On success the Move window closes and the folders
            re-render with that group open; when it cannot move (the autosave group, a
            write error) the window stays open and the note says why. An empty group does
            nothing.
            """
            if not (group or "").strip():
                return gr.update(), gr.update(), gr.update(), gr.update(value=None), gr.update()
            done, message = move_presets([name] if name else [], group, lang)
            presets = load_presets()
            view = preset_view_data(presets, name if done else None)
            return (message, view, gr.update(visible=not done), gr.update(value=None),
                    gr.update(value="" if done else group))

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
                              outputs=[preset_modal, preset_note, preset_view, preset_del_row,
                                       preset_pending, preset_move_modal])
        # ✕ (upper right) closes the window, and its Move window with it.
        preset_close.click(lambda: (gr.update(visible=False), gr.update(visible=False)),
                           outputs=[preset_modal, preset_move_modal])
        # A record's red ✕ asks first (ask_delete_one, wired in render_preset_groups);
        # Confirm deletes it and re-renders the folders.
        preset_del_yes.click(do_delete_presets, inputs=[preset_pending, lang_in, last_preset],
                             outputs=[preset_note, preset_view, preset_del_row, preset_pending,
                                      last_preset])
        preset_del_no.click(lambda: (gr.update(visible=False), []),
                            outputs=[preset_del_row, preset_pending])
        # The Move window: a group picked in its list, or a new one typed, moves the preset.
        move_outputs = [preset_note, preset_view, preset_move_modal, preset_move_pick,
                        preset_move_new_in]
        preset_move_pick.input(do_move_one,
                               inputs=[preset_move_name, preset_move_pick, lang_in],
                               outputs=move_outputs)
        for trigger in (preset_move_new_btn.click, preset_move_new_in.submit):
            trigger(do_move_one, inputs=[preset_move_name, preset_move_new_in, lang_in],
                    outputs=move_outputs)
        preset_move_close.click(lambda: gr.update(visible=False), outputs=preset_move_modal)

        # ---- Claude Normal / Project switch (+ horizontal flip of the run card) ----
        llm_in.change(on_llm_change, inputs=[llm_in, mode_in], outputs=mode_in)
        # ---- "Login to LLM": locked on for the LLMs that only work signed in ----
        llm_in.change(on_llm_login, inputs=[llm_in, lang_in], outputs=login_in,
                      show_progress="hidden")
        # ---- Local LLM: its server URL / model fields are shown only for it ----
        llm_in.change(lambda llm: gr.update(visible=llm == "Local"), inputs=llm_in,
                      outputs=local_box, show_progress="hidden")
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

        # Run starts the run in the background at once (the button is free for the next
        # one); its live log appears under the form. Stop stops every run going.
        run_btn.click(
            start_run,
            inputs=[llm_in, task_in, root_in, output_in, title_in, prompt_in, login_in,
                    headless_in, delete_in, retries_in, mode_in, sync_in, lang_in,
                    ignore_in, ignore_auto, include_in, docker_in, docker_vmode_in,
                    docker_rows, tests_in, more_tasks, local_url_in, local_model_in],
            outputs=[status, runs_ids],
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
    FONTS_DIR.mkdir(exist_ok=True)      # gui/fonts/: font files for ⚙️ Settings
    install_exit_autosave()             # the form -> preset "autosave" when the app closes
    build_ui().queue().launch(
        inbrowser=True,
        favicon_path=str(LOGO_PATH) if LOGO_PATH.is_file() else None,
        allowed_paths=[str(FONTS_DIR)],  # so the page can load the font files
    )
