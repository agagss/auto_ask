import ast
import json
import re
from datetime import datetime
from pathlib import Path

# The checklist window's header, e.g. "### This is current task_checklist.json".
# Also accepted: "the current", "task checklist", no ".json", a trailing ":" or
# "###", and the JSON starting on the header line itself ("rest").
CHECKLIST_HEADER_RE = re.compile(
    r"^[ \t]*###[ \t]*(?:this[ \t]+is[ \t]+)?(?:the[ \t]+)?current[ \t]+"
    r"task[_ \t]?checklist(?:\.json)?[ \t]*:?(?P<rest>[^\r\n]*)$",
    re.IGNORECASE | re.MULTILINE,
)
# Opening fence of a code window (same rule as ReplyProtocol.FENCE_OPEN_RE).
FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})(?P<info>[^\r\n]*)$")

DONE, WORKING, TODO = "done", "working", "todo"
STATUS_ALIASES = {
    "done": DONE, "completed": DONE, "complete": DONE, "finished": DONE,
    "passed": DONE, "ok": DONE, "yes": DONE, "true": DONE,
    "working": WORKING, "in progress": WORKING, "inprogress": WORKING,
    "doing": WORKING, "ongoing": WORKING, "wip": WORKING, "started": WORKING,
    "todo": TODO, "to do": TODO, "pending": TODO, "not started": TODO,
    "open": TODO, "planned": TODO, "no": TODO, "false": TODO,
}


def normalize_status(value) -> str:
    """
    Inputs: value (str|bool|dict) - a checklist value as the LLM wrote it
    ("Done", "in-progress", True, {"status": "todo"}, ...).
    Output: str - "done", "working" or "todo" for known spellings; any other
    text is returned lower-cased (and counts as not done).
    """
    if isinstance(value, dict):
        value = value.get("status", "")
    if isinstance(value, bool):
        return DONE if value else TODO
    key = re.sub(r"[-_]+", " ", str(value)).strip().lower()
    return STATUS_ALIASES.get(key, key or TODO)


def _json_span(text: str, start: int) -> int:
    """
    Inputs: text (str); start (int) - index of a "{".
    Output: int - index just past the matching "}" (quotes of both kinds and
    backslash escapes are respected); len(text) if it is never closed.
    """
    depth, quote, i = 0, "", start
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return len(text)


def _header_rest(m: re.Match) -> str:
    """
    Inputs: m (re.Match) - a CHECKLIST_HEADER_RE match.
    Output: str - what followed the header on its line (the start of the JSON
    when the LLM wrote it there), without a trailing "###"; "" if nothing.
    """
    rest = m.group("rest").strip()
    if rest.endswith("###"):
        rest = rest[:-3].rstrip()
    return rest + "\n" if rest else ""


def _checklist_in_window(info: str, body: list[str], out: list[str]) -> str | None:
    """
    Inputs: info (str) - the opening fence's info string; body (list[str]) -
    the window's lines (with line endings); out (list[str]) - text kept so far
    (its last header line is removed when it belongs to this window).
    Output: str|None - the raw checklist text if this window is the task
    checklist, else None. The header may be the window's first line, on the
    fence line (```### This is current task_checklist.json) or the last line
    above the window (a Markdown heading); in the last two cases the window
    must hold a JSON object.
    """
    first = next((k for k, line in enumerate(body) if line.strip()), None)
    if first is not None:
        hm = CHECKLIST_HEADER_RE.match(body[first].rstrip("\r\n"))
        if hm:
            return _header_rest(hm) + "".join(body[first + 1:])

    looks_like_json = "".join(body).lstrip().startswith("{")
    if not looks_like_json:
        return None

    hm = CHECKLIST_HEADER_RE.match(info.strip())
    if hm:
        return _header_rest(hm) + "".join(body)

    k = len(out) - 1
    while k >= 0 and not out[k].strip():
        k -= 1
    if k >= 0:
        hm = CHECKLIST_HEADER_RE.match(out[k].rstrip("\r\n"))
        if hm:
            del out[k:]
            return _header_rest(hm) + "".join(body)
    return None


def split_checklist(text: str) -> tuple[str, str | None]:
    """
    Inputs: text (str) - raw LLM reply.
    Output: (rest, raw) - rest is the reply with every task-checklist window
    removed (so the code parser never sees it); raw is the text of the last
    checklist found (header removed, JSON not yet parsed), or None.
    Without any code fence in the reply, a bare header line followed by a
    {...} object is taken (and removed) instead.
    """
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    raw: str | None = None
    fenced = False
    i = 0
    while i < len(lines):
        m = FENCE_OPEN_RE.match(lines[i].rstrip("\r\n"))
        if not m or (m.group("fence")[0] == "`" and "`" in m.group("info")):
            out.append(lines[i])
            i += 1
            continue

        fenced = True
        fence = m.group("fence")
        closing = re.compile(
            r"^[ \t]{0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*$"
        )
        j = i + 1
        while j < len(lines) and not closing.match(lines[j].rstrip("\r\n")):
            j += 1
        body = lines[i + 1:j]
        found = _checklist_in_window(m.group("info"), body, out)
        if found is not None:
            raw = found
        else:
            # The checklist written at the end of a code window: cut it off,
            # so it never ends up inside the file.
            cut = next((k for k, line in enumerate(body)
                        if CHECKLIST_HEADER_RE.match(line.rstrip("\r\n"))), None)
            if cut is None:
                out.extend(lines[i:j + 1])
            else:
                hm = CHECKLIST_HEADER_RE.match(body[cut].rstrip("\r\n"))
                raw = _header_rest(hm) + "".join(body[cut + 1:])
                out.extend([lines[i], *body[:cut], *lines[j:j + 1]])
        i = j + 1

    if fenced:
        return "".join(out), raw

    m = CHECKLIST_HEADER_RE.search(text)
    if not m:
        return text, None
    brace = text.find("{", m.start("rest"))
    if brace < 0:
        return text[:m.start()] + text[m.end():], m.group("rest")
    end = _json_span(text, brace)
    return text[:m.start()] + text[end:], text[brace:end]


def parse_checklist(raw: str) -> tuple[dict[str, str] | None, str | None]:
    """
    Inputs: raw (str) - text from split_checklist().
    Output: (items, None) with items {task: "done"|"working"|"todo"|other}
    in the LLM's order, or (None, reason) when it is not a non-empty JSON
    object. Single-quoted (Python-style) dicts are accepted too.
    """
    s = (raw or "").strip()
    brace = s.find("{")
    if brace < 0:
        return None, "the checklist window holds no JSON object"
    chunk = s[brace:_json_span(s, brace)]
    try:
        data = json.loads(chunk)
    except ValueError:
        try:
            data = ast.literal_eval(chunk)
        except (ValueError, SyntaxError) as e:
            return None, f"the checklist is not valid JSON ({e})"
    if not isinstance(data, dict) or not data:
        return None, 'the checklist must be a non-empty JSON object {"task": "status"}'
    return {str(k).strip(): normalize_status(v) for k, v in data.items()}, None


class TaskChecklist:
    """
    The LLM's own task list for one run. Every reply ends with a
    `### This is current task_checklist.json` window; the newest one replaces
    the list (items may be added or dropped mid-run) and is saved to
    <session folder>/task_checklist.json, next to meta.json, as
    {"task": "status", ...}. Every update (with what was added, removed and
    changed) is appended to task_checklist_history.json in the same folder.
    """

    FILE_NAME = "task_checklist.json"
    HISTORY_NAME = "task_checklist_history.json"

    def __init__(self, folder: str | Path):
        """
        Inputs: folder (str|Path) - the session log folder (log/<time>/).
        Output: None. Starts empty; nothing is written until update().
        """
        self.folder = Path(folder)
        self.items: dict[str, str] = {}
        self.history: list[dict] = []
        self.received = False

    @property
    def path(self) -> Path:
        """Inputs: none. Output: Path - <folder>/task_checklist.json."""
        return self.folder / self.FILE_NAME

    @property
    def history_path(self) -> Path:
        """Inputs: none. Output: Path - <folder>/task_checklist_history.json."""
        return self.folder / self.HISTORY_NAME

    def update(self, items: dict[str, str], round_no: int) -> dict:
        """
        Inputs: items (dict) - parsed checklist {task: status}; round_no
        (int) - the reply round it came from.
        Output: dict - the history entry {"round", "time", "tasks", "added",
        "removed", "changed"}. Replaces the list and saves both files.
        """
        old = self.items
        entry = {
            "round": round_no,
            "time": datetime.now().isoformat(timespec="seconds"),
            "tasks": dict(items),
            "added": [k for k in items if k not in old],
            "removed": [k for k in old if k not in items],
            "changed": {k: [old[k], v] for k, v in items.items()
                        if k in old and old[k] != v},
        }
        self.items = dict(items)
        self.received = True
        self.history.append(entry)
        self.save()
        return entry

    def all_done(self) -> bool:
        """Inputs: none. Output: bool - the list is non-empty and every item is "done"."""
        return bool(self.items) and all(v == DONE for v in self.items.values())

    def not_done(self) -> list[str]:
        """Inputs: none. Output: list[str] - items whose status is not "done", in order."""
        return [k for k, v in self.items.items() if v != DONE]

    def counts(self) -> str:
        """Inputs: none. Output: str - e.g. "3/5 done"."""
        done = sum(v == DONE for v in self.items.values())
        return f"{done}/{len(self.items)} done"

    def as_json(self) -> str:
        """Inputs: none. Output: str - the current list as indented JSON."""
        return json.dumps(self.items, indent=2, ensure_ascii=False)

    def save(self) -> None:
        """
        Inputs: none.
        Output: None. Writes task_checklist.json and the history file
        (temp file + replace, so a crash never leaves half a file). Errors
        are printed, never raised.
        """
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            for path, data in ((self.path, self.items), (self.history_path, self.history)):
                tmp = path.with_suffix(path.suffix + ".tmp")
                tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                               encoding="utf-8")
                tmp.replace(path)
        except OSError as e:
            print(f"[Checklist] Could not save the checklist: {e}")
