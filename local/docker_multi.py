"""
docker_multi.py - ONE Docker image holding the runtime of every language a project uses.

local/docker_env.py builds one image per language, from that language's official image
(python:3.12-slim, the .NET SDK, ...). That is all a one-language project needs, but a
project with Python AND C# then runs its Python checks in an image without `dotnet` and its
C# checks in an image without `python`, so code or a test of one language can never start
the other. With "Run in Docker", agents/multi_agent.py therefore asks this module for the
project's image:

  * one language with an image  -> docker_env.ensure_image(kind): unchanged behaviour;
  * two or more                 -> one combined image (combined_dockerfile), tagged
    agent-console-multi:<hash of every included language's docker/ files>. A language
    that shows up later (a first .js file) changes the hash, so the next check builds a
    new image with that runtime added; until then the cached image is reused.

How each runtime gets into the combined image (versions from docker/<lang>-version.txt,
DEFAULT_VERSIONS when missing - the same base images as the one-language images):

    base        gcc:<v> when the project has C++ (compiler + toolchain), else
                debian:bookworm-slim; apt-packages.txt (+ ca-certificates, curl, git)
    C#          /usr/share/dotnet copied from mcr.microsoft.com/dotnet/sdk:<v>
                (+ the libraries .NET needs: ICU, OpenSSL, Kerberos, zlib)
    Java        /opt/java/openjdk and /usr/share/maven from maven:3-eclipse-temurin-<v>
    Go          /usr/local/go from golang:<v>
    Node        node + npm from node:<v>-slim
    Python      uv (ghcr.io/astral-sh/uv) installs Python <v> and a venv /opt/venv with
                pytest; `python` is that venv's interpreter
    Lean        elan + the toolchain, as in the one-language image

A version set in the GUI ("Runtime version: Manual", bot.docker_versions) wins over the
docker/<lang>-version.txt file. docker/requirements.txt and docker/npm-packages.txt are
not in the image: project_runner installs them at check time into the runner's cache
folder (docker_env.DockerRunner.install_packages), so they never change the image's hash.

Web, LaTeX, Markdown and text add nothing (the web agent's browser runs in the Playwright
image, see docker_env.PlaywrightServer).

The runner of a combined image (project_runner) is a docker_env.DockerRunner whose kind is
"multi-<kinds>": its environment variables, tmpfs mounts and files are those of every
included language together (register_runner_kind), so C# keeps its DOTNET_CLI_HOME / tmpfs
TMPDIR setup there too. Everything here calls the real subprocess module, like docker_env.
"""
import hashlib
import os
from pathlib import Path

from local import docker_env as de

MULTI_PREFIX = "multi-"
COMBINED_TEMPLATE_VERSION = "2"     # bump when combined_dockerfile changes
# Order of the runtimes in the combined Dockerfile: the big, rarely changed ones first, so
# Docker's layer cache keeps them when a later one (packages) changes.
COMBINED_ORDER = ("cpp", "csharp", "java", "go", "javascript", "python", "lean")
COMBINED_BASE = "debian:bookworm-slim"
UV_IMAGE = "ghcr.io/astral-sh/uv:latest"
BASE_APT = ("ca-certificates", "curl", "git")
# What the .NET SDK needs at run time besides libc (ICU and OpenSSL are picked in the
# Dockerfile, since their package names change between Debian releases).
DOTNET_APT = ("libgcc-s1", "libgssapi-krb5-2", "libstdc++6", "zlib1g", "tzdata")


def image_kinds(kinds) -> list[str]:
    """
    Inputs: kinds (Iterable[str]) - agent kinds of a project ("python", "web", ...).
    Output: list[str] - the ones that need a runtime in an image (docker_env.IMAGE_KINDS),
    in COMBINED_ORDER, without duplicates. Web and the document kinds are dropped.
    """
    wanted = set(kinds or ())
    return [k for k in COMBINED_ORDER if k in wanted and k in de.IMAGE_KINDS]


def runner_kind(kinds) -> str | None:
    """
    Inputs: kinds (Iterable[str]) - agent kinds of a project.
    Output: str | None - the DockerRunner kind for them: the kind itself for one language,
    "multi-<k1>+<k2>..." (sorted) for several, None when none needs an image.
    """
    found = image_kinds(kinds)
    if not found:
        return None
    if len(found) == 1:
        return found[0]
    return MULTI_PREFIX + "+".join(sorted(found))


def register_runner_kind(kinds) -> str | None:
    """
    Inputs: kinds (Iterable[str]) - agent kinds of a project.
    Output: str | None - runner_kind(kinds). For a combined kind, docker_env's per-kind
    tables (KIND_ENV, KIND_TMPFS, KIND_FILES, KIND_DIRS) get an entry for it holding
    every included language's entries together, so DockerRunner sets up its containers
    the way each of those languages needs. Calling it again changes nothing.
    """
    key = runner_kind(kinds)
    if key is None or not key.startswith(MULTI_PREFIX):
        return key
    env, tmpfs, files, dirs = {}, {}, [], []
    for kind in image_kinds(kinds):
        env.update(de.KIND_ENV.get(kind, {}))
        tmpfs.update(de.KIND_TMPFS.get(kind, {}))
        files += de.KIND_FILES.get(kind, ())
        dirs += de.KIND_DIRS.get(kind, ())
    if env:
        de.KIND_ENV[key] = env
    if tmpfs:
        de.KIND_TMPFS[key] = tmpfs
    if files:
        de.KIND_FILES[key] = tuple(dict.fromkeys(files))
    if dirs:
        de.KIND_DIRS[key] = tuple(dict.fromkeys(dirs))
    return key


# ===========================================================================
# The combined Dockerfile
# ===========================================================================

def read_specs(root: str | Path, kinds,
               versions: dict | None = None) -> tuple[dict[str, dict], list[str]]:
    """
    Inputs: root (str | Path) - the project folder; kinds (Iterable[str]) - agent kinds;
    versions (dict | None) - {kind: version} set in the GUI (docker_env.read_spec).
    Output: (specs, problems) - {kind: docker_env.read_spec(root, kind, versions)[0]} for
    every kind of image_kinds(kinds), and every unusable docker/ line they reported (each
    reported once).
    """
    specs, problems = {}, []
    for kind in image_kinds(kinds):
        spec, found = de.read_spec(root, kind, versions)
        specs[kind] = spec
        problems += [p for p in found if p not in problems]
    return specs, problems


def combined_apt(specs: dict[str, dict]) -> list[str]:
    """
    Inputs: specs (dict) - from read_specs.
    Output: list[str] - the apt packages of the combined image: BASE_APT, DOTNET_APT with
    C#, then every language's own list (docker/apt-packages.txt, EXTRA_APT), no duplicates.
    """
    pkgs = list(BASE_APT)
    if "csharp" in specs:
        pkgs += DOTNET_APT
    for kind in COMBINED_ORDER:
        if kind in specs:
            pkgs += specs[kind]["apt"]
    return list(dict.fromkeys(pkgs))


def combined_base(specs: dict[str, dict]) -> str:
    """
    Inputs: specs (dict) - from read_specs.
    Output: str - the image the combined one starts FROM: gcc:<v> with C++ (it brings the
    whole compiler toolchain), else COMBINED_BASE.
    """
    if "cpp" in specs:
        return de.BASE_IMAGES["cpp"].format(v=specs["cpp"]["version"])
    return COMBINED_BASE


def combined_dockerfile(specs: dict[str, dict]) -> str:
    """
    Inputs: specs (dict) - {kind: spec} from read_specs (two or more image kinds).
    Output: str - a multi-stage Dockerfile: one stage per official image a runtime is
    copied from, then the base (combined_base) with the apt packages (apt-packages.list in
    the build folder), each runtime in COMBINED_ORDER, and the /cache folder every user
    may write to (replaced by the cache mount at run time, HOME=/cache/home) - see the
    module docstring.
    """
    v = {kind: spec["version"] for kind, spec in specs.items()}
    stages = []
    if "csharp" in specs:
        stages.append(f"FROM {de.BASE_IMAGES['csharp'].format(v=v['csharp'])} AS dotnet")
    if "java" in specs:
        stages.append(f"FROM {de.BASE_IMAGES['java'].format(v=v['java'])} AS java")
    if "go" in specs:
        stages.append(f"FROM {de.BASE_IMAGES['go'].format(v=v['go'])} AS go")
    if "javascript" in specs:
        stages.append(f"FROM {de.BASE_IMAGES['javascript'].format(v=v['javascript'])} AS node")
    if "python" in specs:
        stages.append(f"FROM {UV_IMAGE} AS uv")

    pick, extra = "", ""
    if "csharp" in specs:          # ICU / OpenSSL package names differ between releases
        pick = ("icu=\"$(apt-cache search --names-only '^libicu[0-9]+$' | cut -d' ' -f1 "
                "| sort -V | tail -n1)\"; ssl=libssl3; "
                "apt-cache show libssl3t64 >/dev/null 2>&1 && ssl=libssl3t64; ")
        extra = " $icu $ssl"
    lines = stages + [
        f"FROM {combined_base(specs)}",
        "ENV DEBIAN_FRONTEND=noninteractive",
        "COPY apt-packages.list /tmp/agent/",
        f"RUN set -e; apt-get update; {pick}apt-get install -y --no-install-recommends"
        f"{extra} $(cat /tmp/agent/apt-packages.list); rm -rf /var/lib/apt/lists/*",
    ]
    for kind in COMBINED_ORDER:
        if kind not in specs or kind == "cpp":   # C++ is the base image itself
            continue
        if kind == "csharp":
            lines += ["COPY --from=dotnet /usr/share/dotnet /usr/share/dotnet",
                      "RUN ln -sf /usr/share/dotnet/dotnet /usr/bin/dotnet",
                      "ENV DOTNET_ROOT=/usr/share/dotnet DOTNET_NOLOGO=1 "
                      "DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1"]
        elif kind == "java":
            lines += ["COPY --from=java /opt/java/openjdk /opt/java/openjdk",
                      "COPY --from=java /usr/share/maven /usr/share/maven",
                      "RUN ln -sf /usr/share/maven/bin/mvn /usr/bin/mvn",
                      "ENV JAVA_HOME=/opt/java/openjdk MAVEN_HOME=/usr/share/maven "
                      "PATH=/opt/java/openjdk/bin:$PATH",
                      "ENV MAVEN_CONFIG=/cache/home/.m2 MAVEN_OPTS=-Duser.home=/cache/home"]
        elif kind == "go":
            lines += ["COPY --from=go /usr/local/go /usr/local/go",
                      "ENV PATH=/usr/local/go/bin:$PATH GOFLAGS=-buildvcs=false"]
        elif kind == "javascript":
            lines += ["COPY --from=node /usr/local/bin/node /usr/local/bin/node",
                      "COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules",
                      "RUN ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm "
                      "&& ln -sf ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx"]
        elif kind == "python":
            lines += ["COPY --from=uv /uv /uvx /usr/local/bin/",
                      "ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_NO_CACHE=1",
                      f"RUN set -e; uv python install {v['python']}; "
                      f"uv venv --seed --python {v['python']} /opt/venv; "
                      "uv pip install --python /opt/venv/bin/python pytest; "
                      "chmod -R a+rX /opt/uv-python /opt/venv",
                      "ENV PATH=/opt/venv/bin:$PATH VIRTUAL_ENV=/opt/venv "
                      "PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1"]
        elif kind == "lean":
            lines += ["ENV ELAN_HOME=/opt/elan PATH=/opt/elan/bin:$PATH",
                      "RUN set -e; curl -sSfL https://raw.githubusercontent.com/leanprover/"
                      "elan/master/elan-init.sh -o /tmp/elan-init.sh; "
                      f"sh /tmp/elan-init.sh -y --no-modify-path --default-toolchain {v['lean']}; "
                      "chmod -R a+rwX /opt/elan"]
    lines += ["RUN mkdir -p /cache/home && chmod -R 1777 /cache", "ENV HOME=/cache/home"]
    return "\n".join(lines) + "\n"


def combined_label(kinds) -> str:
    """Inputs: kinds (Iterable[str]). Output: str - e.g. "C# + Python" (COMBINED_ORDER)."""
    return " + ".join(de.LABELS.get(k, k) for k in image_kinds(kinds))


def ensure_project_image(kinds, root: str | Path, work_dir: str | Path,
                         versions: dict | None = None) -> tuple[str | None, str, str | None]:
    """
    Inputs: kinds (Iterable[str]) - agent kinds the project holds; root (str | Path) -
    the project folder; work_dir (str | Path) - where build folders go (log/<time>/docker);
    versions (dict | None) - {kind: version} set in the GUI.
    Output: (tag, problem, runner_kind) - the image to run every check in, "" and the
    DockerRunner kind for it (register_runner_kind); (None, text for the LLM, kind) when
    a docker/ file has unusable lines or the build failed; (None, "", None) when no kind
    needs an image. One image kind: docker_env.ensure_image (the one-language image).
    Several: one combined image agent-console-multi:<hash>, built only when that tag is
    missing - so it is rebuilt when a language is added, a version or the apt packages
    change (the Python / Node package lists are installed at check time instead).
    Raises docker_env.DockerUnavailable when Docker cannot be used.
    """
    found = image_kinds(kinds)
    if not found:
        return None, "", None
    key = register_runner_kind(found)
    if len(found) == 1:
        tag, problem = de.ensure_image(found[0], root, work_dir, versions)
        return tag, problem, key

    problem = de.docker_problem()
    if problem:
        raise de.DockerUnavailable(problem)
    specs, problems = read_specs(root, found, versions)
    if problems:
        return None, de.SPEC_PROBLEM_NOTE.format(
            problems="\n".join(f"- {p}" for p in problems)), key
    pinned = [f"{de.LABELS[k]} {s['version']}" for k, s in specs.items() if s.get("pinned")]
    if pinned:
        print(f"[Docker] Versions set in the GUI: {', '.join(pinned)} (their "
              "docker/<lang>-version.txt files are not used).")

    files = {"Dockerfile": combined_dockerfile(specs),
             "apt-packages.list": "".join(f"{p}\n" for p in combined_apt(specs))}
    digest = hashlib.sha256(f"multi{COMBINED_TEMPLATE_VERSION}".encode())
    for name in sorted(files):
        digest.update(f"\0{name}\0{files[name]}".encode("utf-8"))
    short = digest.hexdigest()[:12]
    tag = f"agent-console-multi:{short}"
    if de._image_exists(tag):
        return tag, "", key

    label = combined_label(found)
    ctx = Path(work_dir) / f"multi-{short}"
    ctx.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (ctx / name).write_text(text, encoding="utf-8")
    base = combined_base(specs)
    print(f"[Docker] Building {tag} ({label}, base {base}) from docker/ - one image with "
          "every runtime this project needs; a first build pulls several base images and "
          "can take a while ...")
    env = {**os.environ, "DOCKER_BUILDKIT": "1"}
    proc = de._run(["docker", "build", "--progress=plain", "-t", tag, str(ctx)],
                   de.BUILD_TIMEOUT, env)
    if (proc.returncode != 0 and "--progress" in (proc.stderr or "")
            and "unknown flag" in proc.stderr):
        proc = de._run(["docker", "build", "-t", tag, str(ctx)], de.BUILD_TIMEOUT, env)
    if proc.returncode != 0:
        tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-de.BUILD_TAIL_CHARS:]
        print(f"[Docker] Build failed:\n{tail[-800:]}")
        names = ", ".join(dict.fromkeys(f"docker/{n}" for k in found
                                        for n in de.allowed_files(k)))
        return None, de.BUILD_FAILED_NOTE.format(label=label, files=names, base=base,
                                                 tail=tail), key
    print(f"[Docker] Built {tag} (build files in {ctx}).")
    return tag, "", key


def project_runner(kinds, root: str | Path, work_dir: str | Path,
                   versions: dict | None = None) -> tuple["de.DockerRunner | None", str]:
    """
    Inputs: kinds (Iterable[str]) - agent kinds the project holds; root (str | Path);
    work_dir (str | Path), versions (dict | None) - as ensure_project_image.
    Output: (runner, problem) - a docker_env.DockerRunner for the project's image, with
    the project's Python / Node packages installed for it (install_packages), and "";
    (None, "") when no kind needs an image; (None, text for the LLM) when the image
    cannot be built or the packages cannot be installed. Raises
    docker_env.DockerUnavailable when Docker cannot be used.
    """
    tag, problem, key = ensure_project_image(kinds, root, work_dir, versions)
    if problem or not tag:
        return None, problem
    runner = de.DockerRunner(tag, root, key)
    problem = runner.install_packages(*de.package_lists(root, image_kinds(kinds)))
    if problem:
        return None, problem
    return runner, ""
