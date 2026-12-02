# Agent Console

**English** | [中文](README.zh-CN.md)

Agent Console runs LLM coding agents from a local web UI. You describe a task and pick a folder.
Agent Console then sends the task and the folder's file tree to **ChatGPT, Claude, Gemini or
DeepSeek** in a real browser window. It writes the code the LLM answers with into your folder,
builds and tests it, and sends the results back. This repeats round after round until the task
is done.

You don't need an API key. It drives the normal chat website with your own login.

## Features

- **Many languages.** The agent is picked from the file types in the folder: Python, C++, C#,
  Java, JavaScript, web (HTML/CSS/JS), Go, Lean 4, LaTeX, Markdown and plain text.
- **Edits by declaration.** The LLM replaces or adds single functions, classes or LaTeX
  sections, so it never has to rewrite whole files.
- **Tests on every round.** The LLM writes a standalone test for each file it changes. The
  tests run after every reply, and the run ends only when every test passes and every item on
  the task checklist is done.
- **Optional Docker.** Builds, programs and tests can run in a container made from the
  project's `docker/` folder.
- **File history.** Every version of every changed file is kept, so you can undo anything.
- **Presets.** Save the whole form under a name and a group, and load it again later.
- **Claude project mode.** Syncs files into a claude.ai Project, then starts a chat inside it.
- English and Chinese interface, with a built-in 📖 Tutorial page.

## Project layout

```
agents/      one agent per language (python_agent.py, cpp_agent.py, ...) + pipeline_agent.py
llm/session/ browser sessions for ChatGPT, Claude, Gemini, DeepSeek
llm/protocols/ reply formats and per-language rules sent to the LLM
local/       file ops, safe runs, Docker env, file history, script helpers
gui/         the Gradio web UI (gui.py, tutorial.py, presets)
test/        pipeline tests (one per language); also shipped as test_* presets
setup.sh     install / repair (Linux)      run.sh    start / stop the app (Linux)
setup.ps1    install / repair (Windows)    run.ps1   start / stop the app (Windows)
packaging/   build a one-file Linux installer (see packaging/README.md)
```

## Install

Both systems need Python 3.10+ and Google Chrome (or Chromium). Docker is optional.

Setup creates `.venv`, installs `requirements.txt` and Playwright's Chromium, and checks for
Chrome. It also writes the default presets and adds **Agent Console** shortcuts plus the
`agent-console` command. It is safe to run again. If you move or copy the project folder, run it
again in the new place: the shortcuts are pointed there, and `.venv` is rebuilt (its scripts
still name the old folder).

### Linux

```bash
bash setup.sh
```

This adds an **Agent Console** icon to the app menu and the desktop. Right-click it for
**Stop** and **Open the log file**.

| Command | What it does |
|---|---|
| `bash setup.sh --reset-presets` | add the default (test) presets again; your own are kept |
| `bash setup.sh --group-presets` | only sort `gui/presets.json` into groups |
| `bash setup.sh --remove` | remove the shortcuts (the project and `.venv` stay) |

### Windows

1. Install Python 3.10+ from [python.org](https://www.python.org/downloads/) (or
   `winget install Python.Python.3.13`). In the installer, keep **tcl/tk and IDLE** ticked:
   the 📂 folder pickers need it.
2. Install [Google Chrome](https://www.google.com/chrome/).
3. Open PowerShell **as your normal user** (not as administrator) in the project folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

This adds an **Agent Console** folder to the Start menu, with **Agent Console**,
**Stop Agent Console** and **Agent Console log**, and an **Agent Console** icon on the desktop.
The `agent-console` command works in new terminals.

| Command | What it does |
|---|---|
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets` | add the default (test) presets again; your own are kept |
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --group-presets` | only sort `gui\presets.json` into groups |
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --remove` | remove the shortcuts (the project and `.venv` stay) |

Things to know on Windows:

- **Icon:** shortcuts can't use `.svg`. Put an `icon.ico`, or an `icon.png` of at most
  256×256 pixels, in `local\media\img\`, then run `setup.ps1` again.
- **Chrome:** setup saves the Chrome it found in `.venv\chrome-path.txt`. After installing
  Chrome later, run `setup.ps1` again.
- **⏻ Quit** in the app leaves the bots' Chrome windows open. `agent-console --stop` closes
  them as well.

### Start and stop

These commands are the same on both systems:

| Command | What it does |
|---|---|
| `agent-console` (or `./run.sh` / `.\run.ps1`) | start the app, or re-open it if it is already running |
| `agent-console --stop` | stop it |
| `agent-console --status` | is it running, and on which address |
| `agent-console --log` | open `log/gui.log` |

The app opens in your browser at `http://127.0.0.1:7860/`. Set `AGENT_CONSOLE_PORT` to use
another port.

## Tutorial: your first run

Here you'll have Claude write a small Python tool, with tests, in a new folder.

**1. Start the app.**

```bash
agent-console
```

**2. Open ＋ New run** in the left bar and fill in the form:

| Field | Value |
|---|---|
| LLM | `Claude` |
| Task | `Create wordcount.py: a CLI that prints the 5 most common words of a text file (case-insensitive, punctuation ignored). Add a README.md.` |
| Input root folder | `./output/python/wordcount` (it is created empty if it doesn't exist) |
| Output folder | leave empty, so the root folder is edited in place |
| Include | `*.py` and `README.md` (type each one, then press Enter) |
| Ignore | add `samples/` to the chips that are already there |
| Test files | leave the defaults (`main.py`, `index.html`, `Main.java` ...) |
| Max rounds | `5` |

Include and Ignore are optional. Each pattern becomes a chip when you press Enter, and × removes it. Here **Include** means the LLM sees only the Python files and the README, and **Ignore** keeps a `samples/` folder of large test texts out of the run: it is never listed, sent or changed. Ignore already holds the usual build and cache folders (`.venv`, `__pycache__`, `node_modules` ...), filled in from the languages found.

**Test files** are the project's own programs that every check runs after the LLM's tests. Each one that exists must run to the end without an error, with no input. The defaults are the usual program names, such as `main.py`. A name matches at any depth, and a path with `/` is relative to the root; ↺ restores the defaults. For a language with none of its test files, the check runs the program it finds by itself. Here none of them exists, so the check runs `wordcount.py` with no arguments: it must end without an error then too (for example by printing its usage), and the LLM is told so in the first prompt.

Leave the other options at their defaults. Because the folder is empty, the task says
"Python" and the file is a `.py`, the Python agent is used.

> **⚠️ Important projects: don't leave Output folder empty.** With no output folder, the run
> edits the root folder in place. That is fine for a new, empty folder like this one. For a
> project you care about, set an output folder outside the root: the root is copied there and
> only the copy is changed, so your original files stay untouched. (The output folder can be
> the root itself or a folder outside it, never a folder inside it.)

**3. Press ▶ Run.**

- The first time, a Chrome window opens on claude.ai. Sign in there and the run continues on
  its own. The login is saved, so next time you can tick **Headless** to hide the window.
- Watch the **Log**. Each round, the LLM sends code windows. Agent Console writes the files,
  runs the LLM's tests in a private venv, and sends back the results.

**4. When the run finishes**, the log shows `task finished`, and the folder holds:

```
output/python/wordcount/
├── wordcount.py
└── README.md
```

Try it:

```bash
python output/python/wordcount/wordcount.py some_text.txt
```

**5. Change it.** Run again with the same folder and a new task, for example
`Add a --top N option (default 5)`. The LLM sees the file tree and asks for only the parts it
needs.

**6. Undo a change if needed.** Every run's file history is kept in its log folder, `log/<run>`:

```bash
python -m local.file_history log/<run> list
python -m local.file_history log/<run> restore wordcount.py <version>
```

**7. Save it as a preset.** Click 💾 **Save preset**, enter the name `wordcount` and the group
`misc`. Later, 📂 **Load preset** fills in the whole form again.

### Useful options

| Option | Meaning |
|---|---|
| Output folder | where the changed files go; empty = edit the root in place (set one for important projects) |
| Include / Ignore | chips with file patterns: the only files the LLM sees / files the run never touches |
| Test files | the project's own programs every check runs after the LLM's tests (default: `main.py`, `index.html`, `Main.java` ...); each must run without an error |
| Login to LLM | use the saved Chrome profile (always on for Claude and DeepSeek) |
| Headless | no visible browser window; use it only once you're signed in |
| Delete chat when finished | removes the chat on the LLM's site (the local log stays) |
| Run in Docker | build and test inside a container from the project's `docker/` folder |
| Agent prompt | the protocol sent at the start of the chat; **Reset prompt to preset** restores it |

More help is on the **📖 Tutorial** page in the app's left bar.

## Tests

`test/` has one pipeline test per language (`test/python_pipeline.py`,
`test/cpp_pipeline.py`, ...). The same tests are shipped as the `test_*` presets in the
**test** group.

### Test presets you can run

Setup writes ready-made test presets (from `gui/presets.default.json`) into
`gui/presets.json`. Open 📂 **Load preset**, expand the **test** group, pick one and press
▶ **Run**. They are a quick way to check that your install, login and LLM work.

| Kind | Presets |
|---|---|
| New project, one per language | `test_python`, `test_cpp`, `test_csharp`, `test_java`, `test_js`, `test_go`, `test_web`, `test_lean`, `test_latex` |
| Agent picked automatically | `test_auto_route` |
| Claude project mode (sync only) | `test_sync_project` |
| Simple tasks on files in `test/input/` | `test_input_py_new_project`, `test_input_py_fix_error`, `test_input_py_add_feature`, `test_input_cpp_fix_error`, `test_input_web_new`, `test_input_tex_new`, `test_input_tex_edit`, `test_input_md_edit`, `test_input_include_ignore` |
| Harder fixes across several files | `test_input_py_cross_file_fix`, `test_input_py_package_create`, `test_input_cpp_cross_file_fix`, `test_input_js_cross_module_fix`, `test_input_go_cross_package_fix`, `test_input_tex_multi_file`, `test_input_tex_manual_deep` |

The `test_input_*` presets read from `test/input/<name>` and write to `test/output/<name>`, so
their inputs never change and you can run them again. The other test presets write under
`output/test/`. Most use ChatGPT: to try another LLM, load the preset, change **LLM** and save
it under a new name. If you deleted or changed them, run setup with `--reset-presets` to add
them again (`bash setup.sh --reset-presets` on Linux,
`powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets` on Windows).

## Logs

Everything is written to `log/` in the project folder: `gui.log` for the app, plus one folder
per run with the chat and the file history.

A run's folder is named after its start time and its task: `<YYYYMMDD_HHMMSS>_<task>`. Spaces and symbols in the task become `_`. A task longer than 10 characters is cut to its first 10, followed by `_and_more`. For the tutorial's task that gives:

```
log/20261122_153012_Create_wor_and_more/
```

A run without a task (a Claude project file sync) uses the time only.
