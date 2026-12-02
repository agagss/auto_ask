import mmap
import os
import re
import subprocess
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from agents.pipeline_agent import PipelineAgent
from local.script_manager.csharp_script_helper import CSharpTracebackHandler
from llm.protocols.csharp_protocol import CSHARP_AGENT_PROMPT


class CSharpAgent(PipelineAgent):
    """
    C# coding agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder (created if missing); every file the LLM
                        creates/changes is relative to it.
      target_filename : optional file (relative to folder_name, or a full path)
                        whose full source is put in every prompt.

    Flow (see PipelineAgent._run_check_loop): prompt -> apply -> build + run
    the entry -> build + run every `### Test case:` test program -> on failure
    send state + error back -> retry, up to bot.max_retries times.

    Running (the entry point is found by _find_entry):
      * a .csproj: dotnet build <csproj>, then dotnet run --project <csproj> --no-build
      * otherwise a file-based app: dotnet run <file>.cs  (.NET 10 SDK)

    Tests: each test program becomes Program.cs of a throwaway console project
    in <folder>/.autotest/test_<n>/ that references the project's .csproj
    (or, without one, compiles the project's .cs files that have no entry
    point), run with `dotnet run --project`; passed on exit code 0. The SDK
    leaves dot-folders such as .autotest out of the project's own build.

    Environment (_dotnet_env): the CLI needs a writable DOTNET_CLI_HOME (else
    HOME) and a $TMPDIR where .NET can keep named mutexes such as
    NuGet-Migrations: files in $TMPDIR/.dotnet/shm and $TMPDIR/.dotnet/lockfiles
    that are mmap-ed (MAP_SHARED) and flock-ed. A temp folder where that fails -
    a .dotnet, shm or lockfiles folder owned by another user, or a file system
    without shared mmap / flock (NFS, some container mounts) - makes `dotnet` die
    before building with "IOException: The system cannot open the device or file
    specified. : 'NuGet-Migrations'". So the temp folder is TESTED that way
    (_mutex_dir_ok) and the first that works of $TMPDIR (or /tmp), a private
    folder in /dev/shm (tmpfs), in the system temp folder, in ~/.cache and in
    /var/tmp is used. NuGet only creates that mutex while its migration marker
    ($XDG_DATA_HOME or ~/.local/share, then NuGet/Migrations/1) is missing, so the
    marker is put in place (_skip_nuget_mutex; in Docker: the cache home) and NuGet
    never needs the mutex at all.
    A check that still fails with such a toolchain crash (ENV_FAILURE_PATTERNS)
    stops the run as an environment problem instead of going to the LLM.
    """

    AGENT_PROMPT = CSHARP_AGENT_PROMPT
    PROJECT_EXTS = (".cs", ".csproj")
    OUTLINE_EXTS = (".cs",)
    TEST_SUFFIX = ".cs"
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {"bin", "obj", ".vs", ".nuget"}
    NO_ENTRY_MESSAGE = ("No .csproj and no .cs file with a Main method was found in "
                        "the target folder. Create a .csproj or a file with Main, or "
                        "send a ### Test case window.")

    # MSBuild reads environment variables as properties: no shared compiler server
    # (VBCSCompiler, found through a named mutex) and no MSBuild nodes / build server
    # left running, so every build is one process tree that the runner can stop.
    DOTNET_ENV = {
        "DOTNET_NOLOGO": "1",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "UseSharedCompilation": "false",
        "MSBUILDDISABLENODEREUSE": "1",
        "DOTNET_CLI_DO_NOT_USE_MSBUILD_SERVER": "1",
    }
    # Docker-SDK mode (docker_config): folders inside the container, created by a
    # `sh -c mkdir -p` wrapper before dotnet starts (a fresh /tmp is world-writable).
    # TMPDIR is a tmpfs mount (CONTAINER_TMPFS), so .NET's named mutexes always work.
    CONTAINER_DOTNET_ENV = {
        "DOTNET_CLI_HOME": "/tmp/dotnet_home",
        "TMPDIR": "/dotnet-tmp",
    }
    CONTAINER_TMPFS = {"/dotnet-tmp": "rw,exec,mode=1777"}

    # NuGet (NuGet.Common.Migrations.MigrationRunner, every version since 6.x) creates
    # the "NuGet-Migrations" named mutex ONLY when its marker file is missing:
    # $XDG_DATA_HOME/NuGet/Migrations/1, or $HOME/.local/share/NuGet/Migrations/1 when
    # XDG_DATA_HOME is not set. With the (empty) marker there, NuGet never touches the
    # mutex, so a machine or container where .NET named mutexes fail still builds.
    # Paths relative to HOME; write_nuget_markers writes them into homes the agent
    # controls (the Docker cache home, a private XDG_DATA_HOME on the host).
    NUGET_MIGRATION_MARKERS = (".local/share/NuGet/Migrations/1",)
    NUGET_XDG_MARKER = "NuGet/Migrations/1"          # the same, relative to XDG_DATA_HOME

    # Output of a check that failed because the .NET toolchain itself could not start
    # (no code of the project ran): the LLM cannot fix it, so the run stops with
    # ENV_FAILURE_NOTE (PipelineAgent._environment_failure) instead of asking it.
    ENV_FAILURE_PATTERNS = (
        re.compile(r"NuGet-Migrations"),
        re.compile(r"DotnetFirstTimeUseConfigurer"),
        re.compile(r"Failed to create CoreCLR", re.IGNORECASE),
    )

    MAIN_RE = re.compile(r"\bstatic\s+(?:async\s+)?(?:void|int|Task(?:\s*<\s*int\s*>)?)\s+Main\s*\(")
    COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
    USING_DIRECTIVE_RE = re.compile(
        r"^(?:global\s+)?using\s+(?:static\s+)?[\w.]+(?:\s*=\s*[\w.<>, ]+)?\s*;$")
    DECLARATION_START_RE = re.compile(
        r"^(?:namespace|class|struct|interface|enum|record|delegate|public|internal|"
        r"private|protected|static|sealed|abstract|partial|readonly|unsafe|file)\b|^\[")
    TFM_RE = re.compile(r"<TargetFrameworks?>\s*([^<;\s]+)")
    DEFAULT_TFM = "net8.0"

    TEST_CSPROJ = (
        '<Project Sdk="Microsoft.NET.Sdk">\n'
        "  <PropertyGroup>\n"
        "    <OutputType>Exe</OutputType>\n"
        "    <TargetFramework>{tfm}</TargetFramework>\n"
        "    <ImplicitUsings>enable</ImplicitUsings>\n"
        "    <Nullable>disable</Nullable>\n"
        "    <IsPackable>false</IsPackable>\n"
        "    <TreatWarningsAsErrors>false</TreatWarningsAsErrors>\n"
        "  </PropertyGroup>\n"
        "  <ItemGroup>\n"
        "{items}"
        "  </ItemGroup>\n"
        "</Project>\n"
    )

    # A test program with neither Main nor top-level statements (only classes, e.g. a
    # Tests class with a Run() method) cannot be the Program.cs of an Exe project:
    # dotnet stops with CS5001 "does not contain a static 'Main' method". _write_test
    # then adds ENTRY_FILE next to it: an entry point that calls, by reflection, the
    # test's parameterless Main / Run / RunAll / RunTests / RunTest / Execute methods
    # (else its Test* methods). An exception is rethrown (stack trace + exit code), an
    # int result other than 0 is the exit code, and finding no such method is an error.
    ENTRY_FILE = "AutoTestEntry.cs"
    ENTRY_CS = '''// Generated by AutoTest: the test program has no Main and no top-level statements.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Runtime.ExceptionServices;
using System.Threading.Tasks;

internal static class AutoTestEntry
{
    private static readonly string[] EntryNames =
        { "Main", "Run", "RunAll", "RunTests", "RunTest", "Execute" };

    private const BindingFlags Declared = BindingFlags.Public | BindingFlags.NonPublic
        | BindingFlags.Static | BindingFlags.Instance | BindingFlags.DeclaredOnly;

    private static int Main()
    {
        var methods = new List<MethodInfo>();
        foreach (var type in typeof(AutoTestEntry).Assembly.GetTypes())
        {
            if (type == typeof(AutoTestEntry) || type.IsGenericTypeDefinition
                || (type.IsAbstract && !type.IsSealed) || type.Name.StartsWith("<"))
                continue;
            methods.AddRange(type.GetMethods(Declared).Where(m =>
                m.GetParameters().Length == 0 && !m.IsGenericMethodDefinition && !m.IsSpecialName));
        }

        var entries = methods.Where(m => EntryNames.Contains(m.Name)).ToList();
        if (entries.Count == 0)
            entries = methods.Where(m => m.Name.StartsWith("Test")).ToList();
        if (entries.Count == 0)
        {
            Console.Error.WriteLine("AutoTest: the test program has no Main method, no top-level "
                + "statements and no parameterless method named Main, Run, RunAll, RunTests, "
                + "RunTest, Execute or Test*. Write the test as top-level statements or a static Main.");
            return 1;
        }

        foreach (var m in entries)
        {
            object target = m.IsStatic ? null : Activator.CreateInstance(m.DeclaringType, true);
            object result = null;
            try
            {
                result = m.Invoke(target, null);
            }
            catch (TargetInvocationException e)
            {
                ExceptionDispatchInfo.Capture(e.InnerException).Throw();
            }
            if (result is Task task)
            {
                task.GetAwaiter().GetResult();
                result = task.GetType().IsGenericType ? task.GetType().GetProperty("Result")?.GetValue(task) : null;
            }
            if (result is int code && code != 0)
            {
                Console.Error.WriteLine($"AutoTest: {m.DeclaringType.Name}.{m.Name} returned {code}");
                return code;
            }
        }
        return 0;
    }
}
'''

    # Godot C# project: a test program is a plain .NET console app, so there is no
    # Godot engine / SceneTree in it. Creating or calling a GodotObject (Node, ...)
    # there dies in native code, usually with no output at all (exit code >= 128 or a
    # negative one). GODOT_RE finds such a project, GODOT_CRASH_RE the managed side of
    # that crash, GODOT_TEST_HINT is what the LLM is told.
    GODOT_RE = re.compile(r"Godot\.NET\.Sdk|GodotSharp|^\s*using\s+Godot\s*;", re.MULTILINE)
    GODOT_CRASH_RE = re.compile(
        r"GodotSharp|NativeFuncs|NativeCalls|DllNotFoundException|EntryPointNotFoundException|"
        r"AccessViolationException|Segmentation fault|SIGSEGV")
    GODOT_TEST_HINT = (
        "This is a Godot C# project, and a test program is a plain .NET console app: "
        "there is no Godot engine and no SceneTree in it. Creating or calling anything "
        "that derives from Godot.GodotObject (Node, Node2D, Resource, PackedScene, ...), "
        "GD.Print, GetNode, AddChild, signals, input, or loading / instantiating scenes "
        "crashes the process (often with no output) or hangs. Do not start the engine or "
        "a SceneTree. Test plain C# logic only: move the game rules (damage, turns, score, "
        "state machine) into classes that do not derive from Godot types, let the Node call "
        "them, and test those classes. Godot value types such as Vector2, Vector3 and Color "
        "are fine."
    )

    def __init__(self, bot, base_dir: str | Path = ".", dotnet: str = "dotnet",
                 docker_config: dict | None = None):
        """
        Inputs: bot (ChatSession); base_dir (str|Path) - root written paths stay inside;
        dotnet (str) - .NET CLI executable; docker_config (dict|None) - when set,
        build and run commands execute inside a container.
        Output: None.
        """
        super().__init__(bot, base_dir)
        self.dotnet = dotnet
        self.docker_config = docker_config.copy() if docker_config else None
        self._sdk_tfm: str | None = None
        self._env: dict | None = None

    # ------------------------------------------------------------------
    # Environment
    # ------------------------------------------------------------------
    @staticmethod
    def _writable_dir(path) -> bool:
        """
        Inputs: path (str|Path|None) - a folder.
        Output: bool - it is set, exists, is a folder and this user may write
        into it and enter it.
        """
        return bool(path) and os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK)

    @staticmethod
    def _private_dirs(name: str) -> list[Path]:
        """
        Inputs: name (str) - sub-folder name ("home", "tmp" or "data").
        Output: list[Path] - candidate private folders, in order of preference:
        /dev/shm/agent-console-dotnet-<uid>/<name> (tmpfs: shared mmap and flock
        always work; only for "tmp"), <system temp>/agent-console-dotnet-<uid>/<name>,
        <XDG_CACHE_HOME or ~/.cache>/agent-console/dotnet/<name>,
        /var/tmp/agent-console-dotnet-<uid>/<name>. Nothing is created here.
        """
        uid = os.getuid() if hasattr(os, "getuid") else "user"
        out: list[Path] = []
        if name == "tmp" and os.path.isdir("/dev/shm"):
            out.append(Path("/dev/shm") / f"agent-console-dotnet-{uid}" / name)
        out.append(Path(tempfile.gettempdir()) / f"agent-console-dotnet-{uid}" / name)
        cache = os.environ.get("XDG_CACHE_HOME")
        if not cache and os.environ.get("HOME"):
            cache = os.path.join(os.environ["HOME"], ".cache")
        if cache:
            out.append(Path(cache) / "agent-console" / "dotnet" / name)
        out.append(Path("/var/tmp") / f"agent-console-dotnet-{uid}" / name)
        return out

    @classmethod
    def _make_private(cls, folder: Path) -> bool:
        """
        Inputs: folder (Path) - a candidate private folder.
        Output: bool - it exists (created with mode 0700 when missing) and this
        user may write into it and enter it.
        """
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            return False
        return cls._writable_dir(folder)

    @classmethod
    def _private_dir(cls, name: str) -> Path | None:
        """
        Inputs: name (str) - sub-folder name ("home" or "tmp").
        Output: Path|None - the first of _private_dirs(name) that can be created
        and written; None when none can.
        """
        return next((f for f in cls._private_dirs(name) if cls._make_private(f)), None)

    @classmethod
    def _mutex_dir_ok(cls, tmp) -> bool:
        """
        Inputs: tmp (str|Path) - a folder to use as TMPDIR.
        Output: bool - .NET can keep named mutexes there: <tmp>/.dotnet, its shm and
        lockfiles folders exist or can be created and are writable, and a probe
        file in each can be mmap-ed MAP_SHARED and locked with flock (what the .NET
        runtime does for a named mutex). The probe files are removed; the folders
        are left for .NET. Always True off POSIX (Windows has real named mutexes).
        """
        if os.name != "posix":
            return True
        import fcntl

        if not cls._writable_dir(tmp):
            return False
        base = Path(tmp) / ".dotnet"
        for folder in (base, base / "shm", base / "lockfiles"):
            try:
                folder.mkdir(exist_ok=True, mode=0o777)
            except OSError:
                return False
            if not cls._writable_dir(folder):
                return False
            probe = folder / f".agent-console-probe-{os.getpid()}"
            try:
                fd = os.open(probe, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
                try:
                    os.ftruncate(fd, mmap.PAGESIZE)
                    mapped = mmap.mmap(fd, mmap.PAGESIZE, mmap.MAP_SHARED,
                                       mmap.PROT_READ | mmap.PROT_WRITE)
                    mapped[0] = 1
                    mapped.close()
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)
            except (OSError, ValueError):
                return False
            finally:
                try:
                    probe.unlink()
                except OSError:
                    pass
        return True

    @classmethod
    def write_nuget_markers(cls, home, rels=None) -> bool:
        """
        Inputs: home (str|Path) - a folder the agent controls (the Docker cache home,
        or a private XDG_DATA_HOME); rels (Iterable[str]|None) - marker paths relative
        to it (default NUGET_MIGRATION_MARKERS, i.e. relative to a HOME).
        Output: bool - every marker exists afterwards. Creates the empty NuGet
        migration marker files, so NuGet skips its first-run migration and never
        creates the NuGet-Migrations mutex. Errors are ignored.
        """
        ok = True
        for rel in (cls.NUGET_MIGRATION_MARKERS if rels is None else rels):
            marker = Path(home) / rel
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch(exist_ok=True)
            except OSError:
                ok = False
        return ok

    def _skip_nuget_mutex(self, env: dict) -> None:
        """
        Inputs: env (dict) - the dotnet environment being built (changed in place).
        Output: None. Makes NuGet's first-run migration never create its mutex: when
        the marker already exists where NuGet looks ($XDG_DATA_HOME, else
        $HOME/.local/share) nothing is changed; otherwise XDG_DATA_HOME is pointed
        at a private folder holding the marker, so the person's real home is never
        written. (NuGet keeps its HTTP cache under XDG_DATA_HOME too, so only this
        agent's runs use that private cache.)
        """
        xdg = env.get("XDG_DATA_HOME")
        if xdg and (Path(xdg) / self.NUGET_XDG_MARKER).is_file():
            return
        home = env.get("HOME")
        if not xdg and home and all((Path(home) / m).is_file()
                                    for m in self.NUGET_MIGRATION_MARKERS):
            return
        data = self._private_dir("data")
        if data is not None and self.write_nuget_markers(data, (self.NUGET_XDG_MARKER,)):
            env["XDG_DATA_HOME"] = str(data)
            print(f"[C#] NuGet's migration marker is in {data}; XDG_DATA_HOME points "
                  "there, so dotnet never needs the NuGet-Migrations mutex.")

    def _dotnet_env(self) -> dict:
        """
        Inputs: none.
        Output: dict - the environment for host `dotnet` runs: os.environ plus
        DOTNET_ENV; DOTNET_CLI_HOME set to a private folder when neither
        DOTNET_CLI_HOME nor HOME is a writable folder; NuGet's migration marker made
        available (_skip_nuget_mutex: a private XDG_DATA_HOME holding it when it is
        not in place yet); TMPDIR set to the first candidate where named mutexes work
        (_mutex_dir_ok): the current TMPDIR (or /tmp) when it passes, else a
        private folder from _private_dirs("tmp"), /dev/shm first. When none
        passes, the environment is left as it is and a warning is printed (the
        check will then fail as an environment problem). Worked out once per agent.
        """
        if self._env is not None:
            return self._env
        env = {**os.environ, **self.DOTNET_ENV}
        if not self._writable_dir(env.get("DOTNET_CLI_HOME") or env.get("HOME")):
            home = self._private_dir("home")
            if home is not None:
                env["DOTNET_CLI_HOME"] = str(home)
        if os.name == "posix":
            self._skip_nuget_mutex(env)
            current = env.get("TMPDIR") or "/tmp"
            if not self._mutex_dir_ok(current):
                chosen = next((f for f in self._private_dirs("tmp")
                               if self._make_private(f) and self._mutex_dir_ok(f)), None)
                if chosen is not None:
                    print(f"[C#] Named mutexes do not work in {current}; using "
                          f"TMPDIR={chosen} for dotnet.")
                    env["TMPDIR"] = str(chosen)
                else:
                    print(f"[C#] Named mutexes work in no temp folder tried ({current}, "
                          "/dev/shm, ~/.cache, /var/tmp); dotnet may fail with "
                          "'NuGet-Migrations'.")
        self._env = env
        return env

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------
    def _find_csproj(self, path: Path, root: Path) -> Path | None:
        """
        Inputs: path (Path) - a .cs file (a .csproj is returned as is); root (Path).
        Output: Path|None - nearest *.csproj in the file's folder or a parent,
        never above root; None if there is none.
        """
        if path.suffix.lower() == ".csproj":
            return path.resolve()

        path = path.resolve()
        if root != path and root not in path.parents:
            projects = sorted(path.parent.glob("*.csproj"))
            return projects[0] if projects else None

        for folder in (path.parent, *path.parent.parents):
            projects = sorted(folder.glob("*.csproj"))
            if projects:
                return projects[0]
            if folder == root:
                break
        return None

    def _project_csproj(self, root: Path) -> Path | None:
        """
        Inputs: root (Path).
        Output: Path|None - the project's shallowest .csproj (never one in the
        test folder), or None.
        """
        csprojs = [f for f in self.project_files(root) if f.suffix.lower() == ".csproj"]
        if not csprojs:
            return None
        return min(csprojs, key=lambda p: (len(p.relative_to(root).parts), str(p)))

    def _find_entry(self, root: Path, target_path: Path | None,
                    tests: dict[str, list[dict]]) -> Path | None:
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - unused.
        Output: Path|None - what to build/run, first match of:
          1. a .csproj in the folder (top level first, then deeper)
          2. target_path, if it is a .cs file
          3. a .cs file that defines Main
        """
        csproj = self._project_csproj(root)
        if csproj is not None:
            return csproj

        if target_path and target_path.exists() and target_path.suffix.lower() == ".cs":
            return target_path

        for f in self.project_files(root):
            if re.search(r"\bMain\s*\(", f.read_text(encoding="utf-8", errors="replace")):
                return f
        return None

    # Timeout reports (PipelineAgent._timeout_report) with .NET's usual causes.
    TIMEOUT_STEPS = {**PipelineAgent.TIMEOUT_STEPS,
                     "test": "building and running a test program"}
    BLOCKING_HINT = ("a GUI (Windows Forms / WPF / MAUI: Application.Run(...) only returns "
                     "when the window closes - and there is no screen here), "
                     "Console.ReadLine() / ReadKey() in a loop (ReadLine returns null when "
                     "input ends - stop then), Thread.Sleep / Task.Delay loops, "
                     ".Result / .Wait() on async code (deadlock),")
    TIMEOUT_HINTS = {**PipelineAgent.TIMEOUT_HINTS, "build": (
        "The build did not finish. Usual causes: NuGet restore is downloading packages "
        "(slow or no network), a package source that does not answer, or a very large "
        "project. A build never waits for input.")}

    def _run(self, cmd: list[str], cwd: Path, timeout: int, root=None, what: str = ""):
        """
        Inputs: cmd (list[str]); cwd (Path); timeout (int, sec); root (Path|None)
        - mounted as /workspace in docker mode; what (str) - "build", "entry" or
        "test", for the timeout report.
        Output: (returncode, stdout, stderr). Missing dotnet gives -1 with an
        explanatory stderr. A timeout gives -1, the stdout printed so far, and as
        stderr the full _timeout_report (step, command, the end of both streams,
        usual causes).
        """
        try:
            if self.docker_config is not None:
                proc = self._run_docker(cmd, cwd=cwd, timeout=timeout, root=root)
            else:
                proc = subprocess.run(
                    cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                    env=self._dotnet_env(),
                )
            return proc.returncode, proc.stdout, proc.stderr
        except FileNotFoundError:
            return -1, "", f"`{self.dotnet}` not found; install the .NET SDK."
        except subprocess.TimeoutExpired as e:
            out, err = self._timeout_output(e)
            return -1, out, self._timeout_report(cmd, cwd, root, what, timeout, out, err)

    def _container_env(self) -> dict:
        """
        Inputs: none.
        Output: dict - environment for docker-SDK mode: DOTNET_ENV and
        CONTAINER_DOTNET_ENV, overridden by docker_config["environment"] (a dict,
        or a list of "KEY=VALUE" strings).
        """
        extra = self.docker_config.get("environment") or {}
        if isinstance(extra, (list, tuple)):
            extra = dict(item.split("=", 1) for item in extra if "=" in item)
        return {**self.DOTNET_ENV, **self.CONTAINER_DOTNET_ENV, **extra}

    def _run_docker(self, cmd, cwd=None, timeout=None, root=None):
        """
        Inputs: cmd (list[str]); cwd (Path|None); timeout (int|None, sec);
        root (Path|None) - host folder mounted at /workspace.
        Output: subprocess.CompletedProcess - exit code, stdout and stderr of
        the container (removed afterwards). After timeout seconds the container is
        killed and subprocess.TimeoutExpired is raised carrying the output it had
        printed. TMPDIR is a tmpfs (CONTAINER_TMPFS),
        where .NET's named mutexes always work. The command runs through a
        `sh -c` wrapper that creates DOTNET_CLI_HOME and TMPDIR (owned by the
        container user) and the NuGet migration markers in DOTNET_CLI_HOME and
        HOME, then execs it. Imports docker lazily.
        """
        import docker

        config = self.docker_config
        client = docker.from_env()

        root = os.path.abspath(root or cwd or ".")
        container_cwd = "/workspace"

        if cwd:
            abs_cwd = os.path.abspath(cwd)
            if abs_cwd == root:
                container_cwd = "/workspace"
            elif abs_cwd.startswith(root + os.sep):
                container_cwd = "/workspace/" + os.path.relpath(abs_cwd, root)

        # Convert host paths under the mounted project root to container paths.
        container_cmd = []
        for arg in cmd:
            if isinstance(arg, str) and os.path.isabs(arg):
                abs_arg = os.path.abspath(arg)
                if abs_arg == root:
                    arg = "/workspace"
                elif abs_arg.startswith(root + os.sep):
                    arg = "/workspace/" + os.path.relpath(abs_arg, root)
            container_cmd.append(arg)
        markers = " ".join(f'"$h/{m}"' for m in self.NUGET_MIGRATION_MARKERS)
        container_cmd = ["sh", "-c",
                         'mkdir -p "${DOTNET_CLI_HOME:-/tmp/dotnet_home}" '
                         '"${TMPDIR:-/tmp}" && '
                         'for h in "${DOTNET_CLI_HOME:-/tmp/dotnet_home}" "$HOME"; do '
                         f'for m in {markers}; do mkdir -p "$(dirname "$m")" 2>/dev/null '
                         '&& touch "$m" 2>/dev/null; done; done; exec "$@"',
                         "sh", *container_cmd]

        container = client.containers.run(
            image=config.get("image", "mcr.microsoft.com/dotnet/sdk:10.0"),
            command=container_cmd,
            working_dir=container_cwd,
            volumes={root: {"bind": "/workspace", "mode": "rw"}},
            detach=True,
            mem_limit=config.get("mem_limit", "4g"),
            nano_cpus=int(config.get("cpus", 2) * 1_000_000_000),
            network_disabled=config.get("network_disabled", False),
            pids_limit=config.get("pids_limit", 256),
            user=config.get("user"),
            environment=self._container_env(),
            tmpfs=dict(self.CONTAINER_TMPFS),
        )

        def logs() -> tuple[str, str]:
            """Inputs: none. Output: (stdout, stderr) of the container so far."""
            return (container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace"),
                    container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace"))

        try:
            try:
                result = container.wait(timeout=timeout)
            except Exception as e:                  # requests ReadTimeout / ConnectionError
                if "timed out" not in str(e).lower() and "timeout" not in type(e).__name__.lower():
                    raise
                try:
                    container.kill()
                except docker.errors.DockerException:
                    pass
                stdout, stderr = logs()
                raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr)
            stdout, stderr = logs()
            return subprocess.CompletedProcess(
                args=cmd, returncode=result["StatusCode"], stdout=stdout, stderr=stderr,
            )
        finally:
            try:
                container.remove(force=True)
            except docker.errors.DockerException:
                pass

    def _format_failure(self, source: Path, root: Path, combined: str) -> str:
        """
        Inputs: source (Path) - the .cs/.csproj that was run; root (Path);
        combined (str) - stdout + stderr of the failed run.
        Output: str - stack trace formatted by CSharpTracebackHandler, with the
        raw output tail added when no frame was found.
        """
        handler = CSharpTracebackHandler(
            executable=str(source), project_root=root, stop_at_imported=True,
            dotnet=self.dotnet,
        )
        report = handler.report(combined)
        if report and "Traceback" in report:
            return report
        return (report + "\n\n" if report else "") + combined[-1500:]

    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path) - the .cs or .csproj to run; root (Path);
        timeout (int, sec, per step).
        Output: (ok, stdout_lines, error_text). ok is False on build failure,
        runtime failure or timeout; error_text is "" on success. A timeout's
        error_text is _timeout_report: the step, its command, the end of what it
        printed and the usual causes.
        """
        csproj = self._find_csproj(entry, root)

        if csproj is not None:
            rc, out, err = self._run(
                [self.dotnet, "build", str(csproj), "--nologo", "-v", "q"],
                csproj.parent, timeout, root=root, what="build",
            )
            if rc == -1:
                return False, [], err
            if rc != 0:
                return False, [], (out + "\n" + err).strip()

            cmd = [self.dotnet, "run", "--project", str(csproj), "--no-build"]
            cwd = csproj.parent
        else:
            cmd = [self.dotnet, "run", entry.name]
            cwd = entry.parent

        rc, out, err = self._run(cmd, cwd, timeout, root=root, what="entry")
        actual = [l.strip() for l in out.splitlines() if l.strip()]

        if rc == 0:
            return True, actual, ""
        if rc == -1:                    # missing SDK, or the timeout report (has the output)
            return False, actual, err

        combined = (out + "\n" + err).strip()

        # A file-based build error
        if csproj is None and "error CS" in combined:
            return False, actual, combined
        return False, actual, self._format_failure(entry, root, combined)

    # ------------------------------------------------------------------
    # Test programs
    # ------------------------------------------------------------------
    def _has_entry_point(self, path: Path) -> bool:
        """
        Inputs: path (Path) - a .cs file.
        Output: bool - it defines a Main method or has top-level statements
        (its first line that is not a using directive, preprocessor line or
        #: directive does not start a declaration). Such files are left out
        of a test project, which has its own entry point.
        """
        text = self.COMMENT_RE.sub("", path.read_text(encoding="utf-8", errors="replace"))
        if self.MAIN_RE.search(text):
            return True
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or self.USING_DIRECTIVE_RE.match(s):
                continue
            return not self.DECLARATION_START_RE.match(s)
        return False

    def _target_framework(self, csproj: Path | None) -> str:
        """
        Inputs: csproj (Path|None) - the project's .csproj.
        Output: str - its (first) TargetFramework; without one, the SDK's own
        net<major>.0 (docker: docker_config["tfm"] or net10.0), else DEFAULT_TFM.
        """
        if csproj is not None:
            m = self.TFM_RE.search(csproj.read_text(encoding="utf-8", errors="replace"))
            if m:
                return m.group(1).strip()
        if self.docker_config is not None:
            return self.docker_config.get("tfm", "net10.0")
        if self._sdk_tfm is None:
            self._sdk_tfm = self.DEFAULT_TFM
            try:
                out = subprocess.run([self.dotnet, "--version"], capture_output=True,
                                     text=True, timeout=30,
                                     env=self._dotnet_env()).stdout.strip()
                major = out.split(".", 1)[0]
                if major.isdigit():
                    self._sdk_tfm = f"net{major}.0"
            except (OSError, subprocess.TimeoutExpired):
                pass
        return self._sdk_tfm

    def _write_test(self, item: dict, root: Path, index: int) -> Path:
        """
        Inputs: item (dict) - a test item {"path", "body"}; root (Path);
        index (int).
        Output: Path - <root>/.autotest/test_<index>/AutoTest.csproj, next to a
        Program.cs holding the test program. The project references the
        project's .csproj, or compiles its .cs files without an entry point.
        """
        folder = self._test_dir(root) / f"test_{index}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "Program.cs").write_text(item["body"], encoding="utf-8")

        def rel(p: Path) -> str:
            """Inputs: p (Path). Output: str - posix path of p relative to the test folder."""
            return Path(os.path.relpath(p, folder)).as_posix()

        csproj = self._project_csproj(root)
        if csproj is not None:
            items = f'    <ProjectReference Include="{escape(rel(csproj))}" />\n'
        else:
            items = "".join(
                f'    <Compile Include="{escape(rel(f))}" />\n'
                for f in self.project_files(root)
                if f.suffix.lower() == ".cs" and not self._has_entry_point(f)
            )

        path = folder / "AutoTest.csproj"
        path.write_text(self.TEST_CSPROJ.format(tfm=self._target_framework(csproj),
                                                items=items), encoding="utf-8")
        entry = folder / self.ENTRY_FILE          # a test with no Main: reflection entry
        if self._has_entry_point(folder / "Program.cs"):
            entry.unlink(missing_ok=True)         # left over from an earlier round
        else:
            entry.write_text(self.ENTRY_CS, encoding="utf-8")
        return path

    def _execute_test(self, test_path: Path, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: test_path (Path) - the AutoTest.csproj from _write_test();
        root (Path); timeout (int, sec).
        Output: (passed, output). `dotnet run --project` builds and runs it;
        passed on exit code 0. output is the build errors, or the test's
        output plus the formatted stack trace.
        """
        rc, out, err = self._run(
            [self.dotnet, "run", "--project", str(test_path)],
            test_path.parent, timeout, root=root, what="test",
        )
        if rc == 0:
            return True, ""
        if rc == -1:                    # missing SDK, or the timeout report (has the output)
            return False, err

        combined = (out + "\n" + err).strip()
        if "error CS" in combined or "error MSB" in combined:
            return False, combined[-self.TEST_OUTPUT_CHARS:]
        godot = self._is_godot_project(root)
        silent = not combined or ((rc < 0 or rc >= 128)
                                  and "Unhandled exception" not in combined)
        if silent or (godot and self.GODOT_CRASH_RE.search(combined)):
            return False, self._crash_report(rc, combined, godot)
        return False, self._format_failure(test_path.parent / "Program.cs", root, combined)

    def _is_godot_project(self, root: Path) -> bool:
        """
        Inputs: root (Path) - the project folder.
        Output: bool - it is a Godot C# project: a .csproj names Godot.NET.Sdk or
        GodotSharp, or a .cs file has `using Godot;`.
        """
        for f in self.project_files(root):
            try:
                if self.GODOT_RE.search(f.read_text(encoding="utf-8", errors="replace")):
                    return True
            except OSError:
                continue
        return False

    def _crash_report(self, rc: int, combined: str, godot: bool) -> str:
        """
        Inputs: rc (int) - the test's exit code; combined (str) - its stdout + stderr
        (may be empty); godot (bool) - the project is a Godot C# project.
        Output: str - what the LLM is told when the test program died with no managed
        stack trace: the exit code (negative or >= 128 = killed by a signal, i.e. a
        native crash), what it printed (or "nothing") and, for a Godot project,
        GODOT_TEST_HINT.
        """
        signal = rc < 0 or rc >= 128
        text = (f"The test program {'was killed by a signal (a native crash)' if signal else 'failed'}"
                f" with exit code {rc} and "
                + ("printed nothing." if not combined
                   else "printed:\n" + combined[-self.TEST_OUTPUT_CHARS:]))
        if not combined and not signal:
            text += (" A failing test must print what it expected and what it got to "
                     "stderr before it exits with a non-zero code.")
        return text + ("\n\n" + self.GODOT_TEST_HINT if godot else "")

    # ------------------------------------------------------------------
    # The pipeline
    # ------------------------------------------------------------------
    async def run(
        self,
        task: str,
        target_filename: str | Path | None = None,
        folder_name: str | Path | None = None,
        max_rounds: int = 3,
        extra_prompt: str | None = None,
        include_source: bool = True,
        include_cascade: bool = True,
        timeout: int = 120,
        del_chat_after_finish: bool = False,
        resume_url: str | None = None,
    ) -> bool:
        """
        Inputs: task (str); target_filename (str|Path|None) - file whose source
        goes in every prompt (relative to folder_name, or a full path);
        folder_name (str|Path|None) - project folder, created if missing
        (default: the target file's folder); max_rounds (int) - cap on
        consecutive extra-file requests; other inputs as in PipelineAgent._run_check_loop.
        Output: bool - True when the project builds, runs cleanly and every
        test program passes.
        """
        root, rel_file = self.split_target(target_filename, folder_name)
        self.base_dir = root
        root.mkdir(parents=True, exist_ok=True)
        target_path = self._resolve(rel_file, root) if rel_file else None

        return await self._run_check_loop(
            task=task, root=root, target_path=target_path,
            max_extra_rounds=max_rounds, extra_prompt=extra_prompt,
            include_source=include_source, include_cascade=include_cascade,
            timeout=timeout, del_chat_after_finish=del_chat_after_finish,
            resume_url=resume_url,
        )
