"""
gui/tutorial.py - the "📖 Tutorial" page of Cadence (gui/gui.py).

tutorial_html(lang, font_size, font_style) returns the whole page as HTML, text only (no
pictures): one real example run from start to finish (ChatGPT builds a small Python
project that trains a tiny language model), then what every tab and field is for. English
or Chinese. Its font size and style are the ones picked in ⚙️ Settings (gui/appearance.py,
including the font files in gui/fonts/); colours follow the Gradio theme, so it reads
well in light and dark mode.
"""
import html

try:                                    # gui/ as a package (python -m gui.gui) ...
    from gui.appearance import clean_font, font_family_css
except ImportError:                     # ... or run as a script (gui/ is sys.path[0])
    from appearance import clean_font, font_family_css


# The page's styles, scoped to #tutorial. {size} and {family} are filled in by
# tutorial_html; every other size is in em, so it follows the chosen size.
TUTORIAL_CSS = """
#tutorial { max-width: 980px; font-size: {size}px; line-height: 1.6; font-family: {family}; }
#tutorial * { font-family: inherit; }
#tutorial h2 { font-size: 1.6em; margin: 4px 0 8px; }
#tutorial h3 { font-size: 1.25em; margin: 24px 0 8px; padding-top: 10px;
  border-top: 1px solid var(--border-color-primary); }
#tutorial h4 { font-size: 1.05em; margin: 16px 0 4px; }
#tutorial p, #tutorial li, #tutorial td { font-size: 1em; }
#tutorial li { margin: 3px 0; }
#tutorial code, #tutorial pre { font-family: ui-monospace, Menlo, Consolas, monospace;
  font-size: .92em; background: var(--background-fill-secondary); border-radius: 4px; }
#tutorial code { padding: 1px 5px; }
#tutorial pre { padding: 10px 12px; white-space: pre-wrap; margin: 6px 0 10px; }
#tutorial table { border-collapse: collapse; width: 100%; margin: 6px 0; }
#tutorial td { padding: 6px 10px; border-bottom: 1px solid var(--border-color-primary);
  vertical-align: top; }
#tutorial td:first-child { white-space: nowrap; font-weight: 600; width: 1%; }
#tutorial .tut-step { margin: 10px 0; padding: 8px 12px; border-left: 3px solid #2563eb;
  background: var(--background-fill-secondary); border-radius: 0 8px 8px 0; }
#tutorial .tut-step b.num { color: #2563eb; }
#tutorial .tut-note { opacity: .85; font-size: .93em; }
"""

# The page text, per language.
TEXT = {
    "en": """
<h2>📖 Tutorial</h2>
<p>Cadence runs an LLM coding agent in a real browser window. You describe a task;
it sends the task and your project's file tree to ChatGPT, Claude, Gemini or DeepSeek,
writes the code the LLM answers with into your folder, builds and tests it, and sends the
results back - round after round, until the task is done.</p>
<p class="tut-note">The font size and style of the whole interface (this page too) are
set in <b>⚙️ Settings</b>, top right, and remembered for next time.</p>

<h3>1. A real example, step by step</h3>
<p>Goal: let ChatGPT write a small Python project that shows how to build and train a tiny
language model. Open <b>＋ New run</b> in the left bar, then:</p>

<div class="tut-step"><b class="num">Step 1 - Select the model.</b> In <b>LLM</b> click
<b>ChatGPT</b>. (Claude and DeepSeek always need a login; ChatGPT and Gemini can also run
without one, but a logged-in account works better.)</div>

<div class="tut-step"><b class="num">Step 2 - Write the task.</b> In <b>Task</b> type:
<pre>Make a Python project on how to build and train a small LLM model.</pre>
That is enough to start. The more precise the task, the better the result, e.g.:
<pre>Make a Python project on how to build and train a small LLM model:
- plain Python + numpy only (no torch), so it trains on a laptop CPU in about a minute
- a character-level tokenizer, a tiny transformer (1-2 layers), a training loop
  on data/tiny.txt, and a generate() function that samples text
- train.py runs the whole thing and prints the loss every 100 steps
- README.md explains each part step by step for a beginner
- add a test for every module</pre></div>

<div class="tut-step"><b class="num">Long task? Split it (optional).</b> Press
<b>＋ Add task</b> under <b>Task</b> for each further part; ✕ removes a box. <b>Run</b>
does Task 1 first. Only when it ends with success, Task 2 starts and resumes the
<b>same chat</b> (same URL), then Task 3, and so on. The first task that does not succeed
(or <b>Stop</b>, or an error) ends the chain; the later ones are not run. For example:
<pre>Task 1: write the character tokenizer and its tests
Task 2: add the tiny transformer model and its tests
Task 3: write train.py and README.md</pre>
Parts that build on each other in this way work best. It needs <b>Login to LLM</b> (a
signed-out chat cannot be reopened). Output folder, title, Include / Ignore, Test files
and options are the same for every task; Retries counts for each task on its own.</div>

<div class="tut-step"><b class="num">Step 3 - Choose the input root folder.</b> Type a
folder, e.g. <code>~/projects/tiny_llm</code>, or press 📂 to pick one. A folder that does
not exist yet is created empty - the LLM then creates every file itself. For an existing
project, pick its folder instead: its file tree is sent with the task.</div>

<div class="tut-step"><b class="num">Step 4 - Include / Ignore / Test files (optional).</b>
Leave <b>Include</b> empty (the LLM may see every file). <b>Ignore</b> is filled in for you
(<code>.git</code>, <code>__pycache__</code>, <code>.venv</code> ...); keep it. <b>Test
files</b> (green) holds the usual program names (<code>main.py</code>,
<code>index.html</code>, <code>Main.java</code> ...): after the LLM's own tests, every
check runs the ones that exist, and each must run to the end without an error. Add
<code>train.py</code> there: then the training script itself must run through on every
check, not only the tests. To add a pattern, type it and press Enter; × removes a chip,
↺ restores the defaults.</div>

<div class="tut-step"><b class="num">Step 5 - Output folder and title.</b> Leave
<b>Output folder</b> empty: the files are written into the root folder itself. (With an
output folder, the root is copied there first and only the copy is changed.) In
<b>Title</b> type <code>tiny_llm</code>: the chat is saved under this name, so starting a
run with the same title later continues the same chat.</div>

<div class="tut-step"><b class="num">Step 6 - Agent prompt.</b> Leave it as it is. It is
the reply format sent once at the start of the chat; <b>Reset prompt to preset</b> brings
it back if you changed it.</div>

<div class="tut-step"><b class="num">Step 7 - Options.</b> For this example:
<b>Login to LLM</b> on, <b>Headless</b> off (you want to see the browser), <b>Delete chat
when finished</b> off (so you can read the chat on chatgpt.com later), <b>Run in Docker</b>
off, <b>Retries</b> 6.</div>

<div class="tut-step"><b class="num">Step 8 - Press Run.</b> A Chrome window opens on
chatgpt.com. The first time, log in there - the run waits for you and goes on by itself
once you are signed in. Then you can put the window in the background: everything works
without focus.</div>

<div class="tut-step"><b class="num">Step 9 - Watch the live log.</b> Under the form, the
run gets its own panel: ▾ / ▸ folds it, its title row shows the task, the LLM, the state
and the time, and <b>Stop</b> ends just this run. Typical lines:
<pre>[ChatGPT] Prompt inserted with chunked paste (6,412 chars, 0.38s), 2 piece(s).
[Pipeline] Sending the task to the LLM...
[Agent] Wrote tiny_llm/model.py
[Pipeline] Check 1
[Checklist] 2/5 done -> meta.json
[Pipeline] Check 2
...
✅ Finished: success.</pre>
In the first rounds the LLM may ask for things first (<code>### I need: ...</code>); they
are answered automatically. Each round is one question and one answer; after every reply
the project is built and its tests are run, and the result goes back to the LLM.</div>

<div class="tut-step"><b class="num">Step 10 - The result.</b> When the run ends, the
folder holds the project, for example <code>tokenizer.py</code>, <code>model.py</code>,
<code>train.py</code>, <code>data/tiny.txt</code> and <code>README.md</code> (the exact
files are the LLM's choice). Run <code>python train.py</code> in that folder to train the
model yourself. Every version of every changed file is kept:
<code>python -m local.file_history log/&lt;chat title&gt;/&lt;run folder&gt; list</code> and
<code>restore &lt;file&gt; &lt;version&gt;</code>.</div>

<div class="tut-step"><b class="num">Step 11 - Afterwards.</b> <b>📜 Show log</b> lists the
run with its whole console output; <b>🤖 AI records → ChatGPT</b> shows the conversation
(every prompt and answer). Not finished yet? Run again with the same title: the chat is
resumed and the LLM goes on where it stopped.</div>

<h3>2. What each tab is for</h3>
<h4>Top bar</h4>
<ul>
<li><b>⚙️ Settings</b> (top right) - opens a small panel: <b>Language</b> (English / 中文),
<b>Font size</b> and <b>Font style</b> for the whole interface, all remembered. Font files
put in <code>gui/fonts/</code> (.woff2 .woff .ttf .otf) appear in the Font style list as
📁 &lt;name&gt; the next time the panel is opened; <code>gui/fonts/README.md</code> lists
free fonts to download.</li>
</ul>
<h4>Left bar</h4>
<table>
<tr><td>＋ New run</td><td>The run form: set up and start runs; their live logs appear
under it.</td></tr>
<tr><td>🤖 AI records</td><td>One button per LLM (ChatGPT, Claude, Gemini, DeepSeek). Each
lists every saved run (session) and project sync of that LLM: title, start time, rounds,
type and status. Click a row to read the whole chat of its title, shown from where that run
starts; click its ☐ cell (or ☑ Select all) and 🗑 Delete selected to delete its whole
title: every chat of it on the site and every local log of all its runs.</td></tr>
<tr><td>📜 Show log</td><td>Every run started from the GUI, newest first: start time,
LLM, task, result and duration. Click a row to read that run's full console output;
🗑 Delete this log removes it (not while it is running).</td></tr>
<tr><td>📖 Tutorial</td><td>This page (its font: ⚙️ Settings).</td></tr>
<tr><td>⏻ Quit</td><td>Stops every run, closes the bots' Chrome windows and the app (it
asks first).</td></tr>
</table>
<h4>The New run form, field by field</h4>
<table>
<tr><td>💾 Save preset</td><td>Saves the whole form under a name and a group (default
<code>misc</code>).</td></tr>
<tr><td>📂 Load preset</td><td>Lists the presets by group (click a group to open it);
picking one fills in the form. 🗑 Delete removes presets.</td></tr>
<tr><td>LLM</td><td>Which site does the work, or <b>Local</b> for a model on your own
computer (see below). With Claude a <b>Normal / Project</b> switch appears (see below).</td></tr>
<tr><td>Local server URL / Model name</td><td>Shown only for <b>Local</b>: the model
server's API address and model (see <i>A local LLM</i> below).</td></tr>
<tr><td>Task</td><td>What to create or change. Enter starts a new line.</td></tr>
<tr><td>＋ Add task</td><td>Adds a further task box (✕ removes it). The tasks run one after
the other in the first task's chat, each only after the one before succeeded; the chain
stops at the first failure or when all are done. Needs Login to LLM. Each task gets its
own session record and rounds; the run has one live log, which marks them
<code>Task 2/3</code>. Empty boxes are skipped. Presets save the added tasks too.</td></tr>
<tr><td>Input root folder</td><td>The project (required). Include / Ignore are matched
inside it. The agent for each file is picked from its type, so a project may mix
languages and documents.</td></tr>
<tr><td>↳ Include</td><td>Blue chips: the only files the LLM sees (empty = all). Every
file is still copied; Python's pytest suite runs only the included test files.</td></tr>
<tr><td>↳ Ignore</td><td>Red chips: files and folders the run never copies, shows, sends or
touches. Filled in from the languages found in the root.</td></tr>
<tr><td>↳ Test files</td><td>Green chips: the project's own programs every check runs after
the LLM's tests (by default <code>main.py</code>, <code>index.html</code>,
<code>Main.java</code> ...). Each must run to the end without an error. A name matches at
any depth, a path with <code>/</code> is relative to the root; ↺ restores the defaults. For
a language with none of them, the check runs the program it finds by itself.</td></tr>
<tr><td>Output folder</td><td>Empty = edit the root in place; else the root is copied there
first (never overwriting) and only the copy is changed.</td></tr>
<tr><td>Title</td><td>The chat's name; the same title later resumes the same chat.</td></tr>
<tr><td>Agent prompt</td><td>The reply format the LLM gets at the start of a chat.</td></tr>
<tr><td>Login to LLM</td><td>Whether login into the LLM page, need manually type username and password for the first time (locked on for Claude and
DeepSeek).</td></tr>
<tr><td>Headless</td><td>No visible browser window - only once you are signed in.</td></tr>
<tr><td>Delete chat when finished</td><td>Removes the chat on the site afterwards (the
local log stays). With added tasks it is removed once, when the last task ends or a task
is not resolved; after Stop or an error in an earlier task the chat is kept.</td></tr>
<tr><td>Run in Docker</td><td>Builds, programs and tests run in a container made from the
project's <code>docker/</code> folder. Needs a working <code>docker</code>.</td></tr>
<tr><td>Retries</td><td>Follow-up rounds after the first reply, for each task, to fix
failing checks or unapplied parts.</td></tr>
<tr><td>Run / Stop</td><td>Run starts a run in the background (several can run at once:
each needs its own output folder and title). Stop stops every run; each live log also
has its own Stop. Press Stop again to force it.</td></tr>
</table>
<h4>Claude project mode</h4>
<p>With <b>Claude</b> and <b>Project</b> selected, Title becomes the claude.ai <b>Project
name</b> (opened, or created when it does not exist). The <b>Files to sync</b> (one
pattern per line, e.g. <code>src/</code>, <code>*.md</code>, <code>!tests/</code>) are
uploaded first, then a new chat starts inside the project. Leave the task empty to only
sync the files (the button becomes <b>🔄 Sync files</b>).</p>
<h4>A local LLM (Local)</h4>
<p>Pick <b>Local</b> in <b>LLM</b> to use a model running on your own computer instead of a
website. No browser opens and there is no login: Cadence talks straight to the model
server's API. Any server with an OpenAI-compatible API works: llama.cpp's
<code>llama-server</code>, Ollama, LM Studio, vLLM.</p>
<ol>
<li><b>Start the model server first</b> and leave it running. With the llama.cpp chat GUI
(<code>python3 gui.py</code>, opens at <code>http://127.0.0.1:7861</code>): set the model,
context size and memory, press <b>▶ Start Server</b> and wait for "🟢 Server ready". Give it a
large context (65536 or more if it fits): the agent prompt and the files are long.</li>
<li>In Cadence, <b>LLM</b>: <b>Local</b>. Two fields appear under it:
<b>Local server URL</b> - the model server's API, e.g.
<code>http://127.0.0.1:8080/v1</code> for llama-server; and <b>Model name</b> - leave it empty
(the server's first model is used).</li>
<li>Give the run a <b>Title</b>, fill in the rest as usual and press <b>Run</b>.</li>
</ol>
<div class="tut-step"><b class="num">Example - the tiny_llm run with a local model.</b>
In the llama GUI: Model path empty (the first <code>*UD-Q3_K_XL*.gguf</code> in
<code>~/models</code>), Context size <code>65536</code>, GPU memory limit <code>max</code>,
CPU RAM limit <code>max</code>, llama-server port <code>8080</code> → <b>▶ Start Server</b>.
Then in Cadence:
<pre>LLM               Local
Local server URL  http://127.0.0.1:8080/v1
Model name        (empty)
Task              Make a Python project on how to build and train a small LLM model.
Input root folder ~/projects/tiny_llm_local
Title             tiny_llm_local
Retries           6</pre>
Press <b>Run</b>. The live log starts with
<pre>[Local] Using Qwen3.6-35B-A3B-UD-Q3_K_XL.gguf at http://127.0.0.1:8080/v1.
[Local] Prompt length: 9,214 (1 messages).</pre>
and then goes on like any other run. The chat is in
<code>log/local_chats/&lt;id&gt;.json</code>; run again with the title
<code>tiny_llm_local</code> to continue it. When you are done, press <b>■ Stop Server</b> in
the llama GUI.</div>
<p><b>Two ports, two programs:</b> <code>7861</code> is the llama GUI's web page (for you, in
the browser); <code>8080</code> is <code>llama-server</code>, which runs the model (for
programs). Cadence must talk to the model, so its URL uses 8080 plus <code>/v1</code>.
If you change "llama-server port" in the llama GUI, change the URL to match.</p>
<table>
<tr><td>Local server URL</td><td>Empty = the <code>LOCAL_LLM_URL</code> environment variable,
else <code>http://localhost:11434/v1</code> (Ollama). LM Studio:
<code>http://localhost:1234/v1</code>.</td></tr>
<tr><td>Model name</td><td>Only needed when the server has several models. Empty =
<code>LOCAL_LLM_MODEL</code>, else the server's first model. The names are listed at
<code>&lt;URL&gt;/models</code>.</td></tr>
</table>
<p class="tut-note">Each chat is saved in <code>log/local_chats/</code>, so the same title
resumes it and ＋ Add task chains work (no login needed). The server has one slot: don't chat
in the llama GUI while a run is going. After the server was restarted, a resumed chat is read
again in full once, which takes a while for a long chat. Login to LLM, Headless and the
pause hotkeys do nothing for Local; an external action is asked in the terminal the app was
started from.</p>

<h3>3. What a run keeps: meta.json, the file history and ⏪ Restore</h3>
<p>Every chat title has one folder <code>log/&lt;chat title&gt;/</code>, shared by all its
runs: <code>meta.json</code> (what they share: the title, the LLM, every chat address and
the resume token) and <code>history.jsonl</code> (every message and answer of every run, one
line each; a line marks where each run starts). In it, every run has its own folder
<code>&lt;start time&gt;_&lt;task&gt;/</code>: <code>session_meta.json</code> (what the run
is and how it went, below) and <code>file_history/</code> (every version of every file the
LLM changed, by round). <b>🤖 Session records</b> lists one row per run; clicking a row shows
the title's whole conversation, scrolled to where that run starts. A title is only deleted
as a whole, with all its runs. <b>🔍 See detail</b> shows session_meta.json and the title's
meta.json as a Key / Value table. For the example above, session_meta.json looks like this
once the run is done:</p>
<pre>{
  "chat_start_time": "20261201_101530",
  "session": "20261201_101530_Make_a_Pyt_and_more",
  "round_idx": 7,
  "exchanges": 7,
  "url": "https://chatgpt.com/c/6754a1f0-...",
  "chat_urls": ["https://chatgpt.com/c/6754a1f0-..."],
  "started_at": "2026-12-01T10:15:31",
  "folder": "/home/me/projects/tiny_llm",
  "target": null,
  "task": "Make a Python project on how to build and train a small LLM model.",
  "pipeline": "multi",
  "status": "success",
  "phase": "check 3: pass",
  "tests": 5,
  "tests_removed": [],
  "attempt": 3,
  "last_check": {"attempt": 3, "ok": true, "result": "everything passing"},
  "finished_at": "2026-12-01T10:24:02",
  "checklist": {"task_1: tokenizer": "done", "task_2: model": "done",
                "task_3: train.py": "done"},
  "checklist_history": [{"round": 1, "exchange": 2, "time": "2026-12-01T10:17:05",
                         "added": {"task_1: tokenizer": "working", "...": "todo"},
                         "removed": [], "changed": {}}, "..."]
}</pre>
<table>
<tr><td>chat_start_time</td><td>When the session started (<code>YYYYMMDD_HHMMSS</code>); the run
folder's name starts with it.</td></tr>
<tr><td>session</td><td>The run's folder in <code>log/&lt;chat title&gt;/</code>. The title
(<code>[&lt;bot&gt; autobot]: </code> + the Title field, or the folder name), the session
class (<code>bot</code>: which 🤖 Session records list shows the run), every chat address of
all its runs and the resume token are in that folder's <code>meta.json</code>. A run with
the same title resumes the chat.</td></tr>
<tr><td>exchanges</td><td>How many messages this run sent (its lines in the title's
<code>history.jsonl</code>).</td></tr>
<tr><td>round_idx</td><td>How many replies the chat holds now (the <b>Rounds</b> column). A
resumed chat goes on counting where it stopped.</td></tr>
<tr><td>url</td><td>The chat's address at the last exchange.</td></tr>
<tr><td>chat_urls</td><td>Every chat the run used (mainly for Chatgpt when a chat becomes too long
and Chatgpt asks to spawn a new one), oldest first. Deleting the session deletes all of them.</td></tr>
<tr><td>started_at / updated_at / finished_at</td><td>When the run started, last wrote its
progress (only while it runs) and ended.</td></tr>
<tr><td>folder / target / task</td><td>The folder the run worked in (the output folder), the
target file (<code>null</code> = none) and the task text.</td></tr>
<tr><td>pipeline</td><td><code>multi</code> for a normal run (every file is handled by the
agent of its type), <code>sync</code> for a Claude project file sync.</td></tr>
<tr><td>status</td><td><code>running</code>, then <code>success</code> or <code>fail</code>. A
<code>running</code> left by an app that was closed is shown as <i>interrupted</i>.</td></tr>
<tr><td>phase</td><td>What the run is doing, or did last: <code>starting the chat</code>,
<code>sending the task to the LLM</code>, <code>check 2: running</code>, <code>round 3/6:
waiting for the LLM</code>, <code>check 3: pass</code> ...</td></tr>
<tr><td>attempt / last_check</td><td>The number of the last check, and its result:
<code>ok</code> and <code>result</code> (<code>everything passing</code>, <code>2 failing
check(s)</code>, <code>a test file (or the build) failed</code>).</td></tr>
<tr><td>last_error / error</td><td>The output of the last failed check (dropped on success),
and for a failed run why it failed.</td></tr>
<tr><td>tests / tests_removed</td><td>How many tests are kept (the LLM's and your acceptance
tests), and the tests the LLM dropped: <code>{"id", "path", "reason"}</code>.</td></tr>
<tr><td>checklist</td><td>The LLM's task checklist as it is now: <code>{"item": "done" |
"working" | "todo"}</code>. The run succeeds only when every item is done.</td></tr>
<tr><td>checklist_history</td><td>Every update of the checklist: <code>round</code> (the
check attempt), <code>exchange</code> (the round in history.jsonl), <code>time</code> and
what was <code>added</code>, <code>removed</code> and <code>changed</code>
(<code>[old, new]</code>).</td></tr>
<tr><td>chat_delete</td><td>Only after a delete was tried: <code>url</code>,
<code>deleted</code>, <code>verified</code>, <code>error</code>, <code>at</code> and one
entry per chat in <code>chats</code>.</td></tr>
<tr><td>sync_result ...</td><td>Project syncs only: <code>sync_result</code> (the files
<code>updated</code>, <code>unchanged</code>, <code>missing</code>,
<code>unsupported</code>, <code>upload_failed</code>, <code>skipped</code>,
<code>deleted</code>, <code>delete_failed</code>), <code>project_url</code>,
<code>dry_run</code>, <code>del_other_files_in_repo</code>, <code>exclude</code> and
<code>skip_paths</code>.</td></tr>
</table>
<h4>The file history and ⏪ Restore</h4>
<p><code>file_history/rounds/&lt;NNNN&gt;/</code> holds one folder per round that changed files
(one LLM reply, or a restore): <code>manifest.json</code> (which files, <i>modified</i> /
<i>new</i> / <i>deleted</i>, and the chat round), <code>before/</code> and
<code>after/</code> (every changed file in full, before and after that round). A change is
written there the moment the file is written, so the log always matches your folder.
<code>file_history/index.json</code> lists every version of every file and which ones were
sent to the chat.</p>
<p>In <b>🤖 Session records</b>, the <b>⏪ Restore</b> cell of a row opens that session's
rounds. Click a round: every script or text file that is not as that round left it is shown
as a diff against the file now (red lines go, green lines come back), files deleted or
created since included; data files and images (.csv, .png ...) are never compared.
<b>⏪ Restore these files</b> asks first, then writes them back; the restore is a new round
itself, so it can be undone. In a terminal: <code>python -m local.file_history
log/&lt;chat title&gt;/&lt;run folder&gt; rounds</code> and <code>restore-round &lt;id&gt;</code>.</p>
<p><b>Resuming a chat</b> (same title): the files you changed yourself since are sent to the
LLM first as a diff, with the folder hierarchy; it answers <code>### This is a modified
offline diff acknowledgement</code> and then goes on. Files you added or deleted are not
sent: the hierarchy shows them. With no change it is told to keep doing its task.</p>

<h3>4. Tips</h3>
<ul>
<li>Tell the LLM what to use and what not to ("numpy only", "no network"), how big the
result should be and how it is tested - it follows the task literally.</li>
<li>A long job with separable parts: give each part its own box with <b>＋ Add task</b>.
Each is checked before the next starts. If the chain stops, remove the finished boxes
(move the unfinished one into <b>Task</b>) and run again with the same title.</li>
<li>If a reply only describes changes and the run stops with "created or changed no
files", the LLM used its own tools (code execution, Canvas, file downloads): turn those
off on the site and run again with the same title.</li>
<li>Closing the bot's browser window stops its run at once.</li>
<li>▾ / ▸ fold the folder fields, the input group, the prompt and each live log away.</li>
<li>All logs are in <code>log/</code> inside the Cadence folder.</li>
<li>Moved or copied the Cadence folder? Run <code>setup.sh</code> /
<code>setup.ps1</code> again in the new place: it points the shortcuts there and rebuilds
<code>.venv</code>, whose scripts still name the old folder.</li>
</ul>
""",
    "zh": """
<h2>📖 教程</h2>
<p>Cadence 在真实的浏览器窗口中运行 LLM 编程智能体。你描述一个任务；它把任务和项目的文件树发送给
ChatGPT、Claude、Gemini 或 DeepSeek，把 LLM 回复的代码写入你的文件夹，构建并测试，再把结果发回去 -
一轮接一轮，直到任务完成。</p>
<p class="tut-note">整个界面（包括本页）的字号和字体在右上角的 <b>⚙️ 设置</b>中调整，下次打开时仍会记住。</p>

<h3>1. 一个真实的例子，一步一步来</h3>
<p>目标：让 ChatGPT 写一个小型 Python 项目，演示如何搭建并训练一个微型语言模型。在左侧栏打开
<b>＋ 新建运行</b>，然后：</p>

<div class="tut-step"><b class="num">第 1 步 - 选择模型。</b>在<b>模型</b>中点击 <b>ChatGPT</b>。
（Claude 和 DeepSeek 必须登录；ChatGPT 和 Gemini 也可以不登录运行，但登录账号效果更好。）</div>

<div class="tut-step"><b class="num">第 2 步 - 填写任务。</b>在<b>任务</b>中输入：
<pre>做一个 Python 项目，演示如何搭建并训练一个小型 LLM 模型。</pre>
这样就可以开始了。任务写得越具体，结果越好，例如：
<pre>做一个 Python 项目，演示如何搭建并训练一个小型 LLM 模型：
- 只用 Python + numpy（不用 torch），在笔记本 CPU 上大约一分钟训练完
- 字符级分词器、微型 transformer（1-2 层）、在 data/tiny.txt 上的训练循环，
  以及一个采样生成文本的 generate() 函数
- train.py 运行全部流程，每 100 步打印一次 loss
- README.md 面向初学者一步一步解释每个部分
- 每个模块都写测试</pre></div>

<div class="tut-step"><b class="num">任务很长？拆开来做（可选）。</b>每多一部分，就点<b>任务</b>下方的
<b>＋ 添加任务</b>；✕ 删除一个输入框。点<b>运行</b>后先做任务 1。只有它成功结束，任务 2 才开始，并恢复
<b>同一个对话</b>（同一地址），然后是任务 3，依此类推。第一个没有成功的任务（或点<b>停止</b>、或出错）会结束整个链，
之后的任务不再运行。例如：
<pre>任务 1：编写字符级分词器及其测试
任务 2：添加微型 transformer 模型及其测试
任务 3：编写 train.py 和 README.md</pre>
这样层层递进的部分效果最好。需要勾选<b>登录 LLM</b>（未登录的对话无法重新打开）。输出文件夹、标题、包含 / 忽略、
测试文件和选项对每个任务都相同；重试次数按每个任务单独计算。</div>

<div class="tut-step"><b class="num">第 3 步 - 选择输入根文件夹。</b>输入一个文件夹，例如
<code>~/projects/tiny_llm</code>，或点 📂 选择。不存在的文件夹会新建为空文件夹 - 然后由 LLM 自己创建所有文件。
如果是已有项目，就选它的文件夹：它的文件树会随任务一起发送。</div>

<div class="tut-step"><b class="num">第 4 步 - 包含 / 忽略 / 测试文件（可选）。</b><b>包含</b>留空（LLM 可以看到所有文件）。
<b>忽略</b>已自动填好（<code>.git</code>、<code>__pycache__</code>、<code>.venv</code> ……），保持不变即可。
<b>测试文件</b>（绿色）里是常见的程序名（<code>main.py</code>、<code>index.html</code>、<code>Main.java</code> ……）：
在 LLM 自己的测试之后，每次检查都会运行其中存在的文件，每个都必须无错误地运行结束。把 <code>train.py</code>
加进去：这样每次检查不只是测试，训练脚本本身也必须完整运行结束。
要添加模式，输入后按 Enter；× 删除标签，↺ 恢复默认。</div>

<div class="tut-step"><b class="num">第 5 步 - 输出文件夹和标题。</b><b>输出文件夹</b>留空：文件直接写入根文件夹。
（填了输出文件夹时，会先把根文件夹复制过去，只修改副本。）在<b>标题</b>中输入 <code>tiny_llm</code>：
对话按这个名称保存，以后用同一标题再运行就会接着同一个对话。</div>

<div class="tut-step"><b class="num">第 6 步 - 智能体提示词。</b>保持不变。它是对话开始时发送一次的回复格式；
改动过的话，<b>恢复默认提示词</b>可以还原。</div>

<div class="tut-step"><b class="num">第 7 步 - 选项。</b>本例中：<b>登录 LLM</b> 打开，<b>无头模式</b>关闭
（你要看到浏览器），<b>完成后删除对话</b>关闭（之后还能在 chatgpt.com 上查看对话），<b>在 Docker 中运行</b>关闭，
<b>重试次数</b> 6。</div>

<div class="tut-step"><b class="num">第 8 步 - 点击运行。</b>会打开一个 Chrome 窗口进入 chatgpt.com。
第一次需要在其中登录 - 运行会等待，登录后自动继续。之后可以把窗口放到后台：不需要焦点也能正常工作。</div>

<div class="tut-step"><b class="num">第 9 步 - 查看实时日志。</b>表单下方，每次运行都有自己的面板：▾ / ▸ 折叠，
标题行显示任务、模型、状态和用时，<b>停止</b>只结束这一次运行。常见的日志行：
<pre>[ChatGPT] Prompt inserted with chunked paste (6,412 chars, 0.38s), 2 piece(s).
[Pipeline] Sending the task to the LLM...
[Agent] Wrote tiny_llm/model.py
[Pipeline] Check 1
[Checklist] 2/5 done -> meta.json
[Pipeline] Check 2
...
✅ 完成：成功。</pre>
前几轮 LLM 可能会先请求信息（<code>### I need: ...</code>），这些都会自动回答。每一轮是一次提问和一次回答；
每次回复后都会构建项目并运行测试，再把结果发回给 LLM。</div>

<div class="tut-step"><b class="num">第 10 步 - 结果。</b>运行结束后，文件夹中就是这个项目，例如
<code>tokenizer.py</code>、<code>model.py</code>、<code>train.py</code>、<code>data/tiny.txt</code> 和
<code>README.md</code>（具体文件由 LLM 决定）。在该文件夹中运行 <code>python train.py</code> 即可自己训练模型。
每个被修改文件的每个版本都会保留：<code>python -m local.file_history log/&lt;对话标题&gt;/&lt;运行文件夹&gt; list</code> 和
<code>restore &lt;file&gt; &lt;version&gt;</code>。</div>

<div class="tut-step"><b class="num">第 11 步 - 之后。</b><b>📜 查看日志</b>列出这次运行及其完整的控制台输出；
<b>🤖 AI 记录 → ChatGPT</b> 显示对话（每次提问和回答）。还没做完？用同一标题再运行一次：会恢复同一个对话，
LLM 从上次停下的地方继续。</div>

<h3>2. 每个页面的用途</h3>
<h4>顶部栏</h4>
<ul>
<li><b>⚙️ 设置</b>（右上角）- 打开一个小面板：<b>语言</b>（English / 中文）、整个界面的<b>字号</b>和<b>字体</b>，
都会被记住。放进 <code>gui/fonts/</code> 的字体文件（.woff2 .woff .ttf .otf）会在下次打开面板时以
📁 &lt;名称&gt; 出现在字体列表中；<code>gui/fonts/README.md</code> 列出了可免费下载的字体。</li>
</ul>
<h4>左侧栏</h4>
<table>
<tr><td>＋ 新建运行</td><td>运行表单：设置并启动运行；实时日志显示在它下方。</td></tr>
<tr><td>🤖 AI 记录</td><td>每个模型一个按钮（ChatGPT、Claude、Gemini、DeepSeek）。列出该模型保存的每次运行（会话）和项目同步：
标题、开始时间、轮数、类型和状态。点击一行查看其标题的完整对话，并定位到这次运行开始的地方；勾选 ☐ 单元格（或 ☑ 全选）后点
🗑 删除所选，会删除整个标题：网站上该标题的所有对话及其所有运行的本地日志。</td></tr>
<tr><td>📜 查看日志</td><td>从本界面启动的每次运行，最新在前：开始时间、模型、任务、结果和用时。点击一行查看完整的控制台输出；
🗑 删除此日志可删除它（运行中不可删除）。</td></tr>
<tr><td>📖 教程</td><td>本页面（字体：⚙️ 设置）。</td></tr>
<tr><td>⏻ 退出</td><td>停止所有运行，关闭机器人的 Chrome 窗口并退出应用（会先确认）。</td></tr>
</table>
<h4>新建运行表单，逐项说明</h4>
<table>
<tr><td>💾 保存预设</td><td>把整个表单以一个名称和一个分组保存（默认 <code>misc</code>）。</td></tr>
<tr><td>📂 加载预设</td><td>按分组列出预设（点击分组展开）；选择一个即填入表单。🗑 删除可删除预设。</td></tr>
<tr><td>模型</td><td>由哪个网站完成工作，或选 <b>Local</b> 使用自己电脑上的模型（见下文）。选择 Claude 时会出现<b>普通 / 项目</b>切换（见下文）。</td></tr>
<tr><td>本地服务器地址 / 模型名称</td><td>仅在选择 <b>Local</b> 时显示：模型服务器的 API 地址和模型（见下文<i>本地 LLM</i>）。</td></tr>
<tr><td>任务</td><td>要创建或修改什么。按 Enter 换行。</td></tr>
<tr><td>＋ 添加任务</td><td>增加一个任务输入框（✕ 删除）。这些任务在第一个任务的对话中依次运行，前一个成功后
才运行下一个；遇到第一个失败或全部完成时停止。需要登录 LLM。每个任务有自己的会话记录和轮数；整个运行只有一个
实时日志，其中用 <code>Task 2/3</code> 标记。空输入框会被跳过。预设也会保存添加的任务。</td></tr>
<tr><td>输入根文件夹</td><td>项目本身（必填）。包含 / 忽略在其中匹配。每个文件的智能体按文件类型选择，
所以一个项目可以混合多种语言和文档。</td></tr>
<tr><td>↳ 包含</td><td>蓝色标签：LLM 只看到这些文件（留空 = 全部）。所有文件仍会被复制；Python 的 pytest 测试套件只运行包含的测试文件。</td></tr>
<tr><td>↳ 忽略</td><td>红色标签：运行从不复制、显示、发送或改动的文件和文件夹。按根文件夹中发现的语言自动填写。</td></tr>
<tr><td>↳ 测试文件</td><td>绿色标签：每次检查在 LLM 的测试之后运行的项目自身程序（默认 <code>main.py</code>、
<code>index.html</code>、<code>Main.java</code> ……）。每个都必须无错误地运行结束。名称在任意深度匹配，含 <code>/</code>
的路径相对于根文件夹；↺ 恢复默认。某种语言一个都没有时，检查会运行它自己找到的程序。</td></tr>
<tr><td>输出文件夹</td><td>留空 = 原地修改根文件夹；否则先把根文件夹复制过去（不覆盖），只修改副本。</td></tr>
<tr><td>标题</td><td>对话的名称；以后用同一标题会恢复同一个对话。</td></tr>
<tr><td>智能体提示词</td><td>对话开始时发给 LLM 的回复格式。</td></tr>
<tr><td>登录 LLM</td><td>是否登录llm网页，第一次需要手动输入用户名密码等（Claude 和 DeepSeek 强制开启）。</td></tr>
<tr><td>无头模式</td><td>不显示浏览器窗口 - 仅在已经登录后使用。</td></tr>
<tr><td>完成后删除对话</td><td>结束后删除网站上的对话（本地日志保留）。有添加的任务时只删除一次：最后一个任务结束时，
或某个任务未解决时；较早的任务中点停止或出错时，对话会保留。</td></tr>
<tr><td>在 Docker 中运行</td><td>构建、程序和测试都在由项目 <code>docker/</code> 文件夹构建的容器中运行。
需要可用的 <code>docker</code>。</td></tr>
<tr><td>重试次数</td><td>每个任务在第一次回复之后的后续轮数，用于修复失败的检查或未应用的部分。</td></tr>
<tr><td>运行 / 停止</td><td>运行会在后台启动一次运行（可以同时运行多个：每个需要自己的输出文件夹和标题）。
停止会停止所有运行；每个实时日志也有自己的停止按钮。再按一次停止会强制停止。</td></tr>
</table>
<h4>Claude 项目模式</h4>
<p>选择 <b>Claude</b> 和<b>项目</b>后，标题变为 claude.ai 的<b>项目名称</b>（存在则打开，否则新建）。
先上传<b>同步到项目的文件</b>（每行一个模式，例如 <code>src/</code>、<code>*.md</code>、<code>!tests/</code>），
然后在项目内新建对话。任务留空则只同步文件（按钮变为 <b>🔄 同步文件</b>）。</p>
<h4>本地 LLM（Local）</h4>
<p>在<b>模型</b>中选择 <b>Local</b>，就用你自己电脑上运行的模型代替网站。不会打开浏览器，也不需要登录：
Cadence 直接调用模型服务器的 API。任何兼容 OpenAI API 的服务器都可以：llama.cpp 的
<code>llama-server</code>、Ollama、LM Studio、vLLM。</p>
<ol>
<li><b>先启动模型服务器</b>并保持运行。使用 llama.cpp 聊天界面（<code>python3 gui.py</code>，打开
<code>http://127.0.0.1:7861</code>）：设置模型、上下文大小和内存，点击 <b>▶ Start Server</b>，等待
“🟢 Server ready”。上下文尽量大（放得下的话 65536 或更多）：智能体提示词和文件都很长。</li>
<li>在 Cadence 中，<b>模型</b>选 <b>Local</b>，下方会出现两个字段：<b>本地服务器地址</b> - 模型服务器的 API，
llama-server 例如 <code>http://127.0.0.1:8080/v1</code>；<b>模型名称</b> - 留空（使用服务器的第一个模型）。</li>
<li>给这次运行填一个<b>标题</b>，其余照常填写，然后点击<b>运行</b>。</li>
</ol>
<div class="tut-step"><b class="num">例子 - 用本地模型完成 tiny_llm 运行。</b>
在 llama 界面中：模型路径留空（使用 <code>~/models</code> 中第一个 <code>*UD-Q3_K_XL*.gguf</code>），上下文大小
<code>65536</code>，GPU 内存上限 <code>max</code>，CPU 内存上限 <code>max</code>，llama-server 端口 <code>8080</code>
→ <b>▶ Start Server</b>。然后在 Cadence 中：
<pre>模型          Local
本地服务器地址  http://127.0.0.1:8080/v1
模型名称       （留空）
任务          做一个 Python 项目，演示如何搭建并训练一个小型 LLM 模型。
输入根文件夹    ~/projects/tiny_llm_local
标题          tiny_llm_local
重试次数       6</pre>
点击<b>运行</b>。实时日志开头是
<pre>[Local] Using Qwen3.6-35B-A3B-UD-Q3_K_XL.gguf at http://127.0.0.1:8080/v1.
[Local] Prompt length: 9,214 (1 messages).</pre>
之后和其他运行一样。对话保存在 <code>log/local_chats/&lt;id&gt;.json</code>；用标题 <code>tiny_llm_local</code>
再运行即可继续。用完后在 llama 界面点击 <b>■ Stop Server</b>。</div>
<p><b>两个端口，两个程序：</b><code>7861</code> 是 llama 聊天界面的网页（给你在浏览器中用）；<code>8080</code> 是
<code>llama-server</code>，真正运行模型的程序（给其他程序用）。Cadence 要直接和模型通信，所以地址用 8080 加
<code>/v1</code>。如果在 llama 界面中改了 “llama-server port”，地址里的端口也要一起改。</p>
<table>
<tr><td>本地服务器地址</td><td>留空 = 环境变量 <code>LOCAL_LLM_URL</code>，否则
<code>http://localhost:11434/v1</code>（Ollama）。LM Studio：<code>http://localhost:1234/v1</code>。</td></tr>
<tr><td>模型名称</td><td>只有服务器有多个模型时才需要。留空 = <code>LOCAL_LLM_MODEL</code>，否则使用服务器的第一个模型。
模型名列在 <code>&lt;地址&gt;/models</code>。</td></tr>
</table>
<p class="tut-note">每个对话保存在 <code>log/local_chats/</code> 中，所以同一标题会恢复它，＋ 添加任务的任务链也能用（不需要登录）。
服务器只有一个槽位：运行进行时不要在 llama 界面中聊天。服务器重启后，恢复的对话需要完整重新读一遍，对话很长时会花一些时间。
登录 LLM、无头模式和暂停热键对 Local 无效；外部操作会在启动应用的终端中询问。</p>

<h3>3. 一次运行保存了什么：meta.json、文件历史和 ⏪ 恢复</h3>
<p>每个对话标题有一个文件夹 <code>log/&lt;对话标题&gt;/</code>，由它的所有运行共享：<code>meta.json</code>
（它们共享的内容：标题、模型、所有对话地址和恢复标记）和 <code>history.jsonl</code>（所有运行的每条消息和回答，每行一条；
每次运行开始处有一行标记）。其中每次运行有自己的文件夹 <code>&lt;开始时间&gt;_&lt;任务&gt;/</code>：
<code>session_meta.json</code>（这次运行是什么、结果如何，见下文）和 <code>file_history/</code>（LLM 修改过的每个文件的每个版本，
按轮次保存）。<b>🤖 会话记录</b>每次运行一行；点击一行会显示该标题的完整对话，并滚动到这次运行开始的地方。标题只能整体删除，
连同它的所有运行。<b>🔍 查看详情</b>以键 / 值表格显示 session_meta.json 和标题的 meta.json。
上面的例子运行结束后，session_meta.json 大致如下：</p>
<pre>{
  "chat_start_time": "20261201_101530",
  "session": "20261201_101530_Make_a_Pyt_and_more",
  "round_idx": 7,
  "exchanges": 7,
  "url": "https://chatgpt.com/c/6754a1f0-...",
  "chat_urls": ["https://chatgpt.com/c/6754a1f0-..."],
  "started_at": "2026-12-01T10:15:31",
  "folder": "/home/me/projects/tiny_llm",
  "target": null,
  "task": "Make a Python project on how to build and train a small LLM model.",
  "pipeline": "multi",
  "status": "success",
  "phase": "check 3: pass",
  "tests": 5,
  "tests_removed": [],
  "attempt": 3,
  "last_check": {"attempt": 3, "ok": true, "result": "everything passing"},
  "finished_at": "2026-12-01T10:24:02",
  "checklist": {"task_1: tokenizer": "done", "task_2: model": "done",
                "task_3: train.py": "done"},
  "checklist_history": [{"round": 1, "exchange": 2, "time": "2026-12-01T10:17:05",
                         "added": {"task_1: tokenizer": "working", "...": "todo"},
                         "removed": [], "changed": {}}, "..."]
}</pre>
<table>
<tr><td>chat_start_time</td><td>会话开始的时间（<code>YYYYMMDD_HHMMSS</code>）；运行文件夹的名称以它开头。</td></tr>
<tr><td>session</td><td>这次运行在 <code>log/&lt;对话标题&gt;/</code> 中的文件夹。标题（<code>[&lt;bot&gt; autobot]: </code>
+ 标题字段，或文件夹名）、会话类（<code>bot</code>：决定这次运行显示在哪个 🤖 会话记录列表中）、所有运行的对话地址和恢复标记都在该文件夹的
<code>meta.json</code> 中。用同一标题运行会恢复这个对话。</td></tr>
<tr><td>exchanges</td><td>这次运行发送的消息数（它在标题的 <code>history.jsonl</code> 中的行数）。</td></tr>
<tr><td>round_idx</td><td>对话目前包含的回复数（<b>Rounds</b> 列）。恢复的对话从停下的地方继续计数。</td></tr>
<tr><td>url</td><td>最后一次交互时对话的地址。</td></tr>
<tr><td>chat_urls</td><td>这次运行用过的所有对话（主要用于Chatgpt对话太长时会换成新对话），最早的在前。删除会话会删除全部这些对话。</td></tr>
<tr><td>started_at / updated_at / finished_at</td><td>运行开始的时间、最近一次写入进度的时间（仅在运行中）和结束的时间。</td></tr>
<tr><td>folder / target / task</td><td>运行所在的文件夹（输出文件夹）、目标文件（<code>null</code> = 没有）和任务文本。</td></tr>
<tr><td>pipeline</td><td>普通运行为 <code>multi</code>（每个文件由其类型对应的智能体处理），Claude 项目文件同步为
<code>sync</code>。</td></tr>
<tr><td>status</td><td>先是 <code>running</code>，然后是 <code>success</code> 或 <code>fail</code>。应用被关闭时留下的
<code>running</code> 显示为<i>已中断</i>。</td></tr>
<tr><td>phase</td><td>运行正在做或最后做的事：<code>starting the chat</code>、<code>sending the task to the LLM</code>、
<code>check 2: running</code>、<code>round 3/6: waiting for the LLM</code>、<code>check 3: pass</code> ……</td></tr>
<tr><td>attempt / last_check</td><td>最后一次检查的编号及其结果：<code>ok</code> 和 <code>result</code>
（<code>everything passing</code>、<code>2 failing check(s)</code>、<code>a test file (or the build) failed</code>）。</td></tr>
<tr><td>last_error / error</td><td>最后一次失败检查的输出（成功后删除），以及失败的运行失败的原因。</td></tr>
<tr><td>tests / tests_removed</td><td>保留的测试数量（LLM 的测试和你的验收测试），以及 LLM 删除的测试：
<code>{"id", "path", "reason"}</code>。</td></tr>
<tr><td>checklist</td><td>LLM 当前的任务清单：<code>{"项": "done" | "working" | "todo"}</code>。只有所有项都 done
运行才算成功。</td></tr>
<tr><td>checklist_history</td><td>清单的每次更新：<code>round</code>（检查的尝试编号）、<code>exchange</code>
（history.jsonl 中的轮次）、<code>time</code>，以及 <code>added</code>、<code>removed</code> 和
<code>changed</code>（<code>[旧, 新]</code>）的内容。</td></tr>
<tr><td>chat_delete</td><td>仅在尝试删除对话后出现：<code>url</code>、<code>deleted</code>、<code>verified</code>、
<code>error</code>、<code>at</code>，以及 <code>chats</code> 中每个对话一条记录。</td></tr>
<tr><td>sync_result ……</td><td>仅项目同步：<code>sync_result</code>（<code>updated</code>、<code>unchanged</code>、
<code>missing</code>、<code>unsupported</code>、<code>upload_failed</code>、<code>skipped</code>、
<code>deleted</code>、<code>delete_failed</code> 的文件）、<code>project_url</code>、<code>dry_run</code>、
<code>del_other_files_in_repo</code>、<code>exclude</code> 和 <code>skip_paths</code>。</td></tr>
</table>
<h4>文件历史和 ⏪ 恢复</h4>
<p><code>file_history/rounds/&lt;NNNN&gt;/</code> 中每个修改过文件的轮次（一次 LLM 回复，或一次恢复）有一个文件夹：
<code>manifest.json</code>（哪些文件、<i>modified</i> / <i>new</i> / <i>deleted</i>、对话轮次）、<code>before/</code> 和
<code>after/</code>（每个被修改文件在该轮之前和之后的完整内容）。文件一写入，修改就记录到这里，所以日志总是与你的文件夹一致。
<code>file_history/index.json</code> 列出每个文件的每个版本，以及哪些版本已发送给对话。</p>
<p>在 <b>🤖 会话记录</b>中，点击一行的 <b>⏪ 恢复</b>单元格会打开该会话的轮次。点击一轮：与该轮结束时不同的每个脚本或文本文件
都会以与现在文件的对比显示（红色的行会被删除，绿色的行会被恢复），之后删除或新建的文件也包括在内；数据文件和图片（.csv、.png ……）
从不比较。<b>⏪ 恢复这些文件</b>会先确认，再把它们写回；恢复本身也是新的一轮，所以可以撤销。在终端中：
<code>python -m local.file_history log/&lt;对话标题&gt;/&lt;运行文件夹&gt; rounds</code> 和 <code>restore-round &lt;id&gt;</code>。</p>
<p><b>恢复对话</b>（同一标题）时：你之后自己修改过的文件会先以 diff 形式连同文件夹层级发送给 LLM；它回复
<code>### This is a modified offline diff acknowledgement</code>，然后继续。你新增或删除的文件不会发送：层级中能看到它们。
没有修改时，LLM 会被告知继续它的任务。</p>

<h3>4. 小提示</h3>
<ul>
<li>告诉 LLM 用什么、不用什么（"只用 numpy"、"不联网"）、结果要多大、如何测试 - 它会严格按任务执行。</li>
<li>可以分开做的长任务：用<b>＋ 添加任务</b>给每部分一个输入框，每部分检查通过后才开始下一部分。链中断时，删除已完成的
输入框（把未完成的移到<b>任务</b>中），再用同一标题运行。</li>
<li>如果回复只描述了修改，运行以 "created or changed no files" 停止，说明 LLM 使用了它自己的工具（代码执行、Canvas、
文件下载）：在网站上关闭这些功能，再用同一标题运行。</li>
<li>关闭机器人的浏览器窗口会立即停止它的运行。</li>
<li>▾ / ▸ 可折叠文件夹字段、输入组、提示词和每个实时日志。</li>
<li>所有日志都在 Cadence 文件夹的 <code>log/</code> 中。</li>
<li>移动或复制了 Cadence 文件夹？在新位置再运行一次 <code>setup.sh</code> /
<code>setup.ps1</code>：快捷方式会指向新位置，仍指向旧文件夹的 <code>.venv</code> 会被重建。</li>
</ul>
""",
}


def tutorial_html(lang: str = "en", font_size=None, font_style=None) -> str:
    """
    Inputs: lang (str) - "en" or "zh" (anything else = English); font_size (int | None) -
    body text size in px (None = the default; kept within appearance.FONT_SIZES); font_style
    (str | None) - a style key of gui/appearance.py (None / unknown = its default).
    Output: str - the whole Tutorial page as HTML, text only, with its <style> (the font
    size and family applied to the whole page).
    """
    lang = lang if lang in TEXT else "en"
    size, style = clean_font(font_size, font_style)
    family = font_family_css(style) or "inherit"      # "theme": the page's own font
    css = (TUTORIAL_CSS.replace("{size}", str(size))
           .replace("{family}", html.escape(family, quote=False)))
    return f'<style>{css}</style><div id="tutorial">{TEXT[lang]}</div>'
