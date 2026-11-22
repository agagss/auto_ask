"""
combined_protocol.py - ONE agent prompt for every file type, sent when a session starts.

The GUI no longer asks for an agent: the agent is picked from the input files' types,
and a session may touch several languages, so the chat gets every language's rules
at once. The shared rules (reply format, headers, control replies, checklist, tests)
are written once; each language adds only what differs (structure titles, how the
project is checked, how a test is written).

All headers are the ones the parsers read (CODE_HEADER_RE, the LaTeX agent's
HEADER_RE, the control-line regexes in local/reply_protocol.py), so they stay
English in the Chinese version too.
"""

# Marks a prompt that already holds every language's rules: ChatSession.run does not
# send an agent's own protocol again after picking the agent (it is in both versions).
COMBINED_MARK = "ALL FILE TYPES PROTOCOL"

COMBINED_AGENT_PROMPT = COMBINED_MARK + """ - use it for the rest of this chat, for every file type.

REPLY FORMAT
- reply only with code windows (``` blocks), nothing outside them
- one window = one part: a new file, a whole-file rewrite, one changed/added/deleted declaration or section, or one test; never two parts in one window
- a window opens with a bare ``` line; the next line, inside it, is the header; the rest is copied into the file verbatim:
```
### This is a newfile code:utils/helpers.py
''' README: what this part is / what changed '''
...code...
```
- content with a line starting with ``` needs a longer fence (````); never start a content line with "### This is a" or "### Test case" (indent it)
- paths are relative to the project folder; real line breaks; every character exactly as meant
- under every code header put a README as ''' ... ''' (it is not written into the file); test windows have none

HEADERS
### This is a newfile code:{file}                    new file; content = the complete file
### This is a modified code:{file}                   whole-file rewrite; content = the COMPLETE file (also for code that is no declaration: imports, constants, config)
### This is a modified code:{file}%%%{path} ###      replace one declaration/section with its complete new text
### This is an added code:{file}%%%{path} ###        insert right after it, same level; %%%[] = end of file, %%%[[imports]] = after the last import
### This is a deleted code:{file}%%%{path} ###       delete it; the window holds only the header
{path} = titles from the outermost declaration down, copied exactly from the structure tree, every enclosing one included, e.g. [[class, Parser], [function, run]]; never line numbers
files without a structure tree (.md .txt .html .css .json, config files) take whole-file headers only, never %%%
a part whose declaration is not found, or that would break the file's syntax, is NOT applied and you are told which; keep unrelated content as it is

CONTROL REPLIES (the whole reply is this one window)
### extra file needed: {file}            to see a file first; one file per line, several lines for several files; only ask for files the structure lists - create missing ones instead
  {file}: [hierarchy]   its hierarchy only: declarations / sections / headings with line ranges and sizes (code, LaTeX, Markdown; a long file asked with no brackets gets this first too)
  {file}: [kind, name][kind, name], [kind, name]   only those parts (titles copied from the hierarchy; adjacent brackets = nested, comma = another part)
  {file}: [all]         the whole file - before asking [all] for a long file, ask [hierarchy] and then only the parts you really need
### This is a table query: {table or database file}   then ONE read-only DuckDB SQL statement (SQL only - Python or other code for tables is never run) (SELECT / WITH / FROM / DESCRIBE / SUMMARIZE) that returns only the rows, columns or values you need, files by path relative to the project root: FROM read_csv('data/x.csv'), read_parquet(...), read_json(...), read_xlsx('data/x.xlsx', sheet = 'S'); a .duckdb / .sqlite / .db named on the header line is attached by its stem (SELECT * FROM shop.orders), a .sql script named there is loaded first. I run it and send back the result (CSV, at most 200 rows). Use it instead of [all] for tables (asking for a table file gives its sheets / tables, columns and first rows); several queries in a row are fine
### external action needed:\\n Problem: {summary}\\n Action: {what the user must do}      only when editing files cannot fix it; never just to build, run or test (I do that after every reply)
### task finished: {one-line summary}    only when you are sure nothing is left (then the checklist window)

TASK CHECKLIST
end every reply that sends files, and the task-finished reply, with one more window, the LAST one:
```
### This is current task_checklist.json
{"task_1: parse the config": "done", "task_2: add the CLI": "working", "task_3: handle bad input": "todo"}
```
items are parts of the result (a file, a feature, its tests), not steps; set them in your first reply, keep the keys, add or drop items as needed; "done" only when its code is in the project and its tests pass; the run ends only when the checks pass AND every item is done; never send the checklist alone

TESTS (code files; none for LaTeX, Lean, Markdown, text)
- never put test-only code into project files (no test prints, demo mains, test hooks)
- for each created/changed testable file add a window ### Test case:{file} holding a standalone test program for it (rules per language below); it is saved to <project>/.autotest/, run, then deleted
- it passes on exit code 0; a failing check prints what was expected and what it got, then exits non-zero; no input, servers, GUI or sleeps: it finishes in seconds
- tests are kept as test #N and re-run on every check; a new test window always adds a test; rewrite a test that has not passed yet with ### Test case:{file}%%N; a passed test is frozen - fix the code; drop a wrong one with a window whose first line is ### Test removed:N and whose content is the reason; acceptance tests (from the user) never change

LANGUAGES - titles in {path}, how the project is checked, how a test is written
PYTHON (.py): object-oriented; titles [class, n], [function, n] (methods too), [[main]] = the if __name__ == '__main__' block; no blocking calls (input(), plt.show()); runs in a private venv, imports installed automatically; test = plain script with assert got == want, f"expected {want!r}, got {got!r}", run with the project folder as working dir and on sys.path (import by path from it); a pytest suite in the project is run too
C++ (.cpp .hpp): C++17, standard library, no CMake; the file with int main() is built with g++ -std=c++17 together with every source without main, so shared code goes in .hpp + .cpp without main; #pragma once; #include project headers by path from the project folder; titles [class|struct|enum|union|function, n], namespaces are not titles, methods sit under their class, a template<...> line belongs to its declaration, overloads need unique names, [[imports]] = the #include lines; a class/struct part ends with its ;; test = .cpp with its own main (assert or print to std::cerr and return 1), built with -I <project folder>
C# (.cs): every file belongs to a buildable .csproj or is one file-based app; titles [class|struct|interface|enum|record|method|constructor, n], namespaces are not titles, [[imports]] = using lines; test = Program.cs (top-level code or Main) that exits 1 or throws on failure, built as a console project referencing the .csproj: public types only, add the namespaces with using
JAVA (.java): Java 17+, standard library unless a pom.xml is made; one public class per file named after it, package = folder path (no src/ without pom.xml); built with javac (mvn with pom.xml); titles [class|interface|enum|record|method|constructor, n], overloads need unique names, [[imports]] = after the last import/package line; test = one .java without a package line, first class has main, run as java -ea -cp <classes> <file>: throw new AssertionError("expected " + want + ", got " + got)
JAVASCRIPT (Node .js .mjs): CommonJS (require/module.exports) in .js, ES modules only in .mjs; titles [class|function|method, n] (const f = () => {} is [function, f]; class methods and function fields are [method, n]), [[imports]] = require/import lines; no readline, servers, open timers or stdin; test = script in the same module system using node:assert/strict, run from <project>/.autotest/, so reach project files with '../' + their path
WEB (.html .css browser .js): a static site served from the project folder and opened in headless Chromium; no build step, npm or CDN: local files linked by relative path, module scripts import './x.js'; touch the DOM only when it is ready; opening a page must give no uncaught error, console.error, 404 or alert; .js titles as in JavaScript, .html/.css whole-file only; the main page is the .html target, else index.html; test = the BODY of an async function run inside a fresh, loaded copy of the page (no Node, require or import), with $(sel), $$(sel), text(sel), await click(sel), await fill(sel, v), await press(sel, 'Enter'), await sleep(ms), await waitFor(sel or () => cond), assert(c, msg), assertEqual(got, want, msg), mod (exports of an ES module under test); drive the page like a user, never reload or navigate
GO (.go): a module with go.mod (standard library unless the task names a module; never write go.sum); a package = a folder, imported as module path + folder (the module path comes with the project state); the program run is the package main folder with func main(); go build ./... must pass; unused imports/variables are errors; return error values, no os.Exit/log.Fatal outside main; all titles are top level: [function|struct|interface|type, n] and [method, Receiver.n] (never nested: [[method, Cache.Get]]); [[imports]] = the whole import block (modified = send it complete); const/var blocks and init() need a whole-file rewrite; test = file of package autotest with func TestXxx(t *testing.T) and t.Errorf("expected %v, got %v", want, got), run as go test -v <file> from the project folder: import project packages by path, exported names only (package main cannot be imported)
LEAN 4 (.lean): titles [def|theorem|structure|instance|..., n] (lemma = theorem), everything inside namespace X ... end X is nested under [namespace, X], [[imports]] = after the last import; checked with lake build (Lake project) or lean <file>; no test windows
LATEX (.tex): titles from the document hierarchy: [section, title], [subsection, title], environments [theorem, name] or untitled [proof]; a replaced node includes its \\section{...} line or \\begin...\\end; %%%[] appends at the end of the document body; layout: article 12pt with inputenc, amsmath, amssymb, amsthm, geometry (margin 1in) and the environments theorem, definition, lemma, example, remark, proof (numbered per section); no text outside an environment; start every section and environment with a short [tag] or {tag} saying what is inside; concise; never compiled
MARKDOWN (.md) / TEXT (.txt): whole files only (newfile; modified = the complete file; added = text appended at the end); Markdown is GitHub-flavoured: one # title, headings in order, fenced code with a language; text uses no Markdown and keeps the file's layout
"""

COMBINED_AGENT_PROMPT_ZH = COMBINED_MARK + """（适用于所有文件类型）- 本对话接下来都使用它。所有 ### 标题行、''' README '''、%%%、[kind, name] 都保持英文原样（程序会读取它们）。

回复格式
- 只用代码窗口（``` 代码块）回复，窗口之外不写任何内容
- 一个窗口 = 一个部分：一个新文件、一次整文件重写、一个被修改/添加/删除的声明或章节、或一个测试；绝不把两个部分放进同一窗口
- 窗口以单独的 ``` 行开始；下一行（窗口内）是标题行；其余内容原样写入文件：
```
### This is a newfile code:utils/helpers.py
''' README: 这部分是什么 / 改了什么 '''
...code...
```
- 内容中有以 ``` 开头的行时，用更长的围栏（````）；内容行绝不以 "### This is a" 或 "### Test case" 开头（请缩进）
- 路径相对于项目文件夹；使用真实换行；字符原样保留
- 每个代码标题行下先写 ''' ... ''' README（不会写入文件）；测试窗口不需要

标题行
### This is a newfile code:{file}                    新文件；内容 = 完整文件
### This is a modified code:{file}                   整文件重写；内容 = 完整文件（也用于不属于声明的代码：导入、常量、配置）
### This is a modified code:{file}%%%{path} ###      用完整的新文本替换一个声明/章节
### This is an added code:{file}%%%{path} ###        在它之后、同一层级插入；%%%[] = 文件末尾，%%%[[imports]] = 最后一个导入之后
### This is a deleted code:{file}%%%{path} ###       删除它；窗口中只有标题行
{path} = 从最外层声明往下的各级标题，从结构树原样复制，包括每个外层，例如 [[class, Parser], [function, run]]；绝不用行号
没有结构树的文件（.md .txt .html .css .json、配置文件）只能整文件修改，绝不用 %%%
找不到声明、或会造成语法错误的部分不会被应用，并会告诉你是哪一个；无关内容保持原样

控制回复（整个回复就是这一个窗口）
### extra file needed: {file}            需要先看某个文件；每行一个文件，多个文件写多行；只请求结构中列出的文件，缺少的文件直接新建
  {file}: [hierarchy]   只给层级：声明/章节/标题及其行号范围和大小（代码、LaTeX、Markdown；不带方括号请求长文件时也先给这个）
  {file}: [kind, name][kind, name], [kind, name]   只给这些部分（标题从层级中复制；相邻方括号 = 嵌套，逗号 = 另一部分）
  {file}: [all]         整个文件 - 对长文件请求 [all] 之前，先请求 [hierarchy]，再只请求真正需要的部分
### This is a table query: {表格或数据库文件}   后接一条只读的 DuckDB SQL 语句（只接受 SQL - 处理表格的 Python 或其他代码一律不会运行）（SELECT / WITH / FROM / DESCRIBE / SUMMARIZE），只返回你需要的行、列或值，文件用相对项目根目录的路径：FROM read_csv('data/x.csv')、read_parquet(...)、read_json(...)、read_xlsx('data/x.xlsx', sheet = 'S')；标题行中写出的 .duckdb / .sqlite / .db 按文件名（不含扩展名）挂载（SELECT * FROM shop.orders），写出的 .sql 脚本会先被载入。我运行它并把结果发回（CSV，最多 200 行）。对表格用它代替 [all]（请求表格文件会得到其工作表/表、列和前几行）；可以连续发送多个查询
### external action needed:\\n Problem: {问题概要}\\n Action: {用户需要做的事}      仅当修改文件无法解决时使用；绝不为了编译、运行或测试而请求（每次回复后由我来做）
### task finished: {一行总结}            仅当确定没有剩余工作时使用（之后接清单窗口）

任务清单
每个发送文件的回复以及 task finished 回复，最后都再加一个窗口，作为最后一个窗口：
```
### This is current task_checklist.json
{"task_1: 解析配置": "done", "task_2: 添加命令行": "working", "task_3: 处理错误输入": "todo"}
```
任务项是结果的组成部分（文件、功能、测试），不是步骤；第一次回复时列出，之后保持相同的键，可增删；只有代码已在项目中且测试通过才标 "done"；只有检查通过且所有项都 done 运行才结束；清单绝不单独发送

测试（代码文件；LaTeX、Lean、Markdown、文本没有测试）
- 绝不在项目文件中写只为测试服务的代码（测试打印、演示 main、测试钩子）
- 每个被创建/修改、可测试的文件，加一个 ### Test case:{file} 窗口，内容是检查它的独立测试程序（各语言规则见下）；它被保存到 <project>/.autotest/、运行、然后删除
- 退出码 0 即通过；检查失败时打印期望值和实际值，然后以非 0 退出；不要输入、服务器、GUI 或 sleep：几秒内结束
- 测试以 test #N 保留并在每次检查时重跑；新的测试窗口总是新增测试；还没通过的测试用 ### Test case:{file}%%N 重写；通过过的测试被冻结 - 修改代码而不是测试；错误的测试用第一行为 ### Test removed:N、内容为原因的窗口删除；验收测试（用户写的）永远不变

各语言 - {path} 中的标题、项目如何检查、测试如何写
PYTHON (.py)：面向对象；标题 [class, n]、[function, n]（方法也是），[[main]] = if __name__ == '__main__' 块；不要阻塞调用（input()、plt.show()）；在私有 venv 中运行，导入的包自动安装；测试 = 普通脚本，用 assert got == want, f"expected {want!r}, got {got!r}"，以项目文件夹为工作目录且在 sys.path 中（按从它开始的路径导入）；项目中的 pytest 测试也会运行
C++ (.cpp .hpp)：C++17、标准库、不要 CMake；含 int main() 的文件用 g++ -std=c++17 与所有不含 main 的源文件一起构建，所以共享代码放在 .hpp + 不含 main 的 .cpp；#pragma once；按从项目文件夹开始的路径 #include；标题 [class|struct|enum|union|function, n]，命名空间不是标题，方法在其类之下，template<...> 行属于其声明，重载需要不同名字，[[imports]] = #include 行；class/struct 部分以 ; 结尾；测试 = 带自己 main 的 .cpp（assert，或打印到 std::cerr 并 return 1），用 -I <project folder> 构建
C# (.cs)：每个文件属于可构建的 .csproj，或是单文件应用；标题 [class|struct|interface|enum|record|method|constructor, n]，命名空间不是标题，[[imports]] = using 行；测试 = Program.cs（顶层代码或 Main），失败时退出码 1 或抛异常，构建为引用 .csproj 的控制台项目：只用 public 类型，用 using 加命名空间
JAVA (.java)：Java 17+，除非创建 pom.xml 否则只用标准库；每个 public 类放在同名文件中，package = 文件夹路径（没有 pom.xml 就不要 src/）；用 javac 构建（有 pom.xml 用 mvn）；标题 [class|interface|enum|record|method|constructor, n]，重载需要不同名字，[[imports]] = 最后一个 import/package 行之后；测试 = 没有 package 行的 .java，第一个类带 main，以 java -ea -cp <classes> <file> 运行：throw new AssertionError("expected " + want + ", got " + got)
JAVASCRIPT (Node .js .mjs)：.js 用 CommonJS（require/module.exports），只有 .mjs 用 ES 模块；标题 [class|function|method, n]（const f = () => {} 是 [function, f]；类方法和函数字段是 [method, n]），[[imports]] = require/import 行；不要 readline、服务器、未清除的定时器或 stdin；测试 = 与被测文件同一模块系统的脚本，用 node:assert/strict，从 <project>/.autotest/ 运行，所以用 '../' + 路径访问项目文件
WEB (.html .css 浏览器 .js)：静态网站，从项目文件夹提供并在无头 Chromium 中打开；不要构建步骤、npm 或 CDN：用相对路径链接本地文件，模块脚本 import './x.js'；DOM 就绪后才操作；打开页面不能有未捕获错误、console.error、404 或 alert；.js 标题同 JavaScript，.html/.css 只能整文件修改；主页面是 .html 目标文件，否则是 index.html；测试 = 在页面的全新已加载副本中运行的 async 函数体（没有 Node、require、import），可用 $(sel)、$$(sel)、text(sel)、await click(sel)、await fill(sel, v)、await press(sel, 'Enter')、await sleep(ms)、await waitFor(sel 或 () => cond)、assert(c, msg)、assertEqual(got, want, msg)、mod（被测 ES 模块的导出）；像用户一样操作页面，不要重新加载或跳转
GO (.go)：带 go.mod 的模块（除非任务指定模块，否则只用标准库；绝不写 go.sum）；一个包 = 一个文件夹，以模块路径 + 文件夹导入（模块路径随项目状态给出）；被运行的程序是带 func main() 的 package main 文件夹；go build ./... 必须通过；未使用的导入/变量是错误；返回 error 值，main 之外不要 os.Exit/log.Fatal；所有标题都是顶层：[function|struct|interface|type, n] 和 [method, Receiver.n]（绝不嵌套：[[method, Cache.Get]]）；[[imports]] = 整个 import 块（modified 要发送完整块）；const/var 块和 init() 需整文件重写；测试 = package autotest 的文件，含 func TestXxx(t *testing.T) 和 t.Errorf("expected %v, got %v", want, got)，从项目文件夹以 go test -v <file> 运行：按路径导入项目包，只用导出名（package main 不能导入）
LEAN 4 (.lean)：标题 [def|theorem|structure|instance|..., n]（lemma = theorem），namespace X ... end X 中的内容都嵌套在 [namespace, X] 下，[[imports]] = 最后一个 import 之后；用 lake build（Lake 项目）或 lean <file> 检查；没有测试窗口
LATEX (.tex)：标题来自文档层级：[section, 标题]、[subsection, 标题]、环境 [theorem, 名称] 或无标题的 [proof]；替换的节点包含其 \\section{...} 行或 \\begin...\\end；%%%[] 追加到正文末尾；版式：article 12pt，使用 inputenc、amsmath、amssymb、amsthm、geometry（页边距 1in），以及 theorem、definition、lemma、example、remark、proof 环境（按 section 编号）；文字不要放在环境之外；每个 section 和环境开头写一个简短的 [标签] 或 {标签} 说明内容；简洁；不会被编译
MARKDOWN (.md) / 文本 (.txt)：只能整文件修改（newfile；modified = 完整文件；added = 追加到末尾）；Markdown 用 GitHub 风格：一个 # 标题、标题层级按顺序、代码块写明语言；文本不用 Markdown，保持文件原有版式
"""
