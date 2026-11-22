#!/usr/bin/env python3
"""
pack.py - seals every file of this project that .gitignore does NOT ignore into one
compressed archive, ready to copy to another machine.

    python pack.py                    -> dist/<project>-<YYYYmmdd_HHMMSS>.tar.gz
    python pack.py --zip              -> the same as a .zip (handy for Windows)
    python pack.py -o ~/agent.tar.gz  -> choose the archive's path
    python pack.py --list             -> only print what would be packed

The rules are exactly git's: every .gitignore in the tree (also nested ones), with
negations (!pattern). The project need not be a git repository: a throw-away git index
in a temp folder is used, so tracked-but-ignored files are left out too and the
project's own .git is never touched. Your global git excludes are NOT applied (the pack
must not depend on who builds it). Without git, the pathspec package is used for the
root .gitignore only (pip install pathspec).

Inside the archive everything sits under one folder named after the project, so
unpacking it (tar -xzf X.tar.gz / unzip X.zip) recreates <project>/ as it is here.
Executable bits (run.sh, setup.sh) are kept.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent     # pack.py lives in the project root
ALWAYS_SKIP = {".git"}                     # never packed, whatever .gitignore says


def git_files(root: Path) -> list[str] | None:
    """
    Inputs: root (Path) - the project folder.
    Output: list[str] | None - posix paths (relative to root) of every file .gitignore
    does not ignore, sorted; None when git is not installed or fails. Uses a temporary
    GIT_DIR, so the project needs no repository and its own one is left alone. A folder
    that is itself a git repository is listed by git as "sub/": its files are added by
    walking it (minus .git).
    """
    git = shutil.which("git")
    if not git:
        return None
    with tempfile.TemporaryDirectory(prefix="pack-git-") as tmp:
        base = [git, f"--git-dir={tmp}", f"--work-tree={root}",
                "-c", f"core.excludesFile={os.devnull}"]
        try:
            subprocess.run([git, "init", "-q", "--bare", tmp], check=True,
                           capture_output=True)
            out = subprocess.run([*base, "ls-files", "-z", "--others", "--exclude-standard"],
                                 cwd=root, check=True, capture_output=True).stdout
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"[pack] git failed ({exc}); trying pathspec instead.", file=sys.stderr)
            return None
    files = []
    for rel in filter(None, out.decode("utf-8", "surrogateescape").split("\0")):
        if rel.endswith("/"):                      # a nested repository
            print(f"[pack] {rel} is a separate git repository: packing all its files "
                  "(its own .gitignore is not applied).", file=sys.stderr)
            files += walk_all(root, root / rel)
        else:
            files.append(rel)
    return sorted(set(files))


def walk_all(root: Path, folder: Path) -> list[str]:
    """
    Inputs: root (Path) - the project folder; folder (Path) - a folder inside it.
    Output: list[str] - posix paths (relative to root) of every file under folder,
    skipping ALWAYS_SKIP folders.
    """
    found = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if d not in ALWAYS_SKIP]
        for name in filenames:
            found.append((Path(dirpath) / name).relative_to(root).as_posix())
    return found


def pathspec_files(root: Path) -> list[str]:
    """
    Inputs: root (Path) - the project folder.
    Output: list[str] - posix paths of every file the ROOT .gitignore does not ignore
    (nested .gitignore files are not read), sorted. Exits with a message when the
    pathspec package is missing.
    """
    try:
        import pathspec
    except ImportError:
        sys.exit("[pack] Needs git, or the pathspec package: pip install pathspec")
    gi = root / ".gitignore"
    lines = gi.read_text(encoding="utf-8").splitlines() if gi.is_file() else []
    spec = pathspec.GitIgnoreSpec.from_lines(lines)
    print("[pack] git not found: using the root .gitignore only.", file=sys.stderr)
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        prefix = "" if rel_dir == "." else rel_dir + "/"
        dirnames[:] = [d for d in dirnames
                       if d not in ALWAYS_SKIP and not spec.match_file(prefix + d + "/")]
        files += [prefix + n for n in filenames if not spec.match_file(prefix + n)]
    return sorted(files)


def default_output(root: Path, use_zip: bool) -> Path:
    """
    Inputs: root (Path) - the project folder; use_zip (bool) - .zip instead of .tar.gz.
    Output: Path - dist/<project>-<YYYYmmdd_HHMMSS>.tar.gz (or .zip) in the project.
    """
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return root / "dist" / f"{root.name}-{stamp}{'.zip' if use_zip else '.tar.gz'}"


def write_archive(root: Path, files: list[str], out: Path, use_zip: bool) -> None:
    """
    Inputs: root (Path) - the project folder; files (list[str]) - posix paths relative to
    root; out (Path) - the archive to create; use_zip (bool) - zip (deflate) instead of
    tar.gz.
    Output: None. Writes the archive with every file under "<root name>/", via a temp
    file renamed into place, so a failed pack never leaves a broken archive. Symlinks are
    stored as links in a tar, as the files they point to in a zip.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    top = root.name
    try:
        if use_zip:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
                for rel in files:
                    zf.write(root / rel, f"{top}/{rel}")
        else:
            with tarfile.open(tmp, "w:gz", compresslevel=9) as tf:
                for rel in files:
                    tf.add(root / rel, f"{top}/{rel}", recursive=False)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def human(size: float) -> str:
    """
    Inputs: size (float) - bytes.
    Output: str - e.g. "812 B", "4.2 MB".
    """
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def main() -> int:
    """
    Inputs: none (command-line arguments, see --help).
    Output: int - exit status. Lists the project's non-ignored files and packs them (or
    only prints them with --list).
    """
    ap = argparse.ArgumentParser(description="Pack every non-ignored file of the project.")
    ap.add_argument("-o", "--output", type=Path, help="archive path (default: dist/...)")
    ap.add_argument("--zip", action="store_true", help="make a .zip instead of a .tar.gz")
    ap.add_argument("--list", action="store_true", help="only print the files to pack")
    args = ap.parse_args()

    files = git_files(ROOT)
    if files is None:
        files = pathspec_files(ROOT)
    out = (args.output.expanduser().resolve() if args.output
           else default_output(ROOT, args.zip))
    use_zip = args.zip or out.suffix.lower() == ".zip"
    # never pack an earlier archive, nor the one being written
    skip = {out.relative_to(ROOT).as_posix()} if ROOT in out.parents else set()
    files = [f for f in files if f not in skip and not f.endswith(".part")
             and (ROOT / f).exists()]
    if not files:
        print("[pack] Nothing to pack.", file=sys.stderr)
        return 1

    if args.list:
        print("\n".join(files))
        print(f"\n{len(files)} files, {human(sum((ROOT / f).stat().st_size for f in files))}")
        return 0

    write_archive(ROOT, files, out, use_zip)
    print(f"[pack] {len(files)} files -> {out} ({human(out.stat().st_size)})")
    print(f"[pack] unpack with: " + (f"unzip {out.name}" if use_zip else f"tar -xzf {out.name}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
