"""
file_history.py - every version of the files a chat session asks for or changes.

Each session keeps, under log/<time>/file_history/:
    blobs/<aa>/<sha256>   the content of every version (stored once per content)
    index.json            per file (absolute path): its versions, oldest first, each
                          {"version", "hash", "status", "source", "time"}, plus
                          "asked" (the LLM asked for this file at least once)

Version numbers count per file from 0. A new version is recorded when the content
differs from the newest one:
    * the LLM asks for the file (source "asked"),
    * just before the LLM changes it (source "before change": the content it had),
    * right after the LLM changes it (source "llm change"),
    * a restore (source "restored from vN").
Status (for files the LLM asked for, shown in meta.json "files_given"):
    "asked for"      requested, not sent yet (or held back by the message limit)
    "sent"           pasted into / attached to the chat
    "not asked yet"  a newer version (e.g. after an LLM change) that was never sent

Restore a file from the command line (paths as printed by "list"):
    python -m local.file_history log/<time> list [file]
    python -m local.file_history log/<time> restore <file> <version>
"""
import hashlib
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ASKED, SENT, NOT_ASKED = "asked for", "sent", "not asked yet"


class FileHistory:
    """Versions (content copies + status) of the files one chat session touched."""

    REMIND_LIMIT = 1   # "already sent" answers for one version before it is sent again

    def __init__(self, session_dir: str | Path):
        """
        Inputs: session_dir (str|Path) - the session's log folder (log/<time>/).
        Output: None. Loads file_history/index.json when it exists; nothing is
        written until the first version is recorded.
        """
        self.dir = Path(session_dir) / "file_history"
        self.index_path = self.dir / "index.json"
        self.files: dict[str, dict] = {}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            self.files = data.get("files", {}) if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            self.files = {}

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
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

    def save(self) -> None:
        """
        Inputs: none.
        Output: None. Rewrites index.json atomically (temp file + replace). Errors are
        printed, never raised (history must never stop a run).
        """
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.index_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"files": self.files}, indent=2, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(self.index_path)
        except OSError as e:
            print(f"[History] Could not write {self.index_path}: {e}")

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

    def record(self, path: str | Path, source: str, status: str = NOT_ASKED) -> dict | None:
        """
        Inputs: path (str|Path) - a file; source (str) - why ("asked", "before change",
        "llm change", ...); status (str) - status of a NEW version.
        Output: dict|None - the newest version after recording: the existing newest one
        when the content did not change, else a new one (version + 1) with this source
        and status; None when the file cannot be read (e.g. it does not exist).
        """
        try:
            data = Path(path).read_bytes()
        except OSError:
            return None
        digest = self._store(data)
        rec = self.files.setdefault(self.key(path), {"asked": False, "versions": []})
        versions = rec["versions"]
        if versions and versions[-1]["hash"] == digest:
            return versions[-1]
        entry = {"version": len(versions), "hash": digest, "status": status,
                 "source": source, "time": datetime.now().isoformat(timespec="seconds")}
        versions.append(entry)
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
        is sent again. Otherwise the version becomes "asked for" and is sent.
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
        Output: dict - for meta.json: {path: {"<version>": {"status", "hash"}}} for every
        file the LLM asked for at least once, all its versions included.
        """
        return {path: {str(v["version"]): {"status": v["status"], "hash": v["hash"]}
                       for v in rec["versions"]}
                for path, rec in self.files.items() if rec.get("asked")}

    # ------------------------------------------------------------------
    # the LLM changes files
    # ------------------------------------------------------------------
    def before_change(self, path: str | Path) -> None:
        """
        Inputs: path (str|Path) - a file about to be overwritten by an LLM change.
        Output: None. Its current content is recorded (if it exists and differs from
        the newest version), so the state before the change can be restored.
        """
        if Path(path).is_file():
            self.record(path, "before change")

    def after_change(self, path: str | Path) -> None:
        """
        Inputs: path (str|Path) - a file the LLM just changed (or created).
        Output: None. Records the new content as version + 1 with status "not asked
        yet" (asked for later, it is sent again).
        """
        self.record(path, "llm change", status=NOT_ASKED)

    # ------------------------------------------------------------------
    # restore / carry over
    # ------------------------------------------------------------------
    def restore(self, path: str | Path, version: int) -> Path:
        """
        Inputs: path (str|Path) - a recorded file; version (int) - which version.
        Output: Path - the file, now holding that version's content (its folders are
        created when missing). The current content is recorded first, and the restore
        itself becomes a new version ("restored from vN"), so nothing is lost and a
        restore can be undone. Raises KeyError for an unknown file or version.
        """
        versions = self.versions(path)
        match = next((v for v in versions if v["version"] == int(version)), None)
        if match is None:
            raise KeyError(f"no version {version} of {self.key(path)}")
        target = Path(self.key(path))
        self.before_change(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self._blob(match["hash"]).read_bytes())
        self.record(target, f"restored from v{match['version']}")
        return target

    def adopt(self, other_session_dir: str | Path) -> bool:
        """
        Inputs: other_session_dir (str|Path) - the log folder of an earlier session of
        the SAME chat (a resumed chat).
        Output: bool - True when its history was taken over: its index (statuses
        included, so files sent there count as sent here) and its content copies are
        copied into this session; files this session already recorded keep theirs.
        """
        other = FileHistory(other_session_dir)
        if not other.files:
            return False
        for path, rec in other.files.items():
            if path in self.files:
                continue
            self.files[path] = json.loads(json.dumps(rec))
            for v in rec.get("versions", []):
                src, dst = other._blob(v["hash"]), self._blob(v["hash"])
                if src.is_file() and not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
        self.save()
        return True


def _main(argv: list[str]) -> int:
    """
    Inputs: argv (list[str]) - <session_dir> list [file] | <session_dir> restore <file> <version>.
    Output: int - exit code. Prints the versions, or restores one.
    """
    if len(argv) < 2 or argv[1] not in ("list", "restore"):
        print("usage: python -m local.file_history <session_dir> list [file]\n"
              "       python -m local.file_history <session_dir> restore <file> <version>")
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
    if len(argv) < 4:
        print("usage: python -m local.file_history <session_dir> restore <file> <version>")
        return 2
    try:
        print(f"Restored {history.restore(argv[2], int(argv[3]))} to version {argv[3]}.")
    except (KeyError, ValueError, OSError) as e:
        print(f"Restore failed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
