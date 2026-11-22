"""
gui/tutorial.py - the "📖 Tutorial" page of Agent Console (gui/gui.py).

tutorial_html(lang) returns the whole page as HTML: short how-to sections in English or
Chinese, with inline SVG diagrams (the screen layout, the steps of a first run, the run
loop and the preset groups). The diagrams follow the Gradio theme through its CSS
variables, so they read well in light and dark mode.
"""
import html

# Styles of the page and its diagrams (scoped to #tutorial).
TUTORIAL_CSS = """
#tutorial { max-width: 980px; line-height: 1.55; }
#tutorial h2 { margin: 4px 0 6px; }
#tutorial h3 { margin: 22px 0 6px; padding-top: 10px;
  border-top: 1px solid var(--border-color-primary); }
#tutorial p, #tutorial li { font-size: 14px; }
#tutorial code { padding: 1px 5px; border-radius: 4px;
  background: var(--background-fill-secondary); }
#tutorial table { border-collapse: collapse; width: 100%; font-size: 14px; }
#tutorial td { padding: 6px 10px; border-bottom: 1px solid var(--border-color-primary);
  vertical-align: top; }
#tutorial td:first-child { white-space: nowrap; font-weight: 600; width: 1%; }
#tutorial .tut-fig { margin: 8px 0 4px; padding: 10px; border-radius: 12px;
  background: var(--background-fill-secondary); }
#tutorial .tut-fig svg { width: 100%; height: auto; display: block; }
#tutorial .tut-cap { font-size: 12px; opacity: .75; margin: 2px 0 0; text-align: center; }
#tutorial svg text { font: 13px system-ui, sans-serif; fill: var(--body-text-color); }
#tutorial svg .zone { fill: none; stroke: var(--border-color-primary); stroke-dasharray: 5 4; }
#tutorial svg .box { fill: var(--background-fill-primary); stroke: var(--border-color-primary); }
#tutorial svg .main { fill: #2563eb; }
#tutorial svg .claude { fill: #c96442; }
#tutorial svg .warn { fill: #dc2626; }
#tutorial svg .ok { fill: #16a34a; }
#tutorial svg .main-t, #tutorial svg .claude-t, #tutorial svg .warn-t, #tutorial svg .ok-t {
  fill: #fff; font-weight: 600; }
#tutorial svg .small { font-size: 11px; opacity: .8; }
#tutorial svg .arrow { stroke: var(--body-text-color); stroke-width: 1.6; fill: none;
  opacity: .7; }
#tutorial svg .arrow-head { fill: var(--body-text-color); opacity: .7; }
"""

# Diagram labels, per language.
LABELS = {
    "en": {
        "lang": "🌐 Language", "app": "Agent Console", "new": "＋ New run",
        "records": ["🤖 AI records ▾", "ChatGPT · Claude", "Gemini · DeepSeek"],
        "logs": "📜 Show log", "tut": "📖 Tutorial", "quit": "⏻ Quit",
        "presets": "💾 Save preset · 📂 Load preset (groups)",
        "llm": "LLM: ChatGPT / Claude / Gemini / DeepSeek  (+ Claude Normal / Project)",
        "task": "Task - what to create or change",
        "inputs": ["📁 Input root folder (required)", "↳ Include (blue chips) · Ignore (red chips)"],
        "output": "Output folder · Title · Agent prompt",
        "opts": "Login · Headless · Delete chat · Docker · Max rounds · Retries",
        "run": "▶ Run   ■ Stop   + live Log",
        "left": "left bar", "centre": "centre page",
        "steps": [["1", "Pick the LLM"], ["2", "Write the task"], ["3", "Root folder"],
                  ["4", "Include / Ignore", "(optional)"], ["5", "▶ Run"],
                  ["6", "Watch the log", "→ results"]],
        "loop_a": ["Agent Console sends", "task + file tree"],
        "loop_b": ["LLM in its browser", "answers with code windows"],
        "loop_c": ["Files written", "(every version kept)"],
        "loop_d": ["Build + tests", "(Docker optional)"],
        "loop_e": ["Results sent back", "to the LLM"],
        "loop_f": ["Done: task finished,", "checklist done or max rounds"],
        "next": "↺ next round", "finished": "finished",
        "save_name": "💾 Preset name: my_project", "save_group": "Group: misc ▾  (pick or type)",
        "load": "📂 Load preset", "misc": "📁 misc (5)  ▾", "test": "📁 test (11)  ▸",
        "work": "📁 work (2)  ▸", "item1": "○ coding", "item2": "○ network",
        "cap_layout": "Where everything is", "cap_steps": "A first run, step by step",
        "cap_loop": "What one run does, round after round",
        "cap_presets": "Saving into a group, and the groups in the Load window",
    },
    "zh": {
        "lang": "🌐 语言", "app": "智能体控制台", "new": "＋ 新建运行",
        "records": ["🤖 AI 记录 ▾", "ChatGPT · Claude", "Gemini · DeepSeek"],
        "logs": "📜 查看日志", "tut": "📖 教程", "quit": "⏻ 退出",
        "presets": "💾 保存预设 · 📂 加载预设（分组）",
        "llm": "模型：ChatGPT / Claude / Gemini / DeepSeek（+ Claude 普通 / 项目）",
        "task": "任务 - 要创建或修改什么",
        "inputs": ["📁 输入根文件夹（必填）", "↳ 包含（蓝色标签）· 忽略（红色标签）"],
        "output": "输出文件夹 · 标题 · 智能体提示词",
        "opts": "登录 · 无头 · 删除对话 · Docker · 最大轮数 · 重试",
        "run": "▶ 运行   ■ 停止   + 实时日志",
        "left": "左侧栏", "centre": "中间页面",
        "steps": [["1", "选择模型"], ["2", "填写任务"], ["3", "根文件夹"],
                  ["4", "包含 / 忽略", "（可选）"], ["5", "▶ 运行"],
                  ["6", "查看日志", "→ 结果"]],
        "loop_a": ["智能体控制台发送", "任务 + 文件树"],
        "loop_b": ["浏览器中的 LLM", "用代码窗口回复"],
        "loop_c": ["写入文件", "（保留每个版本）"],
        "loop_d": ["构建 + 测试", "（可选 Docker）"],
        "loop_e": ["把结果", "发回给 LLM"],
        "loop_f": ["完成：任务结束、", "清单完成或达到最大轮数"],
        "next": "↺ 下一轮", "finished": "完成",
        "save_name": "💾 预设名称：my_project", "save_group": "分组：misc ▾（选择或输入）",
        "load": "📂 加载预设", "misc": "📁 misc (5)  ▾", "test": "📁 test (11)  ▸",
        "work": "📁 work (2)  ▸", "item1": "○ coding", "item2": "○ network",
        "cap_layout": "各部分的位置", "cap_steps": "第一次运行的步骤",
        "cap_loop": "一次运行如何一轮接一轮地进行",
        "cap_presets": "保存到分组，以及加载窗口中的分组",
    },
}

# The page text around the diagrams, per language. {layout}, {steps}, {loop} and
# {presets} are replaced by the diagrams.
TEXT = {
    "en": """
<h2>📖 Tutorial</h2>
<p>Agent Console runs an LLM coding agent in a real browser window. You describe a task;
it sends the task and your project's file tree to ChatGPT, Claude, Gemini or DeepSeek,
writes the code the LLM answers with into your folder, builds and tests it, and sends the
results back - round after round, until the task is done.</p>

<h3>1. The screen</h3>
{layout}
<ul>
<li><b>＋ New run</b> - the run form; start here.</li>
<li><b>🤖 AI records</b> - every saved conversation per LLM: click a title to read it,
click its ☐ cell (or ☑ Select all) to delete chats.</li>
<li><b>📜 Show log</b> - the console output of every run started from this GUI.</li>
<li><b>📖 Tutorial</b> - this page.</li>
<li><b>⏻ Quit</b> - stops a running job, closes the bots' Chrome windows and the app.</li>
<li>Top right: the interface language (English / 中文), remembered for next time.</li>
</ul>

<h3>2. Your first run</h3>
{steps}
<ol>
<li>Pick the <b>LLM</b>. Claude and DeepSeek always use your saved login: the first time,
a browser window opens and the run waits until you have signed in there.</li>
<li>Describe the <b>Task</b>: what to create or change, as precisely as you can.</li>
<li>Choose the <b>Input root folder</b> (📂 opens a folder picker). A folder that does not
exist yet is created empty. The agent (Python, C++, C#, Java, JS, web, Go, Lean, LaTeX,
Markdown ...) is picked from the file types in it.</li>
<li>Optional: an <b>Output folder</b> (empty = edit the root in place; otherwise the root
is copied there first), <b>Include</b> chips (the only files the LLM sees) and
<b>Ignore</b> chips (files the run never touches; filled in from the languages found).
Type a pattern and press Enter; × removes a chip.</li>
<li>Press <b>Run</b> and watch the <b>Log</b>. <b>Stop</b> cancels the run; press it a
second time to force it.</li>
</ol>

<h3>3. What happens during a run</h3>
{loop}
<p>Each round is one question and one answer. The run ends when the LLM reports the task
finished, every item of its checklist is done and the tests pass - or after
<b>Max rounds</b>. Every version of every changed file is kept in the run's file history:
<code>python -m local.file_history log/&lt;time&gt; list</code> and
<code>restore &lt;file&gt; &lt;version&gt;</code>. Closing the bot's browser window stops
the run at once.</p>

<h3>4. Options</h3>
<table>
<tr><td>Login to LLM</td><td>Use the LLM's saved Chrome profile (locked on for Claude and
DeepSeek).</td></tr>
<tr><td>Headless</td><td>No visible browser window - only once you are signed in.</td></tr>
<tr><td>Delete chat when finished</td><td>Removes the conversation on the LLM's site
afterwards (the local log stays).</td></tr>
<tr><td>Run in Docker</td><td>Builds, programs and tests run in a container made from the
project's <code>docker/</code> folder. Needs a working <code>docker</code>.</td></tr>
<tr><td>Max rounds / Retries</td><td>Rounds per run / retries of a failing browser
action.</td></tr>
<tr><td>Agent prompt</td><td>The protocol sent at the start of the chat; <b>Reset prompt
to preset</b> restores it.</td></tr>
</table>

<h3>5. Presets and groups</h3>
{presets}
<p><b>💾 Save preset</b> stores the whole form under a name and a <b>group</b> (default
<code>misc</code>; pick an existing group or type a new one). <b>📂 Load preset</b> shows
the groups as folders: click a group to open or close it, pick a preset to fill in the
form. The test presets (<code>test_*</code>, re-added with
<code>bash setup.sh --reset-presets</code>) are in the <code>test</code> group. Saving a
preset again under another group moves it there; 🗑 Delete removes presets of any
group.</p>

<h3>6. Claude project mode</h3>
<p>With <b>Claude</b> selected, the <b>Normal / Project</b> switch appears. In project
mode the Title field becomes the claude.ai <b>Project name</b> (opened, or created when
it does not exist), the <b>Files to sync</b> are uploaded first (new or changed files
only), then a new chat starts inside the project. Leave the task empty to only sync the
files (the button becomes <b>🔄 Sync files</b>).</p>

<h3>7. Tips</h3>
<ul>
<li>▾ / ▸ fold the folder fields, the input group and the prompt away.</li>
<li>All logs live in <code>log/</code> inside the project folder.</li>
<li>Moved the project folder? Run <code>bash setup.sh</code> again to fix the shortcut.</li>
</ul>
""",
    "zh": """
<h2>📖 教程</h2>
<p>智能体控制台在真实的浏览器窗口中运行 LLM 编程智能体。你描述一个任务；它把任务和项目的文件树发送给
ChatGPT、Claude、Gemini 或 DeepSeek，把 LLM 回复的代码写入你的文件夹，构建并测试，再把结果发回去 -
一轮接一轮，直到任务完成。</p>

<h3>1. 界面</h3>
{layout}
<ul>
<li><b>＋ 新建运行</b> - 运行表单，从这里开始。</li>
<li><b>🤖 AI 记录</b> - 每个模型保存的所有对话：点击标题查看，点击 ☐ 单元格（或 ☑ 全选）删除对话。</li>
<li><b>📜 查看日志</b> - 从本界面启动的每次运行的控制台输出。</li>
<li><b>📖 教程</b> - 本页面。</li>
<li><b>⏻ 退出</b> - 停止正在进行的运行，关闭机器人的 Chrome 窗口并退出应用。</li>
<li>右上角：界面语言（English / 中文），下次启动仍会记住。</li>
</ul>

<h3>2. 第一次运行</h3>
{steps}
<ol>
<li>选择<b>模型</b>。Claude 和 DeepSeek 总是使用保存的登录：第一次会打开一个浏览器窗口，运行会等你在其中登录。</li>
<li>填写<b>任务</b>：要创建或修改什么，越具体越好。</li>
<li>选择<b>输入根文件夹</b>（📂 打开文件夹选择器）。不存在的文件夹会新建为空文件夹。智能体（Python、C++、C#、
Java、JS、网页、Go、Lean、LaTeX、Markdown ……）根据其中的文件类型选择。</li>
<li>可选：<b>输出文件夹</b>（留空 = 原地修改根文件夹；否则先把根文件夹复制过去）、<b>包含</b>标签（LLM 只看到这些文件）
和<b>忽略</b>标签（运行完全不处理的文件；按发现的语言自动填写）。输入模式后按 Enter，× 删除标签。</li>
<li>点击<b>运行</b>并查看<b>日志</b>。<b>停止</b>取消运行；再按一次强制停止。</li>
</ol>

<h3>3. 运行过程</h3>
{loop}
<p>每一轮是一次提问和一次回答。当 LLM 报告任务完成、清单中每一项都完成且测试通过时 - 或达到<b>最大轮数</b>时 -
运行结束。每个被修改文件的每个版本都保存在本次运行的文件历史中：
<code>python -m local.file_history log/&lt;time&gt; list</code> 和
<code>restore &lt;file&gt; &lt;version&gt;</code>。关闭机器人的浏览器窗口会立即停止运行。</p>

<h3>4. 选项</h3>
<table>
<tr><td>登录 LLM</td><td>使用该模型保存的 Chrome 配置（Claude 和 DeepSeek 强制开启）。</td></tr>
<tr><td>无头模式</td><td>不显示浏览器窗口 - 仅在已经登录后使用。</td></tr>
<tr><td>完成后删除对话</td><td>结束后删除模型网站上的对话（本地日志保留）。</td></tr>
<tr><td>在 Docker 中运行</td><td>构建、程序和测试都在由项目 <code>docker/</code> 文件夹构建的容器中运行。
需要可用的 <code>docker</code>。</td></tr>
<tr><td>最大轮数 / 重试次数</td><td>每次运行的轮数 / 浏览器操作失败时的重试次数。</td></tr>
<tr><td>智能体提示词</td><td>对话开始时发送的协议；<b>恢复默认提示词</b>可还原。</td></tr>
</table>

<h3>5. 预设和分组</h3>
{presets}
<p><b>💾 保存预设</b>把整个表单以一个名称和一个<b>分组</b>保存（默认 <code>misc</code>；可选择已有分组或输入新分组）。
<b>📂 加载预设</b>把分组显示为文件夹：点击分组展开或收起，选择一个预设填入表单。测试预设（<code>test_*</code>，
可用 <code>bash setup.sh --reset-presets</code> 重新添加）在 <code>test</code> 分组中。用另一个分组再次保存同名预设会把它移过去；
🗑 删除可删除任何分组的预设。</p>

<h3>6. Claude 项目模式</h3>
<p>选择 <b>Claude</b> 后会出现<b>普通 / 项目</b>切换。项目模式下标题栏变为 claude.ai 的<b>项目名称</b>（存在则打开，
否则新建），先上传<b>同步到项目的文件</b>（只传新增或修改过的文件），然后在项目内新建对话。任务留空则只同步文件
（按钮变为 <b>🔄 同步文件</b>）。</p>

<h3>7. 小提示</h3>
<ul>
<li>▾ / ▸ 可折叠文件夹字段、输入组和提示词。</li>
<li>所有日志都在项目文件夹的 <code>log/</code> 中。</li>
<li>移动了项目文件夹？再次运行 <code>bash setup.sh</code> 修复快捷方式。</li>
</ul>
""",
}

ARROW_DEFS = ('<defs><marker id="tut-arrow" viewBox="0 0 10 10" refX="9" refY="5" '
              'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
              '<path d="M0,0 L10,5 L0,10 z" class="arrow-head"/></marker></defs>')


def _text(x: float, y: float, s: str, cls: str = "", anchor: str = "start") -> str:
    """
    Inputs: x, y (float) - position; s (str) - the text; cls (str) - CSS class;
    anchor (str) - "start", "middle" or "end".
    Output: str - one SVG <text> element (text escaped).
    """
    return (f'<text x="{x}" y="{y}" class="{cls}" text-anchor="{anchor}" '
            f'dominant-baseline="central">{html.escape(s)}</text>')


def _box(x: float, y: float, w: float, h: float, lines, kind: str = "box") -> str:
    """
    Inputs: x, y, w, h (float) - the rectangle; lines (str | list[str]) - text, centred,
    one entry per line; kind (str) - "box" (neutral), "main", "claude", "warn" or "ok".
    Output: str - SVG of a rounded box with its text.
    """
    lines = [lines] if isinstance(lines, str) else list(lines)
    cls = "" if kind == "box" else f"{kind}-t"
    top = y + h / 2 - (len(lines) - 1) * 8
    texts = "".join(_text(x + w / 2, top + i * 16, s, cls, "middle")
                    for i, s in enumerate(lines))
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" class="{kind}"/>{texts}'


def _arrow(x1: float, y1: float, x2: float, y2: float) -> str:
    """
    Inputs: x1, y1, x2, y2 (float) - start and end of the arrow.
    Output: str - an SVG line with an arrow head at the end.
    """
    return (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" class="arrow" '
            f'marker-end="url(#tut-arrow)"/>')


def _figure(view_w: int, view_h: int, body: str, caption: str) -> str:
    """
    Inputs: view_w, view_h (int) - SVG viewBox size; body (str) - SVG elements;
    caption (str) - text under the figure.
    Output: str - the figure as HTML (the SVG scales to the page width).
    """
    return (f'<div class="tut-fig"><svg viewBox="0 0 {view_w} {view_h}" role="img" '
            f'aria-label="{html.escape(caption)}">{ARROW_DEFS}{body}</svg>'
            f'<p class="tut-cap">{html.escape(caption)}</p></div>')


def layout_svg(L: dict) -> str:
    """
    Inputs: L (dict) - LABELS of one language.
    Output: str - figure of the GUI: top bar, left bar buttons, the New run form.
    """
    b = [_box(10, 10, 740, 34, ""), _text(24, 27, L["app"]),
         _box(600, 14, 140, 26, L["lang"], "main"),
         '<rect x="10" y="54" width="170" height="266" rx="10" class="zone"/>',
         '<rect x="190" y="54" width="560" height="266" rx="10" class="zone"/>',
         _box(20, 64, 150, 30, L["new"], "main"),
         _box(20, 102, 150, 72, L["records"]),
         _box(20, 182, 150, 30, L["logs"]),
         _box(20, 220, 150, 30, L["tut"], "ok"),
         _box(20, 258, 150, 30, L["quit"], "warn"),
         _text(95, 304, L["left"], "small", "middle"),
         _box(200, 64, 540, 28, L["presets"]),
         _box(200, 98, 540, 28, L["llm"]),
         _box(200, 132, 540, 30, L["task"]),
         _box(200, 168, 540, 40, L["inputs"]),
         _box(200, 214, 540, 28, L["output"]),
         _box(200, 248, 540, 28, L["opts"]),
         _box(200, 282, 400, 30, L["run"], "main"),
         _text(675, 297, L["centre"], "small", "middle")]
    return _figure(760, 330, "".join(b), L["cap_layout"])


def steps_svg(L: dict) -> str:
    """
    Inputs: L (dict) - LABELS of one language.
    Output: str - figure of the six steps of a first run, left to right.
    """
    parts = []
    for i, step in enumerate(L["steps"]):
        x = 10 + i * 126
        kind = "main" if i == 4 else "box"
        parts.append(_box(x, 22, 110, 62, [f"{step[0]}. {step[1]}", *step[2:]], kind))
        if i < len(L["steps"]) - 1:
            parts.append(_arrow(x + 112, 53, x + 124, 53))
    return _figure(760, 106, "".join(parts), L["cap_steps"])


def loop_svg(L: dict) -> str:
    """
    Inputs: L (dict) - LABELS of one language.
    Output: str - figure of one run: send, answer, write, build/test, report back,
    repeated until done.
    """
    b = [_box(20, 20, 200, 54, L["loop_a"], "main"),
         _box(280, 20, 200, 54, L["loop_b"], "claude"),
         _box(540, 20, 200, 54, L["loop_c"]),
         _box(540, 150, 200, 54, L["loop_d"]),
         _box(280, 150, 200, 54, L["loop_e"]),
         _box(20, 150, 200, 54, L["loop_f"], "ok"),
         _arrow(222, 47, 278, 47), _arrow(482, 47, 538, 47),
         _arrow(640, 76, 640, 148), _arrow(538, 177, 482, 177),
         _arrow(380, 148, 380, 76), _text(390, 112, L["next"], "small"),
         _arrow(278, 177, 222, 177), _text(250, 194, L["finished"], "small", "middle")]
    return _figure(760, 222, "".join(b), L["cap_loop"])


def presets_svg(L: dict) -> str:
    """
    Inputs: L (dict) - LABELS of one language.
    Output: str - figure of saving a preset into a group and the Load window's
    collapsible groups (one open, two closed).
    """
    b = [_box(20, 40, 290, 36, L["save_name"]),
         _box(20, 86, 290, 36, L["save_group"], "main"),
         _arrow(312, 81, 386, 81),
         '<rect x="390" y="8" width="350" height="172" rx="10" class="zone"/>',
         _text(404, 26, L["load"]),
         _box(400, 42, 330, 26, L["misc"], "main"),
         _text(424, 82, L["item1"]), _text(424, 100, L["item2"]),
         _box(400, 114, 330, 26, L["test"]),
         _box(400, 146, 330, 26, L["work"])]
    return _figure(760, 190, "".join(b), L["cap_presets"])


def tutorial_html(lang: str = "en") -> str:
    """
    Inputs: lang (str) - "en" or "zh" (anything else = English).
    Output: str - the whole Tutorial page as HTML (its <style> included).
    """
    lang = lang if lang in TEXT else "en"
    L = LABELS[lang]
    body = TEXT[lang].format(layout=layout_svg(L), steps=steps_svg(L), loop=loop_svg(L),
                             presets=presets_svg(L))
    return f'<style>{TUTORIAL_CSS}</style><div id="tutorial">{body}</div>'
