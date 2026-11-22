"""
safe_run.py - run the programs an LLM wrote without letting them hurt the machine.

guarded_run() is a drop-in for subprocess.run() used for every build, program and
test run of the agents (PipelineAgent installs it into each agent module, see
guard_module). Compared with subprocess.run(capture_output=True) it

  * gives the program EMPTY input (stdin = /dev/null) unless input= is passed, so a
    run never reads the GUI's own input and behaves the same however the GUI was
    started (a program that reads input sees "end of input" at once);
  * writes stdout / stderr to temporary files instead of memory and stops the
    program once together they pass max_output bytes (an endless print loop no
    longer fills RAM); the note OUTPUT_NOTE is added to stderr;
  * on Linux, stops the program once its processes together use more than
    max_memory_mb of memory (RSS, read from /proc); the note MEMORY_NOTE is added;
  * starts the program in its own process group / session and, on a timeout or a
    limit, kills the WHOLE group, so a child it started (`dotnet run` -> the app)
    never keeps running after it.

Docker: while a runner is installed with using_runner() (PipelineAgent does it for a
check with "Run in Docker", see local/docker_env.DockerRunner), every guarded run is
turned into a `docker run --rm` of the same command in the project's image. The output
cap works as before; the memory cap becomes the container's own limit (the host only
sees the docker client), and a timeout or a limit also kills the container.

A program that finishes by itself but printed more than max_output keeps its
returncode; its output is cut and CUT_NOTE is added to stderr.
A stopped program gets returncode STOPPED_RC (-9, "killed"); a timeout raises
subprocess.TimeoutExpired exactly as subprocess.run does. A call that does not
capture output (no capture_output / stdout=PIPE) runs through subprocess.run with
empty input and its own session, without the caps.
"""
import contextlib
import locale
import os
import signal
import subprocess
import sys
import tempfile
import time
import types

DEFAULT_MAX_OUTPUT = 2_000_000     # bytes of stdout + stderr kept at most
DEFAULT_MAX_MEMORY_MB = 4096       # RSS of the whole process group (Linux); 0 = off
POLL_SEC = 0.05                    # how often a running program is checked
MEMORY_POLL_SEC = 0.5              # how often its memory is measured
STOPPED_RC = -9                    # returncode of a program stopped by a limit

OUTPUT_NOTE = ("\n[runner] Stopped: the program printed more than {limit} of output. "
               "This is usually an endless loop - often a menu or prompt loop that does "
               "not stop when input ends (the check runs programs with NO input, so "
               "reading input gives end-of-input at once).")
CUT_NOTE = "\n[runner] The output was longer than {limit}; only its first {limit} are kept."
MEMORY_NOTE = ("\n[runner] Stopped: the program used more than {limit} MB of memory "
               "(an endless loop that keeps allocating, or data that grows without end).")

# The Docker runner every guarded run goes through (None = run on this machine).
_RUNNER = None


@contextlib.contextmanager
def using_runner(runner):
    """
    Inputs: runner (DockerRunner | None) - runs commands in a container (None = no
    change: commands run on this machine).
    Output: context manager. While it is open, every guarded_run() call runs its command
    through runner; the runner that was installed before comes back afterwards.
    """
    global _RUNNER
    previous = _RUNNER
    if runner is not None:
        _RUNNER = runner
    try:
        yield runner
    finally:
        _RUNNER = previous


def current_runner():
    """Inputs: none. Output: DockerRunner | None - the runner guarded runs use now."""
    return _RUNNER


def _size_text(n: int) -> str:
    """Inputs: n (int) - bytes. Output: str - e.g. "2 MB", "512 KB"."""
    return f"{n / 1_000_000:g} MB" if n >= 1_000_000 else f"{n / 1000:g} KB"


def _kill_tree(proc: subprocess.Popen) -> None:
    """
    Inputs: proc (Popen) - a process started by guarded_run (own session / group).
    Output: None. Kills it and every process of its group (POSIX: SIGKILL to the
    process group; Windows: taskkill /T /F). Never raises.
    """
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10)
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def session_rss_mb(sid: int) -> float:
    """
    Inputs: sid (int) - a session id (the pid of a process started with
    start_new_session=True).
    Output: float - resident memory in MB of every process in that session, read
    from /proc (0.0 where /proc is not available, i.e. not Linux).
    """
    if not os.path.isdir("/proc"):
        return 0.0
    page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    total = 0
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                stat = f.read().decode("ascii", "replace")
            fields = stat.rsplit(")", 1)[1].split()
            # fields[0] = state (field 3); session = field 6, rss = field 24
            if int(fields[3]) == sid:
                total += int(fields[21]) * page
        except (OSError, ValueError, IndexError):
            continue
    return total / 1_000_000


def _decode(data: bytes, encoding: str | None, errors: str | None) -> str:
    """
    Inputs: data (bytes); encoding (str|None) - None = the locale's; errors (str|None)
    - None = "replace".
    Output: str - decoded with universal newlines (\\r\\n and \\r become \\n), as
    subprocess.run(text=True) gives it.
    """
    text = data.decode(encoding or locale.getpreferredencoding(False), errors or "replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def guarded_run(args, *, input=None, capture_output=False, timeout=None, check=False,
                max_output: int = DEFAULT_MAX_OUTPUT,
                max_memory_mb: int = DEFAULT_MAX_MEMORY_MB, **kwargs):
    """
    Inputs: args, input, capture_output, timeout, check and **kwargs (cwd, env, text,
    universal_newlines, encoding, errors, stdin, stdout, stderr, shell, ...) - as
    subprocess.run; max_output (int) - bytes of stdout + stderr allowed (0 = no cap);
    max_memory_mb (int) - memory allowed for the program's processes, Linux only
    (0 = no cap); with a Docker runner installed (using_runner) it is the container's
    memory limit instead.
    Output: subprocess.CompletedProcess - returncode, stdout, stderr (str with
    text / encoding / errors, else bytes). A program stopped by a limit gets
    returncode STOPPED_RC and OUTPUT_NOTE / MEMORY_NOTE at the end of stderr.
    Raises subprocess.TimeoutExpired after timeout seconds (the whole process group
    - and the container - is killed first, the output so far attached) and
    CalledProcessError with check on a non-zero exit, like subprocess.run; in Docker,
    FileNotFoundError when the program is not in the image. stdin is /dev/null unless
    input= or stdin= is given. Output that is not captured (no capture_output and
    stdout is not PIPE) is passed through unchanged, without the caps.
    """
    stdout_arg, stderr_arg = kwargs.pop("stdout", None), kwargs.pop("stderr", None)
    capture_out = capture_output or stdout_arg == subprocess.PIPE
    capture_err = capture_output or stderr_arg == subprocess.PIPE
    text = bool(kwargs.pop("text", False) or kwargs.pop("universal_newlines", False))
    encoding, errors = kwargs.pop("encoding", None), kwargs.pop("errors", None)
    text = text or encoding is not None or errors is not None
    stdin_arg = kwargs.pop("stdin", None)

    runner, container, container_mb = _RUNNER, None, 0
    if runner is not None:                        # run the same command in a container
        container_mb = max_memory_mb
        args, container = runner.command(
            args, cwd=kwargs.pop("cwd", None), env=kwargs.pop("env", None),
            shell=bool(kwargs.pop("shell", False)), max_memory_mb=container_mb,
            interactive=input is not None or stdin_arg is not None)
        max_memory_mb = 0                         # the host only sees the docker client

    if os.name == "posix":
        kwargs.setdefault("start_new_session", True)
    else:
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))

    if not (capture_out or capture_err):          # nothing to hold in memory
        try:
            done = subprocess.run(
                args, input=input, timeout=timeout, check=check,
                stdin=stdin_arg if stdin_arg is not None or input is not None
                else subprocess.DEVNULL,
                stdout=stdout_arg, stderr=stderr_arg, text=text, encoding=encoding,
                errors=errors, **kwargs)
        except subprocess.TimeoutExpired:
            if container:
                runner.kill(container)
            raise
        if container:
            runner.explain(done.returncode, done.stderr, container_mb)
        return done

    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f, \
            tempfile.TemporaryFile() as in_f:
        if input is not None:
            in_f.write(input.encode(encoding or locale.getpreferredencoding(False))
                       if isinstance(input, str) else input)
            in_f.seek(0)
            stdin = in_f
        else:
            stdin = stdin_arg if stdin_arg is not None else subprocess.DEVNULL

        proc = subprocess.Popen(
            args, stdin=stdin,
            stdout=out_f if capture_out else stdout_arg,
            stderr=(err_f if capture_err
                    else subprocess.STDOUT if stderr_arg == subprocess.STDOUT
                    else stderr_arg),
            **kwargs)

        start = time.monotonic()
        next_mem = start
        note = ""
        timed_out = False
        while proc.poll() is None:
            now = time.monotonic()
            if timeout is not None and now - start > timeout:
                timed_out = True
                break
            if max_output:
                size = os.fstat(out_f.fileno()).st_size + os.fstat(err_f.fileno()).st_size
                if size > max_output:
                    note = OUTPUT_NOTE.format(limit=_size_text(max_output))
                    break
            if max_memory_mb and os.name == "posix" and now >= next_mem:
                next_mem = now + MEMORY_POLL_SEC
                if session_rss_mb(proc.pid) > max_memory_mb:
                    note = MEMORY_NOTE.format(limit=max_memory_mb)
                    break
            time.sleep(POLL_SEC)

        if timed_out or note:
            if container:
                runner.kill(container)            # killing the client leaves it running
            _kill_tree(proc)
        returncode = STOPPED_RC if note else proc.returncode
        if not note and max_output and not timed_out:
            size = os.fstat(out_f.fileno()).st_size + os.fstat(err_f.fileno()).st_size
            if size > max_output:       # finished before the check saw it pass the cap
                note = CUT_NOTE.format(limit=_size_text(max_output))

        def read(f) -> bytes:
            """Inputs: f (file) - a temp output file. Output: bytes - at most max_output of it."""
            f.seek(0)
            return f.read(max_output) if max_output else f.read()

        out = read(out_f) if capture_out else None
        err = read(err_f) if capture_err else None

    if text:
        out = _decode(out, encoding, errors) if out is not None else None
        err = _decode(err, encoding, errors) if err is not None else None
        if note:
            err = (err or "") + note
    elif note:
        err = (err or b"") + note.encode("utf-8")

    if timed_out:
        raise subprocess.TimeoutExpired(args, timeout, output=out, stderr=err)
    if container and not note:
        err = runner.explain(returncode, err, container_mb)
    result = subprocess.CompletedProcess(args, returncode, out, err)
    if check and returncode:
        raise subprocess.CalledProcessError(returncode, args, output=out, stderr=err)
    return result


def guarded_subprocess(max_output: int = DEFAULT_MAX_OUTPUT,
                       max_memory_mb: int = DEFAULT_MAX_MEMORY_MB) -> types.ModuleType:
    """
    Inputs: max_output (int) - bytes of output allowed per run; max_memory_mb (int) -
    memory allowed per run (Linux; 0 = off).
    Output: module - a stand-in for the subprocess module: run() is guarded_run with
    these limits, everything else (Popen, PIPE, DEVNULL, TimeoutExpired,
    CompletedProcess, ...) is the real subprocess module's.
    """
    shim = types.ModuleType("subprocess", "subprocess with guarded run() (local.safe_run)")
    shim.__dict__.update({k: v for k, v in vars(subprocess).items() if not k.startswith("__")})

    def run(*args, **kwargs):
        """Inputs/Output: as guarded_run, with this stand-in's limits as defaults."""
        kwargs.setdefault("max_output", max_output)
        kwargs.setdefault("max_memory_mb", max_memory_mb)
        return guarded_run(*args, **kwargs)

    shim.run = run
    shim.__guarded__ = True
    return shim


def guard_module(module, max_output: int = DEFAULT_MAX_OUTPUT,
                 max_memory_mb: int = DEFAULT_MAX_MEMORY_MB) -> bool:
    """
    Inputs: module (module|None) - a module that did `import subprocess` (an agent);
    max_output, max_memory_mb (int) - the limits for its runs.
    Output: bool - True when its `subprocess` name now refers to a guarded stand-in
    (guarded_subprocess), so every subprocess.run() call in it is guarded; False when
    the module has no `subprocess` name (nothing to guard). Other modules are not
    touched.
    """
    current = getattr(module, "subprocess", None) if module is not None else None
    if current is not subprocess and not getattr(current, "__guarded__", False):
        return False
    module.subprocess = guarded_subprocess(max_output, max_memory_mb)
    return True


if __name__ == "__main__":          # python -m local.safe_run <command ...>: try a command
    res = guarded_run(sys.argv[1:], capture_output=True, text=True, timeout=30)
    print(f"returncode {res.returncode}; stdout {len(res.stdout)} chars; "
          f"stderr tail: {res.stderr[-300:]!r}")
