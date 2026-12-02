from llm.protocols.protocol_mixin import (CODE_WINDOW_PROMPT, CODE_WINDOW_PROMPT_ZH,
                                          code_tests_prompt, code_tests_prompt_zh)


CSHARP_SCRIPT_PROMPT = CODE_WINDOW_PROMPT + (
    "\n"
    "C#\n"
    "the code is C#; every file you create must belong to a buildable "
    "project (with a .csproj) or be a single self-contained file-based app\n"
    "use object oriented scripting as much as possible\n"
    "declarations are written [class, name], [struct, name], [interface, name], "
    "[enum, name], [record, name], [method, name], [constructor, name], "
    "e.g. [[class, Calculator], [method, Add]]; namespaces are not part of a "
    "title; [[imports]] adds using lines after the last using\n"
)


CSHARP_TESTS_PROMPT = code_tests_prompt("C#", (
    "a Program.cs (top-level statements or a Main) that checks with if + "
    "Console.Error.WriteLine($\"expected {want}, got {got}\") and "
    "Environment.Exit(1), or throws\n"
    "it is built as a separate console project that references the project's "
    ".csproj (or, without one, compiles the project's .cs files that have no "
    "entry point), so use only public types and add the project's namespaces "
    "with using\n"
    "in a Godot project (using Godot;) the test runs without the engine or a SceneTree: "
    "never create or call Godot objects (Node, GD.Print, GetNode ...), test plain C# logic only\n"
))


CSHARP_AGENT_PROMPT = CSHARP_SCRIPT_PROMPT + CSHARP_TESTS_PROMPT


# Chinese version (shown by the GUI in 中文 mode); the reply-format keywords stay English.
CSHARP_SCRIPT_PROMPT_ZH = CODE_WINDOW_PROMPT_ZH + (
    "\n"
    "C#\n"
    "代码为 C#；你创建的每个文件都必须属于一个可构建的项目（带 .csproj），或者是一个"
    "独立的单文件应用\n"
    "尽可能使用面向对象的写法\n"
    "声明写作 [class, name]、[struct, name]、[interface, name]、[enum, name]、"
    "[record, name]、[method, name]、[constructor, name]，"
    "例如 [[class, Calculator], [method, Add]]；命名空间不属于标题；"
    "[[imports]] 在最后一个 using 之后添加 using 行\n"
)


CSHARP_TESTS_PROMPT_ZH = code_tests_prompt_zh("C#", (
    "一个 Program.cs（顶层语句或 Main），用 if + "
    "Console.Error.WriteLine($\"expected {want}, got {got}\") 和 Environment.Exit(1) 检查，"
    "或者抛出异常\n"
    "它被构建为一个单独的控制台项目，引用项目的 .csproj（没有 .csproj 时，编译项目中"
    "没有入口点的 .cs 文件），所以只使用 public 类型，并用 using 添加项目的命名空间\n"
    "在 Godot 项目（using Godot;）中，测试运行时没有引擎和 SceneTree："
    "不要创建或调用 Godot 对象（Node、GD.Print、GetNode 等），只测试纯 C# 逻辑\n"
))


CSHARP_AGENT_PROMPT_ZH = CSHARP_SCRIPT_PROMPT_ZH + CSHARP_TESTS_PROMPT_ZH
