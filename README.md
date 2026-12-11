# Cadence

**English** | [中文](README.zh-CN.md)

Cadence runs LLM coding agents from a local web UI. You describe a task and pick a folder.
Cadence then sends the task and the folder's file tree to **ChatGPT, Claude, Gemini or
DeepSeek** in a real browser window, or to a **local model** on your own computer. It writes
the code the LLM answers with into your folder, builds and tests it, and sends the results
back. This repeats round after round until the task is done.

You don't need an API key. It drives the normal chat website with your own login.

## Features

- **Many languages.** The agent is picked per file from its type, so one project can mix
  them: Python, C++, C#, Java, JavaScript, web (HTML/CSS/JS), Go, Godot (GDScript, scenes,
  resources), Lean 4, LaTeX, Markdown and plain text.
- **Edits by declaration.** The LLM replaces or adds single functions, classes or LaTeX
  sections, so it never has to rewrite whole files. It can also move and delete files, and
  write small images (`.png` and others) as pixel matrices.
- **Tests on every round.** The LLM writes a standalone test for each file it changes. The
  tests run after every reply, followed by your **Test files** (the project's own programs,
  such as `main.py`). The run ends only when every test passes and every item on the task
  checklist is done.
- **Local LLM.** Pick **Local** to use any server with an OpenAI-compatible API
  (llama.cpp's `llama-server`, Ollama, LM Studio, vLLM). No browser and no login.
- **Long tasks in parts.** **＋ Add task** splits a job into tasks that run one after the
  other in the same chat, each only after the one before succeeded.
- **Resume a chat.** A run with the same **Title** continues the same chat. Files you
  changed by hand since are sent to the LLM first as a diff.
- **File history and ⏪ Restore.** Every version of every changed file is kept, round by
  round. ⏪ Restore shows a round's changes as a diff and writes the files back.
- **Optional Docker.** Builds, programs and tests can run in one container per project, made
  from its `docker/` folder, with the runtimes of every language it holds. Runtime versions
  can be set by hand.
- **Pause and edit.** In the bot's browser window, Shift+P pauses before the next prompt is
  sent so you can edit it; Ctrl+P sends it on. When the LLM needs something only you can do,
  a Done / Skip box appears.
- **Presets.** Save the whole form under a name and a group, and load it again later.
- **Claude project mode.** Syncs files into a claude.ai Project, then starts a chat inside it.
- English and Chinese interface, a choice of font size and style (your own fonts too), and a
  built-in 📖 Tutorial page.

## Project layout

```
agents/      one agent per language (python_agent.py, cpp_agent.py, godot_agent.py ...) + pipeline_agent.py, multi_agent.py
llm/session/ sessions for ChatGPT, Claude, Gemini, DeepSeek (browser) and Local (API)
llm/protocols/ reply formats and per-language rules sent to the LLM
local/       file ops, safe runs, Docker env, file history, image writer, script helpers
gui/         the Gradio web UI (gui.py, tutorial.py, history_view.py, appearance.py, presets, fonts/)
test/        pipeline tests (one per language); also shipped as test_* presets
install.py   install / repair on Linux, macOS and Windows (setup.sh / setup.ps1 run it)
setup.sh     runs install.py (Linux, macOS)   run.sh    start / stop the app (Linux, macOS)
setup.ps1    runs install.py (Windows)        run.ps1   start / stop the app (Windows)
packaging/   build a one-file Linux installer (see packaging/README.md)
```

## Install

Every system needs Python 3.10+ and Google Chrome (or Chromium). Docker is optional.

One script, `install.py`, does the setup on all three systems. `setup.sh` (Linux, macOS) and
`setup.ps1` (Windows) only find a Python 3.10+ and run it; `python3 install.py` works too.
Setup creates `.venv`, installs `requirements.txt` and Playwright's Chromium, and checks for
Chrome. It also writes the default presets and adds **Cadence** shortcuts plus the `cadence`
command. It is safe to run again. If you move or copy the project folder, run it again in the
new place: the shortcuts are pointed there, and `.venv` is rebuilt (its scripts still name the
old folder).

### Linux

```bash
bash setup.sh
```

This adds a **Cadence** icon to the app menu and the desktop. Right-click it for
**Stop** and **Open the log file**.

| Command | What it does |
|---|---|
| `bash setup.sh --reset-presets` | add the default (test) presets again; your own are kept |
| `bash setup.sh --group-presets` | only sort `gui/presets.json` into groups |
| `bash setup.sh --remove` | remove the shortcuts (the project and `.venv` stay) |

### macOS

1. Install Python 3.10+ with tkinter (the 📂 folder pickers need it):
   `brew install python@3.13 python-tk@3.13`, or the installer from
   [python.org](https://www.python.org/downloads/) (tkinter included). The `python3` that
   comes with macOS is too old.
2. Install [Google Chrome](https://www.google.com/chrome/).
3. Open Terminal in the project folder and run:

```bash
bash setup.sh
```

This adds a **Cadence** folder to `~/Applications` with **Cadence**, **Stop Cadence** and
**Cadence log** (Spotlight finds them), and **Cadence** on the desktop. The `cadence`
command goes into `~/.local/bin`; when that folder is not on your PATH yet, setup offers to
add it in `~/.zshrc`. The options are the same as on Linux (`--reset-presets`,
`--group-presets`, `--remove`).

Things to know on macOS:

- **Icon:** apps can't use `.svg`. Put an `icon.icns`, or a square `icon.png` (512×512 or
  1024×1024 works best), in `local/media/img/`, then run `bash setup.sh` again; the png is
  converted with `sips`.
- **Chrome:** setup saves the Chrome it found in `.venv/chrome-path.txt`. After installing
  Chrome later, run `bash setup.sh` again.

### Windows

1. Install Python 3.10+ from [python.org](https://www.python.org/downloads/) (or
   `winget install Python.Python.3.13`). In the installer, keep **tcl/tk and IDLE** ticked:
   the 📂 folder pickers need it.
2. Install [Google Chrome](https://www.google.com/chrome/).
3. Open PowerShell **as your normal user** (not as administrator) in the project folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

This adds a **Cadence** folder to the Start menu, with **Cadence**,
**Stop Cadence** and **Cadence log**, and a **Cadence** icon on the desktop.
The `cadence` command works in new terminals.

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
- **⏻ Quit** in the app leaves the bots' Chrome windows open. `cadence --stop` closes
  them as well.

### Start and stop

These commands are the same on every system:

| Command | What it does |
|---|---|
| `cadence` (or `./run.sh` / `.\run.ps1`) | start the app, or re-open it if it is already running |
| `cadence --stop` | stop it |
| `cadence --status` | is it running, and on which address |
| `cadence --log` | open `log/gui.log` |

The app opens in your browser at `http://127.0.0.1:7860/`. Set `CADENCE_PORT` to use
another port.

## Tutorial: your first run

Here you'll have Claude write a small Python tool, with tests, in a new folder.

**1. Start the app.**

```bash
cadence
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
| Title | `wordcount` |
| Retries | `6` |

Include and Ignore are optional. Each pattern becomes a chip when you press Enter, and × removes it. Here **Include** means the LLM sees only the Python files and the README, and **Ignore** keeps a `samples/` folder of large test texts out of the run: it is never listed, sent or changed. Ignore already holds the usual build and cache folders (`.venv`, `__pycache__`, `node_modules` ...), filled in from the languages found.

**Test files** are the project's own programs that every check runs after the LLM's tests. Each one that exists must run to the end without an error, with no input. The defaults are the usual program names, such as `main.py`. A name matches at any depth, and a path with `/` is relative to the root; ↺ restores the defaults. For a language with none of its test files, the check runs the program it finds by itself. Here none of them exists, so the check runs `wordcount.py` with no arguments: it must end without an error then too (for example by printing its usage), and the LLM is told so in the first prompt.

**Title** names the chat. A later run with the same title continues the same chat.
**Retries** is how many follow-up rounds the run may use after the first reply to fix failing
checks.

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
- Watch the run's live log under the form. Each round, the LLM sends code windows. Cadence
  writes the files, runs the LLM's tests in a private venv, and sends back the results.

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

**5. Change it.** Run again with the same folder, the same title `wordcount` and a new task,
for example `Add a --top N option (default 5)`. The chat is resumed, so the LLM goes on with
what it already knows. If you edited files yourself in between, it gets those changes first
as a diff.

**6. Undo a change if needed.** Open **🤖 AI records → Claude**, find the run and click its
**⏪ Restore** cell. Pick a round: every file that is not as that round left it is shown as a
diff against the file now. **⏪ Restore these files** asks first, then writes them back. The
same from a terminal:

```bash
python -m local.file_history log/<chat title>/<run folder> rounds
python -m local.file_history log/<chat title>/<run folder> restore-round <id>
python -m local.file_history log/<chat title>/<run folder> list
python -m local.file_history log/<chat title>/<run folder> restore wordcount.py <version>
```

**7. Save it as a preset.** Click 💾 **Save preset**, enter the name `wordcount` and the group
`misc`. Later, 📂 **Load preset** fills in the whole form again.

### Useful options

| Option | Meaning |
|---|---|
| LLM | ChatGPT, Claude, Gemini, DeepSeek, or Local (a model on your own computer) |
| ＋ Add task | add more task boxes, run one after the other in the same chat (see below) |
| Output folder | where the changed files go; empty = edit the root in place (set one for important projects) |
| Include / Ignore | chips with file patterns: the only files the LLM sees / files the run never touches |
| Test files | the project's own programs every check runs after the LLM's tests (default: `main.py`, `index.html`, `Main.java` ...); each must run without an error |
| Title | the chat's name; the same title later resumes the same chat |
| Login to LLM | use the saved Chrome profile (always on for Claude and DeepSeek) |
| Headless | no visible browser window; use it only once you're signed in |
| Delete chat when finished | removes the chat on the LLM's site (the local log stays) |
| Run in Docker | build and test inside a container from the project's `docker/` folder; runtime versions *Auto* (from `docker/`) or *Manual* (one row per language) |
| Retries | follow-up rounds after the first reply, for each task |
| Agent prompt | the protocol sent at the start of the chat; **Reset prompt to preset** restores it |

Several runs can go at once, each with its own output folder and title. Each live log has
its own **Stop**. Font size, font style and language are in **⚙️ Settings** (top right);
font files put in `gui/fonts/` appear there too.

More help is on the **📖 Tutorial** page in the app's left bar.

## Long tasks: ＋ Add task

Press **＋ Add task** under **Task** for each further part of a long job (✕ removes a box).
**Run** does Task 1 first. Only when it ends with success does Task 2 start, resuming the
**same chat**, then Task 3, and so on. The first task that does not succeed (or Stop, or an
error) ends the chain. For example:

```
Task 1: write the character tokenizer and its tests
Task 2: add the tiny transformer model and its tests
Task 3: write train.py and README.md
```

It needs **Login to LLM** (a signed-out chat can't be reopened). The other fields are the same
for every task; Retries counts for each task on its own. Each task gets its own session
record, and the live log marks them `Task 2/3`. Presets save the added tasks too.

## Using a local LLM

Pick **Local** in **LLM** to use a model running on your own computer. Cadence talks
straight to the model server's API, so no browser opens and no login is needed.

1. Start a server with an OpenAI-compatible API and leave it running: llama.cpp's
   `llama-server`, Ollama, LM Studio or vLLM. Give it a large context (65536 or more if it
   fits): the agent prompt and the files are long.
2. In Cadence, set **LLM** to `Local`. Two fields appear:

| Field | Meaning |
|---|---|
| Local server URL | the server's API, e.g. `http://127.0.0.1:8080/v1` for llama-server. Empty = the `LOCAL_LLM_URL` environment variable, else `http://localhost:11434/v1` (Ollama). LM Studio: `http://localhost:1234/v1` |
| Model name | only needed when the server has several models. Empty = `LOCAL_LLM_MODEL`, else the server's first model (the names are listed at `<URL>/models`) |

3. Give the run a **Title**, fill in the rest as usual and press **Run**. The log starts with
   `[Local] Using <model> at <URL>.`

`LOCAL_LLM_API_KEY` is sent as the API key if the server needs one. Each chat is saved in
`log/local_chats/<id>.json`, so the same title resumes it and ＋ Add task chains work. The
server has one slot: don't chat with it elsewhere while a run is going. Login to LLM,
Headless and the pause hotkeys do nothing for Local; an external action is asked in the
terminal the app was started from.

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
| Images written by the LLM | `test_gen_img` |
| Claude project mode (sync only) | `test_sync_project` |
| Simple tasks on files in `test/input/` | `test_input_py_new_project`, `test_input_py_fix_error`, `test_input_py_add_feature`, `test_input_cpp_fix_error`, `test_input_web_new`, `test_input_tex_new`, `test_input_tex_edit`, `test_input_md_edit`, `test_input_include_ignore` |
| Harder fixes across several files | `test_input_py_cross_file_fix`, `test_input_py_package_create`, `test_input_cpp_cross_file_fix`, `test_input_js_cross_module_fix`, `test_input_go_cross_package_fix`, `test_input_tex_multi_file`, `test_input_tex_manual_deep` |

The `test_input_*` presets read from `test/input/<name>` and write to `test/output/<name>`, so
their inputs never change and you can run them again. The other test presets write under
`output/test/`. Most use ChatGPT: to try another LLM, load the preset, change **LLM** and save
it under a new name. If you deleted or changed them, run setup with `--reset-presets` to add
them again (`bash setup.sh --reset-presets` on Linux and macOS,
`powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets` on Windows).

## Logs

Everything is written to `log/` in the project folder:

```
log/
├── gui.log                    the app's own log
├── gui_runs/                  the console output of every run started from the GUI (📜 Show log)
├── local_chats/               the chats of Local runs
└── <chat title>/              one folder per chat title, shared by all its runs
    ├── meta.json              title, LLM, every chat address, resume token
    ├── history.jsonl          every message and answer of every run, one line each
    └── <YYYYMMDD_HHMMSS>_<task>/   one folder per run
        ├── session_meta.json  what the run was and how it went (status, checks, checklist ...)
        └── file_history/      every changed file, before and after, per round
```

A run's folder is named after its start time and its task. Spaces and symbols in the task
become `_`. A task longer than 10 characters is cut to its first 10, followed by
`_and_more`. For the tutorial's task that gives `20261122_153012_Create_wor_and_more/`. A run
without a task (a Claude project file sync) uses the time only.

**🤖 AI records** lists the runs of each LLM, one block per title. Clicking a row shows the
title's whole chat, scrolled to where that run starts; **🔍 See detail** shows its
`session_meta.json` and `meta.json`. A title is deleted only as a whole: every chat of it on
the site and every local log of all its runs.
