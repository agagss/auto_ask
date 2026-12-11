# Cadence

[English](README.md) | **中文**

Cadence 通过本地网页界面运行 LLM 编程智能体。你描述一个任务并选择一个文件夹，它就在真实的浏览器窗口中把任务和文件树发送给
**ChatGPT、Claude、Gemini 或 DeepSeek**，或者发送给你自己电脑上的**本地模型**，把 LLM 回复的代码写入你的文件夹，构建并测试，再把结果发回去，一轮接一轮，直到任务完成。

不需要 API 密钥：它使用你自己登录的普通聊天网站。

## 功能

- **多种语言**：每个文件按其类型选择智能体，所以一个项目可以混合多种语言：Python、C++、C#、Java、JavaScript、网页（HTML/CSS/JS）、Go、Godot（GDScript、场景、资源）、Lean 4、LaTeX、Markdown 和纯文本。
- **按声明修改**：LLM 只替换或添加单个函数、类或 LaTeX 章节，不必重写整个文件。它还可以移动和删除文件，并以像素矩阵的形式写出小图片（`.png` 等）。
- **每轮都测试**：LLM 为每个修改的文件编写独立测试，每次回复后都会运行，之后再运行你的**测试文件**（项目自身的程序，例如 `main.py`）。只有所有测试通过且任务清单全部完成，运行才结束。
- **本地 LLM**：选择 **Local** 即可使用任何兼容 OpenAI API 的服务器（llama.cpp 的 `llama-server`、Ollama、LM Studio、vLLM），不需要浏览器，也不需要登录。
- **长任务分段完成**：**＋ 添加任务**把一项工作拆成几个任务，在同一个对话中依次运行，前一个成功后才开始下一个。
- **恢复对话**：用同一个**标题**运行会继续同一个对话。你之后手动修改过的文件会先以 diff 形式发给 LLM。
- **文件历史和 ⏪ 恢复**：每个被修改文件的每个版本都按轮次保留。⏪ 恢复以 diff 显示某一轮的修改，并把文件写回。
- **可选 Docker**：构建、程序和测试可以在每个项目一个的容器中运行，容器由项目的 `docker/` 文件夹构建，包含项目中所有语言的运行环境。运行环境版本可以手动设置。
- **暂停并编辑**：在机器人的浏览器窗口中按 Shift+P，会在发送下一条提示前暂停，你可以编辑提示；按 Ctrl+P 继续发送。LLM 需要只有你才能完成的操作时，会弹出 完成 / 跳过 对话框。
- **预设**：把整个表单以名称和分组保存，之后再加载。
- **Claude 项目模式**：先把文件同步到 claude.ai 项目，再在项目内开始对话。
- 中英文界面，可选字号和字体（也可以用你自己的字体），内置 📖 教程页面。

## 项目结构

```
agents/        每种语言一个智能体（python_agent.py、cpp_agent.py、godot_agent.py ……）+ pipeline_agent.py、multi_agent.py
llm/session/   ChatGPT、Claude、Gemini、DeepSeek 的会话（浏览器）以及 Local（API）
llm/protocols/ 发送给 LLM 的回复格式和各语言规则
local/         文件操作、安全运行、Docker 环境、文件历史、图片写入、脚本助手
gui/           Gradio 网页界面（gui.py、tutorial.py、history_view.py、appearance.py、预设、fonts/）
test/          流水线测试（每种语言一个），也作为 test_* 预设提供
install.py     在 Linux、macOS 和 Windows 上安装 / 修复（由 setup.sh / setup.ps1 运行）
setup.sh       运行 install.py（Linux、macOS）   run.sh    启动 / 停止应用（Linux、macOS）
setup.ps1      运行 install.py（Windows）        run.ps1   启动 / 停止应用（Windows）
packaging/     打包成单文件 Linux 安装程序（见 packaging/README.md）
```

## 安装

每个系统都需要：Python 3.10+，Google Chrome（或 Chromium）。Docker 可选。

三个系统都由同一个脚本 `install.py` 完成安装。`setup.sh`（Linux、macOS）和 `setup.ps1`（Windows）只负责找到 Python 3.10+ 并运行它；直接运行 `python3 install.py` 也可以。

安装脚本会创建 `.venv`，安装 `requirements.txt` 和 Playwright 的 Chromium，并检查 Chrome。它还会写入默认预设，添加
**Cadence** 快捷方式以及 `cadence` 命令。可以重复运行；移动或复制项目文件夹后请在新位置再运行一次：快捷方式会指向新位置，
`.venv` 也会重建（它的脚本仍指向旧文件夹）。

### Linux

```bash
bash setup.sh
```

它会在应用菜单和桌面添加 **Cadence** 图标；右键图标可以选择**停止**和**打开日志文件**。

| 命令 | 作用 |
|---|---|
| `bash setup.sh --reset-presets` | 重新添加默认（测试）预设，保留你自己的预设 |
| `bash setup.sh --group-presets` | 只把 `gui/presets.json` 中的预设整理到分组 |
| `bash setup.sh --remove` | 删除快捷方式（项目和 `.venv` 保留） |

### macOS

1. 安装带 tkinter 的 Python 3.10+（📂 文件夹选择器需要它）：`brew install python@3.13 python-tk@3.13`，或使用
   [python.org](https://www.python.org/downloads/) 的安装程序（已包含 tkinter）。macOS 自带的 `python3` 版本太旧。
2. 安装 [Google Chrome](https://www.google.com/chrome/)。
3. 在项目文件夹中打开“终端”，运行：

```bash
bash setup.sh
```

它会在 `~/Applications` 中添加 **Cadence** 文件夹（内含 **Cadence**、**Stop Cadence** 和 **Cadence log**，聚焦搜索可以找到），并在桌面添加 **Cadence**。`cadence` 命令放在 `~/.local/bin` 中；该文件夹还不在 PATH 中时，安装脚本会询问是否把它加入 `~/.zshrc`。选项与 Linux 相同（`--reset-presets`、`--group-presets`、`--remove`）。

macOS 上需要注意：

- **图标**：应用不能使用 `.svg`。请在 `local/media/img/` 中放一个 `icon.icns`，或一个正方形的 `icon.png`（512×512 或 1024×1024 效果最好），然后再运行一次 `bash setup.sh`；png 会用 `sips` 转换。
- **Chrome**：安装脚本会把找到的 Chrome 路径保存在 `.venv/chrome-path.txt`。之后才安装 Chrome 的话，请再运行一次 `bash setup.sh`。

### Windows

1. 从 [python.org](https://www.python.org/downloads/) 安装 Python 3.10+（或运行
   `winget install Python.Python.3.13`）。安装时保持勾选 **tcl/tk and IDLE**：📂 文件夹选择器需要它。
2. 安装 [Google Chrome](https://www.google.com/chrome/)。
3. **以普通用户身份**（不要“以管理员身份运行”）在项目文件夹中打开 PowerShell，运行：

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

它会在开始菜单添加 **Cadence** 文件夹（内含 **Cadence**、**Stop Cadence** 和
**Cadence log**），在桌面添加 **Cadence** 图标。新打开的终端中可以使用 `cadence` 命令。

| 命令 | 作用 |
|---|---|
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets` | 重新添加默认（测试）预设，保留你自己的预设 |
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --group-presets` | 只把 `gui\presets.json` 中的预设整理到分组 |
| `powershell -ExecutionPolicy Bypass -File setup.ps1 --remove` | 删除快捷方式（项目和 `.venv` 保留） |

Windows 上需要注意：

- **图标**：快捷方式不能使用 `.svg`。请在 `local\media\img\` 中放一个 `icon.ico`，或一个不超过
  256×256 像素的 `icon.png`，然后再运行一次 `setup.ps1`。
- **Chrome**：安装脚本会把找到的 Chrome 路径保存在 `.venv\chrome-path.txt`。之后才安装 Chrome 的话，请再运行一次 `setup.ps1`。
- 应用中的 **⏻ 退出**不会关闭机器人打开的 Chrome 窗口；`cadence --stop` 会把它们一起关闭。

### 启动和停止

下面的命令在每个系统上都相同：

| 命令 | 作用 |
|---|---|
| `cadence`（或 `./run.sh` / `.\run.ps1`） | 启动应用；已在运行时重新打开 |
| `cadence --stop` | 停止 |
| `cadence --status` | 是否在运行，以及地址 |
| `cadence --log` | 打开 `log/gui.log` |

应用会在浏览器中打开 `http://127.0.0.1:7860/`。设置 `CADENCE_PORT` 可以换端口。

## 教程：第一次运行

下面让 Claude 在一个新文件夹中写一个带测试的小 Python 工具。

**1. 启动应用。**

```bash
cadence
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
| 标题 | `wordcount` |
| 重试次数 | `6` |

包含和忽略是可选的。输入模式后按 Enter 即变成标签，× 删除标签。这里**包含**让 LLM 只能看到 Python 文件和 README，**忽略**把存放大型测试文本的 `samples/` 文件夹排除在运行之外：它不会被列出、发送或修改。忽略中已经按发现的语言填好了常见的构建和缓存文件夹（`.venv`、`__pycache__`、`node_modules` ……）。

**测试文件**是每次检查在 LLM 的测试之后运行的项目自身程序。其中存在的每个文件都必须在没有输入的情况下无错误地运行结束。默认是常见的程序名，例如 `main.py`。名称在任意深度匹配，含 `/` 的路径相对于根文件夹；↺ 恢复默认。某种语言一个测试文件都没有时，检查会运行它自己找到的程序。这里一个都不存在，所以检查会不带参数地运行 `wordcount.py`：这时它也必须无错误地结束（例如打印用法说明），第一条提示会告诉 LLM 这一点。

**标题**是对话的名称，以后用同一标题运行会继续同一个对话。**重试次数**是第一次回复之后，运行可以用来修复失败检查的后续轮数。

其他选项保持默认。文件夹是空的，而任务写明了 Python、文件是 `.py`，所以会使用 Python 智能体。

> **⚠️ 重要项目：不要把输出文件夹留空。** 没有输出文件夹时，运行会原地修改根文件夹。对于像这里这样新建的空文件夹没有问题；但对于重要的项目，请在根文件夹之外设置一个输出文件夹：根文件夹会被复制到那里，只修改副本，原始文件保持不变。（输出文件夹可以是根文件夹本身或根文件夹之外的文件夹，但不能在根文件夹内部。）

**3. 点击 ▶ 运行。**

- 第一次运行时会打开一个 Chrome 窗口进入 claude.ai。在其中登录后，运行会自动继续。登录会被保存，以后可以勾选**无头**隐藏窗口。
- 查看表单下方这次运行的实时日志。每一轮 LLM 都会发送代码窗口，Cadence 写入文件，在私有 venv 中运行 LLM 写的测试，并把结果发回去。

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

**5. 继续修改。** 用同一个文件夹、同一个标题 `wordcount` 和新任务再运行一次，例如 `添加 --top N 选项（默认 5）`。对话会被恢复，LLM 接着它已经了解的内容继续。如果你在这期间自己改过文件，它会先收到这些修改的 diff。

**6. 需要时撤销修改。** 打开 **🤖 AI 记录 → Claude**，找到这次运行，点击它的 **⏪ 恢复**单元格。选择一轮：与该轮结束时不同的每个文件都会以与现在文件的对比显示。**⏪ 恢复这些文件**会先确认，再把它们写回。在终端中也可以：

```bash
python -m local.file_history log/<对话标题>/<运行文件夹> rounds
python -m local.file_history log/<对话标题>/<运行文件夹> restore-round <id>
python -m local.file_history log/<对话标题>/<运行文件夹> list
python -m local.file_history log/<对话标题>/<运行文件夹> restore wordcount.py <version>
```

**7. 保存为预设。** 点击 💾 **保存预设**，名称填 `wordcount`，分组填 `misc`。以后用 📂 **加载预设**即可重新填好整个表单。

### 常用选项

| 选项 | 含义 |
|---|---|
| 模型 | ChatGPT、Claude、Gemini、DeepSeek，或 Local（你自己电脑上的模型） |
| ＋ 添加任务 | 添加更多任务输入框，在同一个对话中依次运行（见下文） |
| 输出文件夹 | 修改后的文件写到哪里；留空 = 原地修改根文件夹（重要项目请设置） |
| 包含 / 忽略 | 文件模式标签：LLM 只能看到的文件 / 运行完全不处理的文件 |
| 测试文件 | 每次检查在 LLM 的测试之后运行的项目自身程序（默认：`main.py`、`index.html`、`Main.java` ……）；每个都必须无错误地运行 |
| 标题 | 对话的名称；以后用同一标题会恢复同一个对话 |
| 登录 LLM | 使用保存的 Chrome 配置（Claude 和 DeepSeek 始终开启） |
| 无头模式 | 不显示浏览器窗口；仅在已登录后使用 |
| 完成后删除对话 | 删除模型网站上的对话（本地日志保留） |
| 在 Docker 中运行 | 在由项目 `docker/` 文件夹构建的容器中构建和测试；运行环境版本可选*自动*（取自 `docker/`）或*手动*（每种语言一行） |
| 重试次数 | 每个任务在第一次回复之后的后续轮数 |
| 智能体提示词 | 对话开始时发送的协议；**恢复默认提示词**可还原 |

可以同时进行多个运行，每个需要自己的输出文件夹和标题；每个实时日志都有自己的**停止**按钮。字号、字体和语言在右上角的 **⚙️ 设置**中；放进 `gui/fonts/` 的字体文件也会出现在那里。

更多帮助见应用左侧栏的 **📖 教程** 页面。

## 长任务：＋ 添加任务

一项长工作每多一部分，就点**任务**下方的 **＋ 添加任务**（✕ 删除一个输入框）。点**运行**后先做任务 1。只有它成功结束，任务 2 才开始，并恢复**同一个对话**，然后是任务 3，依此类推。第一个没有成功的任务（或点停止、或出错）会结束整个链。例如：

```
任务 1：编写字符级分词器及其测试
任务 2：添加微型 transformer 模型及其测试
任务 3：编写 train.py 和 README.md
```

需要勾选**登录 LLM**（未登录的对话无法重新打开）。其他字段对每个任务都相同；重试次数按每个任务单独计算。每个任务有自己的会话记录，实时日志中用 `Task 2/3` 标记。预设也会保存添加的任务。

## 使用本地 LLM

在**模型**中选择 **Local**，就用你自己电脑上运行的模型。Cadence 直接调用模型服务器的 API，所以不会打开浏览器，也不需要登录。

1. 启动一个兼容 OpenAI API 的服务器并保持运行：llama.cpp 的 `llama-server`、Ollama、LM Studio 或 vLLM。上下文尽量大（放得下的话 65536 或更多）：智能体提示词和文件都很长。
2. 在 Cadence 中把**模型**设为 `Local`，会出现两个字段：

| 字段 | 含义 |
|---|---|
| 本地服务器地址 | 服务器的 API，llama-server 例如 `http://127.0.0.1:8080/v1`。留空 = 环境变量 `LOCAL_LLM_URL`，否则 `http://localhost:11434/v1`（Ollama）。LM Studio：`http://localhost:1234/v1` |
| 模型名称 | 只有服务器有多个模型时才需要。留空 = `LOCAL_LLM_MODEL`，否则使用服务器的第一个模型（模型名列在 `<地址>/models`） |

3. 给这次运行填一个**标题**，其余照常填写，然后点击**运行**。日志开头是 `[Local] Using <模型> at <地址>.`

服务器需要 API 密钥时，会发送 `LOCAL_LLM_API_KEY`。每个对话保存在 `log/local_chats/<id>.json` 中，所以同一标题会恢复它，＋ 添加任务的任务链也能用。服务器只有一个槽位：运行进行时不要在别处和它聊天。登录 LLM、无头模式和暂停热键对 Local 无效；外部操作会在启动应用的终端中询问。

## 测试

`test/` 中每种语言有一个流水线测试（`test/python_pipeline.py`、`test/cpp_pipeline.py` ……），同样的测试也作为 **test**
分组中的 `test_*` 预设提供。

### 可以直接运行的测试预设

安装脚本会把现成的测试预设（来自 `gui/presets.default.json`）写入 `gui/presets.json`。打开 📂 **加载预设**，展开 **test** 分组，选择一个，然后点击 ▶ **运行**。用它们可以快速检查安装、登录和 LLM 是否正常。

| 类型 | 预设 |
|---|---|
| 新建项目，每种语言一个 | `test_python`、`test_cpp`、`test_csharp`、`test_java`、`test_js`、`test_go`、`test_web`、`test_lean`、`test_latex` |
| 自动选择智能体 | `test_auto_route` |
| 由 LLM 写出的图片 | `test_gen_img` |
| Claude 项目模式（仅同步） | `test_sync_project` |
| 针对 `test/input/` 中文件的简单任务 | `test_input_py_new_project`、`test_input_py_fix_error`、`test_input_py_add_feature`、`test_input_cpp_fix_error`、`test_input_web_new`、`test_input_tex_new`、`test_input_tex_edit`、`test_input_md_edit`、`test_input_include_ignore` |
| 跨多个文件的较难修复 | `test_input_py_cross_file_fix`、`test_input_py_package_create`、`test_input_cpp_cross_file_fix`、`test_input_js_cross_module_fix`、`test_input_go_cross_package_fix`、`test_input_tex_multi_file`、`test_input_tex_manual_deep` |

`test_input_*` 预设从 `test/input/<名称>` 读取，写入 `test/output/<名称>`，所以输入不会被修改，可以反复运行。其他测试预设写入 `output/test/` 下。大多数预设使用 ChatGPT：想换一个 LLM，加载预设后修改**模型**，再用新名称保存。如果删除或改动了它们，用 `--reset-presets` 运行安装脚本即可重新添加（Linux 和 macOS：`bash setup.sh --reset-presets`；Windows：`powershell -ExecutionPolicy Bypass -File setup.ps1 --reset-presets`）。

## 日志

所有内容都写在项目文件夹的 `log/` 中：

```
log/
├── gui.log                    应用自身的日志
├── gui_runs/                  从界面启动的每次运行的控制台输出（📜 查看日志）
├── local_chats/               Local 运行的对话
└── <对话标题>/                 每个对话标题一个文件夹，由它的所有运行共享
    ├── meta.json              标题、模型、所有对话地址、恢复标记
    ├── history.jsonl          所有运行的每条消息和回答，每行一条
    └── <YYYYMMDD_HHMMSS>_<任务>/   每次运行一个文件夹
        ├── session_meta.json  这次运行是什么、结果如何（状态、检查、任务清单 ……）
        └── file_history/      每个被修改文件每一轮之前和之后的版本
```

每次运行的文件夹以开始时间和任务命名。任务中的空格和符号会变成 `_`；任务超过 10 个字符时只取前 10 个，再加上 `_and_more`。上面教程中的中文任务会得到 `20261122_153012_创建_wordcou_and_more/`。没有任务的运行（Claude 项目的文件同步）只用时间命名。

**🤖 AI 记录**按模型列出运行，每个标题一组。点击一行会显示该标题的完整对话，并滚动到这次运行开始的地方；**🔍 查看详情**显示它的 `session_meta.json` 和 `meta.json`。标题只能整体删除：网站上该标题的所有对话及其所有运行的本地日志。
