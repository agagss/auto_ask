"""
text_doc_protocol.py - reply format of the Markdown and Text agents.

These file types have no declarations to locate, so every change is a WHOLE file:
a new file, a complete rewrite, or text appended at the end. The headers are the
code agents' ones (CODE_HEADER_RE reads them), without %%% hierarchy paths.
"""
from llm.protocols.protocol_mixin import FINISH_PROMPT, FINISH_PROMPT_ZH

# Extra files are always sent whole here (no structure tree, no [kind, name]).
DOC_EXTRA_FILE_PROMPT = (
    "if you need to see existing files, send back ONE window and nothing else; every "
    "line of it starts with ### extra file needed: and names exactly ONE file (path "
    "relative to the project folder); several files = several lines, e.g.\n"
    "### extra file needed: docs/setup.md\n"
    "### extra file needed: notes/todo.txt\n"
    "each file is sent to you complete\n"
    "only ask for files that the structure of the target folder lists; a file it does "
    "not list does not exist yet: create it with ### This is a newfile code instead\n"
)

DOC_EXTRA_FILE_PROMPT_ZH = (
    "如果你需要查看已有文件，只发回一个窗口、不要发送其他内容；窗口中每一行都以 "
    "### extra file needed: 开头，并且恰好写一个文件（相对于项目文件夹的路径）；多个文件 = 多行，例如\n"
    "### extra file needed: docs/setup.md\n"
    "### extra file needed: notes/todo.txt\n"
    "每个文件都会完整地发给你\n"
    "只请求目标文件夹结构中列出的文件；没有列出的文件还不存在：请改用 "
    "### This is a newfile code 创建它\n"
)


def whole_file_prompt(kind: str, style_rules: str) -> str:
    """
    Inputs: kind (str) - the document type, e.g. "Markdown"; style_rules (str) -
    newline-terminated lines on how that type is written.
    Output: str - the English agent prompt: one window per file, whole-file headers
    only (newfile / modified / added at the end), extra-file and finish replies, then
    the style rules.
    """
    return (
        "For your following answer throughout the chat use exactly this reply format.\n"
        "\n"
        "REPLY FORMAT\n"
        f"you edit {kind} files; reply only with code windows (``` fenced blocks), "
        "write nothing outside them\n"
        "one window holds exactly one file; several files = several windows\n"
        "a window opens with a bare ``` line (nothing after the backticks); the very "
        "next line, INSIDE the window, is its header; the rest of the window is the "
        "content and is copied into the file verbatim, e.g.\n"
        "```\n"
        "### This is a newfile code:docs/guide.md\n"
        "''' README: what this file is and what changed '''\n"
        "...the complete file...\n"
        "```\n"
        "if the content has a line starting with ``` (e.g. a fenced block inside "
        "Markdown), open and close the window with more backticks than any run inside "
        "it, e.g. ````\n"
        "inside content never start a line with '### This is a' (indent it), so it is "
        "never read as a header\n"
        "paths are relative to the project folder, default base dir is ./\n"
        "\n"
        "HEADERS (whole files only - there are no section paths, never use %%%)\n"
        "### This is a newfile code:{full_filename}\n"
        "  a new file; content = the complete file\n"
        "### This is a modified code:{full_filename}\n"
        "  a rewrite; content = the COMPLETE new file, every unchanged line included "
        "(never send only the changed part, never write '...rest unchanged')\n"
        "### This is an added code:{full_filename}\n"
        "  text appended at the end of an existing file; content = only the new text\n"
        "right under the header put a short README wrapped by ''' {readme} ''' (it is "
        "not written into the file), then the content\n"
        "when you modify a file, keep all unrelated content exactly as it is\n"
        "\n"
        "CONTROL REPLIES (the whole reply is this one window)\n"
    ) + DOC_EXTRA_FILE_PROMPT + FINISH_PROMPT + "\n" + style_rules


def whole_file_prompt_zh(kind: str, style_rules: str) -> str:
    """
    Inputs: kind (str) - the document type, e.g. "Markdown"; style_rules (str) -
    newline-terminated Chinese lines on how that type is written.
    Output: str - the Chinese agent prompt, same rules as whole_file_prompt (every
    ### header and ''' README ''' stays English: the parser reads them).
    """
    return (
        "在本对话接下来的所有回答中都严格使用以下回复格式。\n"
        "\n"
        "回复格式（REPLY FORMAT）\n"
        f"你编辑 {kind} 文件；只用代码窗口（``` 围起来的代码块）回复，窗口之外不要写任何内容\n"
        "一个窗口只放恰好一个文件；多个文件 = 多个窗口\n"
        "窗口以单独的 ``` 行开始（反引号后面什么都没有）；紧接着的下一行、也就是窗口内部的第一行，"
        "是它的标题行；窗口其余部分是内容，会被原样复制到文件中，例如\n"
        "```\n"
        "### This is a newfile code:docs/guide.md\n"
        "''' README: 这个文件是什么、改了什么 '''\n"
        "...完整的文件...\n"
        "```\n"
        "如果内容中有以 ``` 开头的行（例如 Markdown 中的代码块），就用比内容中任何一串反引号都多的"
        "反引号来开始和结束这个窗口，例如 ````\n"
        "内容中绝不要有以 '### This is a' 开头的行（请缩进），这样它就永远不会被当作标题行\n"
        "路径相对于项目文件夹，默认基础目录是 ./\n"
        "\n"
        "标题行（HEADERS，保持英文原样；只处理整个文件 - 没有章节路径，绝不要使用 %%%）\n"
        "### This is a newfile code:{full_filename}\n"
        "  新文件；内容 = 完整的文件\n"
        "### This is a modified code:{full_filename}\n"
        "  重写；内容 = 完整的新文件，包括所有未改动的行（绝不要只发改动部分，"
        "绝不要写“...其余不变”）\n"
        "### This is an added code:{full_filename}\n"
        "  追加到已有文件末尾的文字；内容 = 只有新增的文字\n"
        "在标题行之下先放一个用 ''' {readme} ''' 包住的简短 README（它不会写入文件），然后是内容\n"
        "修改文件时，所有无关内容保持原样\n"
        "\n"
        "控制回复（CONTROL REPLIES，整个回复就是这一个窗口）\n"
    ) + DOC_EXTRA_FILE_PROMPT_ZH + FINISH_PROMPT_ZH + "\n" + style_rules


MARKDOWN_STYLE = (
    "MARKDOWN\n"
    "write GitHub-flavoured Markdown: one # title, then ## / ### headings in order "
    "(never skip a level), short paragraphs, lists for steps and options, tables only "
    "for real comparisons, fenced code blocks with a language tag, relative links to "
    "other files of the project\n"
)

MARKDOWN_STYLE_ZH = (
    "MARKDOWN\n"
    "使用 GitHub 风格的 Markdown：一个 # 标题，然后按顺序使用 ## / ### 标题（不要跳级），"
    "段落简短，步骤和选项用列表，只有真正的比较才用表格，代码块写明语言，"
    "链接项目中的其他文件时用相对路径\n"
)

TEXT_STYLE = (
    "PLAIN TEXT\n"
    "write plain text: no Markdown syntax (no #, **, backticks or tables) unless the "
    "file already uses it; keep the file's existing line endings, indentation, "
    "line width and layout\n"
)

TEXT_STYLE_ZH = (
    "纯文本（PLAIN TEXT）\n"
    "写纯文本：不要使用 Markdown 语法（不要 #、**、反引号或表格），除非文件本来就在用；"
    "保持文件原有的换行方式、缩进、行宽和版式\n"
)

MARKDOWN_AGENT_PROMPT = whole_file_prompt("Markdown (.md)", MARKDOWN_STYLE)
MARKDOWN_AGENT_PROMPT_ZH = whole_file_prompt_zh("Markdown (.md)", MARKDOWN_STYLE_ZH)
TEXT_AGENT_PROMPT = whole_file_prompt("plain-text (.txt)", TEXT_STYLE)
TEXT_AGENT_PROMPT_ZH = whole_file_prompt_zh("纯文本 (.txt)", TEXT_STYLE_ZH)
