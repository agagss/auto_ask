import re

from local.data_preview import MAX_JSON_ITEMS, MAX_ROW_DISPLAY

FINISH_PROMPT = (
    "if you are very sure the task is fully done and nothing more needs changing,"
    "just send back a window start with ### task finished: {one-line summary}, "
    "send nothing else\n"
)

# Chinese version (the ### header stays English: the parser reads it).
FINISH_PROMPT_ZH = (
    "如果你非常确定任务已全部完成、不再需要任何修改，"
    "只发回一个以 ### task finished: {one-line summary} 开头的窗口，"
    "不要发送其他任何内容\n"
)

# The LLM must not use its own tools (code execution, Canvas / artifacts, file
# creation, web search): whatever it makes there never reaches the project, and the
# reply then holds only a summary, so nothing is applied. Part of every agent prompt.
NO_TOOLS_PROMPT = (
    "NO TOOLS\n"
    "never use your own tools in this chat: no code execution (Python, code "
    "interpreter, analysis), no Canvas, canvas or artifacts, no file creation, "
    "uploads or download links, no web search; never write, run or test code on "
    "your side\n"
    "everything goes in the reply text itself, in exactly the required format: a tool, "
    "panel or file of yours never reaches my project, so a reply that only "
    "describes changes made there changes nothing\n"
    "I build, run and test the project after every reply and send you the result: "
    "never say tests pass, and never mark a checklist item done, for code that is "
    "not in your code windows\n"
)

NO_TOOLS_PROMPT_ZH = (
    "禁止使用工具（NO TOOLS）\n"
    "在本对话中绝不要使用你自己的工具：不要代码执行（Python、代码解释器、分析工具），"
    "不要 Canvas、画布或 artifacts，不要创建文件、上传或下载链接，不要网页搜索；"
    "绝不要在你那边编写、运行或测试代码\n"
    "所有内容都直接写在回复文本中，严格按要求的格式：你的工具、面板或文件永远不会到达我的"
    "项目，所以只描述在那里所做修改的回复不会改变任何东西\n"
    "每次回复后由我编译、运行并测试项目，再把结果发给你：对不在你代码窗口中的代码，"
    "绝不要说测试通过，也绝不要把清单项标为 done\n"
)

# Data files (local/data_preview.py, local/table_helper.py): what "file summary" and
# "file content" give for them. Part of NEED_PROMPT and of the combined prompt.
DATA_FILES_RULE = (
    "DATA FILES (.csv .tsv .xlsx .xlsm .parquet .json .jsonl .ndjson, databases .duckdb "
    ".sqlite .db) never come raw: file summary gives a table's sheets / tables with row "
    "counts, columns and types, or a JSON file's merged key tree (every key chain once, "
    "how often it occurs, its value types; the items of an array are merged); file "
    "content gives a table's rows - all of them when it has at most "
    + str(MAX_ROW_DISPLAY) + ", else the first " + str(MAX_ROW_DISPLAY) + " with a note "
    "- and a JSON file whole when it holds at most " + str(MAX_JSON_ITEMS) + " values, "
    "else one example per key chain with a note; for other rows or values send a "
    "table query\n"
)

DATA_FILES_RULE_ZH = (
    "数据文件（DATA FILES：.csv .tsv .xlsx .xlsm .parquet .json .jsonl .ndjson，数据库 "
    ".duckdb .sqlite .db）从不原样发送：file summary 给出表格的工作表/表及其行数、列和类型，或 "
    "JSON 文件合并后的键树（每条键链一次，带出现次数和值类型；数组的元素被合并）；file content "
    "给出表格的行——不超过 " + str(MAX_ROW_DISPLAY) + " 行时全部给出，否则给出前 "
    + str(MAX_ROW_DISPLAY) + " 行并附说明——以及 JSON 文件：不超过 " + str(MAX_JSON_ITEMS)
    + " 个值时完整给出，否则每条键链给一个示例并附说明；需要其他行或值时发送表格查询\n"
)

# One line for the combined prompt's ### I need entry.
DATA_FILES_SHORT = (
    "data files (.csv .tsv .xlsx .parquet .json .jsonl, databases) never come raw: file "
    "summary: {file} = a table's sheets / tables, row counts, columns and types, or a "
    "JSON file's merged key tree (each key chain once with how often it occurs; array "
    "items merged); file content: {file} = a table's rows (all when at most "
    + str(MAX_ROW_DISPLAY) + ", else the first " + str(MAX_ROW_DISPLAY) + " with a note) "
    "or a JSON file (whole when at most " + str(MAX_JSON_ITEMS) + " values, else one "
    "example per key chain with a note); other files with no hierarchy (.txt .yml "
    "config) always come whole"
)

DATA_FILES_SHORT_ZH = (
    "数据文件（.csv .tsv .xlsx .parquet .json .jsonl、数据库）从不原样发送：file summary: "
    "{file} = 表格的工作表/表、行数、列和类型，或 JSON 文件合并后的键树（每条键链一次，带出现"
    "次数；数组元素合并）；file content: {file} = 表格的行（不超过 " + str(MAX_ROW_DISPLAY)
    + " 行时全部，否则前 " + str(MAX_ROW_DISPLAY) + " 行并附说明）或 JSON 文件（不超过 "
    + str(MAX_JSON_ITEMS) + " 个值时完整，否则每条键链一个示例并附说明）；其他没有层级的文件"
    "（.txt .yml 配置文件）总是整个发送"
)

# What I send and what the LLM may ask for: every item has ONE name, used both in
# the LLM's request ("### I need: <item>") and in my answer ("### This is my <item>:").
# ReplyProtocol.parse_extra_file_request reads the requests (the old
# "### extra file needed: <file>" line is still accepted); ChatSession.upload_local_files
# answers them. After the first task message only what is asked for is sent, and after
# a failed check only "### This is my current error:" (plus short notes).
NEED_PROMPT = (
    "ASKING FOR THINGS\n"
    "my messages use these headings, one per item:\n"
    "### This is my folder hierarchy:  the project's folders and files\n"
    "### This is my file hierarchy: {full_filename}  the file's declarations / "
    "sections / headings ('|_ [kind, name]' lines, indented by nesting, with line "
    "ranges and sizes)\n"
    "### This is my file content: {full_filename}  the file (or the parts you asked for)\n"
    "### This is my file summary: {full_filename}  a data file's structure (see DATA FILES)\n"
    "### This is my session task:  the task of this chat\n"
    "### This is my current task list:  your task checklist as I have it\n"
    "### This is my current error:  what failed when I checked the project\n"
    "### This is my full traceback:  the whole traceback of the last Python error\n"
    "the first task message holds my folder hierarchy and the session task; after it I "
    "send only what you ask for, and after a failed check only my current error - so "
    "ask for anything else you need\n"
    "to ask, send back ONE window and nothing else; every line of it is one request:\n"
    "### I need: folder hierarchy\n"
    "### I need: file hierarchy: {full_filename}\n"
    "### I need: file content: {full_filename}\n"
    "### I need: file content: {full_filename}: [kind, name][kind, name], [kind, name]\n"
    "### I need: file summary: {full_filename}   (data files only, see DATA FILES)\n"
    "### I need: session task\n"
    "### I need: current task list\n"
    "### I need: full traceback   (a Python error I sent is shortened to the project's "
    "frames; this gives the whole traceback, library frames too)\n"
    "several things = several lines, one per line; paths are relative to the project "
    "folder; for parts, copy each title exactly from the file hierarchy: adjacent "
    "brackets are one nested declaration, outer first, a comma separates different "
    "declarations of the same file, e.g.\n"
    "### I need: file hierarchy: utils/helpers.py\n"
    "### I need: file content: utils/helpers.py: [class, Parser][function, parse], [function, helper]\n"
    "### I need: file content: main.py\n"
    + DATA_FILES_RULE +
    "a file with no hierarchy that is no data file (.txt .yml .ini, config files) always "
    "comes whole; only ask for files my folder hierarchy lists: a file it does not list does "
    "not exist yet, so create it with ### This is a newfile code instead (when the "
    "folder is empty, create every file you need right away)\n"
)

NEED_PROMPT_ZH = (
    "请求信息（ASKING FOR THINGS）\n"
    "我的消息使用以下标题，每项一个（标题保持英文原样）：\n"
    "### This is my folder hierarchy:  项目的文件夹和文件\n"
    "### This is my file hierarchy: {full_filename}  文件中的声明/章节/标题（'|_ [kind, name]' "
    "行，按嵌套缩进，带行号范围和大小）\n"
    "### This is my file content: {full_filename}  文件内容（或你请求的部分）\n"
    "### This is my file summary: {full_filename}  数据文件的结构（见 DATA FILES）\n"
    "### This is my session task:  本对话的任务\n"
    "### This is my current task list:  我这里记录的你的任务清单\n"
    "### This is my current error:  我检查项目时失败的内容\n"
    "### This is my full traceback:  上一次 Python 错误的完整 traceback\n"
    "第一条任务消息包含我的文件夹层级和本次任务；之后我只发送你请求的内容，检查失败后只发送"
    "当前错误——所以你需要的其他信息都要主动请求\n"
    "请求时只发回一个窗口、不要发送其他内容；窗口中每一行是一个请求：\n"
    "### I need: folder hierarchy\n"
    "### I need: file hierarchy: {full_filename}\n"
    "### I need: file content: {full_filename}\n"
    "### I need: file content: {full_filename}: [kind, name][kind, name], [kind, name]\n"
    "### I need: file summary: {full_filename}   （仅限数据文件，见 DATA FILES）\n"
    "### I need: session task\n"
    "### I need: current task list\n"
    "### I need: full traceback   （我发送的 Python 错误只保留项目文件中的帧；这会给出完整的 "
    "traceback，包括库内部的帧）\n"
    "多个请求 = 多行，每行一个；路径相对于项目文件夹；请求部分内容时，每个标题都从文件层级中"
    "原样复制：相邻的方括号表示一个嵌套声明，外层在前，逗号分隔同一文件中的不同声明，例如\n"
    "### I need: file hierarchy: utils/helpers.py\n"
    "### I need: file content: utils/helpers.py: [class, Parser][function, parse], [function, helper]\n"
    "### I need: file content: main.py\n"
    + DATA_FILES_RULE_ZH +
    "不是数据文件且没有层级的文件（.txt .yml .ini、配置文件）总是整个发送；只请求我的文件夹层级中"
    "列出的文件：没有列出的文件还不存在，请用 ### This is a newfile code 创建它（文件夹为空时，"
    "立即创建你需要的所有文件）\n"
)

# Old names, kept for code that imports them.
EXTRA_FILE_PROMPT = NEED_PROMPT
EXTRA_FILE_PROMPT_ZH = NEED_PROMPT_ZH

EXTERNAL_ACTION_PROMPT = (
    "if you are very sure that the error can't be fixed by just modifying script, such as sudo install some pkg,"
    "just send back a window start with ### external action needed: "
    "\\n Problem: {summary of the problem}"
    "\\n Action:{the neededaction described}"
    "send nothing else\n"
    "you never build, run or test anything yourself: after every reply I build and "
    "run the project and its tests and send you the result, so never ask for an "
    "external action just to test the code; a control window "
    "is the whole reply, never one window among code windows\n"
)

EXTERNAL_ACTION_PROMPT_ZH = (
    "如果你非常确定错误无法仅通过修改脚本来修复，例如 sudo install some pkg，"
    "只发回一个以 ### external action needed: 开头的窗口，格式为 "
    "\\n Problem: {summary of the problem}"
    "\\n Action:{the neededaction described}"
    "（Problem: 和 Action: 保持英文，后面的内容可以用中文），不要发送其他内容\n"
    "你从不自己编译、运行或测试任何东西：每次回复后由我编译并运行项目及其测试，再把结果"
    "发给你，所以绝不要仅仅为了测试代码而请求外部操作；控制窗口就是整个回复，"
    "绝不能与代码窗口混在一起\n"
)

# The task checklist: the LLM ends every working reply with it; the agent saves
# it to log/<time>/task_checklist.json and only succeeds once every item is done.
CHECKLIST_PROMPT = (
    "\n"
    "TASK CHECKLIST\n"
    "end every reply that sends code or tests, and the ### task finished reply, "
    "with one more window, the LAST one, whose header (first line inside it) is:\n"
    "### This is current task_checklist.json\n"
    "content = one JSON object, no README: each key is one short task item, each "
    "value its status: \"done\", \"working\" or \"todo\", e.g.\n"
    "```\n"
    "### This is current task_checklist.json\n"
    "{\"task_1: parse the config file\": \"done\", \"task_2: add the CLI\": \"working\", "
    "\"task_3: handle bad input\": \"todo\"}\n"
    "```\n"
    "(this window comes after the other windows, also after a ### task finished "
    "window; it is not needed in an extra-file or external-action request)\n"
    "once every item is done the task is over: a file request sent with an all-done "
    "checklist is not answered, so do not ask for files you no longer need\n"
    "split the whole task into items in your first reply and keep the same keys "
    "later; you may add items, or drop items that turned out to be unnecessary\n"
    "items are parts of the result (a file, a feature, its tests), not steps "
    "such as 'read the requirements' or 'identify the target files'\n"
    "the checklist never comes alone: the first reply already holds the code and "
    "tests for the first items, then the checklist; a reply with no code or test "
    "window changes nothing\n"
    "mark an item done only when its code is in the project and its tests pass; "
    "the run ends only when the checks pass AND every item is done, so after "
    "each reply keep working on the next item that is not done\n"
)

# Chinese version (the header line and the statuses stay English).
CHECKLIST_PROMPT_ZH = (
    "\n"
    "任务清单（TASK CHECKLIST）\n"
    "每个发送代码或测试的回复，以及 ### task finished 回复，最后都要再加一个窗口，"
    "它必须是最后一个窗口，其标题行（窗口内的第一行）为：\n"
    "### This is current task_checklist.json\n"
    "内容 = 一个 JSON 对象，不要 README：每个键是一个简短的任务项，每个值是它的状态："
    "\"done\"、\"working\" 或 \"todo\"（状态值保持英文），例如\n"
    "```\n"
    "### This is current task_checklist.json\n"
    "{\"task_1: 解析配置文件\": \"done\", \"task_2: 添加命令行接口\": \"working\", "
    "\"task_3: 处理错误输入\": \"todo\"}\n"
    "```\n"
    "（这个窗口放在其他窗口之后，也在 ### task finished 窗口之后；请求额外文件或外部操作"
    "时不需要它）\n"
    "所有项都为 done 时任务就结束了：附带全部 done 清单的文件请求不会得到回答，所以不要再请求"
    "已经不需要的文件\n"
    "在第一次回复中把整个任务拆分成若干项，之后保持相同的键；可以添加新项，或删除后来发现"
    "不必要的项\n"
    "任务项是结果的组成部分（一个文件、一个功能、它的测试），而不是诸如“阅读需求”或"
    "“确定目标文件”之类的步骤\n"
    "清单从不单独出现：第一次回复就已经包含前几项的代码和测试，然后才是清单；没有代码或"
    "测试窗口的回复不会改变任何东西\n"
    "只有当某项的代码已在项目中且测试通过时，才把它标为 done；只有检查通过且所有项都为 "
    "done 时运行才会结束，所以每次回复后都继续处理下一个未完成的项\n"
)

# Sent with the next prompt when a reply had no (readable) checklist.
CHECKLIST_REMINDER = (
    "Your last reply had no task checklist window. End every reply that sends code "
    "or tests with it, as the last window:\n"
    "```\n"
    "### This is current task_checklist.json\n"
    "{\"task_1: ...\": \"done\", \"task_2: ...\": \"working\"}\n"
    "```\n"
)

# ----------------------------------------------------------------------
# Small images (local/image_protocol.py): one window per image, header
# "### This is a new img file:{file}", content = an h x w matrix of [r, g, b]
# pixels. ReplyProtocol.parse_code_reply turns it into an "image" item and
# apply_code_items writes the file (PNG without Pillow; other types need it).
# The size limit here is the one the LLM is told; image_protocol.MAX_SIDE is
# the hard limit of the parser.
# ----------------------------------------------------------------------
IMAGE_PROMPT = (
    "\n"
    "SMALL IMAGES\n"
    "to create or replace an image file (.png; also .bmp .gif .jpg .webp .ico), "
    "send one window per image whose header (first line inside it) is:\n"
    "### This is a new img file:{full_filename}\n"
    "content = ONE JSON matrix and nothing else (no README, no comments): h rows, "
    "row 0 at the top, each row w pixels [r, g, b] with integers 0-255 "
    "([r, g, b, a] for transparency, a = 0 is fully transparent), e.g. a 2x3 image:\n"
    "```\n"
    "### This is a new img file:assets/flag.png\n"
    "[[[255,0,0],[255,255,255],[0,0,255]],\n"
    " [[255,0,0],[255,255,255],[0,0,255]]]\n"
    "```\n"
    "every row has the same number of pixels; keep images small: at most 32x32 "
    "unless the task asks for more, never above 64x64\n"
    "the window always holds the complete image (no partial edits); an image "
    "window needs no test window; you cannot ask for an image's pixels with "
    "### I need\n"
)

IMAGE_PROMPT_ZH = (
    "\n"
    "小图片（SMALL IMAGES）\n"
    "要创建或替换一个图片文件（.png；也支持 .bmp .gif .jpg .webp .ico），每张图片发送一个"
    "窗口，其标题行（窗口内第一行）为：\n"
    "### This is a new img file:{full_filename}\n"
    "内容 = 一个 JSON 矩阵，不要其他任何内容（不要 README、不要注释）：h 行，第 0 行在最上面，"
    "每行 w 个像素 [r, g, b]，取值为 0-255 的整数（需要透明时用 [r, g, b, a]，a = 0 为完全"
    "透明），例如一张 2x3 的图片：\n"
    "```\n"
    "### This is a new img file:assets/flag.png\n"
    "[[[255,0,0],[255,255,255],[0,0,255]],\n"
    " [[255,0,0],[255,255,255],[0,0,255]]]\n"
    "```\n"
    "每一行的像素个数必须相同；图片要小：除非任务要求更大，最多 32x32，绝不超过 64x64\n"
    "窗口中总是完整的图片（不能只改一部分）；图片窗口不需要测试窗口；不能用 "
    "### I need 请求图片的像素\n"
)

# ----------------------------------------------------------------------
# Deleting and moving files (local/file_ops_protocol.py): one window of
# operation lines. ReplyProtocol.apply_file_ops does them before the reply's
# code windows, so a moved file is edited under its new path in the same reply.
# ----------------------------------------------------------------------
FILE_OPS_PROMPT = (
    "\n"
    "DELETING AND MOVING FILES\n"
    "to delete or move (rename) existing files, send ONE window holding only "
    "operation lines, one operation per line, no README:\n"
    "### This is a file deletion:{full_filename}\n"
    "### This is a file move:[{old_full_filename}, {new_full_filename}]\n"
    "### This is a folder deletion:{full_foldername}\n"
    "e.g.\n"
    "```\n"
    "### This is a file deletion:old/unused.py\n"
    "### This is a file move:[utils/helpers.py, core/helpers.py]\n"
    "### This is a folder deletion:legacy\n"
    "```\n"
    "this window goes with your other windows (before the checklist); every "
    "deletion and move is done FIRST, before the other windows, in order, so "
    "write changes to a moved file under its NEW path, and update every import "
    "or reference to it\n"
    "a folder deletion removes the folder and everything in it; only files "
    "can be moved, never folders; a move never overwrites an existing file; "
    "missing folders of the new path are created; never delete a file just to "
    "rewrite it (use ### This is a modified code instead)\n"
)

FILE_OPS_PROMPT_ZH = (
    "\n"
    "删除和移动文件（DELETING AND MOVING FILES）\n"
    "要删除或移动（重命名）已有文件，发送一个只含操作行的窗口，每行一个操作，不要 README：\n"
    "### This is a file deletion:{full_filename}\n"
    "### This is a file move:[{old_full_filename}, {new_full_filename}]\n"
    "### This is a folder deletion:{full_foldername}\n"
    "例如\n"
    "```\n"
    "### This is a file deletion:old/unused.py\n"
    "### This is a file move:[utils/helpers.py, core/helpers.py]\n"
    "### This is a folder deletion:legacy\n"
    "```\n"
    "这个窗口与你的其他窗口一起发送（放在清单之前）；所有删除和移动都会先按顺序执行，"
    "再处理其他窗口，所以对被移动文件的修改要用它的新路径，并更新所有引用它的 import 或路径\n"
    "folder deletion 会删除整个文件夹及其中所有内容；只能移动文件，不能移动文件夹；"
    "移动绝不会覆盖已存在的文件；新路径中缺少的文件夹会被"
    "自动创建；绝不要为了重写文件而先删除它（请用 ### This is a modified code）\n"
)

# ----------------------------------------------------------------------
# The wait signal: when one answer of mine needs several messages (a file cut into
# parts, or more files than one message holds), every message but the last asks the
# LLM to reply with this line alone, in one window (ReplyProtocol.WAIT_SIGNAL_RE reads
# it; ChatSession.send_waiting sends the next part only once it came back). The last
# message says so (LAST_PART_NOTE), so the LLM knows it must answer with work.
# ----------------------------------------------------------------------
WAIT_SIGNAL = "### This is waiting for later file part signal"

WAIT_PROMPT = (
    "\n"
    "WAITING FOR LATER PARTS\n"
    "when my message ends by saying more follows in the next message (a file cut into "
    "parts, or more files than one message holds), do not answer it yet: reply with ONE "
    "window holding only this line, nothing else:\n"
    + WAIT_SIGNAL + "\n"
    "the last message says everything has been sent; answer that one in exactly the usual reply "
    "format, never with this line\n"
)

WAIT_PROMPT_ZH = (
    "\n"
    "等待后续部分（WAITING FOR LATER PARTS）\n"
    "当我的消息结尾说下一条消息还有后续内容（一个文件被分成几部分，或文件太多一条消息放不下）时，"
    "先不要回答：只回复一个窗口，窗口中只有下面这一行，不要其他任何内容：\n"
    + WAIT_SIGNAL + "\n"
    "最后一条消息会说明所有内容都已发送；对那一条严格按通常的回复格式回答，绝不要回复这一行\n"
)

# ----------------------------------------------------------------------
# A new task in a folder with no files of a known type (an empty folder): the
# agent cannot be picked yet, so the first message after the default prompt
# (ChatSession._route_by_reply) shows the folder's structure as "(nothing)", holds
# the task and asks which files the LLM will create; their types pick the agent.
# The rule for that reply is part of the default prompt (BASE_AGENT_PROMPT, and so
# DOCUMENT_AGENT_PROMPT): the message itself then only asks ROUTE_QUESTION. A chat
# started with another prompt has no ROUTE_MARK in it and gets ROUTE_QUESTION_FULL.
# ----------------------------------------------------------------------
ROUTE_MARK = "WHICH FILES"

ROUTE_RULE = (
    "WHICH FILES: when my message says the structure of the target folder is "
    "(nothing) and asks which files you will create, then before writing any code, "
    "list every file you will create or modify for the task below, one header per "
    "file, e.g. ### This is a newfile code:{full_filename} , and no code; the code "
    "comes later, when I send you the task again\n"
)

ROUTE_RULE_ZH = (
    "WHICH FILES：当我的消息说目标文件夹的结构是 (nothing) 并询问你要创建哪些文件时，在写"
    "任何代码之前，列出你为下面的任务要创建或修改的每个文件，每个文件一个标题行，例如 "
    "### This is a newfile code:{full_filename} ，不要写代码；代码在我再次发送任务时再写\n"
)

# The question under the task in that first message (the chat's prompt has the rule).
ROUTE_QUESTION = (
    "Which files will you create or modify for this task? Answer as the WHICH FILES "
    "rule says: one header per file, no code.\n"
)

# The same question for a chat whose prompt has no WHICH FILES rule.
ROUTE_QUESTION_FULL = (
    "Before writing any code, list every file you will create or modify "
    "for the task above. Reply with one header per file, e.g. "
    "### This is a newfile code:{full_filename} , and no code.\n"
)

# "### This is my folder hierarchy:" when the folder is empty (or not created yet):
# the same heading as for a folder with files, its tree being "nothing".
EMPTY_FOLDER_STRUCTURE = (
    "### This is my folder hierarchy:\n"
    "(nothing - the folder is empty)\n"
)

# Under EMPTY_FOLDER_STRUCTURE in an agent's task prompt.
EMPTY_FOLDER_NOTE = (
    "There are no existing files, so there is nothing to ask for: do not send "
    "### I need for files. Create every file the task needs right away with "
    "### This is a newfile code, in exactly the usual reply format.\n"
)

# Legacy framing (one code window holding every part). Used by the Lean,
# LaTeX/document agents and by the auto-router's first question; the default
# prompt of a session (ChatSession.default_agent_skill).
BASE_AGENT_PROMPT = (
    "For your following answer throughout the chat\n"
    "only return code and readme(plaintext) of what you had "
    "modified in one code window, show nothing other than the window\n"
    "\n"
    "default base dir is./,"
    "\n"
    "if you create new file, add a "
    "### This is a newfile code:{full_filename} at the very first line,"
    "nothing should be added before ### like % ~ ...,"
    "after that is the main code section\n"
    "Output source code with actual line breaks. Preserve all characters exactly.\n"
    "inside a file's content no line may start with ### (column 0): indent it, "
    "or build the string from pieces, so it is never read as a header\n"
) + EXTRA_FILE_PROMPT + FINISH_PROMPT + ROUTE_RULE + NO_TOOLS_PROMPT

BASE_AGENT_PROMPT_ZH = (
    "在本对话接下来的所有回答中\n"
    "只返回你修改过的代码和 readme（纯文本），全部放在一个代码窗口中，窗口之外不要显示"
    "任何内容\n"
    "\n"
    "默认基础目录是 ./，"
    "\n"
    "如果你创建新文件，在第一行加上 "
    "### This is a newfile code:{full_filename}，"
    "### 之前不能有任何字符（例如 % ~ ...），"
    "之后是主要代码部分\n"
    "输出源代码时使用真实的换行。所有字符都要原样保留。\n"
    "文件内容中不能有任何一行以 ### 开头（第 0 列）：请缩进它，或把字符串拆成几段拼接，"
    "这样它就永远不会被当作标题行\n"
) + EXTRA_FILE_PROMPT_ZH + FINISH_PROMPT_ZH + ROUTE_RULE_ZH + NO_TOOLS_PROMPT_ZH


DOCUMENT_AGENT_PROMPT = BASE_AGENT_PROMPT + (
    "if you modify one of the part, add the following at the very first line:\n"
    "### This is a modified code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "e.g. if modify section{Analysis}/subsection{Continuity]}/proof[Intermediate Value Theorem]"
    "then nested_hirearchy_list=[[section, Analysis], [subsection, Continuity],, [proof, Intermediate Value Theorem]]"
    "if you ad sth one of the part, add the following at the very first line:\n"
    "### This is an added code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "e.g. if add sth after section{Analysis}/subsection{Continuity]}/proof[Intermediate Value Theorem](still under subsection{Continuity]})"
    "then nested_hirearchy_list=[[section, Analysis], [subsection, Continuity], [proof, Intermediate Value Theorem]]"
    "nothing should be added before ### like % ~ ...,"

    "above is plain text, don't add any other characters"

    "then below the above meta, give the source code, start with a README section at the start of the document "
    "(wrap by ''' {readme} ''')\n"

    "if the document format does not support comments or if adding "
    "metadata would invalidate the document syntax,"
    "just skip the comments\n"

    "if many sections in a file need modifying, still use the full "
    "### This is a modified code: ... ### header and README "
    "before each modified section, identifying the original line range "
    "when applicable, then provide the complete replacement content "
    "for that section.\n"

    "if many files need modifying or creating, show them one by one, "
    "each starting with the appropriate "
    "### This is a modified code: ... ### header, still inside "
    "one code window.\n"

    "if modifying an existing document, preserve all unrelated content, "
    "do not invent line numbers when the original file is unavailable.\n"

    "if essential information is missing, "
    "create (TODO:) near the related aprt inside the window\n"
)

DOCUMENT_AGENT_PROMPT_ZH = BASE_AGENT_PROMPT_ZH + (
    "如果你修改其中某一部分，在第一行加上：\n"
    "### This is a modified code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "例如修改 section{Analysis}/subsection{Continuity}/proof[Intermediate Value Theorem] 时，"
    "nested_hirearchy_list=[[section, Analysis], [subsection, Continuity], "
    "[proof, Intermediate Value Theorem]]\n"
    "如果你在某一部分之后添加内容，在第一行加上：\n"
    "### This is an added code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "例如在 section{Analysis}/subsection{Continuity}/proof[Intermediate Value Theorem] 之后"
    "（仍在 subsection{Continuity} 之下）添加内容时，"
    "nested_hirearchy_list=[[section, Analysis], [subsection, Continuity], "
    "[proof, Intermediate Value Theorem]]\n"
    "### 之前不能有任何字符（例如 % ~ ...），"
    "以上是纯文本，不要添加任何其他字符\n"
    "在上述标题行之下给出源代码，开头是一个 README 部分"
    "（用 ''' {readme} ''' 包住）\n"
    "如果文档格式不支持注释，或者添加元数据会破坏文档语法，就省略注释\n"
    "如果一个文件中有多个部分需要修改，每个修改部分之前仍然使用完整的 "
    "### This is a modified code: ... ### 标题行和 README，然后给出该部分完整的替换内容。\n"
    "如果有多个文件需要修改或创建，逐个给出，每个都以相应的 "
    "### This is a modified code: ... ### 标题行开头，仍然全部放在一个代码窗口中。\n"
    "修改已有文档时，保留所有无关内容；原文件不可用时不要编造行号。\n"
    "如果缺少必要信息，在窗口内相关部分附近写上 (TODO:)\n"
)


# Framing for the code agents (Python, C++, Java, C#, JavaScript): one code
# window per part, so a file's content can never be mistaken for a header.
CODE_WINDOW_PROMPT = (
    "For your following answer throughout the chat use exactly this reply format.\n"
    "\n"
    "REPLY FORMAT\n"
    "reply only with code windows (``` fenced blocks), write nothing outside them\n"
    "one window holds exactly one part: one new file, one whole-file rewrite, "
    "one modified/added/deleted declaration, or one test; never put two parts "
    "in one window (three changed functions = three windows)\n"
    "a window opens with a bare ``` line (nothing after the backticks); the very "
    "next line, INSIDE the window, is its header; never put the header on the "
    "``` line or above the window; the rest of the window is the content and is "
    "copied into the file verbatim. A window looks exactly like this:\n"
    "```\n"
    "### This is a newfile code:utils/helpers.py\n"
    "''' README '''\n"
    "...code...\n"
    "```\n"
    "LONGER FENCE: if the content has a line starting with ``` (e.g. a Markdown "
    "file with code blocks), open AND close that window with more backticks than "
    "any run inside it, e.g. ````; a ``` line inside a ``` window ENDS the window "
    "there, so the file is cut off and the rest is lost. Example:\n"
    "````\n"
    "### This is a modified code:docs/setup.md\n"
    "''' README '''\n"
    "# Setup\n"
    "```bash\n"
    "dotnet build\n"
    "```\n"
    "````\n"
    "inside content never start a line with '### This is a' or '### Test case' "
    "(indent it), so it is never read as a header\n"
    "Output source code with actual line breaks. Preserve all characters exactly.\n"
    "paths are relative to the project folder, default base dir is ./\n"
    "\n"
    "HEADERS\n"
    "### This is a newfile code:{full_filename}\n"
    "  a new file; content = the complete file\n"
    "### This is a modified code:{full_filename}\n"
    "  a whole-file rewrite, also used for code that is not a declaration "
    "(imports, constants, top-level statements, config files); "
    "content = the complete file\n"
    "### This is a modified code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "  replace one declaration; content = the COMPLETE declaration "
    "(decorators/annotations, signature, body) with its normal indentation\n"
    "### This is an added code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "  insert new code right after that declaration, at the same level; "
    "%%%[] appends at the end of the file, %%%[[imports]] adds import lines "
    "after the last import\n"
    "### This is a deleted code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "  delete that declaration; the window holds only the header line\n"
    "nested_hirearchy_list lists the titles from the top-level declaration down, "
    "copied exactly from the structure tree, every enclosing class included "
    "(never skip an outer class), e.g. [[class, Parser], [function, run]]; "
    "never use line numbers\n"
    "right under a code header (not under a test header) put a README "
    "wrapped by ''' {readme} ''', then the code\n"
    "if modifying an existing file, preserve all unrelated content\n"
    "every part is checked before it is saved: a part whose declaration is not "
    "found, or that would leave the file with a syntax error, is NOT applied "
    "and you are told which one\n"
    "\n"
    "CONTROL REPLIES (the whole reply is this one window)\n"
) + (EXTRA_FILE_PROMPT + FINISH_PROMPT + EXTERNAL_ACTION_PROMPT + CHECKLIST_PROMPT
     + IMAGE_PROMPT + FILE_OPS_PROMPT + "\n" + NO_TOOLS_PROMPT)

# Chinese version: explanations in Chinese, every header / keyword the parser
# reads (### ..., [kind, name], %%%, [[imports]], ''' README ''') stays English.
CODE_WINDOW_PROMPT_ZH = (
    "在本对话接下来的所有回答中都严格使用以下回复格式。\n"
    "\n"
    "回复格式（REPLY FORMAT）\n"
    "只用代码窗口（``` 围起来的代码块）回复，窗口之外不要写任何内容\n"
    "一个窗口只放恰好一个部分：一个新文件、一次整文件重写、一个被修改/添加/删除的声明，"
    "或一个测试；绝不要把两个部分放进同一个窗口（改了三个函数 = 三个窗口）\n"
    "窗口以单独的 ``` 行开始（反引号后面什么都没有）；紧接着的下一行、也就是窗口内部的"
    "第一行，是它的标题行；绝不要把标题行写在 ``` 那一行或窗口上方；窗口其余部分是内容，"
    "会被原样复制到文件中。一个窗口看起来完全是这样：\n"
    "```\n"
    "### This is a newfile code:utils/helpers.py\n"
    "''' README '''\n"
    "...code...\n"
    "```\n"
    "更长的围栏（LONGER FENCE）：如果内容中有以 ``` 开头的行（例如带代码块的 Markdown "
    "文件），就用比内容中任何一串反引号都多的反引号来开始和结束这个窗口，例如 ````；"
    "``` 窗口里的一行 ``` 会在那里结束窗口，文件被截断，后面的内容全部丢失。例如：\n"
    "````\n"
    "### This is a modified code:docs/setup.md\n"
    "''' README '''\n"
    "# Setup\n"
    "```bash\n"
    "dotnet build\n"
    "```\n"
    "````\n"
    "内容中绝不要有以 '### This is a' 或 '### Test case' 开头的行（请缩进），这样它就永远"
    "不会被当作标题行\n"
    "输出源代码时使用真实的换行。所有字符都要原样保留。\n"
    "路径相对于项目文件夹，默认基础目录是 ./\n"
    "\n"
    "标题行（HEADERS，保持英文原样）\n"
    "### This is a newfile code:{full_filename}\n"
    "  新文件；内容 = 完整的文件\n"
    "### This is a modified code:{full_filename}\n"
    "  整文件重写，也用于不属于声明的代码（导入、常量、顶层语句、配置文件）；"
    "内容 = 完整的文件\n"
    "### This is a modified code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "  替换一个声明；内容 = 完整的声明（装饰器/注解、签名、函数体），保持正常缩进\n"
    "### This is an added code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "  在该声明之后、同一层级插入新代码；%%%[] 追加到文件末尾，%%%[[imports]] 在最后一个"
    "导入之后添加导入行\n"
    "### This is a deleted code:{full_filename}%%%{nested_hirearchy_list} ###\n"
    "  删除该声明；窗口中只有标题行\n"
    "nested_hirearchy_list 从顶层声明开始向下列出各级标题，从结构树中原样复制，包括每一个"
    "外层类（绝不要跳过外层类），例如 [[class, Parser], [function, run]]；绝不要使用行号\n"
    "在代码标题行之下（测试标题行之下不需要）先放一个用 ''' {readme} ''' 包住的 README，"
    "然后是代码\n"
    "修改已有文件时，保留所有无关内容\n"
    "每个部分在保存前都会被检查：找不到对应声明、或会让文件出现语法错误的部分不会被应用，"
    "并且会告诉你是哪一个\n"
    "\n"
    "控制回复（CONTROL REPLIES，整个回复就是这一个窗口）\n"
) + (EXTRA_FILE_PROMPT_ZH + FINISH_PROMPT_ZH + EXTERNAL_ACTION_PROMPT_ZH
     + CHECKLIST_PROMPT_ZH + IMAGE_PROMPT_ZH + FILE_OPS_PROMPT_ZH + "\n" + NO_TOOLS_PROMPT_ZH)


# Every code / test header with one example (the example hierarchy is the method run of
# the class Parser in test.py). Sent again whenever a header could not be used - in the
# short protocol reminder, the format-fix prompt and the "NOT applied" notes of a part
# (header_format) - so the LLM sees the exact form right next to the problem.
HEADER_FORMATS = (
    ("newfile code", "### This is a newfile code:{file}",
     "### This is a newfile code:utils/helpers.py"),
    ("modified code", "### This is a modified code:{file}",
     "### This is a modified code:test.py   (the complete file)"),
    ("modified code", "### This is a modified code:{file}%%%{path} ###",
     "### This is a modified code:test.py%%%[[class, Parser], [function, run]] ###"),
    ("modified code", "### This is a modified code:{file}%%%[[start]] ###",
     "### This is a modified code:test.py%%%[[start]] ###   (the start section: everything "
     "before the first declaration - imports, constants; content = all of it, new)"),
    ("added code", "### This is an added code:{file}%%%{path} ###",
     "### This is an added code:test.py%%%[[class, Parser], [function, run]] ###   "
     "(%%%[] = end of file, %%%[[start]] = at the end of the start section, before the "
     "first declaration)"),
    ("deleted code", "### This is a deleted code:{file}%%%{path} ###",
     "### This is a deleted code:test.py%%%[[class, Parser], [function, helper]] ###"),
    ("test case", "### Test case:{file}", "### Test case:test.py"),
    ("test case", "### Test case:{file}%%N", "### Test case:test.py%%3   (rewrites test #3)"),
)


def header_format(*ops: str) -> str:
    """
    Inputs: ops (str) - canonical header ops ("newfile code", "modified code",
    "added code", "deleted code", "test case"); none given = every header.
    Output: str - one line per matching HEADER_FORMATS entry:
    "the format is: <format>, e.g. <example>" (both lines for "modified code": the
    whole-file and the %%% form).
    """
    wanted = {op.lower() for op in ops}
    return "\n".join(f"the format is: {fmt}, e.g. {example}"
                     for op, fmt, example in HEADER_FORMATS if not wanted or op in wanted)


# The same list as prompt lines, "<format>   e.g. <example>" (each ends with a newline).
HEADER_EXAMPLE_LINES = "".join(f"{fmt}   e.g. {example}\n"
                               for _, fmt, example in HEADER_FORMATS)


# Sent back instead of applying a reply whose code windows have no header.
FORMAT_FIX_PROMPT = (
    "Your last reply was NOT applied: {problems} had no header line the parser "
    "recognizes. Copy the header words exactly: '### This is a newfile code:', "
    "'### This is a modified code:', '### This is an added code:', "
    "'### This is a deleted code:', '### Test case:', "
    "'### This is a new img file:', '### This is a file deletion:', "
    "'### This is a folder deletion:' or '### This is a file move:'.\n"
    "The code and test headers, each with an example:\n"
    + HEADER_EXAMPLE_LINES.replace("{", "{{").replace("}", "}}") +
    "Every code window must open with a bare ``` line, and its header must be "
    "the next line, inside the window (not on the ``` line, not above it). When "
    "the file's content itself has lines starting with ``` (e.g. a Markdown file "
    "with code blocks), open AND close that window with 4 backticks ```` instead, "
    "or the first ``` line in the content ends the window and cuts the file off. "
    "E.g.\n"
    "```\n"
    "### This is a newfile code:utils/helpers.py\n"
    "''' README '''\n"
    "...code...\n"
    "```\n"
    "```\n"
    "### Test case:utils/helpers.py\n"
    "...test program...\n"
    "```\n"
    "The task checklist window keeps its own header "
    "(### This is current task_checklist.json) and comes last.\n"
    "Resend the complete reply in exactly this format.\n"
)


# Sent back when some parts of a reply could not be applied (the rest were).
APPLY_FIX_PROMPT = (
    "Some parts of your last reply were NOT applied; the other parts were applied "
    "and are in the files now:\n"
    "{problems}\n\n"
    "{outlines}"
    "Resend ONLY the parts that were not applied, fixed, in exactly the required format "
    "(copy declaration titles exactly from the structure above), followed by the "
    "task checklist window. Do not resend parts that were applied.\n"
)


# Sent back when a reply created or changed nothing (e.g. it held only the
# task checklist, or a plan in prose) while work is still left.
NO_CHANGES_PROMPT = (
    "Your last reply created or changed no files: it had no code or test window. "
    "A task checklist or a plan on its own does nothing. Send the actual changes "
    "now, in exactly the required format: the code windows and their test windows, "
    "then the task checklist window last (if your format uses one). If you must "
    "see existing files first, send only the ### I need request; if "
    "the task really is complete, send ### task finished. Put everything in the "
    "reply text: never use code execution, Canvas / artifacts or files on your "
    "side - nothing made there reaches my project.\n"
)


# Sent instead of NO_CHANGES_PROMPT when the reply did hold code windows, but
# every file it sent already had exactly that content ({files}: `a`, `b`).
UNCHANGED_PROMPT = (
    "Your last reply changed nothing: {files} already had exactly the content you "
    "sent, so sending it again does nothing - do not resend it. Only the files "
    "listed in my folder hierarchy exist; anything else you sent "
    "earlier was NOT applied. Send the parts that are still missing or wrong now, "
    "in exactly the required format: the code windows and their test windows, then the "
    "task checklist window last. If the task really is complete, send "
    "### task finished.\n"
)


# Put under the task in the first task prompt: the round before only installed
# the format and was answered with OK; this one must be answered with work.
TASK_START_NOTE = (
    "This message holds the task: answer it now in exactly the reply format (code windows, "
    "their test windows, then the task checklist window), not with OK.\n"
)


# Ends a follow-up message (after "### This is my current error:", or the status of a
# round whose checks pass): nothing else is re-sent, so the LLM is reminded it can ask.
FOLLOW_UP_NOTE = (
    "Only this is sent now. If you need more (folder hierarchy, a file hierarchy or "
    "content, the session task, the current task list), ask with ### I need: ... "
    "first; otherwise reply in exactly the required format.\n"
)
ERROR_FIX_NOTE = "Fix the error above.\n"


# Appended to the agent skill when it is first sent: that round only installs
# the format, so the LLM must not answer it with code, a checklist or a request.
SKILL_SETUP_NOTE = (
    "SETUP ONLY: this message just sets the reply format for the rest of the chat; "
    "there is no task in it yet. Do not apply the format to this message: send no "
    "code window, no task checklist, no extra-file request and no task finished. "
    "Reply with only the word OK. Use exactly this format from the next message on, which "
    "holds the task.\n"
)


# Ends the last message of an answer that needed several messages (the earlier ones
# asked for WAIT_SIGNAL): now the LLM must answer with work.
LAST_PART_NOTE = (
    "Everything you asked for has now been sent (this was the last part). Do not send "
    + WAIT_SIGNAL + " now: answer in exactly the required format.\n"
)


# Every ### command of the protocol, one line each: sent (with the reason) instead of
# the whole protocol whenever a reply cannot be resolved (reminder_prompt), until a
# reply that can be resolved comes back.
SHORT_PROTOCOL_PROMPT = (
    "PROTOCOL REMINDER - reply only with ``` code windows; the first line inside each "
    "window is exactly one of these (a README block goes under code headers):\n"
    + HEADER_EXAMPLE_LINES +
    "### Test removed:N\n"
    "### This is a new img file:{file}\n"
    "### This is a file deletion:{file}\n"
    "### This is a file move:[{old file}, {new file}]\n"
    "### This is a folder deletion:{folder}\n"
    "### This is current task_checklist.json   (the last window of every reply that sends files; "
    "content = ONE flat JSON object: each key a task item, each value \"done\", \"working\" or "
    "\"todo\" - no lists, no summary fields, e.g. {\"task_1: add the CLI\": \"done\", "
    "\"task_2: its tests\": \"working\"})\n"
    "### I need: folder hierarchy | file hierarchy: {file} | file content: {file} | "
    "file content: {file}: [kind, name] | file summary: {file} | session task | "
    "current task list | full traceback   "
    "(the whole reply; one item per line)\n"
    "### This is a table query: {file}   (the whole reply; then ONE read-only SQL statement)\n"
    "### external action needed:\\n Problem: {summary}\\n Action: {what to do}   (the whole reply)\n"
    "### task finished: {one-line summary}   (then the checklist window)\n"
    + WAIT_SIGNAL + "   (the whole reply, only when my message says more follows)\n"
)


def reminder_prompt(reason: str, tail: str | None = None) -> str:
    """
    Inputs: reason (str) - why the last reply could not be resolved; tail (str|None) -
    what to send now (None = resend the reply in the right format).
    Output: str - the short protocol reminder: the reason, SHORT_PROTOCOL_PROMPT (every
    ### command, one line each), then the tail.
    """
    return (f"Your last reply could not be used: {reason}\n\n" + SHORT_PROTOCOL_PROMPT
            + "\n" + (tail or "Send the reply again in exactly this format.") + "\n")


# Every program run (entry point, tests, builds) gets EMPTY input, and is stopped
# when it prints more than about 2 MB or uses too much memory (local/safe_run.py).
# A program that reads input must therefore stop cleanly when the input ends.
INPUT_END_RULE = (
    "every program is run with NO input (stdin is empty) and is stopped when it "
    "prints more than 2 MB or uses too much memory; a program that reads input "
    "must stop cleanly when the input ends (C#: Console.ReadLine() returns null; "
    "Python: input() raises EOFError, readline() returns ''; C++: std::getline / "
    "std::cin fails; Java: Scanner.hasNextLine() is false, readLine() returns null; "
    "JavaScript: readline 'close' / stdin 'end'; Go: bufio.Scanner.Scan() is false), "
    "never loop on an empty answer\n"
)
INPUT_END_RULE_ZH = (
    "每个程序运行时都没有输入（stdin 为空），输出超过 2 MB 或占用内存过多时会被停止；"
    "读取输入的程序必须在输入结束时干净地退出（C#：Console.ReadLine() 返回 null；"
    "Python：input() 抛出 EOFError、readline() 返回 ''；C++：std::getline / std::cin 失败；"
    "Java：Scanner.hasNextLine() 为 false、readLine() 返回 null；"
    "JavaScript：readline 的 'close' / stdin 的 'end'；Go：bufio.Scanner.Scan() 为 false），"
    "绝不要在空回答上循环\n"
)


def code_tests_prompt(language: str, program_rules: str) -> str:
    """
    Inputs: language (str) - language of the test program, e.g. "Python";
    program_rules (str) - newline-terminated lines saying how a test program in
    that language is written and how it reaches the project's code.
    Output: str - the TESTS section of a code agent prompt: tests are separate
    `### Test case:` windows holding a test program that is run from
    <project>/.autotest/ and passes on exit code 0; project files get no
    test-only code. Tests are kept by id: new ones are added, a test that has
    passed is frozen, rewriting uses `%%N`, removing needs a reason, and
    acceptance tests never change.
    """
    return (
        "\n"
        "TESTS\n"
        "never add code that only serves testing to project files: no test "
        "prints, no demo main/__main__ blocks, no helpers written only for a test\n"
        "for each created or changed file that can be tested, add one test window "
        "whose header (first line inside the window) is:\n"
        "### Test case:{full_filename}\n"
        "  content = a complete standalone " + language + " test program that "
        "checks {full_filename} (the file under test)\n"
        "the test is saved to <project>/.autotest/, run, then deleted; "
        "it is never part of the project\n"
        "it passes when it exits with code 0; when a check fails it prints what "
        "was expected and what it got, then exits with a non-zero code\n"
        + program_rules +
        "no blocking code in a test: no input, servers, GUI, sleeps or endless "
        "loops; it must finish within seconds\n"
        + INPUT_END_RULE +
        "every test you send is KEPT and re-run on every check, each with an id "
        "(test #N in the results); a new ### Test case window always adds a test, "
        "it never replaces an earlier one\n"
        "to rewrite test #N while it has NOT passed yet, use the header "
        "### Test case:{full_filename}%%N\n"
        "a test that has passed once is frozen: fix the code, not the test; if a "
        "test is really wrong or obsolete, drop it with a window whose first line "
        "is ### Test removed:N and whose content is the reason\n"
        "acceptance tests (written by the user) can never be changed or removed\n"
    )


def code_tests_prompt_zh(language: str, program_rules: str) -> str:
    """
    Inputs: language (str) - language of the test program, e.g. "Python";
    program_rules (str) - newline-terminated Chinese lines saying how a test
    program in that language is written and how it reaches the project's code.
    Output: str - the Chinese TESTS section, same rules as code_tests_prompt
    (the ### Test case: / ### Test removed:N headers and %%N stay English).
    """
    return (
        "\n"
        "测试（TESTS）\n"
        "绝不要在项目文件中添加只为测试服务的代码：不要测试用的打印、不要演示用的 "
        "main/__main__ 块、不要只为测试而写的辅助函数\n"
        "每个被创建或修改、并且可以测试的文件，都添加一个测试窗口，其标题行（窗口内第一行）为：\n"
        "### Test case:{full_filename}\n"
        "  内容 = 一个完整、独立的 " + language + " 测试程序，用来检查 {full_filename}"
        "（被测文件）\n"
        "测试会被保存到 <project>/.autotest/，运行，然后删除；它从不属于项目\n"
        "以退出码 0 结束即为通过；检查失败时，打印期望值和实际值，然后以非 0 退出码退出\n"
        + program_rules +
        "测试中不能有阻塞代码：不要输入、服务器、GUI、sleep 或死循环；必须在几秒内结束\n"
        + INPUT_END_RULE_ZH +
        "你发送的每个测试都会被保留，并在每次检查时重新运行，每个测试都有编号"
        "（结果中的 test #N）；新的 ### Test case 窗口总是新增一个测试，绝不会替换之前的测试\n"
        "要在 test #N 还没通过时重写它，使用标题行 ### Test case:{full_filename}%%N\n"
        "测试一旦通过就被冻结：修改代码，而不是修改测试；如果某个测试确实错误或已过时，"
        "用第一行为 ### Test removed:N 的窗口删除它，窗口内容写明原因\n"
        "验收测试（由用户编写）永远不能被修改或删除\n"
    )


    # "### This is a modified/an added/a deleted/a newfile code: path%%%[[class, A], [function, f]] ###"
    # "### Test case: path"


# ----------------------------------------------------------------------
# Code/test header lines, matched approximately.
# A header is "###", a label, a colon, then the spec (path%%%hierarchy ###).
# "###" and the colon are required; the label only has to resemble one of
# HEADER_PHRASES: similarity = 1 - edit_distance / longer length (case and
# spacing ignored), and it must be above HEADER_MIN_SIMILARITY.
# ("### This is a new img file:", "### This is a file deletion:" and
# "### This is a file move:" are too far from every phrase to match; they are
# read by local/image_protocol.py and local/file_ops_protocol.py.)
# ----------------------------------------------------------------------
HEADER_MIN_SIMILARITY = 0.90

# normalized label -> canonical op, the form group(1) returns
HEADER_PHRASES = {
    f"{article}{op} code": f"{op} code"
    for op in ("newfile", "modified", "added", "deleted")
    for article in ("this is a ", "this is an ", "this is ", "")
}
HEADER_PHRASES.update({"test case": "test case", "this is a test case": "test case"})


def edit_distance(a: str, b: str, limit: int | None = None) -> int:
    """
    Inputs: a, b (str); limit (int|None) - stop early once the distance is
    certain to exceed it.
    Output: int - Levenshtein distance (insert / delete / substitute, cost 1).
    With a limit, any returned value > limit only means "more than limit".
    """
    if len(a) < len(b):
        a, b = b, a
    if limit is not None and len(a) - len(b) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if limit is not None and min(cur) > limit:   # row minimum never decreases
            return limit + 1
        prev = cur
    return prev[-1]


def header_op(label: str) -> str | None:
    """
    Inputs: label (str) - the text between ### and the first colon.
    Output: str|None - the canonical op ("modified code", "added code",
    "deleted code", "newfile code" or "test case") of the HEADER_PHRASES entry
    the label is most similar to, when that similarity is above
    HEADER_MIN_SIMILARITY; None otherwise.
    """
    label = " ".join(label.lower().split())
    best_score, best_op = 0.0, None
    for phrase, op in HEADER_PHRASES.items():
        longest = max(len(label), len(phrase))
        limit = int(longest * (1 - HEADER_MIN_SIMILARITY) + 1e-9)
        score = 1 - edit_distance(label, phrase, limit) / longest
        if score > best_score:
            best_score, best_op = score, op
    return best_op if best_score > HEADER_MIN_SIMILARITY else None


class HeaderMatch:
    """
    re.Match look-alike for one header line found by FuzzyHeaderPattern.
    group(0): the matched line; group(1) / "op": the canonical op (not the
    label as written); group(2) / "spec": the text after the colon.
    """

    _INDEX = {"op": 1, "spec": 2}

    def __init__(self, raw: re.Match, op: str, spec: str, spec_span: tuple[int, int]):
        """
        Inputs: raw (re.Match) - the loose line match; op (str) - canonical op;
        spec (str) - the spec after cleanup; spec_span (tuple[int, int]) - its
        position in raw.string.
        Output: None.
        """
        self._groups = (raw.group(0), op, spec)
        self._spans = (raw.span(0), raw.span("label"), spec_span)
        self.string = raw.string
        self.pos, self.endpos = raw.pos, raw.endpos
        self.lastindex, self.lastgroup = 2, "spec"

    def _idx(self, g) -> int:
        """Inputs: g (int|str) - group number or name. Output: int - its index (IndexError if unknown)."""
        i = self._INDEX.get(g, g) if isinstance(g, str) else g
        if i not in (0, 1, 2):
            raise IndexError("no such group")
        return i

    def group(self, *groups):
        """Inputs: groups (int|str, ...) - default 0. Output: str, or tuple[str, ...] for several groups."""
        if not groups:
            return self._groups[0]
        if len(groups) == 1:
            return self._groups[self._idx(groups[0])]
        return tuple(self._groups[self._idx(g)] for g in groups)

    def __getitem__(self, g):
        """Inputs: g (int|str). Output: str - same as group(g)."""
        return self.group(g)

    def groups(self, default=None) -> tuple[str, str]:
        """Inputs: default (ignored, every group is set). Output: (op, spec)."""
        return self._groups[1], self._groups[2]

    def groupdict(self, default=None) -> dict[str, str]:
        """Inputs: default (ignored). Output: {"op": op, "spec": spec}."""
        return {"op": self._groups[1], "spec": self._groups[2]}

    def span(self, g=0) -> tuple[int, int]:
        """Inputs: g (int|str) - group; for "op" it is where the label is. Output: (start, end)."""
        return self._spans[self._idx(g)]

    def start(self, g=0) -> int:
        """Inputs: g (int|str). Output: int - start offset of the group."""
        return self.span(g)[0]

    def end(self, g=0) -> int:
        """Inputs: g (int|str). Output: int - end offset of the group (end of the line for 0)."""
        return self.span(g)[1]

    def __repr__(self) -> str:
        """Inputs: none. Output: str - debug form."""
        return f"<HeaderMatch span={self._spans[0]} op={self._groups[1]!r} spec={self._groups[2]!r}>"


class FuzzyHeaderPattern:
    """
    Drop-in for a compiled header regex (finditer / search / match / findall).
    Finds lines "<lead>###<label>:<spec>" whose label header_op() accepts;
    lines whose label resembles no header are skipped, as a regex would skip
    them.
    """

    def __init__(self, lead: str = "", strip_trailing_hashes: bool = True):
        """
        Inputs: lead (str) - regex allowed before ### ("" = column 0,
        r"[ \\t%]*" = indented or %-commented); strip_trailing_hashes (bool) -
        drop a closing "###" and trailing blanks from the spec.
        Output: None.
        """
        self._line_re = re.compile(
            r"^" + lead + r"###[ \t]*(?P<label>[^:\r\n]+?)[ \t]*:[ \t]*(?P<rest>[^\r\n]*)",
            re.MULTILINE,
        )
        self.strip_trailing_hashes = strip_trailing_hashes
        self.pattern = self._line_re.pattern
        self.flags = self._line_re.flags
        self.groups = 2
        self.groupindex = dict(HeaderMatch._INDEX)

    def _wrap(self, raw: re.Match | None) -> HeaderMatch | None:
        """
        Inputs: raw (re.Match|None) - a loose line match.
        Output: HeaderMatch|None - None when there is no match or the label is
        not close enough to any header phrase.
        """
        if raw is None:
            return None
        op = header_op(raw.group("label"))
        if op is None:
            return None
        spec, start = raw.group("rest"), raw.start("rest")
        if self.strip_trailing_hashes:
            spec = spec.rstrip(" \t")
            if spec.endswith("###"):
                spec = spec[:-3].rstrip(" \t")
        return HeaderMatch(raw, op, spec, (start, start + len(spec)))

    @staticmethod
    def _end(string: str, endpos: int | None) -> int:
        """Inputs: string (str); endpos (int|None). Output: int - endpos, or len(string) when None."""
        return len(string) if endpos is None else endpos

    def finditer(self, string: str, pos: int = 0, endpos: int | None = None):
        """
        Inputs: string (str); pos, endpos (int) - as for re.Pattern.finditer.
        Output: iterator of HeaderMatch, in text order.
        """
        for raw in self._line_re.finditer(string, pos, self._end(string, endpos)):
            m = self._wrap(raw)
            if m is not None:
                yield m

    def search(self, string: str, pos: int = 0, endpos: int | None = None) -> HeaderMatch | None:
        """Inputs: string, pos, endpos - as for re.Pattern.search. Output: HeaderMatch|None - the first header."""
        return next(self.finditer(string, pos, endpos), None)

    def match(self, string: str, pos: int = 0, endpos: int | None = None) -> HeaderMatch | None:
        """Inputs: string, pos, endpos - as for re.Pattern.match. Output: HeaderMatch|None - a header starting at pos."""
        return self._wrap(self._line_re.match(string, pos, self._end(string, endpos)))

    def findall(self, string: str, pos: int = 0, endpos: int | None = None) -> list[tuple[str, str]]:
        """Inputs: string, pos, endpos - as for re.Pattern.findall. Output: list[(op, spec)]."""
        return [m.groups() for m in self.finditer(string, pos, endpos)]


# A code/test header line at column 0 (content lines that only look like
# headers must be indented, see CODE_WINDOW_PROMPT).
CODE_HEADER_RE = FuzzyHeaderPattern()


# ----------------------------------------------------------------------
# ONE agent prompt for every file type (the only copy; combined_protocol.py is gone), sent when a
# session starts. The GUI does not ask for an agent: the agent is picked from the
# input files' types, and a session may touch several languages, so the chat gets
# every language's rules at once. The shared rules (reply format, headers, control
# replies, checklist, tests) are written once; each language adds only what differs
# (structure titles, how the project is checked, how a test is written).
# All headers are the ones the parsers read (CODE_HEADER_RE, the LaTeX agent's
# HEADER_RE, the control-line regexes in local/reply_protocol.py), so they stay
# English in the Chinese version too. Files are asked for in two steps
# (ChatSession.HIERARCHY_FIRST): the first request for a file has no brackets and
# gets its hierarchy; every later request has brackets. The SMALL IMAGES section
# (IMAGE_PROMPT) is appended at the end.
# ----------------------------------------------------------------------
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
- LONGER FENCE: when a file's content has lines starting with ``` (a Markdown file with code blocks, docs, prompts), open AND close its window with 4 backticks ````. A ``` line inside a ``` window ENDS the window right there: the file is cut off at that line and everything after it is lost. Example:
````
### This is a modified code:docs/setup.md
''' README: how to build '''
# Setup
```bash
dotnet build
```
````
- never start a content line with "### This is a" or "### Test case" (indent it)
- paths are relative to the project folder; real line breaks; every character exactly as meant
- under every code header put a README as ''' ... ''' (it is not written into the file); test windows have none

NO TOOLS
- never use your own tools here: no code execution (Python, code interpreter, analysis), no Canvas, canvas or artifacts, no file creation, uploads or download links, no web search; never write, run or test code on your side
- everything goes in the reply text as code windows: a tool, panel or file of yours never reaches my project, so a reply that only describes changes made there changes nothing
- I build, run and test after every reply and send you the result: never say tests pass, and never mark an item done, for code that is not in your code windows

HEADERS
(each with an example; the example hierarchy is the method run of the class Parser in test.py)
### This is a newfile code:{file}                    new file; content = the complete file
  e.g. ### This is a newfile code:utils/helpers.py
### This is a modified code:{file}                   whole-file rewrite; content = the COMPLETE file - whatever you leave out is DELETED (for files without a structure tree, or a real rewrite; a text that drops most of a file's declarations is refused)
  e.g. ### This is a modified code:test.py
### This is a modified code:{file}%%%{path} ###      replace one declaration/section with its complete new text
  e.g. ### This is a modified code:test.py%%%[[class, Parser], [function, run]] ###
  [[start]] = the START SECTION of a file, in every language: everything before its first declaration (module docstring, imports, constants, top-level settings); to change an import or a constant there, modify [[start]] - content = the complete new start section
  e.g. ### This is a modified code:test.py%%%[[start]] ###
### This is an added code:{file}%%%{path} ###        insert right after it, same level; %%%[] = end of file, %%%[[start]] = at the end of the start section, before the first declaration (class / function / ...) - where new imports or constants go
  e.g. ### This is an added code:test.py%%%[[class, Parser], [function, run]] ###   (a new method right after run)
  e.g. ### This is an added code:test.py%%%[[start]] ###   (new import lines, before the first class / function)
  e.g. ### This is an added code:test.py%%%[] ###   (new code at the end of the file)
### This is a deleted code:{file}%%%{path} ###       delete it; the window holds only the header
  e.g. ### This is a deleted code:test.py%%%[[class, Parser], [function, helper]] ###
{path} = titles from the outermost declaration down, copied exactly from the structure tree, every enclosing one included, e.g. [[class, Parser], [function, run]]; never line numbers
files without a structure tree (.md .txt .html .css .json, config files) take whole-file headers only, never %%%
a part whose declaration is not found, or that would break the file's syntax, is NOT applied and you are told which; keep unrelated content as it is

CONTROL REPLIES (the whole reply is this one window)
### I need: {item}                       to see more; one request per line: folder hierarchy | file hierarchy: {file} | file content: {file} | file content: {file}: [kind, name][kind, name], [kind, name] (only those parts; titles copied from the file hierarchy; adjacent brackets = nested, comma = another part; [[start]] = the start section) | file content: {file}: [version: previous] or [version: N] (an earlier saved version of the file, e.g. from before a bad edit) | file summary: {file} | session task | current task list; the first time you ask for a file, and again whenever its hierarchy changed, you get its hierarchy first - then ask again for the parts, or the file content; only ask for files my folder hierarchy lists - create missing ones instead; """ + DATA_FILES_SHORT + """
  my messages use the same names as headings: ### This is my folder hierarchy: / ### This is my file hierarchy: {file} / ### This is my file content: {file} / ### This is my file summary: {file} / ### This is my session task: / ### This is my current task list: / ### This is my current error:
  the first task message holds my folder hierarchy and the session task; after it I send only what you ask for, and after a failed check only my current error (with short notes) - ask for anything else you need
### This is a table query: {table or database file}   then ONE read-only DuckDB SQL statement (SQL only - Python or other code for tables is never run) (SELECT / WITH / FROM / DESCRIBE / SUMMARIZE) that returns only the rows, columns or values you need, files by path relative to the project root: FROM read_csv('data/x.csv'), read_parquet(...), read_json(...), read_xlsx('data/x.xlsx', sheet = 'S'); a .duckdb / .sqlite / .db named on the header line is attached by its stem (SELECT * FROM shop.orders), a .sql script named there is loaded first. I run it and send back the result (CSV, at most 200 rows). Use it instead of asking for a table's file content (asking for a table file gives its sheets / tables, columns and first rows); several queries in a row are fine
### external action needed:\\\\n Problem: {summary}\\\\n Action: {what the user must do}      only when editing files cannot fix it; never just to build, run or test (I do that after every reply)
### task finished: {one-line summary}    only when you are sure nothing is left (then the checklist window)

TASK CHECKLIST
end every reply that sends files, and the task-finished reply, with one more window, the LAST one:
```
### This is current task_checklist.json
{"task_1: parse the config": "done", "task_2: add the CLI": "working", "task_3: handle bad input": "todo"}
```
items are parts of the result (a file, a feature, its tests), not steps; set them in your first reply, keep the keys, add or drop items as needed; "done" only when its code is in the project and its tests pass (I run them, not you); the run ends only when the checks pass AND every item is done; never send the checklist alone

TESTS (code files; none for LaTeX, Lean, Markdown, text)
- never put test-only code into project files (no test prints, demo mains, test hooks)
- for each created/changed testable file add a window ### Test case:{file} (e.g. ### Test case:test.py) holding a standalone test program for it (rules per language below); it is saved to <project>/.autotest/, run, then deleted
- it passes on exit code 0; a failing check prints what was expected and what it got, then exits non-zero; no input, servers, GUI or sleeps: it finishes in seconds
- every program (the project's entry point too) runs with NO input (stdin is empty) and is stopped when it prints more than 2 MB or uses too much memory: a program that reads input must stop cleanly when the input ends (per language below), never loop on an empty answer
- tests are kept as test #N and re-run on every check; a new test window always adds a test; rewrite a test that has not passed yet with ### Test case:{file}%%N (e.g. ### Test case:test.py%%3 rewrites test #3); a passed test is frozen - fix the code; drop a wrong one with a window whose first line is ### Test removed:N and whose content is the reason; acceptance tests (from the user) never change

LANGUAGES - titles in {path}, how the project is checked, how a test is written
PYTHON (.py): object-oriented; titles [class, n], [function, n] (methods too), [[main]] = the if __name__ == '__main__' block; no blocking calls (input(), plt.show()); input ends: input() raises EOFError, readline() returns '' - stop then; runs in a private venv, imports installed automatically; test = plain script with assert got == want, f"expected {want!r}, got {got!r}", run with the project folder as working dir and on sys.path (import by path from it); a pytest suite in the project is run too
C++ (.cpp .hpp): C++17, standard library, no CMake; the file with int main() is built with g++ -std=c++17 together with every source without main, so shared code goes in .hpp + .cpp without main; #pragma once; input ends when std::getline / std::cin >> fails - stop then; #include project headers by path from the project folder; titles [class|struct|enum|union|function, n], namespaces are not titles, methods sit under their class, a template<...> line belongs to its declaration, overloads need unique names, [[start]] = before the first declaration (new #include lines go there); a class/struct part ends with its ;; test = .cpp with its own main (assert or print to std::cerr and return 1), built with -I <project folder>
C# (.cs): every file belongs to a buildable .csproj or is one file-based app; titles [class|struct|interface|enum|record|method|constructor, n], namespaces are not titles, [[start]] = before the first declaration (new using lines go there); Console.ReadLine() returns null when input ends - stop then (never ?? "" in a loop); test = Program.cs (top-level code or Main) that exits 1 or throws on failure, built as a console project referencing the .csproj: public types only, add the namespaces with using
JAVA (.java): Java 17+, standard library unless a pom.xml is made; one public class per file named after it, package = folder path (no src/ without pom.xml); built with javac (mvn with pom.xml); titles [class|interface|enum|record|method|constructor, n], overloads need unique names, [[start]] = before the first declaration (new import lines go there); input ends when Scanner.hasNextLine() is false / readLine() returns null - stop then; test = one .java without a package line, first class has main, run as java -ea -cp <classes> <file>: throw new AssertionError("expected " + want + ", got " + got)
JAVASCRIPT (Node .js .mjs): CommonJS (require/module.exports) in .js, ES modules only in .mjs; titles [class|function|method, n] (const f = () => {} is [function, f]; class methods and function fields are [method, n]), [[start]] = before the first declaration (new require/import lines go there); no readline, servers, open timers or stdin (a program that must read stdin stops on its 'end' / readline 'close'); test = script in the same module system using node:assert/strict, run from <project>/.autotest/, so reach project files with '../' + their path
WEB (.html .css browser .js): a static site served from the project folder and opened in headless Chromium; no build step, npm or CDN: local files linked by relative path, module scripts import './x.js'; touch the DOM only when it is ready; opening a page must give no uncaught error, console.error, 404 or alert; .js titles as in JavaScript, .html/.css whole-file only; the main page is the .html target, else index.html; test = the BODY of an async function run inside a fresh, loaded copy of the page (no Node, require or import), with $(sel), $$(sel), text(sel), await click(sel), await fill(sel, v), await press(sel, 'Enter'), await sleep(ms), await waitFor(sel or () => cond), assert(c, msg), assertEqual(got, want, msg), mod (exports of an ES module under test); drive the page like a user, never reload or navigate
GO (.go): a module with go.mod (standard library unless the task names a module; never write go.sum); a package = a folder, imported as module path + folder (the module path comes with the project state); the program run is the package main folder with func main(); go build ./... must pass; unused imports/variables are errors; return error values, no os.Exit/log.Fatal outside main; input ends when bufio.Scanner.Scan() is false - stop then; all titles are top level: [function|struct|interface|type, n] and [method, Receiver.n] (never nested: [[method, Cache.Get]]); [[start]] = the start section (package line, import block, const/var blocks before the first declaration): modify it to change the import block, e.g. drop an unused import; const/var blocks after the first declaration and init() need a whole-file rewrite; test = file of package autotest with func TestXxx(t *testing.T) and t.Errorf("expected %v, got %v", want, got), run as go test -v <file> from the project folder: import project packages by path, exported names only (package main cannot be imported)
LEAN 4 (.lean): titles [def|theorem|structure|instance|..., n] (lemma = theorem), everything inside namespace X ... end X is nested under [namespace, X], [[start]] = the start section, everything before the first declaration (Lean needs every import at the very top: to add one, modify [[start]] with the complete new start section); checked with lake build (Lake project) or lean <file>; no test windows
LATEX (.tex): titles from the document hierarchy: [section, title], [subsection, title], environments [theorem, name] or untitled [proof]; a replaced node includes its \\\\section{...} line or \\\\begin...\\\\end; %%%[] appends at the end of the document body; layout: article 12pt with inputenc, amsmath, amssymb, amsthm, geometry (margin 1in) and the environments theorem, definition, lemma, example, remark, proof (numbered per section); no text outside an environment; start every section and environment with a short [tag] or {tag} saying what is inside; concise; never compiled
MARKDOWN (.md) / TEXT (.txt): whole files only (newfile; modified = the complete file; added = text appended at the end); Markdown is GitHub-flavoured: one # title, headings in order, fenced code with a language (so a .md file with code blocks always goes in a 4-backtick ```` window, see LONGER FENCE); text uses no Markdown and keeps the file's layout
""" + IMAGE_PROMPT + FILE_OPS_PROMPT + WAIT_PROMPT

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
- 更长的围栏（LONGER FENCE）：当文件内容中有以 ``` 开头的行时（带代码块的 Markdown 文件、文档、提示词），这个窗口的开始和结束都必须用 4 个反引号 ````。``` 窗口里的一行 ``` 会在那里结束窗口：文件在这一行被截断，后面的内容全部丢失。例如：
````
### This is a modified code:docs/setup.md
''' README: 如何构建 '''
# Setup
```bash
dotnet build
```
````
- 内容行绝不以 "### This is a" 或 "### Test case" 开头（请缩进）
- 路径相对于项目文件夹；使用真实换行；字符原样保留
- 每个代码标题行下先写 ''' ... ''' README（不会写入文件）；测试窗口不需要

禁止使用工具（NO TOOLS）
- 绝不要使用你自己的工具：不要代码执行（Python、代码解释器、分析工具），不要 Canvas、画布或 artifacts，不要创建文件、上传或下载链接，不要网页搜索；绝不要在你那边编写、运行或测试代码
- 所有内容都以代码窗口写在回复文本中：你的工具、面板或文件永远不会到达我的项目，所以只描述在那里所做修改的回复不会改变任何东西
- 每次回复后由我编译、运行并测试，再把结果发给你：对不在你代码窗口中的代码，绝不要说测试通过，也绝不要把任务项标为 done

标题行
（每个都附一个例子；例子中的层级是 test.py 里 Parser 类的 run 方法）
### This is a newfile code:{file}                    新文件；内容 = 完整文件
  例如 ### This is a newfile code:utils/helpers.py
### This is a modified code:{file}                   整文件重写；内容 = 完整文件 - 你没写出的内容都会被删除（用于没有结构树的文件，或真正的重写；删掉文件大部分声明的文本会被拒绝）
  例如 ### This is a modified code:test.py
### This is a modified code:{file}%%%{path} ###      用完整的新文本替换一个声明/章节
  例如 ### This is a modified code:test.py%%%[[class, Parser], [function, run]] ###
  [[start]] = 文件的开头部分（所有语言相同）：第一个声明之前的全部内容（模块文档字符串、导入、常量、顶层设置）；要修改那里的导入或常量，就修改 [[start]] - 内容 = 完整的新开头部分
  例如 ### This is a modified code:test.py%%%[[start]] ###
### This is an added code:{file}%%%{path} ###        在它之后、同一层级插入；%%%[] = 文件末尾，%%%[[start]] = 开头部分的末尾、第一个声明（类/函数等）之前 - 新的导入或常量写在这里
  例如 ### This is an added code:test.py%%%[[class, Parser], [function, run]] ###（紧接在 run 之后的新方法）
  例如 ### This is an added code:test.py%%%[[start]] ###（新的导入行，放在第一个类/函数之前）
  例如 ### This is an added code:test.py%%%[] ###（追加到文件末尾的新代码）
### This is a deleted code:{file}%%%{path} ###       删除它；窗口中只有标题行
  例如 ### This is a deleted code:test.py%%%[[class, Parser], [function, helper]] ###
{path} = 从最外层声明往下的各级标题，从结构树原样复制，包括每个外层，例如 [[class, Parser], [function, run]]；绝不用行号
没有结构树的文件（.md .txt .html .css .json、配置文件）只能整文件修改，绝不用 %%%
找不到声明、或会造成语法错误的部分不会被应用，并会告诉你是哪一个；无关内容保持原样

控制回复（整个回复就是这一个窗口）
### I need: {item}                       需要更多信息；每行一个请求：folder hierarchy | file hierarchy: {file} | file content: {file} | file content: {file}: [kind, name][kind, name], [kind, name]（只给这些部分；标题从文件层级中复制；相邻方括号 = 嵌套，逗号 = 另一部分；[[start]] = 开头部分）| file content: {file}: [version: previous] 或 [version: N]（该文件之前保存的版本，例如一次错误修改之前的）| file summary: {file} | session task | current task list；第一次请求某个文件、以及它的层级变化之后，你会先收到它的层级 - 然后再请求需要的部分或文件内容；只请求我的文件夹层级中列出的文件，缺少的文件直接新建；""" + DATA_FILES_SHORT_ZH + """
  我的消息使用相同名称作为标题：### This is my folder hierarchy: / ### This is my file hierarchy: {file} / ### This is my file content: {file} / ### This is my file summary: {file} / ### This is my session task: / ### This is my current task list: / ### This is my current error:
  第一条任务消息包含我的文件夹层级和本次任务；之后我只发送你请求的内容，检查失败后只发送当前错误（附简短说明）——你需要的其他信息都要主动请求
### This is a table query: {表格或数据库文件}   后接一条只读的 DuckDB SQL 语句（只接受 SQL - 处理表格的 Python 或其他代码一律不会运行）（SELECT / WITH / FROM / DESCRIBE / SUMMARIZE），只返回你需要的行、列或值，文件用相对项目根目录的路径：FROM read_csv('data/x.csv')、read_parquet(...)、read_json(...)、read_xlsx('data/x.xlsx', sheet = 'S')；标题行中写出的 .duckdb / .sqlite / .db 按文件名（不含扩展名）挂载（SELECT * FROM shop.orders），写出的 .sql 脚本会先被载入。我运行它并把结果发回（CSV，最多 200 行）。对表格用它代替请求整个文件内容（请求表格文件会得到其工作表/表、列和前几行）；可以连续发送多个查询
### external action needed:\\\\n Problem: {问题概要}\\\\n Action: {用户需要做的事}      仅当修改文件无法解决时使用；绝不为了编译、运行或测试而请求（每次回复后由我来做）
### task finished: {一行总结}            仅当确定没有剩余工作时使用（之后接清单窗口）

任务清单
每个发送文件的回复以及 task finished 回复，最后都再加一个窗口，作为最后一个窗口：
```
### This is current task_checklist.json
{"task_1: 解析配置": "done", "task_2: 添加命令行": "working", "task_3: 处理错误输入": "todo"}
```
任务项是结果的组成部分（文件、功能、测试），不是步骤；第一次回复时列出，之后保持相同的键，可增删；只有代码已在项目中且测试通过（由我运行，不是你）才标 "done"；只有检查通过且所有项都 done 运行才结束；清单绝不单独发送

测试（代码文件；LaTeX、Lean、Markdown、文本没有测试）
- 绝不在项目文件中写只为测试服务的代码（测试打印、演示 main、测试钩子）
- 每个被创建/修改、可测试的文件，加一个 ### Test case:{file} 窗口（例如 ### Test case:test.py），内容是检查它的独立测试程序（各语言规则见下）；它被保存到 <project>/.autotest/、运行、然后删除
- 退出码 0 即通过；检查失败时打印期望值和实际值，然后以非 0 退出；不要输入、服务器、GUI 或 sleep：几秒内结束
- 每个程序（包括项目的入口程序）运行时都没有输入（stdin 为空），输出超过 2 MB 或占用内存过多时会被停止：读取输入的程序必须在输入结束时干净地退出（各语言见下），绝不要在空回答上循环
- 测试以 test #N 保留并在每次检查时重跑；新的测试窗口总是新增测试；还没通过的测试用 ### Test case:{file}%%N 重写（例如 ### Test case:test.py%%3 重写 test #3）；通过过的测试被冻结 - 修改代码而不是测试；错误的测试用第一行为 ### Test removed:N、内容为原因的窗口删除；验收测试（用户写的）永远不变

各语言 - {path} 中的标题、项目如何检查、测试如何写
PYTHON (.py)：面向对象；标题 [class, n]、[function, n]（方法也是），[[main]] = if __name__ == '__main__' 块；不要阻塞调用（input()、plt.show()）；输入结束：input() 抛出 EOFError、readline() 返回 '' - 此时退出；在私有 venv 中运行，导入的包自动安装；测试 = 普通脚本，用 assert got == want, f"expected {want!r}, got {got!r}"，以项目文件夹为工作目录且在 sys.path 中（按从它开始的路径导入）；项目中的 pytest 测试也会运行
C++ (.cpp .hpp)：C++17、标准库、不要 CMake；含 int main() 的文件用 g++ -std=c++17 与所有不含 main 的源文件一起构建，所以共享代码放在 .hpp + 不含 main 的 .cpp；#pragma once；std::getline / std::cin >> 失败即输入结束 - 此时退出；按从项目文件夹开始的路径 #include；标题 [class|struct|enum|union|function, n]，命名空间不是标题，方法在其类之下，template<...> 行属于其声明，重载需要不同名字，[[start]] = 第一个声明之前（新的 #include 行写在这里）；class/struct 部分以 ; 结尾；测试 = 带自己 main 的 .cpp（assert，或打印到 std::cerr 并 return 1），用 -I <project folder> 构建
C# (.cs)：每个文件属于可构建的 .csproj，或是单文件应用；标题 [class|struct|interface|enum|record|method|constructor, n]，命名空间不是标题，[[start]] = 第一个声明之前（新的 using 行写在这里）；输入结束时 Console.ReadLine() 返回 null - 此时退出（绝不在循环里用 ?? ""）；测试 = Program.cs（顶层代码或 Main），失败时退出码 1 或抛异常，构建为引用 .csproj 的控制台项目：只用 public 类型，用 using 加命名空间
JAVA (.java)：Java 17+，除非创建 pom.xml 否则只用标准库；每个 public 类放在同名文件中，package = 文件夹路径（没有 pom.xml 就不要 src/）；用 javac 构建（有 pom.xml 用 mvn）；标题 [class|interface|enum|record|method|constructor, n]，重载需要不同名字，[[start]] = 第一个声明之前（新的 import 行写在这里）；Scanner.hasNextLine() 为 false / readLine() 返回 null 即输入结束 - 此时退出；测试 = 没有 package 行的 .java，第一个类带 main，以 java -ea -cp <classes> <file> 运行：throw new AssertionError("expected " + want + ", got " + got)
JAVASCRIPT (Node .js .mjs)：.js 用 CommonJS（require/module.exports），只有 .mjs 用 ES 模块；标题 [class|function|method, n]（const f = () => {} 是 [function, f]；类方法和函数字段是 [method, n]），[[start]] = 第一个声明之前（新的 require/import 行写在这里）；不要 readline、服务器、未清除的定时器或 stdin（必须读 stdin 的程序在 'end' / readline 'close' 时退出）；测试 = 与被测文件同一模块系统的脚本，用 node:assert/strict，从 <project>/.autotest/ 运行，所以用 '../' + 路径访问项目文件
WEB (.html .css 浏览器 .js)：静态网站，从项目文件夹提供并在无头 Chromium 中打开；不要构建步骤、npm 或 CDN：用相对路径链接本地文件，模块脚本 import './x.js'；DOM 就绪后才操作；打开页面不能有未捕获错误、console.error、404 或 alert；.js 标题同 JavaScript，.html/.css 只能整文件修改；主页面是 .html 目标文件，否则是 index.html；测试 = 在页面的全新已加载副本中运行的 async 函数体（没有 Node、require、import），可用 $(sel)、$$(sel)、text(sel)、await click(sel)、await fill(sel, v)、await press(sel, 'Enter')、await sleep(ms)、await waitFor(sel 或 () => cond)、assert(c, msg)、assertEqual(got, want, msg)、mod（被测 ES 模块的导出）；像用户一样操作页面，不要重新加载或跳转
GO (.go)：带 go.mod 的模块（除非任务指定模块，否则只用标准库；绝不写 go.sum）；一个包 = 一个文件夹，以模块路径 + 文件夹导入（模块路径随项目状态给出）；被运行的程序是带 func main() 的 package main 文件夹；go build ./... 必须通过；未使用的导入/变量是错误；返回 error 值，main 之外不要 os.Exit/log.Fatal；bufio.Scanner.Scan() 为 false 即输入结束 - 此时退出；所有标题都是顶层：[function|struct|interface|type, n] 和 [method, Receiver.n]（绝不嵌套：[[method, Cache.Get]]）；[[start]] = 开头部分（第一个声明之前的 package 行、import 块、const/var 块）：要修改 import 块（例如删掉未使用的导入）就修改 [[start]]；第一个声明之后的 const/var 块和 init() 需整文件重写；测试 = package autotest 的文件，含 func TestXxx(t *testing.T) 和 t.Errorf("expected %v, got %v", want, got)，从项目文件夹以 go test -v <file> 运行：按路径导入项目包，只用导出名（package main 不能导入）
LEAN 4 (.lean)：标题 [def|theorem|structure|instance|..., n]（lemma = theorem），namespace X ... end X 中的内容都嵌套在 [namespace, X] 下，[[start]] = 开头部分，即第一个声明之前的全部内容（Lean 要求所有 import 都在文件最开头：要新增 import，请用完整的新开头部分修改 [[start]]）；用 lake build（Lake 项目）或 lean <file> 检查；没有测试窗口
LATEX (.tex)：标题来自文档层级：[section, 标题]、[subsection, 标题]、环境 [theorem, 名称] 或无标题的 [proof]；替换的节点包含其 \\\\section{...} 行或 \\\\begin...\\\\end；%%%[] 追加到正文末尾；版式：article 12pt，使用 inputenc、amsmath、amssymb、amsthm、geometry（页边距 1in），以及 theorem、definition、lemma、example、remark、proof 环境（按 section 编号）；文字不要放在环境之外；每个 section 和环境开头写一个简短的 [标签] 或 {标签} 说明内容；简洁；不会被编译
MARKDOWN (.md) / 文本 (.txt)：只能整文件修改（newfile；modified = 完整文件；added = 追加到末尾）；Markdown 用 GitHub 风格：一个 # 标题、标题层级按顺序、代码块写明语言（所以带代码块的 .md 文件总是放在 4 个反引号的 ```` 窗口中，见 LONGER FENCE）；文本不用 Markdown，保持文件原有版式
""" + IMAGE_PROMPT_ZH + FILE_OPS_PROMPT_ZH + WAIT_PROMPT_ZH
