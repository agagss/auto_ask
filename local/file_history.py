"""
file_history.py - every version of the files a chat session asks for or changes,
grouped by round.

Each session keeps, under log/<chat title>/<time>_<task>/file_history/:
    blobs/<aa>/<sha256>   the content of every version (stored once per content)
    index.json            "files": per file (absolute path) its versions, oldest first,
                          each {"version", "hash", "status", "source", "time"} (a
                          change also has "group"), plus "asked" (the LLM asked for
                          the file at least once) and "hierarchy_shown";
                          "groups": every round that changed files (see below);
                          "tree": {path: {"hash", "rel"}} - every file the LLM could
                          see, as this session last knew it (what a resumed chat is
                          compared with, see offline_changes);
                          "session_task": the task of the chat
    rounds/<NNNN>/        one folder per group, oldest first (NNNN = group id):
        manifest.json     {"id", "round", "label", "time", "root", "files":
                          {path: {"rel", "status", "before", "after"}}} - status
                          "modified" / "new" / "deleted", before / after = content
                          hashes (null = the file did not exist)
        before/<rel>      every file of the group as it was before the round (full copy)
        after/<rel>       every file of the group as the round left it (full copy; a
                          file the round deleted has none)

A group is one LLM reply that changed files - its "round" is the chat exchange
(history.jsonl "round") - or a restore ("label": "restore to round N"). Every change is
put into its group the moment the file is written (before_change / after_change): the
full copies, the manifest and index.json are rewritten at once, so the log always
matches the files on disk, even when a run stops half-way through a reply.

Version numbers count per file from 0. A new version is recorded when the content
differs from the newest one:
    * the LLM asks for the file (source "asked"),
    * just before the LLM changes it (source "before change": the content it had),
    * right after the LLM changes it (source "llm change"),
    * a restore (source "restored from vN" / "restored to round N").
Status (for files the LLM asked for):
    "asked"          asked for, not sent yet (or held back by the message limit)
    "sent"           pasted into / attached to the chat
    "unasked"        a newer version (e.g. after an LLM change) that was never sent
The send records the session keeps per file ("send": its hierarchy and each part, see
ChatSession) use the same three words. Older logs ("asked for", "not asked yet",
"unsent", "requested") are read with the new words (_normalize_states).

Only script and text files are compared and restored by round (is_text_path: data
files and images such as .csv or .png never are).

From the command line (paths as printed by "list"; <session> = log/<chat title>/
<time>_<task>):
    python -m local.file_history <session> list [file]
    python -m local.file_history <session> restore <file> <version>
    python -m local.file_history <session> rounds
    python -m local.file_history <session> restore-round <group id>
"""
import hashlib
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ASKED, SENT, NOT_ASKED = "asked", "sent", "unasked"
MODIFIED, NEW, DELETED = "modified", "new", "deleted"

# States of older logs -> the words above (versions' "status", send records' "state").
OLD_STATES = {"asked for": ASKED, "not asked yet": NOT_ASKED,
              "requested": ASKED, "unsent": NOT_ASKED}

# Script and text files: the only ones compared and restored by round, and the only
# ones whose content is kept for the resume check (tree). Data files and images (.csv
# .xlsx .parquet .png ...) are not in it.
TEXT_EXTS = frozenset((
    ".py", ".pyw", ".pyi", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".java", ".kt",
    ".kts", ".go", ".cs", ".csproj", ".sln", ".props", ".c", ".h", ".cpp", ".cc", ".cxx",
    ".c++", ".hpp", ".hh", ".hxx", ".rs", ".lean", ".gd", ".tscn", ".tres", ".godot",
    ".tex", ".bib", ".sty", ".cls", ".md", ".markdown", ".txt", ".rst", ".html", ".htm",
    ".css", ".scss", ".xml", ".svg", ".json", ".toml", ".yml", ".yaml", ".ini", ".cfg",
    ".conf", ".env", ".sh", ".bash", ".bat", ".ps1", ".sql", ".gradle", ".mod", ".lock",
))
TEXT_NAMES = frozenset(("Makefile", "makefile", "Dockerfile", "Procfile", "Gemfile",
                        "Rakefile", "Jenkinsfile", "Vagrantfile", "LICENSE", "README",
                        ".gitignore", ".dockerignore", ".editorconfig"))
TEXT_MAX_BYTES = 2_000_000      # larger files are tracked by hash only


def is_text_path(path: str | Path) -> bool:
    """
    Inputs: path (str|Path) - a file name or path.
    Output: bool - True for a script or text file (TEXT_EXTS / TEXT_NAMES), False for
    data files, images and anything else.
    """
    p = Path(str(path))
    return p.suffix.lower() in TEXT_EXTS or p.name in TEXT_NAMES


def text_of(data: bytes | None) -> str | None:
    """
    Inputs: data (bytes|None) - a file's content (None = no file).
    Output: str|None - the content as text when it is UTF-8 without NUL bytes and at
    most TEXT_MAX_BYTES long; None otherwise (or for None).
    """
    if data is None or len(data) > TEXT_MAX_BYTES or b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _read(path: str | Path) -> bytes | None:
    """Inputs: path (str|Path). Output: bytes|None - the file's content, None when it is no file."""
    try:
        p = Path(path)
        return p.read_bytes() if p.is_file() else None
    except OSError:
        return None


class FileHistory:
    """Versions (content copies + status) of the files one chat session touched, by round."""

    REMIND_LIMIT = 1   # "already sent" answers for one version before it is sent again

    def __init__(self, session_dir: str | Path):
        """
        Inputs: session_dir (str|Path) - the session's log folder
        (log/<chat title>/<time>_<task>/).
        Output: None. Loads file_history/index.json when it exists; nothing is
        written until the first version is recorded.
        """
        self.dir = Path(session_dir) / "file_history"
        self.files: dict[str, dict] = {}
        self.groups: list[dict] = []
        self.tree: dict[str, dict] = {}
        self.session_task: str | None = None
        self.root: Path | None = None          # the project folder (set_root)
        self._open: dict | None = None         # the group changes go to now
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if isinstance(data, dict):
            self.files = data.get("files") or {}
            self.groups = [g for g in data.get("groups") or [] if isinstance(g, dict)]
            self.tree = data.get("tree") or {}
            self.session_task = data.get("session_task")
        self._normalize_states()

    def _normalize_states(self) -> None:
        """
        Inputs: none.
        Output: None. Every version "status" and send-record "state" written by an older
        version ("asked for", "not asked yet", "unsent", "requested") gets its current
        word (OLD_STATES: asked / sent / unasked). Only in memory; saved with the next
        change.
        """
        for rec in self.files.values():
            if not isinstance(rec, dict):
                continue
            for v in rec.get("versions") or []:
                if isinstance(v, dict) and v.get("status") in OLD_STATES:
                    v["status"] = OLD_STATES[v["status"]]
            send = rec.get("send")
            if not isinstance(send, dict):
                continue
            entries = [send.get("hierarchy"), *((send.get("parts") or {}).values())]
            for e in entries:
                if isinstance(e, dict) and e.get("state") in OLD_STATES:
                    e["state"] = OLD_STATES[e["state"]]

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
    @property
    def index_path(self) -> Path:
        """Inputs: none. Output: Path - file_history/index.json."""
        return self.dir / "index.json"

    @index_path.setter
    def index_path(self, value: str | Path) -> None:
        """Inputs: value (str|Path) - a new index.json path. Output: None; its folder becomes self.dir."""
        self.dir = Path(value).parent

    @property
    def rounds_dir(self) -> Path:
        """Inputs: none. Output: Path - file_history/rounds/ (one folder per group)."""
        return self.dir / "rounds"

    @staticmethod
    def key(path: str | Path) -> str:
        """Inputs: path (str|Path). Output: str - its resolved absolute posix path (the index key)."""
        return Path(path).expanduser().resolve().as_posix()

    def _blob(self, digest: str) -> Path:
        """Inputs: digest (str) - sha256 hex. Output: Path - where that content is stored."""
        return self.dir / "blobs" / digest[:2] / digest

    def _store(self, data: bytes) -> str:
        """
        Inputs: data (bytes) - file content.
        Output: str - its sha256 hex; the content is written to blobs/ once.
        """
        digest = hashlib.sha256(data).hexdigest()
        blob = self._blob(digest)
        if not blob.exists():
            blob.parent.mkdir(parents=True, exist_ok=True)
            blob.write_bytes(data)
        return digest

    def blob_bytes(self, digest: str | None) -> bytes | None:
        """
        Inputs: digest (str|None) - a content hash (None = no file).
        Output: bytes|None - that content; None for None or a blob that is missing.
        """
        if not digest:
            return None
        try:
            return self._blob(digest).read_bytes()
        except OSError:
            return None

    def save(self) -> None:
        """
        Inputs: none.
        Output: None. Rewrites index.json atomically (temp file + replace). Errors are
        printed, never raised (history must never stop a run).
        """
        data = {"files": self.files, "groups": self.groups, "tree": self.tree,
                "session_task": self.session_task}
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.index_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.index_path)
        except OSError as e:
            print(f"[History] Could not write {self.index_path}: {e}")

    def set_root(self, root: str | Path | None) -> None:
        """
        Inputs: root (str|Path|None) - the project folder of the run.
        Output: None. File paths inside it are shown and copied relative to it.
        """
        self.root = Path(root).expanduser().resolve() if root else None

    def rel(self, path: str | Path, root: str | Path | None = None) -> str:
        """
        Inputs: path (str|Path); root (str|Path|None) - default self.root.
        Output: str - the path relative to the root (posix) when it lies inside it,
        else the absolute path without its leading "/" (and drive colon), so it can
        also name a copy under rounds/<id>/before|after/.
        """
        key = self.key(path)
        base = Path(root).expanduser().resolve() if root else self.root
        if base is not None:
            try:
                return Path(key).relative_to(base).as_posix()
            except ValueError:
                pass
        return key.replace(":", "").lstrip("/")

    # ------------------------------------------------------------------
    # versions
    # ------------------------------------------------------------------
    def versions(self, path: str | Path) -> list[dict]:
        """Inputs: path (str|Path). Output: list[dict] - its versions, oldest first ([] if none)."""
        return self.files.get(self.key(path), {}).get("versions", [])

    def latest(self, path: str | Path) -> dict | None:
        """Inputs: path (str|Path). Output: dict|None - its newest version."""
        versions = self.versions(path)
        return versions[-1] if versions else None

    def record(self, path: str | Path, source: str, status: str = NOT_ASKED,
               save: bool = True) -> dict | None:
        """
        Inputs: path (str|Path) - a file; source (str) - why ("asked", "before change",
        "llm change", ...); status (str) - status of a NEW version; save (bool) -
        rewrite index.json now.
        Output: dict|None - the newest version after recording: the existing newest one
        when the content did not change, else a new one (version + 1) with this source
        and status (and "group", the id of the open group, for a change); None when the
        file cannot be read (e.g. it does not exist).
        """
        data = _read(path)
        if data is None:
            return None
        digest = self._store(data)
        rec = self.files.setdefault(self.key(path), {"asked": False, "versions": []})
        versions = rec["versions"]
        if versions and versions[-1]["hash"] == digest:
            return versions[-1]
        entry = {"version": len(versions), "hash": digest, "status": status,
                 "source": source, "time": datetime.now().isoformat(timespec="seconds")}
        if self._open is not None and source != "asked" and source != "sent":
            entry["group"] = self._open["id"]
        versions.append(entry)
        if save:
            self.save()
        return entry

    # ------------------------------------------------------------------
    # the LLM asks for files / files are sent
    # ------------------------------------------------------------------
    def ask(self, path: str | Path) -> str:
        """
        Inputs: path (str|Path) - a file the LLM asked for (it exists).
        Output: str - "send" or "already sent". The file's current content is recorded
        (a new version when it changed). When that version was already sent in this
        chat, the answer is "already sent" (the LLM is told to look in the chat
        history) - at most REMIND_LIMIT times per version: asked again after that, it
        is sent again. Otherwise the version becomes "asked" and is sent.
        """
        entry = self.record(path, "asked", status=ASKED)
        if entry is None:
            return "send"
        self.files[self.key(path)]["asked"] = True
        if entry["status"] == SENT:
            entry["reminded"] = entry.get("reminded", 0) + 1
            self.save()
            return "already sent" if entry["reminded"] <= self.REMIND_LIMIT else "send"
        entry["status"] = ASKED
        self.save()
        return "send"

    def mark_sent(self, path: str | Path) -> None:
        """
        Inputs: path (str|Path) - a file just pasted into / attached to the chat.
        Output: None. Its newest version (recorded now if the content changed) becomes
        "sent".
        """
        entry = self.record(path, "sent", status=SENT)
        if entry is not None:
            entry["status"] = SENT
            entry.pop("reminded", None)
            self.save()

    def hierarchy_shown(self, path: str | Path) -> bool:
        """
        Inputs: path (str|Path) - a file the LLM asked for.
        Output: bool - True once its hierarchy (structure tree) was sent in this chat
        (mark_hierarchy), so a request for it with brackets is a step-2 request.
        Kept per file, not per version: after an LLM change the titles stay valid.
        """
        return bool(self.files.get(self.key(path), {}).get("hierarchy_shown"))

    def mark_hierarchy(self, path: str | Path) -> None:
        """
        Inputs: path (str|Path) - a file whose hierarchy is being sent to the chat.
        Output: None. Records that (index.json "hierarchy_shown"), so later requests
        with brackets get the parts asked for. Never raises.
        """
        rec = self.files.setdefault(self.key(path), {"asked": False, "versions": []})
        if not rec.get("hierarchy_shown"):
            rec["hierarchy_shown"] = True
            self.save()

    def files_given(self) -> dict:
        """
        Inputs: none.
        Output: dict - {path: {"<version>": {"status", "hash"}}} for every file the LLM
        asked for at least once, all its versions included.
        """
        return {path: {str(v["version"]): {"status": v["status"], "hash": v["hash"]}
                       for v in rec["versions"]}
                for path, rec in self.files.items() if rec.get("asked")}

    # ------------------------------------------------------------------
    # groups (rounds)
    # ------------------------------------------------------------------
    def begin_group(self, round_no: int | None = None, label: str = "") -> dict:
        """
        Inputs: round_no (int|None) - the chat exchange whose reply is applied now
        (history.jsonl "round"); label (str) - what the group is ("LLM reply", "restore
        to round 3", ...).
        Output: dict - the group every change goes to until end_group. It is stored
        (index.json "groups", rounds/<id>/) only once a file changes in it.
        """
        next_id = max((int(g.get("id", 0)) for g in self.groups), default=0) + 1
        self._open = {"id": next_id, "round": round_no, "label": label,
                      "time": datetime.now().isoformat(timespec="seconds"),
                      "root": self.root.as_posix() if self.root else None, "files": {}}
        return self._open

    def end_group(self) -> None:
        """Inputs: none. Output: None. Closes the open group (an empty one leaves no trace)."""
        self._open = None

    def _group(self) -> dict:
        """
        Inputs: none.
        Output: dict - the open group; one labelled "changes" is opened when there is
        none (a change made outside a reply), and stays open until end_group.
        """
        return self._open if self._open is not None else self.begin_group(None, "changes")

    def _group_dir(self, group: dict) -> Path:
        """Inputs: group (dict). Output: Path - rounds/<NNNN>/ of that group."""
        return self.rounds_dir / f"{int(group['id']):04d}"

    def _copy_into(self, group: dict, side: str, rel: str, data: bytes | None) -> None:
        """
        Inputs: group (dict); side (str) - "before" or "after"; rel (str) - the file's
        path in the group; data (bytes|None) - its content (None = no file: an old copy
        is removed).
        Output: None. Writes rounds/<id>/<side>/<rel>. Errors are printed, never raised.
        """
        target = self._group_dir(group) / side / rel
        try:
            if data is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        except OSError as e:
            print(f"[History] Could not copy {rel} into {target.parent}: {e}")

    def _write_manifest(self, group: dict) -> None:
        """
        Inputs: group (dict).
        Output: None. Rewrites rounds/<id>/manifest.json atomically; errors are printed.
        """
        path = self._group_dir(group) / "manifest.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(group, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as e:
            print(f"[History] Could not write {path}: {e}")

    def _entry(self, path: str | Path) -> dict:
        """
        Inputs: path (str|Path) - a file about to change.
        Output: dict - its entry in the open group, made on the first change of this
        group (with the content it had before, copied to rounds/<id>/before/); the
        group itself is stored on its first entry.
        """
        group = self._group()
        key = self.key(path)
        entry = group["files"].get(key)
        if entry is None:
            data = _read(path)
            digest = self._store(data) if data is not None else None
            entry = {"rel": self.rel(path), "status": None, "before": digest, "after": digest}
            group["files"][key] = entry
            self._copy_into(group, "before", entry["rel"], data)
            if not any(g is group for g in self.groups):
                self.groups.append(group)
        return entry

    def before_change(self, path: str | Path) -> None:
        """
        Inputs: path (str|Path) - a file about to be written, created or deleted.
        Output: None. On the file's first change in the open group its current content
        (if any) is copied into the group; it is also recorded as a version ("before
        change"). The manifest and index.json are rewritten at once.
        """
        group = self._group()
        self._entry(path)
        self.record(path, "before change", save=False)
        self._write_manifest(group)
        self.save()

    def after_change(self, path: str | Path, source: str = "llm change") -> None:
        """
        Inputs: path (str|Path) - a file just written, created or deleted; source (str)
        - the version's source ("llm change", "restored from v2", ...).
        Output: None. Its new content is copied into the open group (rounds/<id>/after/;
        none for a deleted file), the group's entry gets its status ("modified", "new"
        or "deleted"; an entry back at its old content is dropped) and the new content
        becomes version + 1 with status "unasked". The resume baseline (tree)
        follows the change. The manifest and index.json are rewritten at once, so the
        log matches the file on disk.
        """
        group = self._group()
        entry = self._entry(path)
        key = self.key(path)
        data = _read(path)
        entry["after"] = self._store(data) if data is not None else None
        self._copy_into(group, "after", entry["rel"], data)
        if entry["before"] == entry["after"]:
            del group["files"][key]
            self._copy_into(group, "before", entry["rel"], None)
            if not group["files"]:
                self.groups = [g for g in self.groups if g is not group]
        else:
            entry["status"] = (NEW if entry["before"] is None else
                               DELETED if entry["after"] is None else MODIFIED)
        if data is not None:
            self.record(path, source, status=NOT_ASKED, save=False)
            self.tree[key] = {"hash": entry["after"], "rel": entry["rel"]}
        else:
            self.tree.pop(key, None)
        if group["files"]:
            self._write_manifest(group)
        else:
            shutil.rmtree(self._group_dir(group), ignore_errors=True)
        self.save()

    def group_list(self) -> list[dict]:
        """
        Inputs: none.
        Output: list[dict] - the stored groups, oldest first: {"id", "round", "label",
        "time", "files"} with "files" the number of files the group changed.
        """
        return [{"id": g.get("id"), "round": g.get("round"), "label": g.get("label", ""),
                 "time": g.get("time", ""), "files": len(g.get("files") or {})}
                for g in sorted(self.groups, key=lambda g: int(g.get("id", 0)))]

    def state_after(self, group_id: int) -> dict[str, str | None]:
        """
        Inputs: group_id (int) - a group.
        Output: dict - {path: content hash, or None for "no file"} of every file any
        group changed, as it was when that group ended: the "after" of the last group
        up to it that changed the file, else (a file changed only later) the "before" of
        the first later group that changed it.
        """
        groups = sorted(self.groups, key=lambda g: int(g.get("id", 0)))
        state: dict[str, str | None] = {}
        for g in groups:
            if int(g.get("id", 0)) <= int(group_id):
                for key, e in (g.get("files") or {}).items():
                    state[key] = e.get("after")
        for g in groups:
            if int(g.get("id", 0)) > int(group_id):
                for key, e in (g.get("files") or {}).items():
                    state.setdefault(key, e.get("before"))
        return state

    def compare(self, group_id: int) -> tuple[list[dict], list[str]]:
        """
        Inputs: group_id (int) - a group.
        Output: (items, skipped) - items: one dict per script / text file whose content
        at the end of that group differs from the file on disk now, sorted by path:
        {"key", "rel", "status", "current" (str|None), "target" (str|None)}, status
        "modified", "deleted" (gone now: a restore brings it back) or "new" (not there
        then: a restore deletes it); skipped: the paths (rel) of other files that differ
        (data files, images, binaries, too large, content missing), never restored.
        """
        group = next((g for g in self.groups if int(g.get("id", 0)) == int(group_id)), None)
        root = (group or {}).get("root")
        items, skipped = [], []
        for key, digest in self.state_after(group_id).items():
            current = _read(key)
            now = hashlib.sha256(current).hexdigest() if current is not None else None
            if now == digest:
                continue
            rel = self.rel(key, root)
            target = self.blob_bytes(digest)
            cur_text, tgt_text = text_of(current), text_of(target)
            if (not is_text_path(key) or (digest and target is None)
                    or (current is not None and cur_text is None)
                    or (target is not None and tgt_text is None)):
                skipped.append(rel)
                continue
            status = DELETED if current is None else NEW if digest is None else MODIFIED
            items.append({"key": key, "rel": rel, "status": status,
                          "current": cur_text, "target": tgt_text})
        items.sort(key=lambda it: it["rel"])
        return items, sorted(skipped)

    def restore_group(self, group_id: int) -> list[str]:
        """
        Inputs: group_id (int) - a group.
        Output: list[str] - the files (rel) put back to how they were when that group
        ended (compare: script / text files only; a file that did not exist then is
        deleted, one deleted since is created again). The restore is a new group
        "restore to round N", so it can be undone the same way. Raises KeyError for an
        unknown group.
        """
        group = next((g for g in self.groups if int(g.get("id", 0)) == int(group_id)), None)
        if group is None:
            raise KeyError(f"no round group {group_id}")
        items, _ = self.compare(group_id)
        if not items:
            return []
        targets = self.state_after(group_id)
        outer, outer_root = self._open, self.root
        if self.root is None and group.get("root"):
            self.root = Path(group["root"])
        shown = group.get("round") if group.get("round") is not None else f"#{group_id}"
        label = f"restore to round {shown}"
        self.begin_group(None, label)
        done = []
        try:
            for it in items:
                path = Path(it["key"])
                self.before_change(path)
                if it["target"] is None:
                    path.unlink(missing_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(self.blob_bytes(targets[it["key"]]))
                self.after_change(path, source=label.replace("restore", "restored", 1))
                done.append(it["rel"])
        finally:
            self._open, self.root = outer, outer_root
        return done

    # ------------------------------------------------------------------
    # resume baseline
    # ------------------------------------------------------------------
    def set_session_task(self, task: str | None) -> None:
        """Inputs: task (str|None) - the chat's task. Output: None; stored in index.json."""
        self.session_task = (task or "").strip() or None
        self.save()

    def snapshot_tree(self, root: str | Path, files) -> None:
        """
        Inputs: root (str|Path) - the project folder; files (Iterable[Path]) - every
        file the LLM can see now (Include / Ignore applied).
        Output: None. index.json "tree" becomes exactly those files with their content
        hashes (the content of script / text files is kept in blobs/), the baseline a
        later resume of this chat is compared with (offline_changes).
        """
        tree = {}
        for f in files:
            data = _read(f)
            if data is None:
                continue
            if is_text_path(f) and len(data) <= TEXT_MAX_BYTES:
                digest = self._store(data)
            else:
                digest = hashlib.sha256(data).hexdigest()
            tree[self.key(f)] = {"hash": digest, "rel": self.rel(f, root)}
        self.tree = tree
        self.save()

    def baseline(self) -> dict[str, str]:
        """
        Inputs: none.
        Output: dict - {path: hash} the files had when the chat was last left: the tree
        when there is one, else (an older session) the newest version of every file.
        """
        if self.tree:
            return {k: v.get("hash") for k, v in self.tree.items() if v.get("hash")}
        return {k: rec["versions"][-1]["hash"] for k, rec in self.files.items()
                if rec.get("versions")}

    def offline_changes(self, root: str | Path, files) -> dict:
        """
        Inputs: root (str|Path) - the project folder; files (Iterable[Path]) - every
        file the LLM can see now.
        Output: dict - {"modified": [{"rel", "old", "new"}] (script / text files whose
        content differs from the baseline, old and new as text; sorted by path),
        "binary": [rel] (other files that differ), "new": [rel] (no baseline entry),
        "deleted": [rel] (in the baseline, gone now)}.
        """
        base = self.baseline()
        out = {"modified": [], "binary": [], "new": [], "deleted": []}
        seen = set()
        for f in files:
            key = self.key(f)
            seen.add(key)
            rel = self.rel(f, root)
            old_hash = base.get(key)
            if old_hash is None:
                out["new"].append(rel)
                continue
            data = _read(f)
            if data is None or hashlib.sha256(data).hexdigest() == old_hash:
                continue
            old, new = text_of(self.blob_bytes(old_hash)), text_of(data)
            if is_text_path(f) and old is not None and new is not None:
                out["modified"].append({"rel": rel, "old": old, "new": new})
            else:
                out["binary"].append(rel)
        root_key = Path(self.key(root))
        for key in base:
            if key in seen:
                continue
            try:
                inside = Path(key).relative_to(root_key).as_posix()
            except ValueError:
                continue
            if not Path(key).exists():
                out["deleted"].append(inside)
        for name in out:
            if name == "modified":
                out[name].sort(key=lambda it: it["rel"])
            else:
                out[name].sort()
        return out

    # ------------------------------------------------------------------
    # restore / carry over
    # ------------------------------------------------------------------
    def restore(self, path: str | Path, version: int) -> Path:
        """
        Inputs: path (str|Path) - a recorded file; version (int) - which version.
        Output: Path - the file, now holding that version's content (its folders are
        created when missing). The current content is recorded first, and the restore
        itself becomes a new group and version ("restored from vN"), so nothing is lost
        and a restore can be undone. Raises KeyError for an unknown file or version.
        """
        versions = self.versions(path)
        match = next((v for v in versions if v["version"] == int(version)), None)
        if match is None:
            raise KeyError(f"no version {version} of {self.key(path)}")
        target = Path(self.key(path))
        outer = self._open
        self.begin_group(None, f"restore {self.rel(target)} to v{match['version']}")
        try:
            self.before_change(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self._blob(match["hash"]).read_bytes())
            self.after_change(target, source=f"restored from v{match['version']}")
        finally:
            self._open = outer
        return target

    def adopt(self, other_session_dir: str | Path) -> bool:
        """
        Inputs: other_session_dir (str|Path) - the log folder of an earlier session of
        the SAME chat (a resumed chat).
        Output: bool - True when its history was taken over: its index (statuses
        included, so files sent there count as sent here), its resume baseline (tree)
        and task, and their content copies are copied into this session; files this
        session already recorded keep theirs. Its round groups stay in its own folder
        (its ⏪ Restore page shows them). A session that kept only its task (an empty
        folder: no file, no tree) is taken over too, so a changed task is still seen.
        """
        other = FileHistory(other_session_dir)
        if not other.files and not other.tree and not other.session_task:
            return False
        hashes = set()
        for path, rec in other.files.items():
            if path in self.files:
                continue
            self.files[path] = json.loads(json.dumps(rec))
            hashes.update(v["hash"] for v in rec.get("versions", []))
        if not self.tree and other.tree:
            self.tree = json.loads(json.dumps(other.tree))
            hashes.update(v.get("hash") for v in other.tree.values() if v.get("hash"))
        if self.session_task is None:
            self.session_task = other.session_task
        for digest in hashes:
            src, dst = other._blob(digest), self._blob(digest)
            if src.is_file() and not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        self.save()
        return True


def _main(argv: list[str]) -> int:
    """
    Inputs: argv (list[str]) - <session_dir> list [file] | <session_dir> restore <file>
    <version> | <session_dir> rounds | <session_dir> restore-round <group id>.
    Output: int - exit code. Prints the versions or the round groups, or restores.
    """
    usage = ("usage: python -m local.file_history <session_dir> list [file]\n"
             "       python -m local.file_history <session_dir> restore <file> <version>\n"
             "       python -m local.file_history <session_dir> rounds\n"
             "       python -m local.file_history <session_dir> restore-round <group id>")
    if len(argv) < 2 or argv[1] not in ("list", "restore", "rounds", "restore-round"):
        print(usage)
        return 2
    history = FileHistory(argv[0])
    if argv[1] == "list":
        paths = [history.key(argv[2])] if len(argv) > 2 else sorted(history.files)
        for p in paths:
            print(p)
            for v in history.files.get(p, {}).get("versions", []):
                print(f"  v{v['version']}  {v['time']}  {v['status']:<14} {v['source']:<22} "
                      f"{v['hash'][:12]}")
        return 0
    if argv[1] == "rounds":
        for g in history.group_list():
            print(f"#{g['id']:<4} round {g['round'] if g['round'] is not None else '-':<5} "
                  f"{g['time']}  {g['files']} file(s)  {g['label']}")
        return 0
    try:
        if argv[1] == "restore-round":
            if len(argv) < 3:
                print(usage)
                return 2
            done = history.restore_group(int(argv[2]))
            print(f"Restored {len(done)} file(s): {', '.join(done) or 'nothing differed'}.")
            return 0
        if len(argv) < 4:
            print(usage)
            return 2
        print(f"Restored {history.restore(argv[2], int(argv[3]))} to version {argv[3]}.")
    except (KeyError, ValueError, OSError, TypeError) as e:
        print(f"Restore failed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
