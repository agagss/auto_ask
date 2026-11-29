"""
file_ops_protocol.py - deleting and moving project files from an LLM reply.

The LLM sends one window holding one or more operation lines (no README, no
other content):

    ```
    ### This is a file deletion:old/unused.py
    ### This is a file move:[utils/helpers.py, core/helpers.py]
    ```

  * "### This is a file deletion:{full_filename}"            delete one file
  * "### This is a file move:[{old_filename}, {new_filename}]" move / rename one
    file (missing folders of the new path are created; an existing new path is
    never overwritten)

  * "### This is a folder deletion:{folder}"                 delete a folder and
    everything in it (refused when it holds a protected or ignored file)

Paths are relative to the project folder. Folders can be deleted, but only
files are moved. ReplyProtocol applies every operation of a reply BEFORE its
code windows, in reply order, so a moved file is edited under its new path in
the same reply.

  * parse_file_op_window() - recognises such a window (used by ReplyProtocol)
  * parse_move_spec()      - "[a, b]" / "a -> b" -> (a, b)
  * FileOpError            - why an operation was refused (message for the LLM)
"""
import re

_OP_LINE_RE = re.compile(
    r"^[ \t]*###[ \t]*(?:this[ \t]+is[ \t]+)?(?:an?[ \t]+)?(?P<target>file|folder|directory|dir)[ \t]*"
    r"(?P<op>deletion|delete|removal|remove|move|rename)[ \t]*:[ \t]*"
    r"(?P<spec>[^\r\n]*?)[ \t]*(?:###)?[ \t]*$",
    re.IGNORECASE,
)
_DELETE_WORDS = {"deletion", "delete", "removal", "remove"}
_QUOTES = "`'\""

# Folders an operation may never touch (as any part of the path).
PROTECTED_PARTS = {".git", ".hg", ".venv", "venv", "env", "node_modules",
                   "__pycache__", "log", ".autotest"}


class FileOpError(ValueError):
    """An operation that was refused; the message is written for the LLM."""


def _clean_path(text: str) -> str:
    """
    Inputs: text (str) - one path as the LLM wrote it.
    Output: str - the path without surrounding blanks / quotes, "\\" turned
    into "/", and a leading "./" dropped.
    """
    path = text.strip().strip(_QUOTES).strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def parse_move_spec(spec: str) -> tuple[str, str] | None:
    """
    Inputs: spec (str) - text after "### This is a file move:", e.g.
    "[utils/a.py, core/a.py]", "utils/a.py, core/a.py" or "utils/a.py -> core/a.py".
    Output: (old, new) - both cleaned paths; None when the spec does not name
    exactly two non-empty paths.
    """
    spec = spec.strip()
    if spec.startswith("[") and spec.endswith("]"):
        spec = spec[1:-1]
    parts = re.split(r"\s*(?:->|=>|,)\s*", spec)
    parts = [_clean_path(p) for p in parts if p.strip()]
    if len(parts) != 2 or not all(parts):
        return None
    return parts[0], parts[1]


def parse_file_op_window(window: str) -> list[dict] | None:
    """
    Inputs: window (str) - the content of one code window.
    Output: list[dict] | None - None when the window's first non-blank line
    is not a file-operation line. Otherwise one item per operation line, in
    order:
        {"kind": "delete", "path": str}
        {"kind": "delete_folder", "path": str}
        {"kind": "move", "src": str, "dst": str}
        {"kind": "file_op_error", "line": str, "reason": str}  (malformed line)
    Lines that are no operation line (blank lines, a stray README) are ignored.
    """
    lines = [l for l in window.strip("\r\n").splitlines() if l.strip()]
    if not lines or not _OP_LINE_RE.match(lines[0]):
        return None
    items: list[dict] = []
    for line in lines:
        m = _OP_LINE_RE.match(line)
        if not m:
            continue
        op, spec = m.group("op").lower(), m.group("spec")
        folder = m.group("target").lower() != "file"
        if op in _DELETE_WORDS:
            path = _clean_path(spec).rstrip("/")
            if path:
                items.append({"kind": "delete_folder" if folder else "delete",
                              "path": path})
            else:
                items.append({"kind": "file_op_error", "line": line.strip(),
                              "reason": "no %s named after the colon"
                                        % ("folder" if folder else "file")})
            continue
        if folder:
            items.append({"kind": "file_op_error", "line": line.strip(),
                          "reason": "folders cannot be moved; move their "
                                    "files one by one with ### This is a file move"})
            continue
        pair = parse_move_spec(spec)
        if pair:
            items.append({"kind": "move", "src": pair[0], "dst": pair[1]})
        else:
            items.append({"kind": "file_op_error", "line": line.strip(),
                          "reason": "a move needs exactly two paths: "
                                    "[old_filename, new_filename]"})
    return items


def check_protected(rel: str) -> None:
    """
    Inputs: rel (str) - a cleaned project-relative path.
    Output: None. Raises FileOpError when the path is empty, is the project
    folder itself, or passes through one of PROTECTED_PARTS.
    """
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts:
        raise FileOpError("the path is the project folder itself")
    bad = next((p for p in parts if p in PROTECTED_PARTS), None)
    if bad:
        raise FileOpError(f"files inside '{bad}/' cannot be deleted or moved")
