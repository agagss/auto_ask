from llm.protocols.protocol_mixin import (CODE_WINDOW_PROMPT, CODE_WINDOW_PROMPT_ZH,
                                          code_tests_prompt, code_tests_prompt_zh)


CPP_SCRIPT_PROMPT = CODE_WINDOW_PROMPT + (
    "\n"
    "C++\n"
    "the code is C++17, standard library only, no CMake/Makefile needed\n"
    "the file that is run (a source file with int main()) is compiled and "
    "linked together with every other project source file that has no main, "
    "so put shared code in headers (.hpp) and sources (.cpp) without a main\n"
    "#include project headers by their path from the project folder or from "
    "the including file; guard every header with #pragma once\n"
    "use object oriented scripting as much as possible\n"
    "declarations are written [class, name], [struct, name], [enum, name], "
    "[union, name], [function, name], e.g. [[class, Parser], [function, run]]; "
    "namespaces are not part of a title; methods are [function, name] under "
    "their class, define them inside the class body when possible; a "
    "template<...> header belongs to its declaration; overloaded functions "
    "share one title, give them unique names; int main() is [function, main]; "
    "[[imports]] means the #include lines\n"
    "a modified/added class or struct ends with its ;\n"
)


CPP_TESTS_PROMPT = code_tests_prompt("C++", (
    "a .cpp file with its own int main() that checks with if tests "
    "(print expected and got to std::cerr, then return 1) or assert from <cassert>\n"
    "it is compiled with every project source file that has no main and with "
    "-I <project folder>, so #include project headers by their path from the "
    "project folder, e.g. #include \"geometry/shape.hpp\"\n"
))


CPP_AGENT_PROMPT = CPP_SCRIPT_PROMPT + CPP_TESTS_PROMPT


# Chinese version (shown by the GUI in 中文 mode); the reply-format keywords stay English.
CPP_SCRIPT_PROMPT_ZH = CODE_WINDOW_PROMPT_ZH + (
    "\n"
    "C++\n"
    "代码为 C++17，只使用标准库，不需要 CMake/Makefile\n"
    "被运行的文件（含 int main() 的源文件）会与项目中所有不含 main 的源文件一起编译链接，"
    "所以把共享代码放在头文件（.hpp）和不含 main 的源文件（.cpp）中\n"
    "按从项目文件夹或从包含它的文件开始的路径 #include 项目头文件；每个头文件都用 "
    "#pragma once 保护\n"
    "尽可能使用面向对象的写法\n"
    "声明写作 [class, name]、[struct, name]、[enum, name]、[union, name]、"
    "[function, name]，例如 [[class, Parser], [function, run]]；"
    "命名空间不属于标题；方法是其类之下的 [function, name]，尽量定义在类体内；"
    "template<...> 头属于其声明；重载函数共用一个标题，请给它们不同的名字；"
    "int main() 是 [function, main]；[[imports]] 表示 #include 行\n"
    "被修改/添加的 class 或 struct 以它的 ; 结尾\n"
)


CPP_TESTS_PROMPT_ZH = code_tests_prompt_zh("C++", (
    "一个带自己的 int main() 的 .cpp 文件，用 if 检查（把期望值和实际值打印到 std::cerr，"
    "然后 return 1），或使用 <cassert> 中的 assert\n"
    "它与项目中所有不含 main 的源文件一起编译，并带有 -I <project folder>，所以按从项目"
    "文件夹开始的路径 #include 项目头文件，例如 #include \"geometry/shape.hpp\"\n"
))


CPP_AGENT_PROMPT_ZH = CPP_SCRIPT_PROMPT_ZH + CPP_TESTS_PROMPT_ZH
