"""
docker_env.py - the reserved docker/ folder and the "Run in Docker" option.

docker/ in a project folder holds plain-text environment files written by the LLM (the
rule is in llm/protocols/docker_protocol.py). Only these names are allowed, per language:

    every language with an image   apt-packages.txt   (Debian/Ubuntu packages)
    python                          python-version.txt, requirements.txt
    javascript (Node)               node-version.txt, npm-packages.txt
    cpp                             gcc-version.txt
    csharp                          dotnet-version.txt
    java                            java-version.txt
    go                              go-version.txt
    lean                            lean-version.txt
    web, latex, markdown, text      none

A version file holds one line (a missing file = DEFAULT_VERSIONS); a package file holds
one item per line; lines starting with # are comments.

With "Run in Docker" (bot.run_in_docker) a code agent's check works like this:

  * ensure_image() builds an image from those files: the Dockerfile is generated in
    log/<time>/docker/<kind>-<hash>/ (never in the project) and the image is tagged with a
    hash of everything that goes into it (the runtime version and the apt packages), so
    it is only rebuilt when those change. A version set in the GUI (bot.docker_versions,
    "Runtime version: Manual") wins over docker/<lang>-version.txt. A file that cannot
    be read, or a build that fails, is a failed check whose text tells the LLM which
    docker/ file to fix.
  * Python and Node packages are NOT in the image: DockerRunner.install_packages puts
    docker/requirements.txt (pip --target) and docker/npm-packages.txt (a node_modules)
    into the runner's cache folder, deps/py-<hash> / deps/npm-<hash>, the hash being the
    image plus the package list. A folder is made once and reused by every project with
    the same image and list, so projects that differ only in their packages share one
    image; the checks get it on PYTHONPATH / NODE_PATH and PATH.
  * DockerRunner is installed into local/safe_run.guarded_run for the check, so every
    build / program / test / test-suite run of the agent becomes one `docker run --rm`:
    the project folder is mounted at the SAME path (every host path the agents pass stays
    valid), the container runs as the host user (files it writes stay yours), HOME is a
    per-language cache folder (~/.cache/agent-console/docker/<kind>, kept between runs:
    npm, Maven, NuGet, Go caches) and the memory limit is the agent's RUN_MAX_MEMORY_MB.
    Some kinds get extra variables (KIND_ENV), tmpfs mounts (KIND_TMPFS) and files
    (KIND_FILES): C# runs with DOTNET_CLI_HOME in that cache folder (with NuGet's
    migration markers) and TMPDIR on a tmpfs (/dotnet-tmp), so the .NET CLI never
    touches a root-owned /tmp/.dotnet and its named mutexes always work.
  * The web agent opens its pages in the Playwright image instead (PlaywrightServer):
    a Playwright server container on the host network that the agent connects to.

Docker that is missing or unusable raises DockerUnavailable: the run stops, since the LLM
cannot fix it. Everything here calls the real subprocess module (never the guarded one).
"""
import hashlib
import importlib.metadata
import itertools
import os
import re
import shlex
import shutil
import socket
import subprocess
import time
from pathlib import Path

DOCKER_DIR = "docker"
COMMON_FILES = ("apt-packages.txt",)
LANGUAGE_FILES = {
    "python": ("python-version.txt", "requirements.txt"),
    "javascript": ("node-version.txt", "npm-packages.txt"),
    "cpp": ("gcc-version.txt",),
    "csharp": ("dotnet-version.txt",),
    "java": ("java-version.txt",),
    "go": ("go-version.txt",),
    "lean": ("lean-version.txt",),
}
IMAGE_KINDS = tuple(LANGUAGE_FILES)                   # kinds whose checks run in an image
VERSION_FILES = {kind: files[0] for kind, files in LANGUAGE_FILES.items()}
DEFAULT_VERSIONS = {"python": "3.12", "javascript": "22", "cpp": "13", "csharp": "8.0",
                    "java": "21", "go": "1.22", "lean": "stable"}
LABELS = {"python": "Python", "javascript": "JavaScript (Node)", "cpp": "C++", "csharp": "C#",
          "java": "Java", "go": "Go", "lean": "Lean 4", "web": "web",
          "latex": "LaTeX", "markdown": "Markdown", "text": "text"}
BASE_IMAGES = {
    "python": "python:{v}-slim",
    "javascript": "node:{v}-slim",
    "cpp": "gcc:{v}",
    "csharp": "mcr.microsoft.com/dotnet/sdk:{v}",
    "java": "maven:3-eclipse-temurin-{v}",
    "go": "golang:{v}",
    "lean": "debian:bookworm-slim",
}
EXTRA_APT = {"cpp": ("gdb",)}       # always installed: the C++ agent's crash backtraces

# Agent class name -> docker kind (the agents keep their own files untouched).
AGENT_KINDS = {"PythonAgent": "python", "JsAgent": "javascript", "CppAgent": "cpp",
               "CSharpAgent": "csharp", "JavaAgent": "java", "GoAgent": "go",
               "LeanAgent": "lean", "WebAgent": "web"}

TEMPLATE_VERSION = "2"              # bump when the Dockerfile templates change
BUILD_TIMEOUT = 1800                # seconds for one image build (first builds pull a base)
DEPS_DIR = "deps"                   # in a runner's cache folder: the installed packages
DEPS_TIMEOUT = 1800                 # seconds for one pip / npm install of a package list
DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
PULL_TIMEOUT = 1800
BUILD_TAIL_CHARS = 3000
CACHE_ROOT = (Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
              / "agent-console" / "docker")
PLAYWRIGHT_IMAGE = "mcr.microsoft.com/playwright:v{v}-noble"
PLAYWRIGHT_START_SEC = 120          # how long the Playwright server may take to listen

VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,80}$")
APT_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]*(?:=[A-Za-z0-9.:~+-]+)?$")
NPM_RE = re.compile(r"^(?:@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*(?:@[\w.^~<>=*|+-]+)?$")

# Environment variables never passed into a container (they describe the host).
SKIP_ENV = {"PATH", "HOME", "PWD", "OLDPWD", "SHLVL", "_", "VIRTUAL_ENV", "PYTHONHOME",
            "LD_LIBRARY_PATH", "LD_PRELOAD", "TMPDIR", "USER", "LOGNAME", "DISPLAY",
            "XAUTHORITY", "SHELL", "TERM", "MAIL", "LANG", "LC_ALL",
            # host folders (the C# agent may point XDG_DATA_HOME at a private host
            # folder for NuGet's marker; in the container HOME=/cache/home holds it)
            "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR",
            "XDG_STATE_HOME"}

# Environment set in every container of a kind; the agent's own variables never override
# it. .NET keeps its named mutexes (NuGet-Migrations, ...) as mmap-ed, flock-ed files
# under $TMPDIR/.dotnet: a /tmp/.dotnet left by root in the SDK base image cannot be
# opened by the host user the container runs as, and a bind mount (the /cache folder,
# above all on Docker Desktop) may not support shared mmap / flock; `dotnet` then dies
# in DotnetFirstTimeUseConfigurer with "IOException: The system cannot open the device
# or file specified. : 'NuGet-Migrations'" (DOTNET_SKIP_FIRST_TIME_EXPERIENCE does not
# prevent it). So TMPDIR is a tmpfs of the container (KIND_TMPFS, world-writable),
# DOTNET_CLI_HOME stays in the cache mount, and the NuGet migration markers
# (KIND_FILES) are written there so NuGet does not take that mutex at all.
KIND_ENV = {"csharp": {"DOTNET_CLI_HOME": "/cache/home", "TMPDIR": "/dotnet-tmp"}}
KIND_DIRS: dict[str, tuple[str, ...]] = {}   # extra folders created in a kind's cache folder
KIND_TMPFS = {"csharp": {"/dotnet-tmp": "rw,exec,mode=1777"}}   # tmpfs mounts per kind
# Empty files created in a kind's cache folder (relative to it) before every run.
# C#: NuGet's migration marker ($HOME/.local/share/NuGet/Migrations/1, HOME=/cache/home):
# with it NuGet never creates the NuGet-Migrations mutex at all.
KIND_FILES = {"csharp": ("home/.local/share/NuGet/Migrations/1",)}

SPEC_PROBLEM_NOTE = (
    "The docker/ folder could not be used, so nothing was run in Docker:\n{problems}\n"
    "Fix those files (one version per version file; one package per line in a package "
    "file; lines starting with # are comments).")
BUILD_FAILED_NOTE = (
    "The Docker image for this {label} project could not be built from the docker/ "
    "folder, so nothing was run. Check the version and the package names in {files} "
    "(base image {base}). End of the build output:\n{tail}")
CONTAINER_MEMORY_NOTE = ("\n[runner] The container was killed (exit code 137): most likely "
                         "it used more than {limit} MB of memory.")
MISSING_HINT = ("\n\n(This check ran in Docker, where nothing is installed automatically: "
                "add {what} to docker/{file}; it is installed from docker/ before the "
                "next check.)")
DEPS_FAILED_NOTE = (
    "The packages in docker/{file} could not be installed for this {label} project, so "
    "nothing was run. Check the package names and versions there. End of the {tool} "
    "output:\n{tail}")

# kind -> (pattern whose group 1 names what is missing, docker file, what to add)
MISSING_PATTERNS = {
    "python": (re.compile(r"ModuleNotFoundError: No module named '([\w.]+)'"),
               "requirements.txt", "the pip package that provides `{name}`"),
    "javascript": (re.compile(r"Cannot find (?:module|package) '([^'./][^']*)'"),
                   "npm-packages.txt", "`{name}` (or list it in package.json)"),
    "cpp": (re.compile(r"fatal error: ([\w./+-]+): No such file or directory"),
            "apt-packages.txt", "the Debian -dev package that provides `{name}`"),
}


class DockerUnavailable(RuntimeError):
    """Docker is missing or this user cannot use it: not something the LLM can fix."""


# ===========================================================================
# The reserved folder
# ===========================================================================

def kind_for_agent(class_name: str) -> str | None:
    """
    Inputs: class_name (str) - an agent class name, e.g. "PythonAgent".
    Output: str | None - its docker kind ("python", ..., "web"), None for agents that
    never run anything (LaTeX, Markdown, text).
    """
    return AGENT_KINDS.get(class_name)


def allowed_files(kind: str | None) -> tuple[str, ...]:
    """
    Inputs: kind (str | None) - a docker kind.
    Output: tuple[str] - the file names allowed in docker/ for it: the language's own
    files plus COMMON_FILES; () for kinds without an image (web, documents).
    """
    if kind not in LANGUAGE_FILES:
        return ()
    return LANGUAGE_FILES[kind] + COMMON_FILES


def is_docker_path(rel: str | Path) -> bool:
    """
    Inputs: rel (str | Path) - a path relative to the project folder.
    Output: bool - True when it is docker/ itself or lies inside it.
    """
    parts = [p for p in Path(str(rel).strip().replace("\\", "/")).parts if p not in (".", "")]
    return bool(parts) and parts[0] == DOCKER_DIR


def docker_path_problem(rel: str, kind: str | None, item_kind: str = "code",
                        op: str | None = "newfile", hier=None) -> str | None:
    """
    Inputs: rel (str) - the path of one reply part; kind (str | None) - the agent's docker
    kind; item_kind (str) - the part's kind ("code", "test", ...); op (str | None) -
    "newfile" / "modified" / "added" / "deleted"; hier - its hierarchy path (None / [] =
    whole file).
    Output: str | None - why the part may not be applied (it writes a docker/ file that
    is not allowed, or not as a whole file); None when it is not a docker/ path or is fine.
    """
    if not is_docker_path(rel):
        return None
    allowed = allowed_files(kind)
    names = ", ".join(f"docker/{n}" for n in allowed)
    label = LABELS.get(kind or "", kind or "this project")
    rule = (f"for a {label} project only {names} may be written there" if allowed
            else f"a {label} project has no docker files")
    parts = [p for p in Path(rel.strip().replace("\\", "/")).parts if p not in (".", "")]
    if item_kind == "test":
        return f"a test can't be written for {rel}: docker/ only holds environment files"
    if len(parts) != 2 or parts[1] not in allowed:
        return f"{rel} can't be written: docker/ is reserved for environment files, and {rule}"
    if op not in ("newfile", "modified") or hier:
        return (f"{rel} can't be changed that way: docker/ files take whole-file headers "
                "only (### This is a newfile code: / ### This is a modified code: "
                "with the complete file, never %%%)")
    return None


# ===========================================================================
# Reading docker/ and building the image
# ===========================================================================

def _lines(path: Path) -> list[str]:
    """
    Inputs: path (Path) - a docker/ text file.
    Output: list[str] - its non-empty lines without comments (a line starting with #, or
    the part after " #"); [] when the file is missing or unreadable.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for raw in text.splitlines():
        line = re.split(r"\s+#", raw.strip(), maxsplit=1)[0].strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def read_spec(root: str | Path, kind: str,
              versions: dict | None = None) -> tuple[dict, list[str]]:
    """
    Inputs: root (str | Path) - the project folder; kind (str) - one of IMAGE_KINDS;
    versions (dict | None) - {kind: version} set in the GUI (Runtime version: Manual).
    Output: (spec, problems) - spec = {"kind", "version", "apt" (list), "npm" (list),
    "requirements" (str), "pinned" (bool: the version came from versions)} read from
    root/docker/ (defaults where a file is missing); a version in versions is used as it
    is and the version file is not read; problems lists every unusable line as
    "docker/<file>: ...".
    """
    folder = Path(root) / DOCKER_DIR
    problems: list[str] = []
    version = DEFAULT_VERSIONS[kind]
    vfile = VERSION_FILES[kind]
    pinned = str((versions or {}).get(kind) or "").strip()
    lines = [] if pinned else _lines(folder / vfile)
    if pinned:
        version = pinned
    elif len(lines) > 1:
        problems.append(f"docker/{vfile}: holds {len(lines)} lines; write one version "
                        f"only, e.g. {DEFAULT_VERSIONS[kind]}")
    elif lines and not VERSION_RE.match(lines[0]):
        problems.append(f"docker/{vfile}: {lines[0]!r} is not a version "
                        f"(e.g. {DEFAULT_VERSIONS[kind]})")
    elif lines:
        version = lines[0]

    def packages(name: str, pattern: re.Pattern) -> list[str]:
        """
        Inputs: name (str) - a package-list file in docker/; pattern - a valid entry.
        Output: list[str] - its entries (several per line allowed, split on spaces);
        every invalid one is added to problems.
        """
        found = []
        for line in _lines(folder / name):
            for entry in line.split():
                if pattern.match(entry):
                    found.append(entry)
                else:
                    problems.append(f"docker/{name}: {entry!r} is not a package name")
        return found

    apt = list(dict.fromkeys([*EXTRA_APT.get(kind, ()), *packages("apt-packages.txt", APT_RE)]))
    npm = packages("npm-packages.txt", NPM_RE) if kind == "javascript" else []
    requirements = ""
    if kind == "python":
        try:
            requirements = (folder / "requirements.txt").read_text(encoding="utf-8",
                                                                   errors="replace")
        except OSError:
            requirements = ""
    return {"kind": kind, "version": version, "apt": apt, "npm": npm,
            "requirements": requirements, "pinned": bool(pinned)}, problems


def requirement_lines(text: str | None) -> list[str]:
    """
    Inputs: text (str | None) - docker/requirements.txt as read by read_spec.
    Output: list[str] - its requirement lines, stripped, without blank lines and
    comments (a line starting with #, or the part after " #"); [] = nothing to install.
    """
    out = []
    for raw in (text or "").splitlines():
        line = re.split(r"\s+#", raw.strip(), maxsplit=1)[0].strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def package_lists(root: str | Path, kinds) -> tuple[list[str], list[str]]:
    """
    Inputs: root (str | Path) - the project folder; kinds (Iterable[str]) - the docker
    kinds whose checks run in the image.
    Output: (requirements, npm) - the lines of docker/requirements.txt when "python" is
    one of them, the entries of docker/npm-packages.txt when "javascript" is; [] when
    the language is not there or lists nothing. Unusable lines were reported by
    ensure_image already (read_spec), so they are left out here.
    """
    kinds = set(kinds or ())
    reqs = (requirement_lines(read_spec(root, "python")[0]["requirements"])
            if "python" in kinds else [])
    npm = read_spec(root, "javascript")[0]["npm"] if "javascript" in kinds else []
    return reqs, npm


def dockerfile(spec: dict) -> str:
    """
    Inputs: spec (dict) - from read_spec().
    Output: str - the Dockerfile: the language's base image, the apt packages (from
    apt-packages.list in the build folder), pytest for Python, and a /cache folder every
    user may write to (it is replaced by the cache mount at run time). Python and Node
    packages are installed at check time instead (DockerRunner.install_packages).
    """
    kind, v = spec["kind"], spec["version"]
    lines = [f"FROM {BASE_IMAGES[kind].format(v=v)}",
             "ENV DEBIAN_FRONTEND=noninteractive",
             "COPY apt-packages.list /tmp/agent/",
             "RUN set -e; if [ -s /tmp/agent/apt-packages.list ]; then apt-get update; "
             "xargs -a /tmp/agent/apt-packages.list apt-get install -y --no-install-recommends; "
             "rm -rf /var/lib/apt/lists/*; fi"]
    if kind == "python":
        lines += ["RUN pip install --no-cache-dir --disable-pip-version-check pytest",
                  "ENV PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1"]
    elif kind == "csharp":
        lines += ["ENV DOTNET_NOLOGO=1 DOTNET_CLI_TELEMETRY_OPTOUT=1 "
                  "DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1"]
    elif kind == "java":
        lines += ["ENV MAVEN_CONFIG=/cache/home/.m2 MAVEN_OPTS=-Duser.home=/cache/home"]
    elif kind == "go":
        lines += ["ENV GOFLAGS=-buildvcs=false"]
    elif kind == "lean":
        lines += ["ENV ELAN_HOME=/opt/elan PATH=/opt/elan/bin:$PATH",
                  "RUN set -e; apt-get update; apt-get install -y --no-install-recommends "
                  "curl git ca-certificates; rm -rf /var/lib/apt/lists/*; "
                  "curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh "
                  "-o /tmp/elan-init.sh; "
                  f"sh /tmp/elan-init.sh -y --no-modify-path --default-toolchain {v}; "
                  "chmod -R a+rwX /opt/elan"]
    lines += ["RUN mkdir -p /cache/home && chmod -R 1777 /cache", "ENV HOME=/cache/home"]
    return "\n".join(lines) + "\n"


def _run(cmd: list[str], timeout: int, env: dict | None = None) -> subprocess.CompletedProcess:
    """
    Inputs: cmd (list[str]) - a docker command; timeout (int, sec); env (dict | None).
    Output: CompletedProcess (text, captured); a timeout gives returncode -1 and a note
    in stderr. Uses the real subprocess module.
    """
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              env=env, stdin=subprocess.DEVNULL, errors="replace")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
        return subprocess.CompletedProcess(cmd, -1, out or "",
                                           f"timed out after {timeout}s")


_DOCKER_OK = False


def docker_problem() -> str | None:
    """
    Inputs: none.
    Output: str | None - why Docker cannot be used here (no docker command, the daemon
    does not answer, no permission), or None when `docker info` works (remembered).
    """
    global _DOCKER_OK
    if _DOCKER_OK:
        return None
    if shutil.which("docker") is None:
        return ("Docker is not installed (no `docker` command). Install Docker Engine "
                "(the installer's --with-docker), or untick \"Run in Docker\".")
    proc = _run(["docker", "info", "--format", "{{.ServerVersion}}"], 30)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["no answer"]
        return ("Docker is installed but cannot be used by this user: " + tail[0]
                + ". Start the docker service and add yourself to the docker group "
                  "(then log in again), or untick \"Run in Docker\".")
    _DOCKER_OK = True
    return None


def _image_exists(tag: str) -> bool:
    """Inputs: tag (str) - an image name. Output: bool - it is in the local image store."""
    return _run(["docker", "image", "inspect", tag], 60).returncode == 0


_IMAGE_PATHS: dict[str, str] = {}


def image_path(tag: str) -> str:
    """
    Inputs: tag (str) - an image name.
    Output: str - the PATH the image sets (its ENV), remembered per tag; DEFAULT_PATH
    when it cannot be read. A container started with -e PATH=... loses the image's PATH,
    so DockerRunner puts this one after the package bin folders.
    """
    if tag not in _IMAGE_PATHS:
        proc = _run(["docker", "image", "inspect", "-f",
                     "{{range .Config.Env}}{{println .}}{{end}}", tag], 60)
        found = [line[5:] for line in (proc.stdout or "").splitlines()
                 if line.startswith("PATH=")] if proc.returncode == 0 else []
        _IMAGE_PATHS[tag] = (found or [DEFAULT_PATH])[-1]
    return _IMAGE_PATHS[tag]


def ensure_image(kind: str, root: str | Path, work_dir: str | Path,
                 versions: dict | None = None) -> tuple[str | None, str]:
    """
    Inputs: kind (str) - a docker kind; root (str | Path) - the project folder;
    work_dir (str | Path) - where build folders go (log/<time>/docker); versions (dict |
    None) - {kind: version} set in the GUI, used instead of docker/<lang>-version.txt.
    Output: (tag, problem) - the image to run in and "", or (None, text for the LLM)
    when docker/ has unusable lines or the build failed; (None, "") for kinds without an
    image. The image is tagged agent-console-<kind>:<hash of the build files> (the
    version and the apt packages, never the Python / Node package lists) and only built
    when that tag is missing. Raises DockerUnavailable when Docker cannot be used.
    """
    if kind not in IMAGE_KINDS:
        return None, ""
    problem = docker_problem()
    if problem:
        raise DockerUnavailable(problem)
    spec, problems = read_spec(root, kind, versions)
    if problems:
        return None, SPEC_PROBLEM_NOTE.format(problems="\n".join(f"- {p}" for p in problems))
    if spec["pinned"]:
        print(f"[Docker] {LABELS[kind]} {spec['version']} (set in the GUI; "
              f"docker/{VERSION_FILES[kind]} is not used).")

    files = {"Dockerfile": dockerfile(spec),
             "apt-packages.list": "".join(f"{p}\n" for p in spec["apt"])}
    digest = hashlib.sha256(TEMPLATE_VERSION.encode())
    for name in sorted(files):
        digest.update(f"\0{name}\0{files[name]}".encode("utf-8"))
    short = digest.hexdigest()[:12]
    tag = f"agent-console-{kind}:{short}"
    if _image_exists(tag):
        return tag, ""

    ctx = Path(work_dir) / f"{kind}-{short}"
    ctx.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (ctx / name).write_text(text, encoding="utf-8")
    base = BASE_IMAGES[kind].format(v=spec["version"])
    print(f"[Docker] Building {tag} ({LABELS[kind]} {spec['version']}, base {base}) from "
          f"docker/ - a first build pulls the base image and can take a few minutes ...")
    env = {**os.environ, "DOCKER_BUILDKIT": "1"}
    proc = _run(["docker", "build", "--progress=plain", "-t", tag, str(ctx)], BUILD_TIMEOUT, env)
    if proc.returncode != 0 and "--progress" in (proc.stderr or "") and "unknown flag" in proc.stderr:
        proc = _run(["docker", "build", "-t", tag, str(ctx)], BUILD_TIMEOUT, env)
    if proc.returncode != 0:
        tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-BUILD_TAIL_CHARS:]
        print(f"[Docker] Build failed:\n{tail[-800:]}")
        names = ", ".join(f"docker/{n}" for n in allowed_files(kind))
        return None, BUILD_FAILED_NOTE.format(label=LABELS[kind], files=names, base=base,
                                              tail=tail)
    print(f"[Docker] Built {tag} (build files in {ctx}).")
    return tag, ""


def missing_hint(kind: str | None, text: str) -> str:
    """
    Inputs: kind (str | None) - the docker kind of a check that ran in Docker; text (str)
    - its error output.
    Output: str - a note naming the docker/ file the missing package belongs in, when the
    error says a module / package / header is missing; "" otherwise.
    """
    entry = MISSING_PATTERNS.get(kind or "")
    if not entry or not text:
        return ""
    pattern, file, what = entry
    m = pattern.search(text)
    if not m:
        return ""
    return MISSING_HINT.format(what=what.format(name=m.group(1)), file=file)


# ===========================================================================
# Running commands in containers
# ===========================================================================

class DockerRunner:
    """
    Turns one command of an agent into a `docker run --rm` of it in `image`
    (local/safe_run.guarded_run calls command() / kill() while it is installed):

        runner = DockerRunner(tag, root, "python")
        with safe_run.using_runner(runner):
            subprocess.run([...], cwd=root, ...)     # an agent module's guarded run
    """

    _counter = itertools.count(1)

    def __init__(self, image: str, root: str | Path, kind: str):
        """
        Inputs: image (str) - the image tag (ensure_image); root (str | Path) - the
        project folder (mounted at the same path); kind (str) - its docker kind (picks
        the cache folder).
        Output: None. Creates the cache folder ~/.cache/agent-console/docker/<kind>/home,
        the kind's KIND_DIRS next to it and its KIND_FILES (C#: the NuGet migration
        marker in home/.local/share).
        """
        self.image = image
        self.root = Path(root).resolve()
        self.kind = kind
        self.cache = CACHE_ROOT / kind
        # Container paths added to these variables in every container (install_packages).
        self.env_paths: dict[str, list[str]] = {"PYTHONPATH": [], "NODE_PATH": [], "PATH": []}
        for sub in ("home", *KIND_DIRS.get(kind, ())):
            (self.cache / sub).mkdir(parents=True, exist_ok=True)
        for rel in KIND_FILES.get(kind, ()):
            try:
                (self.cache / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.cache / rel).touch(exist_ok=True)
            except OSError:
                pass

    def _inside_mounts(self, path: Path, mounts: list[Path]) -> bool:
        """Inputs: path (Path); mounts (list[Path]). Output: bool - path is one of them or inside one."""
        return any(path == m or m in path.parents for m in mounts)

    def _deps_folder(self, prefix: str, items: list[str], tool: str, file: str, label: str,
                     install) -> tuple[str | None, str]:
        """
        Inputs: prefix (str) - "py" / "npm"; items (list[str]) - the package list; tool,
        file, label (str) - for the failure note ("pip", "requirements.txt", "Python");
        install (callable) - install(container folder) -> argument list of the command
        that installs the list into that (new, empty) folder.
        Output: (container folder, "") - /cache/deps/<prefix>-<hash>, made now when it
        was not there yet (into a temporary folder, renamed when the install worked, so a
        failed or stopped install never leaves a half-filled folder); (None, note for the
        LLM) when the install failed. The hash covers the image and the list.
        """
        digest = hashlib.sha256(f"{self.image}\0{prefix}\0".encode())
        digest.update("\n".join(items).encode("utf-8"))
        name = f"{prefix}-{digest.hexdigest()[:16]}"
        deps = self.cache / DEPS_DIR
        if (deps / name / ".complete").is_file():
            return f"/cache/{DEPS_DIR}/{name}", ""
        tmp = f"{name}.tmp-{os.getpid()}-{next(self._counter)}"
        (deps / tmp).mkdir(parents=True, exist_ok=True)
        print(f"[Docker] Installing {len(items)} {label} package(s) from docker/{file} "
              f"into {deps / name} (once per package list) ...")
        cmd, _ = self.command(install(f"/cache/{DEPS_DIR}/{tmp}"), cwd=self.cache)
        proc = _run(cmd, DEPS_TIMEOUT)
        if proc.returncode != 0:
            shutil.rmtree(deps / tmp, ignore_errors=True)
            tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-BUILD_TAIL_CHARS:]
            print(f"[Docker] Installing the {label} packages failed:\n{tail[-800:]}")
            return None, DEPS_FAILED_NOTE.format(file=file, label=label, tool=tool, tail=tail)
        (deps / tmp / ".complete").touch()
        try:
            os.replace(deps / tmp, deps / name)
        except OSError:                       # another run made the same folder meanwhile
            shutil.rmtree(deps / tmp, ignore_errors=True)
        return f"/cache/{DEPS_DIR}/{name}", ""

    def install_packages(self, requirements: list[str] | None = None,
                         npm: list[str] | None = None) -> str:
        """
        Inputs: requirements (list[str] | None) - docker/requirements.txt lines
        (package_lists); npm (list[str] | None) - docker/npm-packages.txt entries.
        Output: str - "" when they are ready, else the note for the LLM (the install
        failed). Python packages go into /cache/deps/py-<hash> (pip install --target, so
        it works with the image's own interpreter and keeps its pytest), Node packages
        into /cache/deps/npm-<hash>/node_modules; both are made once per image and list
        (_deps_folder) and added to PYTHONPATH / NODE_PATH and PATH (their bin folders) of
        every container this runner starts. An empty list installs nothing.
        """
        if requirements:
            folder, problem = self._deps_folder(
                "py", list(requirements), "pip", "requirements.txt", "Python",
                lambda out: ["sh", "-c", 'printf "%s\\n" "$@" > "$0/.requirements.txt" && '
                             'python -m pip install --disable-pip-version-check '
                             '--no-warn-script-location --target "$0" -r '
                             '"$0/.requirements.txt"', out, *requirements])
            if problem:
                return problem
            self.env_paths["PYTHONPATH"].append(folder)
            self.env_paths["PATH"].append(f"{folder}/bin")
        if npm:
            folder, problem = self._deps_folder(
                "npm", list(npm), "npm", "npm-packages.txt", "Node",
                lambda out: ["sh", "-c", 'cd "$0" && npm init -y >/dev/null && '
                             'npm install --no-audit --no-fund "$@"', out, *npm])
            if problem:
                return problem
            self.env_paths["NODE_PATH"].append(f"{folder}/node_modules")
            self.env_paths["PATH"].append(f"{folder}/node_modules/.bin")
        return ""

    def _extra_env(self) -> dict[str, str]:
        """
        Inputs: none.
        Output: dict - the variables install_packages set up: PYTHONPATH / NODE_PATH
        (its folders joined with ":") and PATH (its bin folders before the image's own
        PATH, image_path); only the ones that have folders.
        """
        extra = {k: ":".join(v) for k, v in self.env_paths.items() if v and k != "PATH"}
        if self.env_paths["PATH"]:
            extra["PATH"] = ":".join([*self.env_paths["PATH"], image_path(self.image)])
        return extra

    def command(self, args, cwd=None, env: dict | None = None, shell: bool = False,
                max_memory_mb: int = 0, interactive: bool = False) -> tuple[list[str], str]:
        """
        Inputs: args (list | str) - the command as given to subprocess.run; cwd (path |
        None) - its working folder (default: the project folder); env (dict | None) - its
        environment (only the variables that differ from this process's are passed);
        shell (bool) - args is a shell command line; max_memory_mb (int) - memory limit of
        the container (0 = none); interactive (bool) - the command gets input (docker -i).
        Output: (docker command, container name). The project folder - and the working
        folder when it is outside it - is mounted at the same path, the cache folder at
        /cache (HOME=/cache/home, plus the kind's KIND_ENV, which env cannot override),
        and the kind's KIND_TMPFS folders are tmpfs mounts (C#: /dotnet-tmp, its TMPDIR);
        the container runs as this user. An absolute program path outside the mounts (the
        host's python, say) becomes its bare name.
        """
        if shell or isinstance(args, (str, bytes)):
            line = args if isinstance(args, str) else (
                args.decode() if isinstance(args, bytes) else shlex.join(map(str, args)))
            cmd = ["sh", "-c", line]
        else:
            cmd = [os.fspath(a) for a in args]
        workdir = Path(cwd).resolve() if cwd else self.root
        mounts = [self.root]
        if not self._inside_mounts(workdir, mounts) and workdir.is_dir():
            mounts.append(workdir)
        first = Path(cmd[0])
        if first.is_absolute() and not self._inside_mounts(first, mounts):
            cmd[0] = first.name

        # Docker allows only [a-zA-Z0-9][a-zA-Z0-9_.-] in a container name; a combined
        # image's kind ("javascript+python") has a "+", so every other character becomes "_".
        safe_kind = re.sub(r"[^a-zA-Z0-9_.-]+", "_", self.kind).strip("_.-") or "run"
        name = f"agent-console-{safe_kind}-{os.getpid()}-{next(self._counter)}"
        docker = ["docker", "run", "--rm", "--init", "--name", name, "--pids-limit", "1024",
                  "-w", str(workdir)]
        for m in mounts:
            docker += ["--mount", f"type=bind,src={m},dst={m}"]
        docker += ["--mount", f"type=bind,src={self.cache},dst=/cache", "-e", "HOME=/cache/home"]
        for target, options in KIND_TMPFS.get(self.kind, {}).items():
            docker += ["--tmpfs", f"{target}:{options}"]
        kind_env = KIND_ENV.get(self.kind, {})
        for key, value in kind_env.items():
            docker += ["-e", f"{key}={value}"]
        if hasattr(os, "getuid"):
            docker += ["--user", f"{os.getuid()}:{os.getgid()}"]
        if max_memory_mb:
            docker += ["--memory", f"{int(max_memory_mb)}m",
                       "--memory-swap", f"{int(max_memory_mb)}m"]
        extra = self._extra_env()
        for key, value in (env or {}).items():
            if (key in SKIP_ENV or key in kind_env or os.environ.get(key) == value
                    or "\n" in str(value)):
                continue
            if key in extra:                  # the agent's PYTHONPATH first, then the packages
                value = ":".join(p for p in (str(value), extra.pop(key)) if p)
            docker += ["-e", f"{key}={value}"]
        for key, value in extra.items():
            docker += ["-e", f"{key}={value}"]
        if interactive:
            docker.append("-i")
        return docker + [self.image, *cmd], name

    @staticmethod
    def kill(name: str) -> None:
        """
        Inputs: name (str) - a container started by command().
        Output: None. Kills it (its --rm then removes it); errors are ignored, since a
        container that already ended is gone.
        """
        _run(["docker", "kill", name], 30)

    @staticmethod
    def explain(returncode: int, stderr, max_memory_mb: int):
        """
        Inputs: returncode (int) - of the docker client; stderr (str | bytes | None) - its
        stderr; max_memory_mb (int) - the container's memory limit (0 = none).
        Output: stderr with CONTAINER_MEMORY_NOTE added for exit code 137 (killed, most
        likely by the memory limit). Raises FileNotFoundError when the program is not in
        the image (exit code 127, "executable file not found"), as subprocess.run would
        for a missing program on the host.
        """
        text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else (stderr or "")
        if returncode == 127 and "executable file not found" in text:
            m = re.search(r'exec: "([^"]+)"', text)
            raise FileNotFoundError(2, "not found in the Docker image", m.group(1) if m else "")
        if returncode == 137 and max_memory_mb:
            note = CONTAINER_MEMORY_NOTE.format(limit=max_memory_mb)
            return stderr + note.encode() if isinstance(stderr, bytes) else text + note
        return stderr


# ===========================================================================
# The web agent's browser
# ===========================================================================

def playwright_version() -> str:
    """
    Inputs: none.
    Output: str - the installed Python Playwright package's version (the server in the
    container must be the same version). Raises RuntimeError when it is not installed.
    """
    try:
        return importlib.metadata.version("playwright")
    except importlib.metadata.PackageNotFoundError as exc:
        raise RuntimeError("Playwright is not installed: pip install playwright") from exc


def _free_port() -> int:
    """Inputs: none. Output: int - a free TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _listening(port: int) -> bool:
    """Inputs: port (int). Output: bool - something accepts connections on 127.0.0.1:port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


class PlaywrightServer:
    """
    A Playwright server in the official Playwright image (same version as the installed
    Python package), on the host network so it reaches the agent's local page server:

        with PlaywrightServer() as ws_endpoint:      # "ws://127.0.0.1:<port>/"
            browser = playwright.chromium.connect(ws_endpoint)

    The host network is a Linux feature: on Docker Desktop (macOS / Windows) it needs
    host networking turned on in its settings.
    """

    def __init__(self, version: str | None = None):
        """
        Inputs: version (str | None) - Playwright version (None = the installed package's).
        Output: None (nothing is started yet).
        """
        self.version = version or playwright_version()
        self.image = PLAYWRIGHT_IMAGE.format(v=self.version)
        self.name: str | None = None

    def __enter__(self) -> str:
        """
        Inputs: none.
        Output: str - the server's ws:// endpoint once it listens. Pulls the image when it
        is missing. Raises DockerUnavailable when Docker cannot be used, RuntimeError when
        the image cannot be pulled or the server does not start (with its log).
        """
        problem = docker_problem()
        if problem:
            raise DockerUnavailable(problem)
        if not _image_exists(self.image):
            print(f"[Docker] Pulling {self.image} for the browser checks (first time only) ...")
            proc = _run(["docker", "pull", self.image], PULL_TIMEOUT)
            if proc.returncode != 0:
                raise RuntimeError(f"Could not pull {self.image}: "
                                   + (proc.stderr or proc.stdout).strip()[-500:])
        port = _free_port()
        self.name = f"agent-console-playwright-{os.getpid()}-{port}"
        proc = _run(["docker", "run", "-d", "--init", "--ipc=host", "--network", "host",
                     "--name", self.name, self.image, "npx", "-y",
                     f"playwright@{self.version}", "run-server", "--port", str(port),
                     "--host", "127.0.0.1"], 120)
        if proc.returncode != 0:
            self.name = None
            raise RuntimeError("Could not start the Playwright container: "
                               + (proc.stderr or proc.stdout).strip()[-500:])
        deadline = time.monotonic() + PLAYWRIGHT_START_SEC
        while time.monotonic() < deadline:
            if _listening(port):
                print(f"[Docker] Browser checks run in {self.image}.")
                return f"ws://127.0.0.1:{port}/"
            state = _run(["docker", "inspect", "-f", "{{.State.Running}}", self.name], 30)
            if state.stdout.strip() != "true":
                break
            time.sleep(0.5)
        logs = _run(["docker", "logs", "--tail", "40", self.name], 30)
        self.__exit__(None, None, None)
        raise RuntimeError("The Playwright server in Docker did not start "
                           "(it needs the host network and npm access). Its log:\n"
                           + ((logs.stdout or "") + (logs.stderr or "")).strip()[-1500:])

    def __exit__(self, *exc) -> None:
        """Inputs: exc - exception info (ignored). Output: None. Removes the container."""
        if self.name:
            _run(["docker", "rm", "-f", self.name], 60)
            self.name = None
