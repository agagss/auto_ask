"""
ignore_rules.py - the Include and Ignore lists of a project folder.

Ignore: the files and folders a run leaves alone (never copied to the output folder,
shown in the prompt's file tree, sent when the LLM asks for them, checkpointed or
synced). Include: when not empty, the LLM only sees the files it matches (file tree,
pasted files, extra-file requests); everything else is still copied and built.
Ignore wins over Include.

Entry syntax, the same for both lists (gitignore style; one entry per chip, or one
per line / comma-separated in text; a line starting with "#" is a comment):
  name     a file or folder name at any depth; fnmatch globs allowed
           (".venv", "build", "*.log", "cmake-build-*", "src/")
  a/b      a path relative to the folder (globs allowed): that file or folder and
  /name    everything under it ("data/raw", "/history", "docs/*.pdf")
A trailing "/" is accepted ("build/") and means the same as without it.
"""
import fnmatch
import os
from collections.abc import Iterable, Iterator
from pathlib import Path


def parse_ignore_text(text) -> list[str]:
    """
    Inputs: text (str | Iterable[str] | None) - a list field: one string with entries
    separated by new lines or commas (lines starting with "#" are comments), or a list
    of chips (each chip may itself hold several comma-separated entries).
    Output: list[str] - the stripped, non-empty entries in order, duplicates removed
    (quotes from "Copy as path" removed).
    """
    if text is None:
        return []
    if not isinstance(text, str):
        text = "\n".join(str(item) for item in text if item is not None)
    entries = []
    for line in text.splitlines():
        if line.strip().startswith("#"):
            continue
        for part in line.split(","):
            entry = part.strip().strip('"').strip("'").strip()
            if entry:
                entries.append(entry)
    return list(dict.fromkeys(entries))


class IgnoreRules:
    """
    Matcher for an Ignore list, optionally narrowed by an Include list (see the
    module docstring for the entry syntax).

        rules = IgnoreRules([".venv", "*.log", "data/raw"], include=["src/", "*.md"])
        rules.match_rel("src/.venv/lib/x.py")   # True  (ignored: a name at any depth)
        rules.selects("src/app.py")             # True  (included, not ignored)
        rules.selects("setup.py")               # False (not in the Include list)
        list(rules.iter_files(root))            # every selected file, relative
        list(rules.iter_files(root, include=False))   # every file not ignored
    """

    def __init__(self, patterns: Iterable[str] = (), include: Iterable[str] | None = ()):
        """
        Inputs: patterns (Iterable[str]) - Ignore list entries; include
        (Iterable[str]|None) - Include list entries (empty / None = everything).
        Output: None. Splits the entries into self.names (no "/": matched against
        every path component) and self.paths (with "/" or a leading "/": matched
        against the path relative to the folder and each of its parent folders);
        self.include is the Include list's own IgnoreRules, or None when it is empty.
        """
        names, paths = [], []
        for raw in patterns:
            p = str(raw).strip().replace("\\", "/")
            while p.startswith("./"):
                p = p[2:]
            anchored = p.startswith("/")
            p = p.strip("/")
            if not p:
                continue
            (paths if anchored or "/" in p else names).append(p)
        self.names: list[str] = list(dict.fromkeys(names))
        self.paths: list[str] = list(dict.fromkeys(paths))
        inc = IgnoreRules(include) if include else None
        self.include: IgnoreRules | None = inc if inc else None

    def __bool__(self) -> bool:
        """Inputs: none. Output: bool - True when the lists leave out anything."""
        return bool(self.names or self.paths or self.include)

    @property
    def patterns(self) -> list[str]:
        """Inputs: none. Output: list[str] - the Ignore entries, paths written as "/path"."""
        return self.names + ["/" + p for p in self.paths]

    def match_name(self, name: str) -> bool:
        """
        Inputs: name (str) - one file or folder name.
        Output: bool - it equals or fnmatches (case-sensitive) a name entry.
        """
        return any(name == n or fnmatch.fnmatchcase(name, n) for n in self.names)

    def match_rel(self, rel: str | Path) -> bool:
        """
        Inputs: rel (str | Path) - a path relative to the folder.
        Output: bool - True when it is IGNORED: any of its components matches a name
        entry, or the path or one of its parent folders matches a path entry. (The
        Include list plays no part here; see selects.)
        """
        parts = [p for p in Path(rel).as_posix().split("/") if p not in ("", ".")]
        if any(self.match_name(part) for part in parts):
            return True
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            if any(prefix == p or fnmatch.fnmatchcase(prefix, p) for p in self.paths):
                return True
        return False

    def included(self, rel: str | Path) -> bool:
        """
        Inputs: rel (str | Path) - a file path relative to the folder.
        Output: bool - True when there is no Include list, or the file matches it
        (a name/glob at any depth - "src/" covers every file under a src folder - or a
        path, or one of its parent folders).
        """
        return self.include is None or self.include.match_rel(rel)

    def selects(self, rel: str | Path) -> bool:
        """
        Inputs: rel (str | Path) - a file path relative to the folder.
        Output: bool - True when the file is not ignored and is included.
        """
        return not self.match_rel(rel) and self.included(rel)

    def gitignore_lines(self) -> list[str]:
        """
        Inputs: none.
        Output: list[str] - the Ignore entries as gitignore lines (for a git exclude
        file): names as they are (they match at any depth), paths anchored as "/path";
        a line starting with "!" or "#" is escaped with a backslash. The Include list
        is not part of it.
        """
        return [("\\" + p) if p[0] in "!#" else p for p in self.patterns]

    def iter_files(self, root: str | Path, include: bool = True) -> Iterator[Path]:
        """
        Inputs: root (str | Path) - the folder to walk; include (bool) - also apply
        the Include list (False: every file that is not ignored, e.g. for copying).
        Output: Iterator[Path] - every such file (or link to one) under root, relative
        to root, folder by folder in name order. Ignored folders are not entered, so a
        large .venv or node_modules costs nothing. Links to folders are not followed.
        A missing root gives nothing.
        """
        root = Path(root)
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = Path(dirpath).relative_to(root)
            dirnames[:] = sorted(d for d in dirnames if not self.match_rel(rel_dir / d))
            for name in sorted(filenames):
                rel = rel_dir / name
                if self.match_rel(rel) or (include and not self.included(rel)):
                    continue
                yield rel
