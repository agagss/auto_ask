# 智能体控制台（Agent Console）

[English](README.md) | **中文**

智能体控制台通过本地网页界面运行 LLM 编程智能体。你描述一个任务并选择一个文件夹，它就在真实的浏览器窗口中把任务和文件树发送给
**ChatGPT、Claude、Gemini 或 DeepSeek**，把 LLM 回复的代码写入你的文件夹，构建并测试，再把结果发回去，一轮接一轮，直到任务完成。

不需要 API 密钥：它使用你自己登录的普通聊天网站。

## 功能

- **多种语言**：根据文件夹中的文件类型自动选择智能体：Python、C++、C#、Java、JavaScript、网页（HTML/CSS/JS）、Go、Lean 4、LaTeX、Markdown 和纯文本。
- **按声明修改**：LLM 只替换或添加单个函数、类或 LaTeX 章节，不必重写整个文件。
- **每轮都测试**：LLM 为每个修改的文件编写独立测试，每次回复后都会运行；只有所有测试通过且任务清单全部完成，运行才结束。
- **可选 Docker**：构建、程序和测试可以在由项目 `docker/` 文件夹构建的容器中运行。
- **文件历史**：每个被修改文件的每个版本都会保留，随时可以撤销。
- **预设**：把整个表单以名称和分组保存，之后再加载。
- **Claude 项目模式**：先把文件同步到 claude.ai 项目，再在项目内开始对话。
- 中英文界面，内置 📖 教程页面。

## 项目结构

```
agents/        每种语言一个智能体（python_agent.py、cpp_agent.py ……）+ pipeline_agent.py
llm/session/   ChatGPT、Claude、Gemini、DeepSeek 的浏览器会话
llm/protocols/ 发送给 LLM 的回复格式和各语言规则
local/         文件操作、安全运行、Docker 环境、文件历史、脚本助手
gui/           Gradio 网页界面（gui.py、tutorial.py、预设）
test/          流水线测试（每种语言一个），也作为 test_* 预设提供
setup.sh       安装 / 修复（Linux）       run.sh    启动 / 停止应用（Linux）
setup.ps1      安装 / 修复（Windows）     run.ps1   启动 / 停止应用（Windows）
packaging/     打包成单文件 Linux 安装程序（见 packaging/README.md）
```

## 安装

两个系统都需要：Python 3.10+，Google Chrome（或 Chromium）。Docker 可选。

安装脚本会创建 `.venv`，安装 `requirements.txt` 和 Playwright 的 Chromium，并检查 Chrome。它还会写入默认预设，添加
**Agent Console** 快捷方式以及 `agent-console` 命令。可以重复运行；移动或复制项目文件夹后请在新位置再运行一次：快捷方式会指向新位置，
`.venv` 也会重建（它的脚本仍指向旧文件夹）。

### Linux

```bash
bash setup.sh
```

它会在应用菜单和桌面添加 **Agent Console** 图标；右键图标可以选择**停止**和**打开日志文件**。

| 命令 | 作用 |
|---|---|
| `bash setup.sh --reset-presets` | 重新添加默认（测试）预设，保留你自己的预设 |
| `bash setup.sh --group-presets` | 只把 `gui/presets.json` 中的预设整理到分组 |
| `bash setup.sh --remove` | 删除快捷方式（项目和 `.venv` 保留） |

### Windows

1. 从 [python.org](https://www.python.org/downloads/) 安装 Python 3.10+（或运行
   `winget install Python.Python.3.13`）。安装时保持勾选 **tcl/tk and IDLE**：📂 文件夹选择器需要它。
2. 安装 [Google Chrome](https://www.google.com/chrome/)。
3. **以普通用户身份**（不要“以管理员身份运行”）在项目文件夹中打开 PowerShell，运行：

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

它会在开始菜单添加 **Agent Console** 文件夹（内含 **Agent Console**、**Stop Agent Console** 和
**Agent Console log**），在桌面添加 **Agent Console** 图标。新打开的终端中可以使用 `agent-console` 命令。

| 命令 | 作用 |
|---|---|
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets` | 重新添加默认（测试）预设，保留你自己的预设 |
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --group-presets` | 只把 `gui\presets.json` 中的预设整理到分组 |
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --remove` | 删除快捷方式（项目和 `.venv` 保留） |

Windows 上需要注意：

- **图标**：快捷方式不能使用 `.svg`。请在 `local\media\img\` 中放一个 `icon.ico`，或一个不超过
  256×256 像素的 `icon.png`，然后再运行一次 `setup.ps1`。
- **Chrome**：安装脚本会把找到的 Chrome 路径保存在 `.venv\chrome-path.txt`。之后才安装 Chrome 的话，请再运行一次 `setup.ps1`。
- 应用中的 **⏻ 退出**不会关闭机器人打开的 Chrome 窗口；`agent-console --stop` 会把它们一起关闭。

### 启动和停止

下面的命令在两个系统上相同：

| 命令 | 作用 |
|---|---|
| `agent-console`（或 `./run.sh` / `.\run.ps1`） | 启动应用；已在运行时重新打开 |
| `agent-console --stop` | 停止 |
| `agent-console --status` | 是否在运行，以及地址 |
| `agent-console --log` | 打开 `log/gui.log` |

应用会在浏览器中打开 `http://127.0.0.1:7860/`。设置 `AGENT_CONSOLE_PORT` 可以换端口。

## 教程：第一次运行

下面让 Claude 在一个新文件夹中写一个带测试的小 Python 工具。

**1. 启动应用。**

```bash
agent-console
```

**2. 在左侧栏打开 ＋ 新建运行**，填写表单：

| 字段 | 值 |
|---|---|
| 模型 | `Claude` |
| 任务 | `创建 wordcount.py：一个命令行工具，打印文本文件中出现最多的 5 个单词（不区分大小写，忽略标点）。再添加一个 README.md。` |
| 输入根文件夹 | `./output/python/wordcount`（不存在时会新建为空文件夹） |
| 输出文件夹 | 留空，即原地修改根文件夹 |
| 包含 | `*.py` 和 `README.md`（每输入一个按一次 Enter） |
| 忽略 | 在已有的标签中再加上 `samples/` |
| 测试文件 | 保持默认（`main.py`、`index.html`、`Main.java` ……） |
| 最大轮数 | `5` |

包含和忽略是可选的。输入模式后按 Enter 即变成标签，× 删除标签。这里**包含**让 LLM 只能看到 Python 文件和 README，**忽略**把存放大型测试文本的 `samples/` 文件夹排除在运行之外：它不会被列出、发送或修改。忽略中已经按发现的语言填好了常见的构建和缓存文件夹（`.venv`、`__pycache__`、`node_modules` ……）。

**测试文件**是每次检查在 LLM 的测试之后运行的项目自身程序。其中存在的每个文件都必须在没有输入的情况下无错误地运行结束。默认是常见的程序名，例如 `main.py`。名称在任意深度匹配，含 `/` 的路径相对于根文件夹；↺ 恢复默认。某种语言一个测试文件都没有时，检查会运行它自己找到的程序。这里一个都不存在，所以检查会不带参数地运行 `wordcount.py`：这时它也必须无错误地结束（例如打印用法说明），第一条提示会告诉 LLM 这一点。

其他选项保持默认。文件夹是空的，而任务写明了 Python、文件是 `.py`，所以会使用 Python 智能体。

> **⚠️ 重要项目：不要把输出文件夹留空。** 没有输出文件夹时，运行会原地修改根文件夹。对于像这里这样新建的空文件夹没有问题；但对于重要的项目，请在根文件夹之外设置一个输出文件夹：根文件夹会被复制到那里，只修改副本，原始文件保持不变。（输出文件夹可以是根文件夹本身或根文件夹之外的文件夹，但不能在根文件夹内部。）

**3. 点击 ▶ 运行。**

- 第一次运行时会打开一个 Chrome 窗口进入 claude.ai。在其中登录后，运行会自动继续。登录会被保存，以后可以勾选**无头**隐藏窗口。
- 查看**日志**。每一轮 LLM 都会发送代码窗口，智能体控制台写入文件，在私有 venv 中运行 LLM 写的测试，并把结果发回去。

**4. 运行结束后**，日志显示 `task finished`，文件夹中有：

```
output/python/wordcount/
├── wordcount.py
└── README.md
```

试一下：

```bash
python output/python/wordcount/wordcount.py some_text.txt
```

**5. 继续修改。** 用同一个文件夹和新任务再运行一次，例如 `添加 --top N 选项（默认 5）`。LLM 会先看到文件树，只请求它需要的部分。

**6. 需要时撤销修改。** 每次运行的文件历史保存在它的日志文件夹 `log/<run>` 中：

```bash
python -m local.file_history log/<run> list
python -m local.file_history log/<run> restore wordcount.py <version>
```

**7. 保存为预设。** 点击 💾 **保存预设**，名称填 `wordcount`，分组填 `misc`。以后用 📂 **加载预设**即可重新填好整个表单。

### 常用选项

| 选项 | 含义 |
|---|---|
| 输出文件夹 | 修改后的文件写到哪里；留空 = 原地修改根文件夹（重要项目请设置） |
| 包含 / 忽略 | 文件模式标签：LLM 只能看到的文件 / 运行完全不处理的文件 |
| 测试文件 | 每次检查在 LLM 的测试之后运行的项目自身程序（默认：`main.py`、`index.html`、`Main.java` ……）；每个都必须无错误地运行 |
| 登录 LLM | 使用保存的 Chrome 配置（Claude 和 DeepSeek 始终开启） |
| 无头模式 | 不显示浏览器窗口；仅在已登录后使用 |
| 完成后删除对话 | 删除模型网站上的对话（本地日志保留） |
| 在 Docker 中运行 | 在由项目 `docker/` 文件夹构建的容器中构建和测试 |
| 智能体提示词 | 对话开始时发送的协议；**恢复默认提示词**可还原 |

更多帮助见应用左侧栏的 **📖 教程** 页面。

## 测试

`test/` 中每种语言有一个流水线测试（`test/python_pipeline.py`、`test/cpp_pipeline.py` ……），同样的测试也作为 **test**
分组中的 `test_*` 预设提供。

### 可以直接运行的测试预设

安装脚本会把现成的测试预设（来自 `gui/presets.default.json`）写入 `gui/presets.json`。打开 📂 **加载预设**，展开 **test** 分组，选择一个，然后点击 ▶ **运行**。用它们可以快速检查安装、登录和 LLM 是否正常。

| 类型 | 预设 |
|---|---|
| 新建项目，每种语言一个 | `test_python`、`test_cpp`、`test_csharp`、`test_java`、`test_js`、`test_go`、`test_web`、`test_lean`、`test_latex` |
| 自动选择智能体 | `test_auto_route` |
| Claude 项目模式（仅同步） | `test_sync_project` |
| 针对 `test/input/` 中文件的简单任务 | `test_input_py_new_project`、`test_input_py_fix_error`、`test_input_py_add_feature`、`test_input_cpp_fix_error`、`test_input_web_new`、`test_input_tex_new`、`test_input_tex_edit`、`test_input_md_edit`、`test_input_include_ignore` |
| 跨多个文件的较难修复 | `test_input_py_cross_file_fix`、`test_input_py_package_create`、`test_input_cpp_cross_file_fix`、`test_input_js_cross_module_fix`、`test_input_go_cross_package_fix`、`test_input_tex_multi_file`、`test_input_tex_manual_deep` |

`test_input_*` 预设从 `test/input/<名称>` 读取，写入 `test/output/<名称>`，所以输入不会被修改，可以反复运行。其他测试预设写入 `output/test/` 下。大多数预设使用 ChatGPT：想换一个 LLM，加载预设后修改**模型**，再用新名称保存。如果删除或改动了它们，用 `--reset-presets` 运行安装脚本即可重新添加（Linux：`bash setup.sh --reset-presets`；Windows：`powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets`）。

## 日志

所有内容都写在项目文件夹的 `log/` 中：应用日志 `gui.log`，以及每次运行一个文件夹，内含对话和文件历史。

每次运行的文件夹以开始时间和任务命名：`<YYYYMMDD_HHMMSS>_<任务>`。任务中的空格和符号会变成 `_`；任务超过 10 个字符时只取前 10 个，再加上 `_and_more`。上面教程中的中文任务会得到：

```
log/20261122_153012_创建_wordcou_and_more/
```

没有任务的运行（Claude 项目的文件同步）只用时间命名。
