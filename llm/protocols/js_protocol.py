from llm.protocols.protocol_mixin import (CODE_WINDOW_PROMPT, CODE_WINDOW_PROMPT_ZH,
                                          code_tests_prompt, code_tests_prompt_zh)


JS_SCRIPT_PROMPT = CODE_WINDOW_PROMPT + (
    "\n"
    "JAVASCRIPT\n"
    "the code is JavaScript for Node.js, use CommonJS (require / module.exports) "
    "in .js files, ES modules only in .mjs files\n"
    "use object oriented scripting as much as possible\n"
    "declarations are written [class, name], [function, name], [method, name]; "
    "a `const f = () => {}` / `= function(){}` binding is [function, f]; "
    "class methods and function-valued class fields are [method, name], "
    "e.g. [[class, Parser], [method, run]]; "
    "[[imports]] adds require/import lines after the last one\n"
    "avoid blocking or never-ending code: no readline, servers, open timers or "
    "intervals, no process.stdin\n"
)


JS_TESTS_PROMPT = code_tests_prompt("Node.js", (
    "a script in the same module system as the file under test (require for "
    ".js, import for .mjs or when package.json has \"type\": \"module\"), "
    "checking with node:assert/strict, e.g. "
    "const assert = require('node:assert/strict'); assert.equal(got, want)\n"
    "it runs from <project>/.autotest/, so reach project files with '../' plus "
    "their path from the project folder, e.g. require('../src/calc.js')\n"
))


JS_AGENT_PROMPT = JS_SCRIPT_PROMPT + JS_TESTS_PROMPT


# Chinese version (shown by the GUI in 中文 mode); the reply-format keywords stay English.
JS_SCRIPT_PROMPT_ZH = CODE_WINDOW_PROMPT_ZH + (
    "\n"
    "JAVASCRIPT\n"
    "代码为运行在 Node.js 上的 JavaScript，.js 文件使用 CommonJS（require / module.exports），"
    "只有 .mjs 文件使用 ES 模块\n"
    "尽可能使用面向对象的写法\n"
    "声明写作 [class, name]、[function, name]、[method, name]；"
    "`const f = () => {}` / `= function(){}` 这种绑定是 [function, f]；"
    "类方法和值为函数的类字段是 [method, name]，例如 [[class, Parser], [method, run]]；"
    "[[imports]] 在最后一个 require/import 之后添加 require/import 行\n"
    "避免阻塞或永不结束的代码：不要 readline、服务器、未清除的定时器或 interval，"
    "不要 process.stdin\n"
)


JS_TESTS_PROMPT_ZH = code_tests_prompt_zh("Node.js", (
    "一个与被测文件使用相同模块系统的脚本（.js 用 require；.mjs 或 package.json 中有 "
    "\"type\": \"module\" 时用 import），用 node:assert/strict 检查，例如 "
    "const assert = require('node:assert/strict'); assert.equal(got, want)\n"
    "它从 <project>/.autotest/ 运行，所以用 '../' 加上从项目文件夹开始的路径访问项目文件，"
    "例如 require('../src/calc.js')\n"
))


JS_AGENT_PROMPT_ZH = JS_SCRIPT_PROMPT_ZH + JS_TESTS_PROMPT_ZH
