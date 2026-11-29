"""
gui/tutorial.py - the "📖 Tutorial" page of Agent Console (gui/gui.py).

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
<p>Agent Console runs an LLM coding agent in a real browser window. You describe a task;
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

<div class="tut-step"><b class="num">Step 3 - Choose the input root folder.</b> Type a
folder, e.g. <code>~/projects/tiny_llm</code>, or press 📂 to pick one. A folder that does
not exist yet is created empty - the LLM then creates every file itself. For an existing
project, pick its folder instead: its file tree is sent with the task.</div>

<div class="tut-step"><b class="num">Step 4 - Include / Ignore (optional).</b> Leave
<b>Include</b> empty (the LLM may see every file). <b>Ignore</b> is filled in for you
(<code>.git</code>, <code>__pycache__</code>, <code>.venv</code> ...); keep it. To add a
pattern, type it and press Enter; × removes a chip, ↺ restores the defaults.</div>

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
off, <b>Max rounds</b> 5, <b>Retries</b> 6.</div>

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
<code>python -m local.file_history log/&lt;run folder&gt; list</code> and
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
lists every saved conversation and project sync of that LLM: title, start time, rounds,
type and status. Click a title to read the chat; click its ☐ cell (or ☑ Select all) and
🗑 Delete selected to delete the chat on the site and its local log.</td></tr>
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
<tr><td>LLM</td><td>Which site does the work. With Claude a <b>Normal / Project</b> switch
appears (see below).</td></tr>
<tr><td>Task</td><td>What to create or change. Enter starts a new line.</td></tr>
<tr><td>Input root folder</td><td>The project (required). Include / Ignore are matched
inside it. The agent for each file is picked from its type, so a project may mix
languages and documents.</td></tr>
<tr><td>↳ Include</td><td>Blue chips: the only files the LLM sees (empty = all). Every
file is still built and tested.</td></tr>
<tr><td>↳ Ignore</td><td>Red chips: files and folders the run never copies, shows, sends or
touches. Filled in from the languages found in the root.</td></tr>
<tr><td>Output folder</td><td>Empty = edit the root in place; else the root is copied there
first (never overwriting) and only the copy is changed.</td></tr>
<tr><td>Title</td><td>The chat's name; the same title later resumes the same chat.</td></tr>
<tr><td>Agent prompt</td><td>The reply format the LLM gets at the start of a chat.</td></tr>
<tr><td>Login to LLM</td><td>Use the LLM's saved Chrome profile (locked on for Claude and
DeepSeek).</td></tr>
<tr><td>Headless</td><td>No visible browser window - only once you are signed in.</td></tr>
<tr><td>Delete chat when finished</td><td>Removes the chat on the site afterwards (the
local log stays).</td></tr>
<tr><td>Run in Docker</td><td>Builds, programs and tests run in a container made from the
project's <code>docker/</code> folder. Needs a working <code>docker</code>.</td></tr>
<tr><td>Max rounds / Retries</td><td>Working rounds per run / retries of a failing browser
action.</td></tr>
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

<h3>3. Tips</h3>
<ul>
<li>Tell the LLM what to use and what not to ("numpy only", "no network"), how big the
result should be and how it is tested - it follows the task literally.</li>
<li>If a reply only describes changes and the run stops with "created or changed no
files", the LLM used its own tools (code execution, Canvas, file downloads): turn those
off on the site and run again with the same title.</li>
<li>Closing the bot's browser window stops its run at once.</li>
<li>▾ / ▸ fold the folder fields, the input group, the prompt and each live log away.</li>
<li>All logs are in <code>log/</code> inside the Agent Console folder.</li>
<li>Moved or copied the Agent Console folder? Run <code>setup.sh</code> /
<code>setup.ps1</code> again in the new place: it points the shortcuts there and rebuilds
<code>.venv</code>, whose scripts still name the old folder.</li>
</ul>
""",
    "zh": """
<h2>📖 教程</h2>
<p>智能体控制台在真实的浏览器窗口中运行 LLM 编程智能体。你描述一个任务；它把任务和项目的文件树发送给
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

<div class="tut-step"><b class="num">第 3 步 - 选择输入根文件夹。</b>输入一个文件夹，例如
<code>~/projects/tiny_llm</code>，或点 📂 选择。不存在的文件夹会新建为空文件夹 - 然后由 LLM 自己创建所有文件。
如果是已有项目，就选它的文件夹：它的文件树会随任务一起发送。</div>

<div class="tut-step"><b class="num">第 4 步 - 包含 / 忽略（可选）。</b><b>包含</b>留空（LLM 可以看到所有文件）。
<b>忽略</b>已自动填好（<code>.git</code>、<code>__pycache__</code>、<code>.venv</code> ……），保持不变即可。
要添加模式，输入后按 Enter；× 删除标签，↺ 恢复默认。</div>

<div class="tut-step"><b class="num">第 5 步 - 输出文件夹和标题。</b><b>输出文件夹</b>留空：文件直接写入根文件夹。
（填了输出文件夹时，会先把根文件夹复制过去，只修改副本。）在<b>标题</b>中输入 <code>tiny_llm</code>：
对话按这个名称保存，以后用同一标题再运行就会接着同一个对话。</div>

<div class="tut-step"><b class="num">第 6 步 - 智能体提示词。</b>保持不变。它是对话开始时发送一次的回复格式；
改动过的话，<b>恢复默认提示词</b>可以还原。</div>

<div class="tut-step"><b class="num">第 7 步 - 选项。</b>本例中：<b>登录 LLM</b> 打开，<b>无头模式</b>关闭
（你要看到浏览器），<b>完成后删除对话</b>关闭（之后还能在 chatgpt.com 上查看对话），<b>在 Docker 中运行</b>关闭，
<b>最大轮数</b> 5，<b>重试次数</b> 6。</div>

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
每个被修改文件的每个版本都会保留：<code>python -m local.file_history log/&lt;运行文件夹&gt; list</code> 和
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
<tr><td>🤖 AI 记录</td><td>每个模型一个按钮（ChatGPT、Claude、Gemini、DeepSeek）。列出该模型保存的所有对话和项目同步：
标题、开始时间、轮数、类型和状态。点击标题查看对话；勾选 ☐ 单元格（或 ☑ 全选）后点 🗑 删除所选，
可删除网站上的对话及其本地日志。</td></tr>
<tr><td>📜 查看日志</td><td>从本界面启动的每次运行，最新在前：开始时间、模型、任务、结果和用时。点击一行查看完整的控制台输出；
🗑 删除此日志可删除它（运行中不可删除）。</td></tr>
<tr><td>📖 教程</td><td>本页面（字体：⚙️ 设置）。</td></tr>
<tr><td>⏻ 退出</td><td>停止所有运行，关闭机器人的 Chrome 窗口并退出应用（会先确认）。</td></tr>
</table>
<h4>新建运行表单，逐项说明</h4>
<table>
<tr><td>💾 保存预设</td><td>把整个表单以一个名称和一个分组保存（默认 <code>misc</code>）。</td></tr>
<tr><td>📂 加载预设</td><td>按分组列出预设（点击分组展开）；选择一个即填入表单。🗑 删除可删除预设。</td></tr>
<tr><td>模型</td><td>由哪个网站完成工作。选择 Claude 时会出现<b>普通 / 项目</b>切换（见下文）。</td></tr>
<tr><td>任务</td><td>要创建或修改什么。按 Enter 换行。</td></tr>
<tr><td>输入根文件夹</td><td>项目本身（必填）。包含 / 忽略在其中匹配。每个文件的智能体按文件类型选择，
所以一个项目可以混合多种语言和文档。</td></tr>
<tr><td>↳ 包含</td><td>蓝色标签：LLM 只看到这些文件（留空 = 全部）。所有文件仍会被构建和测试。</td></tr>
<tr><td>↳ 忽略</td><td>红色标签：运行从不复制、显示、发送或改动的文件和文件夹。按根文件夹中发现的语言自动填写。</td></tr>
<tr><td>输出文件夹</td><td>留空 = 原地修改根文件夹；否则先把根文件夹复制过去（不覆盖），只修改副本。</td></tr>
<tr><td>标题</td><td>对话的名称；以后用同一标题会恢复同一个对话。</td></tr>
<tr><td>智能体提示词</td><td>对话开始时发给 LLM 的回复格式。</td></tr>
<tr><td>登录 LLM</td><td>使用该模型保存的 Chrome 配置（Claude 和 DeepSeek 强制开启）。</td></tr>
<tr><td>无头模式</td><td>不显示浏览器窗口 - 仅在已经登录后使用。</td></tr>
<tr><td>完成后删除对话</td><td>结束后删除网站上的对话（本地日志保留）。</td></tr>
<tr><td>在 Docker 中运行</td><td>构建、程序和测试都在由项目 <code>docker/</code> 文件夹构建的容器中运行。
需要可用的 <code>docker</code>。</td></tr>
<tr><td>最大轮数 / 重试次数</td><td>每次运行的工作轮数 / 浏览器操作失败时的重试次数。</td></tr>
<tr><td>运行 / 停止</td><td>运行会在后台启动一次运行（可以同时运行多个：每个需要自己的输出文件夹和标题）。
停止会停止所有运行；每个实时日志也有自己的停止按钮。再按一次停止会强制停止。</td></tr>
</table>
<h4>Claude 项目模式</h4>
<p>选择 <b>Claude</b> 和<b>项目</b>后，标题变为 claude.ai 的<b>项目名称</b>（存在则打开，否则新建）。
先上传<b>同步到项目的文件</b>（每行一个模式，例如 <code>src/</code>、<code>*.md</code>、<code>!tests/</code>），
然后在项目内新建对话。任务留空则只同步文件（按钮变为 <b>🔄 同步文件</b>）。</p>

<h3>3. 小提示</h3>
<ul>
<li>告诉 LLM 用什么、不用什么（"只用 numpy"、"不联网"）、结果要多大、如何测试 - 它会严格按任务执行。</li>
<li>如果回复只描述了修改，运行以 "created or changed no files" 停止，说明 LLM 使用了它自己的工具（代码执行、Canvas、
文件下载）：在网站上关闭这些功能，再用同一标题运行。</li>
<li>关闭机器人的浏览器窗口会立即停止它的运行。</li>
<li>▾ / ▸ 可折叠文件夹字段、输入组、提示词和每个实时日志。</li>
<li>所有日志都在智能体控制台文件夹的 <code>log/</code> 中。</li>
<li>移动或复制了智能体控制台文件夹？在新位置再运行一次 <code>setup.sh</code> /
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
