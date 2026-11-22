from llm.protocols.protocol_mixin import (CODE_WINDOW_PROMPT, CODE_WINDOW_PROMPT_ZH,
                                          code_tests_prompt, code_tests_prompt_zh)


PYTHON_SCRIPT_PROMPT = CODE_WINDOW_PROMPT + (
    "\n"
    "PYTHON\n"
    "use object oriented scripting as much as possible\n"
    "declarations are written [class, name] and [function, name] (methods too), "
    "e.g. [[class, Parser], [function, run]]; "
    "[[main]] is the if __name__ == '__main__' block\n"
    "avoid blocking calls in project code, such as plt.show() or input()\n"
)


PYTHON_TESTS_PROMPT = code_tests_prompt("Python", (
    "a plain Python script (no pytest/unittest needed) that checks with assert, "
    "e.g. assert got == want, f\"expected {want!r}, got {got!r}\"\n"
    "it runs with the project folder as working directory and on sys.path, so "
    "import project code by its path from there, e.g. "
    "from agents.cpp_agent import CppAgent\n"
))


PYTHON_AGENT_PROMPT = PYTHON_SCRIPT_PROMPT + PYTHON_TESTS_PROMPT


# Chinese version (shown by the GUI in 中文 mode); the reply-format keywords stay English.
PYTHON_SCRIPT_PROMPT_ZH = CODE_WINDOW_PROMPT_ZH + (
    "\n"
    "PYTHON\n"
    "尽可能使用面向对象的写法\n"
    "声明写作 [class, name] 和 [function, name]（方法也是），"
    "例如 [[class, Parser], [function, run]]；"
    "[[main]] 表示 if __name__ == '__main__' 块\n"
    "项目代码中避免阻塞调用，例如 plt.show() 或 input()\n"
)


PYTHON_TESTS_PROMPT_ZH = code_tests_prompt_zh("Python", (
    "一个普通的 Python 脚本（不需要 pytest/unittest），用 assert 检查，"
    "例如 assert got == want, f\"expected {want!r}, got {got!r}\"\n"
    "它以项目文件夹为工作目录运行，并且项目文件夹在 sys.path 中，所以按从项目文件夹开始的"
    "路径导入项目代码，例如 from agents.cpp_agent import CppAgent\n"
))


PYTHON_AGENT_PROMPT_ZH = PYTHON_SCRIPT_PROMPT_ZH + PYTHON_TESTS_PROMPT_ZH
