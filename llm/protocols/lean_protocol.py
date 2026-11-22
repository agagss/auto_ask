from llm.protocols.protocol_mixin import BASE_AGENT_PROMPT, BASE_AGENT_PROMPT_ZH


LEAN_SCRIPT_PROMPT = BASE_AGENT_PROMPT + (
    "the code is Lean 4 (.lean files), declarations are written "
    "[def, name], [theorem, name], [structure, name], [instance, name], ... "
    "(lemma counts as theorem), and everything inside "
    "namespace X ... end X is nested under [namespace, X], "
    "e.g. [[namespace, Geo], [theorem, add_comm]]\n"
    "if you modify one of the part, add the following at the very first line:\n"
    "### This is a modified code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "e.g. if modify class{Parser}/func{run}"
    "then nested_hirearchy_list=[[class, Parser], [function, run]]\n"
    "if you add sth after one of the part, add the following at the very first line:\n"
    "### This is an added code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "if you delete one of the part, add the following at the very first line "
    "and nothing below it:\n"
    "### This is a deleted code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "copy every title exactly as shown in the structure tree, start from the "
    "top-level declaration and include every enclosing declaration, "
    "never use line numbers\n"
    "nested_hirearchy_list=[] in an added code appends at the end of the file, "
    "[[imports]] adds import lines after the last import (imports stay at the top of the file)\n"
    "a modified/added code body is the COMPLETE declaration with its normal indentation\n"
    "nothing should be added before ### like % ~ ...,"

    "above is plain text, don't add any other characters"

    "then below the above meta, give the source code, start with a README section "
    "(wrap by ''' {readme} ''')\n"

    "if a file needs rewriting in full, use ### This is a modified code:{full_filename} "
    "(reminder: no %%% part here), then the complete file\n"

    "if many parts or files need changing, repeat the full ### header and README "
    "before each one, all inside one code window\n"

    "if modifying an existing file, preserve all unrelated content\n"

    "if you are very sure that the error can't be fixed by just modifying script,"
    "just send back a window start with ### external action needed: "
    "\\n Problem: {summary of the problem}"
    "\\n Action:{the neededaction described}"
    "send nothing else\n"
)

LEAN_AGENT_PROMPT = LEAN_SCRIPT_PROMPT


# Chinese version (shown by the GUI in 中文 mode); the reply-format keywords stay English.
LEAN_SCRIPT_PROMPT_ZH = BASE_AGENT_PROMPT_ZH + (
    "代码为 Lean 4（.lean 文件），声明写作 "
    "[def, name]、[theorem, name]、[structure, name]、[instance, name] ……"
    "（lemma 算作 theorem），namespace X ... end X 中的所有内容都嵌套在 [namespace, X] 之下，"
    "例如 [[namespace, Geo], [theorem, add_comm]]\n"
    "如果你修改其中某一部分，在第一行加上：\n"
    "### This is a modified code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "例如修改 class{Parser}/func{run} 时，"
    "nested_hirearchy_list=[[class, Parser], [function, run]]\n"
    "如果你在某一部分之后添加内容，在第一行加上：\n"
    "### This is an added code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "如果你删除某一部分，在第一行加上以下内容，其下不写任何东西：\n"
    "### This is a deleted code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "每个标题都按结构树中显示的原样复制，从顶层声明开始，包括每一个外层声明，"
    "绝不要使用行号\n"
    "added code 中 nested_hirearchy_list=[] 表示追加到文件末尾，"
    "[[imports]] 表示在最后一个 import 之后添加 import 行（import 保持在文件顶部）\n"
    "modified/added code 的内容是完整的声明，保持正常缩进\n"
    "### 之前不能有任何字符（例如 % ~ ...），以上是纯文本，不要添加任何其他字符\n"
    "在上述标题行之下给出源代码，开头是一个 README 部分（用 ''' {readme} ''' 包住）\n"
    "如果某个文件需要整体重写，使用 ### This is a modified code:{full_filename}"
    "（注意：这里没有 %%% 部分），然后给出完整的文件\n"
    "如果有多个部分或文件需要修改，每一个之前都重复完整的 ### 标题行和 README，"
    "全部放在一个代码窗口中\n"
    "修改已有文件时，保留所有无关内容\n"
    "如果你非常确定错误无法仅通过修改脚本来修复，"
    "只发回一个以 ### external action needed: 开头的窗口，格式为 "
    "\\n Problem: {summary of the problem}"
    "\\n Action:{the neededaction described}"
    "（Problem: 和 Action: 保持英文），不要发送其他内容\n"
)

LEAN_AGENT_PROMPT_ZH = LEAN_SCRIPT_PROMPT_ZH
