import os
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path


class ShadowGit:
    """
    Checkpoints for a project folder in a separate ("shadow") git repository.

    The repository lives outside the project (git_dir, e.g.
    log/<time>/checkpoints/<folder>.git) and points at the folder as its work
    tree, so the project never gets a .git folder from us and a git repo the
    project already has is never touched. Every snapshot commits the whole
    folder (minus excluded folders); restore() puts the folder back to an
    earlier snapshot. Inspect it by hand with
        git --git-dir=<git_dir> --work-tree=<folder> log --oneline
    """

    # Identity and settings for every call, so commits work on any machine and
    # files come back byte-for-byte (no line-ending or mode rewriting).
    GIT_CONFIG = (
        "-c", "user.name=autobot", "-c", "user.email=autobot@localhost",
        "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false",
        "-c", "core.safecrlf=false", "-c", "core.filemode=false",
    )

    def __init__(self, work_tree: str | Path, git_dir: str | Path,
                 exclude: Iterable[str] = (), timeout: int = 120):
        """
        Inputs: work_tree (str|Path) - the project folder; git_dir (str|Path) -
        where the shadow repository is kept; exclude (Iterable[str]) -
        gitignore-style patterns never committed (e.g. ".venv/"); timeout
        (int, sec) - cap per git call.
        Output: None. Call init() before use.
        """
        self.work_tree = Path(work_tree).resolve()
        self.git_dir = Path(git_dir).resolve()
        self.exclude = list(dict.fromkeys(exclude))
        self.timeout = timeout
        self.ok = False
        self.error = ""

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        """
        Inputs: args (str) - git arguments; check (bool) - raise on a
        non-zero exit.
        Output: CompletedProcess. Runs git with the shadow repo and work tree
        given explicitly, and with the caller's GIT_* variables removed, so
        no other repository is ever used. Raises RuntimeError when check is
        set and git fails.
        """
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        proc = subprocess.run(
            ["git", f"--git-dir={self.git_dir}", f"--work-tree={self.work_tree}",
             *self.GIT_CONFIG, *args],
            cwd=self.work_tree, capture_output=True, text=True,
            timeout=self.timeout, env=env,
        )
        if check and proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: "
                               f"{(proc.stderr or proc.stdout).strip()[-300:]}")
        return proc

    def init(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the shadow repository is ready (created if
        needed, exclude list written). False (reason in self.error) when git
        is not installed or fails; checkpoints are then simply off.
        """
        if shutil.which("git") is None:
            self.error = "git is not installed"
            return False
        try:
            if not (self.git_dir / "HEAD").exists():
                self.git_dir.parent.mkdir(parents=True, exist_ok=True)
                self._git("init", "-q")
            patterns = [".git/", *self.exclude]
            try:   # never commit the shadow repo itself if it sits inside the folder
                rel = self.git_dir.relative_to(self.work_tree).as_posix()
                patterns.append(f"/{rel}/")
            except ValueError:
                pass
            info = self.git_dir / "info"
            info.mkdir(parents=True, exist_ok=True)
            (info / "exclude").write_text("\n".join(patterns) + "\n", encoding="utf-8")
            self.ok = True
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            self.error = str(e)
            self.ok = False
        return self.ok

    def snapshot(self, message: str) -> str | None:
        """
        Inputs: message (str) - commit message.
        Output: str|None - the commit id of the folder's current state, or
        None when checkpoints are off or git failed (printed, never raised).
        """
        if not self.ok:
            return None
        try:
            self._git("add", "-A", ".")
            self._git("commit", "-q", "--allow-empty", "--no-verify", "-m", message)
            return self._git("rev-parse", "HEAD").stdout.strip()
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            print(f"[Checkpoint] Snapshot failed: {e}")
            return None

    def keep(self, name: str, sha: str) -> None:
        """
        Inputs: name (str) - label, e.g. "attempt-3"; sha (str) - a commit.
        Output: None. Stores the commit under refs/attempts/<name>, so a
        rolled-back attempt stays inspectable after restore().
        """
        if not self.ok or not sha:
            return
        try:
            self._git("update-ref", f"refs/attempts/{name}", sha)
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            print(f"[Checkpoint] Could not keep {name}: {e}")

    def differs(self, a: str, b: str) -> bool:
        """
        Inputs: a, b (str) - two commits.
        Output: bool - True when their files differ; False when they hold
        the same files or the comparison fails.
        """
        if not self.ok or not a or not b:
            return False
        try:
            return self._git("diff", "--quiet", a, b, check=False).returncode == 1
        except (OSError, subprocess.SubprocessError):
            return False

    def restore(self, sha: str) -> bool:
        """
        Inputs: sha (str) - a commit made by snapshot().
        Output: bool - True when the folder now matches that snapshot
        (files changed since are put back; files created since are removed
        when a later snapshot holds them, so snapshot first; excluded
        folders are left alone). Never raises.
        """
        if not self.ok or not sha:
            return False
        try:
            self._git("reset", "-q", "--hard", sha)
            return True
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            print(f"[Checkpoint] Restore failed: {e}")
            return False
