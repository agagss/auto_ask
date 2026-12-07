"""
resume_protocol.py - what a resumed chat gets first (agents/pipeline_agent.py).

When a run continues an earlier chat (same title, or a chat URL), the files are compared
with how that chat left them (local/file_history.py: FileHistory.offline_changes). The
first message is then a resume notice instead of the usual task message:
    * files changed offline: "### This is a resume notice", every changed script / text
      file as a unified diff ("### This is my offline diff:"), the folder hierarchy, and
      the request to answer with OFFLINE_ACK alone; that answer is followed by
      RESUME_CONTINUE_PROMPT. Files added or deleted offline are not sent: the folder
      hierarchy shows them, and the LLM asks for them when it needs them;
    * nothing changed: "### This is a resume notice" and "keep doing your task".
RESUME_RULE (+ _ZH) is the part of the agent prompt (llm/protocols/docker_protocol.py)
that explains this; the notice itself names the acknowledgement line too, so a chat
started with an older prompt still knows what to answer.
"""
import difflib
import re

RESUME_NOTICE = "### This is a resume notice"
OFFLINE_DIFF = "### This is my offline diff:"
OFFLINE_ACK = "### This is a modified offline diff acknowledgement"

# The acknowledgement line; spelling slips (an "a" / "an", "acknowledgment",
# "aknowledgement") are accepted.
OFFLINE_ACK_RE = re.compile(
    r"^[ \t]*###[ \t]*this[ \t]+is[ \t]+(?:an?[ \t]+)?modified[ \t]+offline[ \t]+diff[ \t]+"
    r"a?c?k?nowle?dge?ment",
    re.IGNORECASE,
)

DIFF_FILE_MAX_CHARS = 12_000     # a longer diff is replaced by a note (ask for the file)
DIFF_TOTAL_MAX_CHARS = 40_000    # diffs past this are replaced by notes too

RESUME_RULE = (
    "RESUMED CHAT\n"
    "when this chat is continued later, my first message starts with " + RESUME_NOTICE + "\n"
    "- if it holds " + OFFLINE_DIFF + " (files I changed myself since your last reply, as a "
    "unified diff: lines with - were removed, lines with + were added), take those changes "
    "as the current content of the files and reply with ONE window holding only this line, "
    "nothing else:\n"
    + OFFLINE_ACK + "\n"
    "  then I tell you to go on with the task; files added or deleted offline are not in "
    "the diff - the folder hierarchy in that message shows them; ask with ### I need when you "
    "need one\n"
    "- if it says no file has changed, keep doing your task in the usual reply format\n"
)

RESUME_RULE_ZH = (
    "恢复的对话（RESUMED CHAT）\n"
    "当本对话之后被继续时，我的第一条消息以 " + RESUME_NOTICE + " 开头\n"
    "- 如果其中有 " + OFFLINE_DIFF + "（你上次回复之后我自己修改过的文件，unified diff 格式：以 - "
    "开头的行被删除，以 + 开头的行被添加），把这些修改当作这些文件的当前内容，并且只回复一个窗口，"
    "窗口中只有下面这一行，不要其他任何内容：\n"
    + OFFLINE_ACK + "\n"
    "  然后我会告诉你继续任务；离线新增或删除的文件不在 diff 中 - 该消息中的文件夹层级会显示它们；"
    "需要时用 ### I need 请求\n"
    "- 如果消息说没有文件被修改，就按通常的回复格式继续你的任务\n"
)

RESUME_CONTINUE_PROMPT = (
    "Thanks. Keep doing your task now, in exactly the required reply format: the code windows "
    "and their test windows, then the task checklist window last. If you need to see a file "
    "first, ask with ### I need: ... ; if the task is already complete, send ### task "
    "finished.\n"
)

NO_CHANGE_NOTE = (
    "No file has changed since last time. Keep doing your task, in exactly the required reply "
    "format (code windows, their test windows, then the task checklist window); ask with "
    "### I need: ... for anything you need to see first.\n"
)

CHANGED_NOTE = (
    "I have some files modified offline since your last reply in this chat. Their changes "
    "are below as a unified diff (- = removed line, + = added line); take them as the current "
    "content of those files.\n"
)

ACK_REQUEST = (
    "Files added or deleted offline are not in the diff: the folder hierarchy above shows "
    "them; ask with ### I need: ... when you need one. Now reply with ONE window holding only "
    "this line, nothing else (I then tell you to go on):\n" + OFFLINE_ACK + "\n"
)

TASK_CHANGED_NOTE = "The task of this chat has changed; this is the task now:"

# Requests left unanswered when the chat was left (ChatSession.pending_requests): they
# are answered right after the notice (or after the acknowledgement).
PENDING_NOTE = (
    "Before this chat was left you asked for files you never got: {names}. They follow "
    "now, read from disk as they are now (a part that no longer exists is named).\n"
)
WHOLE_CHANGED_NOTE = (
    "These files you had asked for were changed offline since your last reply: {names}. "
    "They are sent in full below, as they are now; take them as their current content.\n"
)


def pending_note(pending) -> str:
    """
    Inputs: pending (Iterable[str]) - files asked for and never sent (relative paths).
    Output: str - PENDING_NOTE naming them; "" for none.
    """
    names = ", ".join(f"`{p}`" for p in pending)
    return PENDING_NOTE.format(names=names) if names else ""


def offline_diff(rel: str, old: str, new: str) -> str:
    """
    Inputs: rel (str) - the file's path relative to the project; old (str) - its content
    when the chat was left; new (str) - its content now.
    Output: str - a unified diff (headers a/<rel>, b/<rel>, 3 lines of context), every
    line ending in a newline ("\\ No newline at end of file" marks a last line without one).
    """
    out = []
    for line in difflib.unified_diff(old.splitlines(keepends=True),
                                     new.splitlines(keepends=True),
                                     fromfile=f"a/{rel}", tofile=f"b/{rel}"):
        if line.endswith("\n"):
            out.append(line)
        else:
            out.append(line + "\n\\ No newline at end of file\n")
    return "".join(out)


def _fence(text: str) -> str:
    """
    Inputs: text (str) - what a code window will hold.
    Output: str - a backtick fence longer than any backtick run at a line start in text
    (at least ```), so the window cannot be closed early.
    """
    longest = max((len(m.group(0)) for m in re.finditer(r"^[ \t]*(`+)", text, re.MULTILINE)),
                  default=0)
    return "`" * max(3, longest + 1)


def resume_prompt(changes: dict, folder: str, task: str | None = None,
                  pending=(), whole=(), replay: str = "") -> tuple[str, bool]:
    """
    Inputs: changes (dict) - FileHistory.offline_changes() result ({"modified": [{"rel",
    "old", "new"}], "binary", "new", "deleted"}); folder (str) - the folder tree now;
    task (str|None) - the task, given only when it differs from the chat's earlier one;
    pending (Iterable[str]) - files the LLM asked for and never got (sent right after
    this notice, or after the acknowledgement); whole (Iterable[str]) - those of them
    that changed offline: the caller took them out of changes, they are sent in full;
    replay (str) - what applying the chat's unapplied last reply did (PipelineAgent.
    _replay_last_reply), put right after RESUME_NOTICE ("" = nothing).
    Output: (prompt, needs_ack) - the resume notice. With modified, other changed or
    deleted files:
    RESUME_NOTICE, CHANGED_NOTE, "### This is my offline diff:" with every diff in one
    ```diff window (a diff over DIFF_FILE_MAX_CHARS, or past DIFF_TOTAL_MAX_CHARS, is
    replaced by a note naming the file), the other changed and the deleted files by name
    (the caller passes only files the LLM has seen; the whole ones
    as "sent in full after your acknowledgement"), "### This is my folder hierarchy:" and
    ACK_REQUEST - needs_ack True. Otherwise RESUME_NOTICE, then WHOLE_CHANGED_NOTE when
    whole files changed, else NO_CHANGE_NOTE, and PENDING_NOTE when files are pending -
    needs_ack False (the pending files follow in the same message). A changed task is
    added as "### This is my session task:" in both.
    """
    task_block = (f"### This is my session task:\n{TASK_CHANGED_NOTE}\n{task.strip()}"
                  if task and task.strip() else "")
    pending, whole = list(pending or []), list(whole or [])
    modified = list(changes.get("modified") or [])
    if not (modified or changes.get("binary") or changes.get("deleted")):
        parts = [RESUME_NOTICE]
        if replay:
            parts.append(replay.rstrip("\n"))
        if task_block:
            parts.append(task_block)
        if whole:
            parts.append(WHOLE_CHANGED_NOTE.format(
                names=", ".join(f"`{w}`" for w in whole)).rstrip("\n"))
        else:
            parts.append(NO_CHANGE_NOTE.rstrip("\n"))
        if pending:
            parts.append(pending_note(pending).rstrip("\n"))
        return "\n\n".join(parts) + "\n", False

    diffs, notes, used = [], [], 0
    for it in modified:
        diff = offline_diff(it["rel"], it["old"], it["new"])
        if len(diff) > DIFF_FILE_MAX_CHARS or used + len(diff) > DIFF_TOTAL_MAX_CHARS:
            notes.append(f"- {it['rel']}: changed offline, but its diff is too long to show "
                         f"here; ask for it with ### I need: file content: {it['rel']}")
            continue
        diffs.append(diff)
        used += len(diff)
    for rel in changes.get("binary") or []:
        notes.append(f"- {rel}: changed offline (not a text file, no diff)")
    for rel in changes.get("deleted") or []:
        notes.append(f"- {rel}: deleted offline")
    for rel in whole:
        notes.append(f"- {rel}: changed offline; you had asked for it, so it is sent in "
                     "full after your acknowledgement")

    body = "".join(diffs)
    parts = [RESUME_NOTICE, *([replay.rstrip("\n")] if replay else []),
             CHANGED_NOTE.rstrip("\n")]
    if body:
        fence = _fence(body)
        parts.append(f"{OFFLINE_DIFF}\n{fence}diff\n{body}{fence}")
    if notes:
        parts.append("\n".join(notes))
    parts.append(f"### This is my folder hierarchy:\n{folder}")
    if task_block:
        parts.append(task_block)
    parts.append(ACK_REQUEST.rstrip("\n"))
    return "\n\n".join(parts) + "\n", True
