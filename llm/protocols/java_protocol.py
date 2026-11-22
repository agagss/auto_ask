from llm.protocols.protocol_mixin import (CODE_WINDOW_PROMPT, CODE_WINDOW_PROMPT_ZH,
                                          code_tests_prompt, code_tests_prompt_zh)


JAVA_SCRIPT_PROMPT = CODE_WINDOW_PROMPT + (
    "\n"
    "JAVA\n"
    "the code is Java 17+, standard library only unless a pom.xml is created\n"
    "every public class lives in its own file named after it; the package of a file "
    "must match its folder path relative to the project folder "
    "(package com.demo; -> com/demo/Main.java), no src/ folder unless a pom.xml is used\n"
    "use object oriented scripting as much as possible\n"
    "declarations are written [class, name], [interface, name], [enum, name], "
    "[record, name], [method, name], [constructor, name], "
    "e.g. [[class, Parser], [method, run]]; "
    "overloaded methods share one title, give them unique names; "
    "[[imports]] adds import lines after the last import (or the package line)\n"
)


JAVA_TESTS_PROMPT = code_tests_prompt("Java", (
    "one .java file without a package line whose first top-level class has "
    "public static void main(String[] args)\n"
    "it is run as java -ea -cp <compiled project classes> <test file>, so "
    "import project classes by their package; check with if + "
    "throw new AssertionError(\"expected \" + want + \", got \" + got) "
    "(assert also works, -ea is on)\n"
))


JAVA_AGENT_PROMPT = JAVA_SCRIPT_PROMPT + JAVA_TESTS_PROMPT


# Chinese version (shown by the GUI in 中文 mode); the reply-format keywords stay English.
JAVA_SCRIPT_PROMPT_ZH = CODE_WINDOW_PROMPT_ZH + (
    "\n"
    "JAVA\n"
    "代码为 Java 17+，除非创建了 pom.xml，否则只使用标准库\n"
    "每个 public 类放在以它命名的单独文件中；文件的 package 必须与它相对于项目文件夹的"
    "路径一致（package com.demo; -> com/demo/Main.java），除非使用 pom.xml，否则不要 src/ "
    "文件夹\n"
    "尽可能使用面向对象的写法\n"
    "声明写作 [class, name]、[interface, name]、[enum, name]、[record, name]、"
    "[method, name]、[constructor, name]，例如 [[class, Parser], [method, run]]；"
    "重载方法共用一个标题，请给它们不同的名字；"
    "[[imports]] 在最后一个 import（或 package 行）之后添加 import 行\n"
)


JAVA_TESTS_PROMPT_ZH = code_tests_prompt_zh("Java", (
    "一个没有 package 行的 .java 文件，其第一个顶层类带有 "
    "public static void main(String[] args)\n"
    "它以 java -ea -cp <compiled project classes> <test file> 的方式运行，所以按 package "
    "导入项目类；用 if + throw new AssertionError(\"expected \" + want + \", got \" + got) "
    "检查（assert 也可以，-ea 已开启）\n"
))


JAVA_AGENT_PROMPT_ZH = JAVA_SCRIPT_PROMPT_ZH + JAVA_TESTS_PROMPT_ZH
