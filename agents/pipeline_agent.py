import asyncio
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

from agents.test_ledger import TestLedger
from local import docker_env, safe_run
from local.ignore_rules import IgnoreRules
from local.reply_protocol import ReplyProtocol
from llm.protocols.protocol_mixin import (APPLY_FIX_PROMPT, CHECKLIST_REMINDER, CODE_HEADER_RE,
                                          EMPTY_FOLDER_NOTE, EMPTY_FOLDER_STRUCTURE,
                                          NO_CHANGES_PROMPT, UNCHANGED_PROMPT,
                                          reminder_prompt)
from llm.protocols.resume_protocol import (OFFLINE_ACK_RE, RESUME_CONTINUE_PROMPT,
                                           pending_note, resume_prompt)


class PipelineAgent(ReplyProtocol):
    """
    Shared skeleton of every agent (Python, C++, Java, C#, JavaScript, Lean, LaTeX).

    Subclasses set:
      AGENT_PROMPT   - protocol prompt installed on a fresh session
      PROJECT_EXTS   - file extensions that count as project source
      OUTLINE_EXTS   - extensions whose declarations are outlined in the prompt
      SKIP_DIRS      - default Ignore list: names never listed or scanned
                       (bot.context_exclude replaces it for a run, see ignore_rules)
      TEST_SUFFIX    - extension of a test program ("" = that of the file under test)
    and implement (code agents) _find_entry(), _execute() and _execute_test(),
    or override _check_project(). The common flow is _run_check_loop():

        prompt -> apply reply -> (resend parts that were not applied)
               -> check -> next prompt

    Applying: a part that cannot be applied (declaration not found, missing
    file, or an edit that would break the file's syntax) is reported back to
    the LLM right away, up to APPLY_RETRIES times, before anything is run.

    docker/: the project's reserved environment folder (local/docker_env.py). A
    reply part that writes a file there that is not allowed for this agent's
    language, or not as a whole file, is refused like any part that cannot be
    applied (docker_env.docker_path_problem).

    Running: every subprocess.run() call in an agent's module (builds, the entry
    point, test programs, the project's test suite) goes through
    local/safe_run.guarded_run, installed by __init_subclass__: the program gets
    empty input, its output is kept in temp files and capped at
    RUN_MAX_OUTPUT_BYTES, its memory is capped at RUN_MAX_MEMORY_MB (Linux), and a
    timeout or a limit kills its whole process group. A stopped run is a failed
    check whose error says why, so the LLM can fix the loop.

    Run in Docker (bot.run_in_docker): before every check the image of the
    agent's language is built from docker/ (docker_env.ensure_image, only when the
    files changed) and the check runs with a DockerRunner installed, so each of
    those runs is a `docker run` in that image. An unusable docker/ file or a
    failed build is a failed check (an entry failure) whose text names the file to
    fix; Docker itself missing stops the run (docker_env.DockerUnavailable). The
    web agent runs its browser in the Playwright image instead.

    Tests: the LLM sends each test as its own `### Test case:{file}` window
    holding a test program. Tests are kept in a TestLedger: new ones are
    added (never silently replaced), a test is frozen once it has passed, and
    removing one needs a reason. Acceptance tests from the user
    (bot.acceptance_tests = [paths]) are run too and can never change. Each
    program is written to <root>/.autotest/, run with _execute_test() (exit
    code 0 = pass) and the folder is deleted, so tests never enter the project.
    A project's own test suite is run too (_run_project_suite; Python: pytest)
    unless bot.run_project_tests is False.

    Attempts: every round goes on from the folder as the last reply left it,
    even when the checks got worse; nothing is ever rolled back (every version
    of every changed file is in the session's file history).

    Done: the run succeeds only when the check passes AND every item of the
    LLM's task checklist (`### This is current task_checklist.json`, kept by
    the bot and written to log/<time>/meta.json as "checklist" and
    "checklist_history") is done; a `### task finished` signal
    is checked like any other reply. It stops at bot.max_retries follow-up
    rounds.

    Meta: while a run is going, its state is written to log/<time>/meta.json
    with "status": "running" (bot.record_run_progress) at the start, before
    and after every check and before every LLM round; the final result
    (bot.record_run_result) replaces the status and keeps those fields.

    Talks to the LLM only through `bot` (send_prompt, initialize,
    resolve_file_requests, wait_for_external_action, update_overlay,
    delete_current_chat, record_run_progress, record_run_result).
    """

    HEADER_RE = CODE_HEADER_RE
    AGENT_PROMPT = ""
    PROJECT_EXTS: tuple = ()
    OUTLINE_EXTS: tuple = ()
    TEST_DIR = ".autotest"
    TEST_SUFFIX = ""
    TEST_OUTPUT_CHARS = 3000
    FORMAT_RETRIES = 3         # short protocol reminders for a reply that cannot be resolved
    APPLY_RETRIES = 2          # resend requests for parts that could not be applied
    EMPTY_RETRIES = 2          # ask again when a reply changed nothing (e.g. only the checklist)
    CHECKLIST_MARK = "task_checklist.json"   # prompts asking for the checklist contain this
    SKIP_DIRS = {".git", ".idea", ".vscode", "__pycache__", "node_modules", TEST_DIR}

    # Limits of every program / build / test run of an agent (local/safe_run.py):
    # stdout + stderr kept at most (bytes; the program is stopped past it) and the
    # memory its processes may use together (MB, Linux; 0 = no limit). Set them on a
    # subclass, or per agent class name in RUN_LIMIT_OVERRIDES: Lean builds
    # (lake build, Mathlib) legitimately print and use far more.
    RUN_MAX_OUTPUT_BYTES = safe_run.DEFAULT_MAX_OUTPUT
    RUN_MAX_MEMORY_MB = safe_run.DEFAULT_MAX_MEMORY_MB
    RUN_LIMIT_OVERRIDES: dict[str, dict] = {
        "LeanAgent": {"max_output": 20_000_000, "max_memory_mb": 0},
    }

    # Output of a check that failed because the language's toolchain itself could not
    # start (no project code ran), e.g. the .NET CLI's NuGet-Migrations mutex: set per
    # agent (compiled regexes). Such a check stops the run with ENV_FAILURE_NOTE - the
    # LLM cannot fix it (it can only ask for an external action).
    ENV_FAILURE_PATTERNS: tuple = ()
    ENV_FAILURE_NOTE = (
        "Environment problem: the {name} toolchain crashed before any project code ran, "
        "so the check could not be done (this is not an error in the code, and the LLM "
        "is not asked to fix it). Fix the machine's setup and run again.{finished}\n\n"
        "Check output:\n{error}"
    )

    FILE_NOTE = ""     # nothing is added to an answer: only what was asked for
    NO_ENTRY_MESSAGE = ("No script to run was found in the target folder: add an "
                        "entry point that runs the code, or a ### Test case window if "
                        "you have finished modifying my code; otherwise keep sending "
                        "your modifications.")

    def __init_subclass__(cls, **kwargs):
        """
        Inputs: cls - an agent class being defined; kwargs - passed on.
        Output: None. Replaces the `subprocess` name of the module that defines cls
        with a guarded stand-in (safe_run.guard_module), so every subprocess.run()
        that agent makes - builds, the entry point, tests, the project suite - runs
        with empty input, a capped output (RUN_MAX_OUTPUT_BYTES) and a capped memory
        (RUN_MAX_MEMORY_MB), and is killed with its whole process group on a timeout
        or a limit. RUN_LIMIT_OVERRIDES[cls.__name__] wins over both. A module
        without `import subprocess` is left alone.
        """
        super().__init_subclass__(**kwargs)
        limits = {"max_output": cls.RUN_MAX_OUTPUT_BYTES,
                  "max_memory_mb": cls.RUN_MAX_MEMORY_MB}
        limits.update(cls.RUN_LIMIT_OVERRIDES.get(cls.__name__, {}))
        safe_run.guard_module(sys.modules.get(cls.__module__), **limits)

    def __init__(self, bot, base_dir: str | Path = "."):
        """
        Inputs: bot (ChatSession) - language-model interface and shared settings;
        base_dir (str|Path) - root that written paths must stay inside.
        Output: None.
        """
        self.bot = bot
        self.base_dir = base_dir
        self.stop_reason = ""      # why the last _ask/_ask_apply returned "stop"
        self.stop_final = False    # that "stop" was the user's own (skip): the run ends
        self.tests_updated = 0     # tests added/rewritten by the last _ask_apply
        self.apply_errors: list[tuple[str, str]] = []        # (file, reason) not applied
        self.unchanged_paths: list[str] = []                 # files the last reply resent verbatim
        self.pending_apply_notes: list[tuple[str, str]] = []  # still not applied after retries
        self.checklist = None      # the run's TaskChecklist (bot.new_checklist(), llm_session.py)
        self.checklist_note = ""   # reminder sent with the next prompt
        self.last_check: dict | None = None
        self.last_test_results: list[dict] = []
        self._round = 0
        # The user's Test files of this agent's language, as existing paths: MultiAgent
        # sets them before every check (see _entries); [] = none listed.
        self.test_files: list[Path] = []
        # The project folder of this agent's own run (None for MultiAgent's
        # sub-agents, whose base_dir is that folder).
        self.run_root: Path | None = None
        # A resumed chat's requests left unanswered (_first_prompt), answered with the
        # first prompt by _ask: (request, whole files, needs_ack) or None.
        self._resume_pending: tuple | None = None
        # While a resumed chat's unapplied last reply is applied again
        # (_replay_last_reply): the project folder, so parse_code_reply leaves out the
        # parts already in place (_unapplied_items); None otherwise.
        self._replay_root: Path | None = None
        self._replay_done = 0                  # parts left out that way

    # Settings live on the bot so changing them there takes effect here.
    @property
    def log_dir(self) -> str:
        """Inputs: none. Output: str - the bot's diff/metadata directory."""
        return self.bot.log_dir

    @property
    def chat_title(self):
        """Inputs: none. Output: str|None - the bot's chat title."""
        return self.bot.chat_title

    @property
    def script_helper(self):
        """Inputs: none. Output: ScriptRegistry - the bot's script helper."""
        return self.bot.script_helper

    @property
    def pipeline_name(self) -> str:
        """
        Inputs: none.
        Output: str - name written to meta.json's "pipeline" field, from the
        class name ("PythonAgent" -> "python", "CSharpAgent" -> "csharp").
        """
        name = self.__class__.__name__
        if name.endswith("Agent"):
            name = name[:-len("Agent")]
        return name.lower() or "pipeline"

    @property
    def docker_kind(self) -> str | None:
        """
        Inputs: none.
        Output: str|None - this agent's language for the docker/ folder and its image
        ("python", "javascript", "cpp", "csharp", "java", "go", "lean", "web"); None
        for agents that never run anything (LaTeX, Markdown, text).
        """
        return docker_env.kind_for_agent(self.__class__.__name__)

    @property
    def docker_on(self) -> bool:
        """
        Inputs: none.
        Output: bool - the run uses Docker (bot.run_in_docker, the GUI's "Run in
        Docker" box). Read on every call, so a change on the bot takes effect at once.
        """
        return bool(getattr(self.bot, "run_in_docker", False))

    @property
    def requires_checklist(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the protocol prompt in use asks for the task
        checklist (so success also needs every item done). Agents whose
        prompt does not mention it (Lean, LaTeX) keep the old rule.
        """
        prompt = getattr(self.bot, "agent_skill", None) or self.AGENT_PROMPT or ""
        return self.CHECKLIST_MARK in prompt

    @property
    def ignore_rules(self) -> IgnoreRules:
        """
        Inputs: none.
        Output: IgnoreRules - what this run never lists, scans or checkpoints:
        bot.context_exclude (the GUI's Ignore list, set by
        bot.run(exclude=...)) when it is not None, else SKIP_DIRS. The test
        folder TEST_DIR and the run logs inside the project (_log_entries) are
        always in it. bot.context_include (the GUI's Include list, set by
        bot.run(include=...)) narrows what is listed and scanned (file tree,
        project files). Read again on every call, so a change on the bot takes
        effect at once.
        """
        custom = getattr(self.bot, "context_exclude", None)
        entries = self.SKIP_DIRS if custom is None else custom
        return IgnoreRules([*entries, self.TEST_DIR, *self._log_entries()],
                           include=getattr(self.bot, "context_include", None) or ())

    def _log_entries(self) -> list[str]:
        """
        Inputs: none.
        Output: list[str] - Ignore entries ("/<path>", relative to the project
        folder) for run logs lying inside it: this console's log folder
        (bot.log_root), and a top-level log/ holding run folders - chat title folders
        log/<title>/ (meta.json + history.jsonl, or <YYYYMMDD_HHMMSS>.../
        session_meta.json in them) or older ones (log/<YYYYMMDD_HHMMSS>.../meta.json or
        file_history/). Those hold copies of project files, which must never be
        listed, scanned or tested. [] when there are none; any other log folder is
        left alone.
        """
        root = Path(self.run_root or self.base_dir).resolve()
        found = []
        log_root = getattr(self.bot, "log_root", None)
        if log_root:
            try:
                rel = Path(log_root).resolve().relative_to(root).as_posix()
            except ValueError:
                rel = "."
            if rel != ".":
                found.append("/" + rel)
        def is_run(folder: Path) -> bool:
            """Inputs: folder (Path). Output: bool - it is a session's log folder."""
            return bool(re.match(r"\d{8}_\d{6}", folder.name)) and (
                (folder / "meta.json").is_file() or (folder / "session_meta.json").is_file()
                or (folder / "file_history").is_dir())

        def is_title(folder: Path) -> bool:
            """Inputs: folder (Path). Output: bool - it is a chat title's log folder."""
            if (folder / "meta.json").is_file() and (folder / "history.jsonl").is_file():
                return True
            return folder.is_dir() and any(sub.is_dir() and is_run(sub)
                                           for sub in folder.iterdir())

        try:
            if any(is_run(run) or is_title(run) for run in (root / "log").iterdir()):
                found.append("/log")
        except OSError:
            pass
        return list(dict.fromkeys(found))

    def _ignored_paths(self, root: Path) -> list[str]:
        """
        Inputs: root (Path) - resolved working folder.
        Output: list[str] - the existing folders and .py files under root that the
        Ignore list (ignore_rules) matches, relative to root, for tools that do
        their own file discovery (pytest). Ignored folders are not entered.
        """
        rules = self.ignore_rules
        out = []
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = Path(dirpath).relative_to(root)
            keep = []
            for name in sorted(dirnames):
                if not rules.match_rel(rel_dir / name):
                    keep.append(name)
                elif name != "__pycache__":
                    out.append((rel_dir / name).as_posix())
            dirnames[:] = keep
            out += [(rel_dir / name).as_posix() for name in sorted(filenames)
                    if name.endswith(".py") and rules.match_rel(rel_dir / name)]
        return out

    def _session_dir(self) -> Path:
        """
        Inputs: none.
        Output: Path - the session's log folder, log/<chat title>/<time>_<task>/ (where
        session_meta.json lives).
        """
        return Path(getattr(self.bot, "session_dir", None) or self.bot.log_dir)

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------
    @staticmethod
    def _resolve(rel: str, root: Path) -> Path:
        """
        Inputs: rel (str) - path as written by the LLM, relative to root;
        root (Path) - resolved working folder.
        Output: Path - absolute path inside root. Raises ValueError if it escapes root.
        """
        rel = rel.strip()
        if rel.startswith("./"):
            rel = rel[2:]
        # The folder tree in the prompt starts with the project folder's own name, and
        # some LLMs (ChatGPT above all) copy it into their paths: "zzz/main.py" for the
        # folder .../zzz, which would create .../zzz/zzz/main.py. That first part is
        # dropped, unless the project really has a folder of that name.
        first, sep, rest = rel.replace("\\", "/").partition("/")
        if sep and rest and root.name and first == root.name and not (root / first).is_dir():
            rel = rest
        path = (root / rel).resolve()
        if path != root and root not in path.parents:
            raise ValueError(f"path '{rel}' escapes the target folder")
        return path

    @staticmethod
    def _rel(path: Path, root: Path) -> str:
        """
        Inputs: path (Path); root (Path) - resolved working folder.
        Output: str - posix path relative to root (absolute text if outside).
        """
        try:
            return Path(path).resolve().relative_to(root).as_posix()
        except ValueError:
            return str(path)

    def project_files(self, root: Path) -> list[Path]:
        """
        Inputs: root (Path) - resolved working folder.
        Output: list[Path] - every file under root whose extension is in
        PROJECT_EXTS, sorted, skipping everything the Ignore list
        (ignore_rules) matches - so never the test folder. Ignored folders are
        not entered.
        """
        if not root.exists():
            return []
        return sorted(
            root / rel for rel in self.ignore_rules.iter_files(root)
            if rel.suffix.lower() in self.PROJECT_EXTS and (root / rel).is_file()
        )

    # ------------------------------------------------------------------
    # Session / LLM round trip
    # ------------------------------------------------------------------
    async def _start_session(self, title_name: str, resume_url: str | None = None) -> None:
        """
        Inputs: title_name (str) - chat-title suffix; resume_url (str|None) -
        URL of an existing chat to continue.
        Output: None. On a not-yet-started session sets the chat title and this
        agent's prompt (only if none were set), then starts it (idempotent).
        """
        bot = self.bot
        if not bot.initialized:
            if not bot.chat_title:
                bot.chat_title = f"[{bot.__class__.__name__} autobot]: {title_name}"
            if bot.agent_skill is None:
                bot.agent_skill = self.AGENT_PROMPT
        await bot.initialize(resume_url=resume_url)

    async def _ask(self, prompt: str, root: Path, max_extra_rounds: int):
        """
        Inputs: prompt (str); root (Path) - where extra files the LLM asks for
        are searched; max_extra_rounds (int) - cap on consecutive extra-file requests.
        Output: (solution, status) - "ok" (use solution), "rerun" (an external
        action was done; ask again), "finished" (the reply asks for files or a
        table query, but its task checklist marks every item done: the files are
        not sent - bot.stopped_all_done - and the reply counts as
        "### task finished") or "stop" (the person skipped it, or the
        extra-file limit was reached; the reason is put in self.stop_reason).
        An external-action request only counts when it opens the reply's
        first window (parse_external_request), so file content never triggers it.
        A reply with code windows that have no header is not used: the LLM is
        told which windows were wrong and asked to resend, up to FORMAT_RETRIES
        times ("stop" after that). A reply that only acknowledges the offline
        changes of a resume notice (is_offline_ack) is answered with
        RESUME_CONTINUE_PROMPT first, and that answer is used.
        A resumed chat's requests left unanswered (self._resume_pending, set by
        _first_prompt) are answered once, with the files read now
        (bot.send_pending_files): in the same message as a notice that needs no
        acknowledgement, else together with RESUME_CONTINUE_PROMPT after the
        acknowledgement. A reply that does not acknowledge leaves them unsent (they stay
        "asked"; the LLM can ask again).
        """
        bot = self.bot
        pending, self._resume_pending = self._resume_pending, None
        if pending and not pending[2]:
            print(f"[Pipeline] Sending {len(pending[0])} file(s) asked for before the chat "
                  "was left, with the resume notice.")
            solution = await bot.send_pending_files(pending[0], root, prompt, pending[1])
        else:
            solution = await bot.send_prompt(prompt)
        if self.is_offline_ack(solution):
            print("[Pipeline] The LLM acknowledged the offline changes; asking it to go on.")
            if pending:
                print(f"[Pipeline] Sending {len(pending[0])} file(s) asked for before the "
                      "chat was left.")
                solution = await bot.send_pending_files(
                    pending[0], root, RESUME_CONTINUE_PROMPT + "\n" + pending_note(pending[0]),
                    pending[1])
            else:
                solution = await bot.send_prompt(RESUME_CONTINUE_PROMPT)
        elif pending and pending[2]:
            print("[Pipeline] The resume notice was not acknowledged; the files asked for "
                  "before the chat was left are not sent (the LLM can ask again).")
        for attempt in range(self.FORMAT_RETRIES + 1):
            solution, still_requesting = await bot.resolve_file_requests(
                solution, root, max_extra_rounds, self.FILE_NOTE,
            )
            if getattr(bot, "stopped_all_done", False):
                print("[Pipeline] Every checklist item is done; files still asked for "
                      "are not sent. Treating the reply as task finished.")
                return solution, "finished"
            if still_requesting:
                print("[Pipeline] Additional-file request limit reached. Stopping.")
                self.stop_reason = (
                    "Additional-file request limit reached (safety cap in a row: "
                    f"{bot.MAX_FILE_REQUEST_ROUNDS} file requests, "
                    f"{bot.MAX_PARTIAL_ROUNDS} follow-ups after partial answers or "
                    f"{bot.MAX_TABLE_QUERIES} table queries).")
                return solution, "stop"

            # A reply that cannot be resolved (no usable header, an unknown ### I need
            # item, a wait signal with nothing pending, prose only) gets the short
            # protocol reminder, again until a usable reply comes back; that reply's
            # file requests are then answered at the top of the loop.
            reason = self.unresolved_reason(solution)
            if not reason:
                break
            if attempt == self.FORMAT_RETRIES:
                print("[Pipeline] The reply still could not be resolved after "
                      f"{self.FORMAT_RETRIES} reminders. Stopping.")
                self.stop_reason = (f"The reply still could not be resolved after "
                                    f"{self.FORMAT_RETRIES} protocol reminders - {reason}")
                return solution, "stop"
            print(f"[Pipeline] Reply could not be resolved: {reason} "
                  "Sending the short protocol reminder.")
            solution = await bot.send_prompt(reminder_prompt(reason))

        external = self.parse_external_request(solution)
        if external:
            problem, action = external
            if not await bot.wait_for_external_action(problem, action):
                print("[Pipeline] External action skipped; stopping.")
                self.stop_reason = (f"External action skipped by the user.\n"
                                    f"Problem: {problem}\nAction: {action}")
                self.stop_final = True
                return solution, "stop"
            print("[Pipeline] External action done.")
            return solution, "rerun"
        return solution, "ok"

    def _take_checklist(self, solution: str) -> None:
        """
        Inputs: solution (str) - the LLM reply about to be used.
        Output: None. Reads its task-checklist window and records it
        (TaskChecklist.update, which rewrites log/<time>/meta.json: "checklist"
        and "checklist_history"). When it is
        missing (and the protocol asks for it) or unreadable, a reminder is
        put in self.checklist_note for the next prompt.
        """
        if self.checklist is None:
            return
        _, raw = self.split_checklist(solution)
        if raw is None:
            if self.requires_checklist:
                print("[Checklist] The reply has no task checklist.")
                self.checklist_note = CHECKLIST_REMINDER
            return
        items, error = self.bot.parse_checklist(raw)
        if error:
            print(f"[Checklist] Not read: {error}")
            self.checklist_note = f"Your last task checklist was not read: {error}.\n" + CHECKLIST_REMINDER
            return
        entry = self.checklist.update(items, self._round,
                                      exchange=getattr(self.bot, "_history_rounds", None))
        self.checklist_note = ""
        changes = []
        if entry["added"]:
            changes.append(f"+{len(entry['added'])}")
        if entry["removed"]:
            changes.append(f"-{len(entry['removed'])}: {entry['removed']}")
        print(f"[Checklist] {self.checklist.counts()}"
              + (f" ({', '.join(changes)})" if changes else "")
              + " -> meta.json")

    def _print_solution(self, label: str, solution: str) -> None:
        """Inputs: label (str); solution (str). Output: None. Prints the reply if enabled."""
        if self.bot.print_llm_response:
            print(f"\n{'=' * 20} LLM Solution ({label}) {'=' * 20}\n"
                  f"{solution}\n{'=' * 65}")

    def _apply_reply(self, apply, solution: str, merge: bool = True) -> list[Path]:
        """
        Inputs: apply (callable) - takes the reply text, returns files written;
        solution (str); merge (bool) - add what the code windows sent during this
        round's file transfer wrote / could not apply (_apply_part_reply).
        Output: list[Path] - files written. self.apply_errors and
        self.unchanged_paths are reset first, so afterwards they hold only
        this reply's parts that were not applied / files it resent verbatim
        (with merge, the transfer's parts that were not applied first).
        Every file the reply changes goes into one round group of the session's
        file history (bot.file_history.begin_group, round = the chat exchange of
        this reply), each part the moment it is written; then the session's send
        records follow the change (bot.note_files_changed), so a changed hierarchy or
        part is sent anew when the LLM asks for it again.
        """
        self.apply_errors = []
        self.unchanged_paths = []
        history = getattr(self.bot, "file_history", None)
        written: list[Path] = []
        if history is not None:
            history.begin_group(getattr(self.bot, "_history_rounds", None), "LLM reply")
        try:
            written = list(apply(solution) or [])
            mark = getattr(self.bot, "mark_reply_applied", None)
            if callable(mark):                 # a resumed chat does not apply it again
                mark()
        finally:
            if history is not None:
                history.end_group()
            note = getattr(self.bot, "note_files_changed", None)
            if callable(note) and written:
                note(written)
        if merge:
            early = list(getattr(self, "_part_written", None) or [])
            written = early + [p for p in written if p not in early]
            self.apply_errors = list(getattr(self, "_part_errors", None) or []) + self.apply_errors
            self._part_written, self._part_errors = [], []
        return written

    def _apply_part_reply(self, apply, reply: str) -> list[Path]:
        """
        Inputs: apply (callable) - as _apply_reply; reply (str) - the LLM's answer to
        a message that said more files follow, which holds code windows anyway.
        Output: list[Path] - files it wrote. Its task checklist (if any) is taken and
        its code windows are applied now (_apply_reply without merge); what it wrote
        and what could not be applied are kept (self._part_written /
        self._part_errors) and added to this round's reply when that is applied.
        Called by the session (bot.part_reply_handler, set in _ask_apply).
        """
        if self.split_checklist(reply or "")[1] is not None:
            self._take_checklist(reply)
        self._print_solution("sent while files were still coming", reply)
        written = self._apply_reply(apply, reply, merge=False)
        done = list(getattr(self, "_part_written", None) or [])
        self._part_written = done + [p for p in written if p not in done]
        self._part_errors = list(getattr(self, "_part_errors", None) or []) + list(self.apply_errors)
        print(f"[Pipeline] Applied a reply sent during the file transfer: "
              f"{len(written)} file(s) written, {len(self.apply_errors)} part(s) not applied.")
        return written

    @classmethod
    def is_offline_ack(cls, text: str) -> bool:
        """
        Inputs: text (str) - raw LLM reply.
        Output: bool - True when its first window (or, without windows, its first
        line) is the acknowledgement of a resume notice's offline diff
        (resume_protocol.OFFLINE_ACK) and no other window holds a code or test
        header; the task checklist window is ignored.
        """
        rest = cls.split_checklist(text or "")[0]
        windows = cls.extract_windows(rest)
        first = windows[0] if windows else rest
        if not OFFLINE_ACK_RE.match(cls.LEADING_BLANK_LINES_RE.sub("", first)):
            return False
        return not any(cls.ANY_HEADER_RE.search(w) for w in windows[1:])

    # ------------------------------------------------------------------
    # Resume: the last reply that was never applied
    # ------------------------------------------------------------------
    REPLAY_NOTE = (
        "Your last reply before this chat was left had not been applied yet; it was "
        "applied now: {written} file(s) changed, {done} part(s) were already in place "
        "(left out)."
    )
    REPLAY_ERRORS_NOTE = (
        "These parts of that reply could NOT be applied (the files may have been "
        "changed, moved or deleted meanwhile); send them again if they are still needed:"
    )

    def parse_code_reply(self, text: str) -> list[dict]:
        """
        Inputs: text (str) - an LLM reply.
        Output: list[dict] - ReplyProtocol.parse_code_reply's items; while a resumed
        chat's last reply is applied again (self._replay_root set), without the parts
        already in place (_unapplied_items).
        """
        items = super().parse_code_reply(text)
        if self._replay_root is not None:
            items = self._unapplied_items(items, self._replay_root)
        return items

    @staticmethod
    def _norm_text(text: str) -> str:
        """
        Inputs: text (str).
        Output: str - its non-blank lines, each stripped, joined by newlines (so a part
        is found in a file whatever its indentation).
        """
        return "\n".join(l.strip() for l in (text or "").splitlines() if l.strip())

    def _unapplied_items(self, items: list[dict], root: Path) -> list[dict]:
        """
        Inputs: items (list[dict]) - parse_code_reply items of a reply applied again;
        root (Path) - the project folder.
        Output: list[dict] - the items still to apply; the others (counted in
        self._replay_done) are already in place:
          * a whole file (newfile / modified without %%%) whose file already holds it;
          * an added part whose text is already in its file;
          * a deleted part whose declaration is no longer there;
          * a modified part whose declaration is not found but whose new text is
            already in the file (it renamed the declaration);
          * a file / folder deletion of something that no longer exists;
          * a move whose old file is gone and whose new one exists.
        Everything else is kept, so it is applied, or reported when it cannot be (a
        file changed, moved or deleted by hand meanwhile). Tests are always kept (each
        run starts a new test ledger).
        """
        keep = []
        for it in items:
            try:
                done = self._item_in_place(it, root)
            except Exception as e:             # cannot tell: apply it (errors are reported)
                print(f"[Resume] Could not check a part of the last reply: {e}")
                done = False
            if done:
                self._replay_done += 1
                label = it.get("path") or f"{it.get('src')} -> {it.get('dst')}"
                print(f"[Resume] Already in place, left out: {it.get('kind')} "
                      f"{it.get('op') or ''} {label}".replace("  ", " "))
            else:
                keep.append(it)
        return keep

    def _item_in_place(self, it: dict, root: Path) -> bool:
        """
        Inputs: it (dict) - one parse_code_reply item; root (Path) - the project folder.
        Output: bool - its change is already in the folder (see _unapplied_items).
        Raises ValueError for a path outside the folder.
        """
        kind = it.get("kind")
        if kind in ("delete", "delete_folder"):
            return not self._resolve(it["path"], root).exists()
        if kind == "move":
            return (not self._resolve(it["src"], root).exists()
                    and self._resolve(it["dst"], root).exists())
        if kind != "code":
            return False
        path = self._resolve(it["path"], root)
        if not path.is_file():
            return it.get("op") == "deleted"
        text = path.read_text(encoding="utf-8", errors="replace")
        op, hier = it.get("op"), it.get("hier")
        if op == "newfile" or (op == "modified" and hier is None):
            return "".join(self.as_lines(it["body"])) == text
        body = self._norm_text(it.get("body", ""))
        if op == "added":
            return bool(body) and body in self._norm_text(text)
        node = self.locate_node(path, text.splitlines(keepends=True), hier or [])
        if op == "deleted":
            return node is None
        return node is None and bool(body) and body in self._norm_text(text)

    def _replay_last_reply(self, apply, root: Path) -> str:
        """
        Inputs: apply (callable) - the run's reply applier (as _apply_reply); root (Path)
        - the project folder.
        Output: str - a note for the resume notice ("" when there was nothing to do).
        A resumed chat whose last reply was never applied (bot.unapplied_last_reply:
        the chat was left between receiving it and applying it, or while applying it)
        gets it applied now, in a round of its own, leaving out every part already in
        place (_unapplied_items). The note says how many files changed and how many
        parts were already there, and lists the parts that could not be applied (the
        files were changed, moved or deleted meanwhile). The reply is then marked
        applied (bot.mark_reply_applied). A reply without code (a request, a finish
        signal) gives "". Errors are printed, never raised.
        """
        bot = self.bot
        lookup = getattr(bot, "unapplied_last_reply", None)
        last = lookup() if callable(lookup) else None
        if not last or not str(last.get("answer") or "").strip():
            return ""
        reply = str(last["answer"])
        if any(self.control_match(rx, reply) for rx in
               (self.EXTRA_SCRIPT_RE, self.EXTERNAL_ACTION_RE, self.TABLE_SQL_RE,
                self.TABLE_QUERY_RE, self.FINISHED_RE)):
            mark = getattr(bot, "mark_reply_applied", None)
            if callable(mark):
                mark(last.get("session"), last.get("round"))
            return ""
        self._replay_root, self._replay_done = root, 0
        try:
            print(f"[Resume] The last reply (session {last.get('session')}, round "
                  f"{last.get('round')}) was never applied; applying it now.")
            written = self._apply_reply(apply, reply, merge=False)
        except Exception as e:
            print(f"[Resume] Could not apply the last reply: {e}")
            return ""
        finally:
            self._replay_root = None
        errors = list(self.apply_errors)
        self.apply_errors = []
        mark = getattr(bot, "mark_reply_applied", None)
        if callable(mark):
            mark(last.get("session"), last.get("round"))
        if not written and not errors and not self._replay_done:
            return ""
        print(f"[Resume] Last reply applied: {len(written)} file(s) changed, "
              f"{self._replay_done} part(s) already in place, {len(errors)} not applied.")
        note = self.REPLAY_NOTE.format(written=len(written), done=self._replay_done)
        if errors:
            note += "\n" + self.REPLAY_ERRORS_NOTE + "\n" + "\n".join(
                self._problem_line(rel, msg) for rel, msg in errors)
        return note

    def _needs_nudge(self, written: list[Path]) -> bool:
        """
        Inputs: written (list[Path]) - files the last reply wrote.
        Output: bool - True when the last reply did nothing (no file written,
        no test added or rewritten, no part waiting to be resent) although work
        is left: the task checklist was not sent or is not all done. A reply
        that only marks every remaining item done is not nudged.
        """
        if written or self.tests_updated or self.apply_errors:
            return False
        return not (self.checklist and self.checklist.all_done())

    def _nudge_prompt(self) -> str:
        """
        Inputs: none.
        Output: str - UNCHANGED_PROMPT naming the files when the last reply
        did send code windows but only resent files verbatim
        (self.unchanged_paths), else NO_CHANGES_PROMPT (the reply had no code
        or test window at all).
        """
        if self.unchanged_paths:
            files = ", ".join(f"`{p}`" for p in dict.fromkeys(self.unchanged_paths))
            return UNCHANGED_PROMPT.format(files=files)
        return NO_CHANGES_PROMPT

    @staticmethod
    def _problem_line(rel: str, msg: str) -> str:
        """
        Inputs: rel (str) - file the problem is about ("" for a skipped
        window, whose message already says "window: ..."); msg (str).
        Output: str - "- rel: msg", or "- msg" when rel is "".
        """
        return f"- {rel}: {msg}" if rel else f"- {msg}"

    def _apply_fix_prompt(self, root: Path) -> str:
        """
        Inputs: root (Path).
        Output: str - APPLY_FIX_PROMPT listing every part in self.apply_errors
        (skipped windows as "window: {first line} can't be applied ..."),
        plus the current structure tree of each file concerned, so the LLM can
        copy the right titles.
        """
        problems = "\n".join(self._problem_line(rel, msg) for rel, msg in self.apply_errors)
        outlines = []
        for rel in dict.fromkeys(rel for rel, _ in self.apply_errors if rel):
            try:
                path = self._resolve(rel, root)
            except ValueError:
                continue
            if path.is_file() and path.suffix.lower() in self.OUTLINE_EXTS:
                tree = self._outline(path)
                outlines.append(f"### This is my file hierarchy: {rel}\n"
                                + ("\n".join(tree) or "(no declarations)"))
        return APPLY_FIX_PROMPT.format(
            problems=problems,
            outlines="\n\n".join(outlines) + "\n\n" if outlines else "",
        )

    async def _ask_apply(self, prompt: str, label: str, root: Path,
                         max_extra_rounds: int, apply):
        """
        Inputs: prompt (str); label (str) - overlay/log text; root (Path);
        max_extra_rounds (int); apply (callable) - takes the reply text and
        returns the list of files it wrote.
        Output: (status, written) - status "ok" (written holds the files, maybe
        empty), "finished" (the LLM sent ### task finished:, or asked for files
        in a reply whose task checklist marks every item done - those files are
        not sent) or "stop" (reason in self.stop_reason).
        The reply's task checklist is saved first. Parts that could not be
        applied (self.apply_errors) are sent back with the files' current
        structure, up to APPLY_RETRIES times; what is still not applied after
        that is left in self.pending_apply_notes for the next prompt.
        A reply that changes nothing while work is left (only the checklist,
        a plan in prose, or files resent verbatim; see _needs_nudge) is
        answered with _nudge_prompt(), up to EMPTY_RETRIES times, before
        giving up.
        self.tests_updated = tests added or rewritten across these replies.
        """
        bot = self.bot
        self.stop_reason = ""
        self.stop_final = False
        self.pending_apply_notes = []
        self.tests_updated = 0
        self._round += 1
        # Code windows the LLM sends while files are still being sent to it (in a reply
        # to a message that said more follows) are applied at once (ChatSession.
        # send_waiting); what they wrote and could not apply joins this reply's.
        self._part_written, self._part_errors = [], []
        bot.part_reply_handler = lambda reply: self._apply_part_reply(apply, reply)
        await bot.update_overlay(label)
        solution, status = await self._ask(prompt, root, max_extra_rounds)

        for _ in range(3):
            if status != "rerun":
                break
            solution, status = await self._ask(
                "The external action is done. Continue and return the files "
                "in the required format.\n",
                root, max_extra_rounds,
            )
        if status == "rerun":
            print("[Pipeline] External-action continuation limit reached. Stopping.")
            self.stop_reason = "External-action continuation limit reached (3 reruns)."
            return "stop", []
        if status == "finished":            # all done: files asked for are not sent
            self._take_checklist(solution)
            return "finished", []
        if status != "ok":
            return "stop", []

        self._take_checklist(solution)
        done = self.parse_finished(solution)
        if done is not None:
            print(f"[Pipeline] LLM signalled finish: {done}")
            return "finished", []

        self._print_solution(label, solution)
        written = self._apply_reply(apply, solution)

        for nudge in range(1, self.EMPTY_RETRIES + 1):
            if not self._needs_nudge(written):
                break
            what = ("only resent unchanged files" if self.unchanged_paths
                    else "created or changed no files")
            print(f"[Pipeline] The reply {what}; asking for the code "
                  f"({nudge}/{self.EMPTY_RETRIES}).")
            await bot.update_overlay(f"{label} (asking for the code)")
            solution, status = await self._ask(self._nudge_prompt(), root, max_extra_rounds)
            if status == "stop":
                return "stop", []
            if status == "finished":        # all done: files asked for are not sent
                self._take_checklist(solution)
                return "finished", []
            if status != "ok":              # an external action was done: ask again
                continue
            self._take_checklist(solution)
            done = self.parse_finished(solution)
            if done is not None:
                print(f"[Pipeline] LLM signalled finish: {done}")
                return "finished", []
            self._print_solution(f"{label}, retry {nudge}", solution)
            written = self._apply_reply(apply, solution)

        for fix in range(1, self.APPLY_RETRIES + 1):
            if not self.apply_errors:
                break
            print(f"[Pipeline] {len(self.apply_errors)} part(s) were not applied; "
                  f"sending them back ({fix}/{self.APPLY_RETRIES}).")
            await bot.update_overlay(f"{label} (resending parts that were not applied)")
            solution, status = await self._ask(self._apply_fix_prompt(root), root,
                                               max_extra_rounds)
            if status == "stop":
                return "stop", []
            if status == "finished":        # all done: files asked for are not sent
                self._take_checklist(solution)
                break
            if status != "ok":              # an external action was done: go on
                break
            self._take_checklist(solution)
            if self.parse_finished(solution) is not None:
                break
            self._print_solution(f"{label}, fix {fix}", solution)
            for p in self._apply_reply(apply, solution):
                if p not in written:
                    written.append(p)

        self.pending_apply_notes = list(self.apply_errors)
        return "ok", written

    # ------------------------------------------------------------------
    # Reply -> files (code agents)
    # ------------------------------------------------------------------
    def _docker_refused(self, items: list[dict]) -> tuple[list[dict], list[tuple[str, str]]]:
        """
        Inputs: items (list[dict]) - parse_code_reply() items of one reply.
        Output: (kept, refused) - the items that may be applied, and one (path, reason)
        per item that writes the reserved docker/ folder in a way this agent's language
        does not allow (docker_env.docker_path_problem: a name not on its list, a
        subfolder, a test, or a %%% part edit). Refused items are never written.
        """
        kept, refused = [], []
        for it in items:
            path = it.get("path")
            problem = (docker_env.docker_path_problem(
                str(path), self.docker_kind, it.get("kind", "code"), it.get("op"),
                it.get("hier")) if path else None)
            if problem:
                print(f"[Docker] Refused: {problem}")
                refused.append((str(path), problem))
            else:
                kept.append(it)
        return kept, refused

    def apply_items(self, items: list[dict], root: Path) -> list[Path]:
        """
        Inputs: items (list[dict]) - parse_code_reply() items for files of this agent's
        type; root (Path) - resolved working folder.
        Output: list[Path] - files written. How THIS agent edits its own file type: the
        code agents use the shared editor (apply_code_items: the language helper of each
        file's extension finds the declarations its %%% path names); LatexAgent (section
        paths) and the Markdown / Text agents (whole files only) override it. Afterwards
        self.apply_errors / self.unchanged_paths hold the parts of this call that were not
        applied / were resent unchanged. MultiAgent calls it per file type.
        """
        return list(self.apply_code_items(items, root) or [])

    def _apply_solution(self, solution: str, root: Path,
                        tests: "TestLedger | dict[str, list[dict]] | None" = None) -> list[Path]:
        """
        Inputs: solution (str) - LLM reply; root (Path) - resolved working
        folder; tests (TestLedger|dict|None) - where the reply's tests go. A
        TestLedger adds new tests, rewrites/removes them by id under its rules
        and reports refused requests; a plain {path: items} dict keeps the
        old behaviour (this reply's tests for a path replace the earlier ones).
        Output: list[Path] - project files written. Afterwards
        self.apply_errors holds every part not applied, code and tests alike,
        starting with one "window: {first line} can't be applied" entry per
        window parse_code_reply skipped (no recognised header, or a malformed
        one), then the docker/ parts that were refused (_docker_refused); the
        other windows are applied as usual.
        self.tests_updated is increased by the tests added or rewritten.
        """
        items, refused = self._docker_refused(self.parse_code_reply(solution))
        skipped = self.skipped_window_errors(
            "the other windows were applied. Resend only this part, with its header "
            "in the format below.")
        written = self.apply_items(items, root)           # resets self.apply_errors
        errors = skipped + refused + list(self.apply_errors)

        if isinstance(tests, TestLedger):
            changed, problems = tests.apply_reply(items)
            self.tests_updated += changed
            errors += [("(tests)", p) for p in problems]
        elif tests is not None:
            fresh: dict[str, list[dict]] = {}
            for it in items:
                if it["kind"] == "test" and it["body"].strip():
                    fresh.setdefault(it["path"], []).append(it)
            tests.update(fresh)
            self.tests_updated += sum(len(v) for v in fresh.values())

        self.apply_errors = errors
        return written

    # ------------------------------------------------------------------
    # Prompt context
    # ------------------------------------------------------------------
    def _outline(self, path: Path) -> list[str]:
        """
        Inputs: path (Path) - a source file.
        Output: list[str] - one indented line per declaration, e.g.
        "|_ [function, run]". [] (with a message) when the language helper or
        its grammar package is unavailable, so the pipeline never stops for it.
        """
        try:
            helper = self.script_helper.helper_for(path)
            tree = helper.build_cascade_structure(
                path.read_text(encoding="utf-8", errors="replace"),
                return_type="nested",
            )
        except Exception as e:
            print(f"[Pipeline] Outline unavailable for {path.name}: {e}")
            return []

        lines: list[str] = []

        def walk(node: dict, depth: int) -> None:
            """Inputs: node (dict), depth (int). Output: None; appends one line per child."""
            for child in node["children"]:
                lines.append(f"{'  ' * depth}|_ {child['title']}")
                walk(child, depth + 1)

        walk(tree, 0)
        try:                                   # the start section first, as in every hierarchy
            head = self.start_node(
                path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True),
                tree)
            if head["end"] >= 1 and tree.get("children"):
                lines.insert(0, f"|_ [[start]]  (lines 1-{head['end']})")
        except Exception:
            pass
        return lines

    def _tree(self, folder: Path, rel: Path, rules: IgnoreRules) -> dict:
        """
        Inputs: folder (Path) - a folder on disk; rel (Path) - that folder
        relative to the working folder; rules (IgnoreRules).
        Output: dict - {name: sub-dict for a folder, None for a file}, sorted by
        name, without the entries rules ignore and, when there is an Include
        list, only with included files (folders left empty by it are dropped).
        Ignored folders are not entered and links to folders are listed as
        files (not followed); an unreadable folder gives {}.
        """
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return {}

        tree: dict = {}
        for entry in entries:
            sub = rel / entry.name
            if rules.match_rel(sub):
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if not is_dir:
                if rules.included(sub):
                    tree[entry.name] = None
                continue
            children = self._tree(Path(entry.path), sub, rules)
            if children or rules.include is None:
                tree[entry.name] = children
        return tree

    def _folder_cascade(self, root: Path, with_outlines: bool = True) -> str:
        """
        Inputs: root (Path) - resolved working folder; with_outlines (bool) -
        put each OUTLINE_EXTS file's declarations under it.
        Output: str - the folder as one drawn tree, without the files and
        folders of the Ignore list (ignore_rules). Its first line is the project
        folder's own name, marked as the root that never goes into a path (LLMs copy
        it into their headers: "ai/main.py" for the folder .../ai).
        """
        root_name = root.name or str(root)
        children = self._tree(root, Path("."), self.ignore_rules)

        lines = [f"{root_name}  (this is the root folder: never put it in your headers or "
                 "paths, write only the path after it, e.g. src/main.py)"]

        def render(node: dict, prefix: str, rel_dir: Path) -> None:
            """
            Inputs: node (dict) - folder node; prefix (str) - drawing prefix;
            rel_dir (Path) - this folder relative to root.
            Output: None; appends the node's lines to `lines`.
            """
            items = list(node.items())
            for index, (name, sub) in enumerate(items):
                is_last = index == len(items) - 1
                lines.append(f"{prefix}{'|___' if is_last else '---'}{name}")
                extension = "    " if is_last else "|   "

                if sub is not None:
                    render(sub, prefix + extension, rel_dir / name)
                elif with_outlines and Path(name).suffix.lower() in self.OUTLINE_EXTS:
                    for line in self._outline(root / rel_dir / name):
                        lines.append(f"{prefix}{extension}{line}")

        render(children, "", Path("."))
        return "\n".join(lines)

    def _context_paths(self, root: Path) -> list[Path]:
        """
        Inputs: root (Path) - resolved working folder.
        Output: list[Path] - the existing files named in bot.context_files (the
        run's input files, relative to root), in order, without duplicates;
        names that escape root or do not exist (any more) are left out.
        """
        out: list[Path] = []
        for rel in getattr(self.bot, "context_files", None) or []:
            try:
                path = self._resolve(str(rel), root)
            except ValueError:
                continue
            if path.is_file() and path not in out:
                out.append(path)
        return out

    def _folder_context(self, root: Path, target_path: Path | None,
                        include_source: bool, include_cascade: bool,
                        error_text: str = "") -> str:
        """
        Inputs: root (Path) - resolved working folder; target_path (Path|None);
        include_source (bool) - put target_path's full code in the prompt;
        include_cascade (bool) - kept for the callers but no longer used: the
        folder structure lists folders and files only, never the declarations
        inside a file (the LLM asks for a file and first gets its hierarchy, see
        ChatSession._answer_block); error_text (str) - latest failure output; kept
        for the callers but no longer used: files named in the error are NOT sent
        in full (the error shows file and line, and the LLM asks for the parts it
        needs with '### extra file needed').
        Output: str - the context block, read from disk now so it reflects
        earlier edits. It always starts with "### Structure of the target folder".
        An empty (or not yet created) folder: EMPTY_FOLDER_STRUCTURE ("(nothing -
        the folder is empty)") and EMPTY_FOLDER_NOTE (create the files, do not ask
        for any). A folder with files but none of PROJECT_EXTS: its tree, and a
        note that there is no such file yet. A missing target file is stated
        explicitly. Only the target file (include_source) and every file in
        bot.context_files (the run's input files, relative to root, any type) are
        sent in full.
        """
        files = self.project_files(root)
        exts = "/".join(self.PROJECT_EXTS)
        inputs = self._context_paths(root)

        missing_target = ""
        if target_path and not target_path.exists():
            missing_target = (
                f"### Target file `{self._rel(target_path, root)}`\n"
                "No file for now: it does not exist yet. There is no code to patch; "
                "create it with '### This is a newfile code'."
            )

        if not files and not inputs:
            tree = self._tree(root, Path("."), self.ignore_rules) if root.is_dir() else {}
            if not tree:                       # nothing at all: same heading, "nothing"
                parts = [EMPTY_FOLDER_STRUCTURE + EMPTY_FOLDER_NOTE.rstrip("\n")]
            else:                              # other files only: show them as usual
                parts = ["### This is my folder hierarchy:\n"
                         + self._folder_cascade(root, with_outlines=False)
                         + (f"\nNo {exts} file yet: create the ones the task needs with "
                            "'### This is a newfile code'." if exts else "")]
            if missing_target:
                parts.append(missing_target)
            return "\n\n".join(parts)

        parts = ["### This is my folder hierarchy:\n"
                 + self._folder_cascade(root, with_outlines=False)]
        if missing_target:
            parts.append(missing_target)

        full: list[Path] = []
        if target_path and target_path.exists() and include_source:
            full.append(target_path)
        full += [p for p in inputs if p not in full]
        for f in full:
            parts.append(f"### This is my file content: {self._rel(f, root)}\n"
                         + f.read_text(encoding="utf-8", errors="replace"))
        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Check hooks (code agents)
    # ------------------------------------------------------------------
    def _find_entry(self, root: Path, target_path: Path | None,
                    tests: dict[str, list[dict]]) -> Path | None:
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - known
        tests (most languages ignore them).
        Output: Path|None - the program to run. Implemented per language.
        """
        raise NotImplementedError

    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path); root (Path); timeout (int, sec).
        Output: (ok, stdout_lines, error_text). Implemented per language.
        """
        raise NotImplementedError

    def _execute_test(self, test_path: Path, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: test_path (Path) - what _write_test() wrote; root (Path);
        timeout (int, sec).
        Output: (passed, output) - passed when the test program builds and
        exits with code 0; output is the failure report ("" on success).
        Implemented per language.
        """
        raise NotImplementedError(f"{self.__class__.__name__} cannot run test programs")

    def _prepare(self, root: Path) -> None:
        """Inputs: root (Path). Output: None. Hook run before every check (venv setup etc.)."""

    def _run_project_suite(self, root: Path, timeout: int) -> tuple[bool | None, str]:
        """
        Inputs: root (Path); timeout (int, sec).
        Output: (passed, output) for the project's own test suite; passed is
        None when the project has no suite (or it cannot be run here). Base:
        no suite. Languages override it (Python: pytest).
        """
        return None, ""

    # ------------------------------------------------------------------
    # Test programs
    # ------------------------------------------------------------------
    def _test_dir(self, root: Path) -> Path:
        """Inputs: root (Path). Output: Path - <root>/.autotest (always ignored)."""
        return root / self.TEST_DIR

    def _test_suffix(self, source: Path) -> str:
        """
        Inputs: source (Path) - the file under test, as named in the header.
        Output: str - extension for its test program: TEST_SUFFIX if set, else
        the source's own extension.
        """
        return self.TEST_SUFFIX or source.suffix.lower()

    def _write_test(self, item: dict, root: Path, index: int) -> Path:
        """
        Inputs: item (dict) - a test item {"path", "body"}; root (Path);
        index (int) - makes the name unique.
        Output: Path - <root>/.autotest/test_<index>_<stem><suffix> holding the
        test program. Languages that need a project around the test override this.
        """
        source = Path(item["path"])
        folder = self._test_dir(root)
        folder.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"\W", "_", source.stem) or "file"
        path = folder / f"test_{index}_{stem}{self._test_suffix(source)}"
        path.write_text(item["body"], encoding="utf-8")
        return path

    def run_tests(self, tests: dict[str, list[dict]], root: Path,
                  timeout: int = 120) -> list[dict]:
        """
        Inputs: tests (dict) - {path under test: test items}; root (Path);
        timeout (int, sec) - per test.
        Output: list[dict] - {"id", "path", "acceptance", "passed", "output"}
        per test program (id None for items without one). Each program is
        written to <root>/.autotest/, run with _execute_test() and the folder
        is deleted afterwards (also on errors). The list is also kept in
        self.last_test_results.
        """
        results = []
        index = 0
        for rel, items in tests.items():
            for item in items:
                index += 1
                try:
                    test_path = self._write_test(item, root, index)
                    passed, output = self._execute_test(test_path, root, timeout)
                except Exception as e:
                    passed, output = False, f"could not run the test program: {e}"
                finally:
                    shutil.rmtree(self._test_dir(root), ignore_errors=True)

                tid = item.get("id")
                tag = f"#{tid} " if tid is not None else ""
                kind = "acceptance test" if item.get("acceptance") else "test"
                print(f"[Agent] {'PASS' if passed else 'FAIL'}: {tag}{kind} of {rel}")
                if not passed and output:
                    print(f"        {output[-500:]}")
                results.append({"id": tid, "path": rel,
                                "acceptance": bool(item.get("acceptance")),
                                "passed": bool(passed), "output": output})
        self.last_test_results = results
        return results

    def _test_failure_text(self, r: dict) -> str:
        """
        Inputs: r (dict) - one failed run_tests() result.
        Output: str - "Test #3 (test program for calc.py) failed:\\n<output>".
        """
        tid = r.get("id")
        if r.get("acceptance"):
            label = f"Acceptance test #{tid} ({r['path']})"
        elif tid is not None:
            label = f"Test #{tid} (test program for {r['path']})"
        else:
            label = f"Test program for {r['path']}"
        return f"{label} failed:\n{r['output'][-self.TEST_OUTPUT_CHARS:] or '(no output)'}"

    def _entries(self, root: Path, target_path: Path | None,
                 tests: dict[str, list[dict]]) -> list[Path]:
        """
        Inputs: root (Path); target_path (Path|None) - kept for the callers (MultiAgent
        passes None: there is no target file any more); tests (dict) - known tests.
        Output: list[Path] - the programs every check runs, in order: each of
        self.test_files (the user's Test files of this language, set by MultiAgent)
        that exists and that this language runs as a program (_find_entry gives that
        very file back), without duplicates. When none of them can be run, the one
        program this language finds by itself (_find_entry: main.py / Main.java / ...,
        else the shallowest file with a main), as before. [] when there is none at all.
        """
        found: list[Path] = []
        for path in self.test_files:
            try:
                if (path.is_file() and path not in found
                        and self._find_entry(root, path, tests) == path):
                    found.append(path)
            except Exception as e:
                print(f"[Pipeline] Test file {self._rel(path, root)} skipped: {e}")
        if found:
            return found
        entry = self._find_entry(root, target_path, tests)
        return [entry] if entry is not None else []

    def _check_project(self, root: Path, target_path: Path | None,
                       tests: dict[str, list[dict]], timeout: int):
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - known test
        programs; timeout (int, sec).
        Output: (ok, error_text). First every test program the LLM sent must pass,
        then every Test file (_entries: the user's Test files of this language, or
        the program it finds by itself) must run cleanly (exit code 0), then the
        project's own test suite (if any, and unless bot.run_project_tests is False).
        A failure does not stop the rest: everything is run and every failure is
        reported, a Test file's error headed "Test file `<path>` failed:" (a single
        failure is sent as it is). With tests but no Test file (a library), only the
        tests are run.
        Side effect: self.last_check = {"entry_failed" (a Test file failed),
        "failed_ids", "suite_failed"}, what the check's result text is made from
        (_result_text, meta.json "last_check").
        """
        check = {"entry_failed": False, "failed_ids": set(), "suite_failed": False}
        self.last_check = check

        entries = self._entries(root, target_path, tests)
        if not entries and not tests:
            print(f"\n[Pipeline] {self.NO_ENTRY_MESSAGE}")
            check["entry_failed"] = True
            return False, self.NO_ENTRY_MESSAGE

        self._prepare(root)
        errors = []
        if tests:
            bad = [r for r in self.run_tests(tests, root, timeout) if not r["passed"]]
            check["failed_ids"] = {r["id"] for r in bad if r.get("id") is not None}
            if bad:
                errors.append("\n\n".join(self._test_failure_text(r) for r in bad))

        if not entries:
            print("\n[Pipeline] No test file to run; the test programs were the check.")
        entry_errors = []
        for entry in entries:
            rel = self._rel(entry, root)
            print(f"\n[Pipeline] Running test file {rel} ...")
            ok, _, error_text = self._execute(entry, root, timeout)
            if not ok:
                check["entry_failed"] = True
                entry_errors.append((rel, error_text or "(no output)"))

        if getattr(self.bot, "run_project_tests", True):
            passed, output = self._run_project_suite(root, timeout)
            if passed is False:
                check["suite_failed"] = True
                errors.append("The project's own test suite failed:\n"
                              + (output or "(no output)"))

        if len(entry_errors) == 1 and not errors:
            return False, entry_errors[0][1]      # one failure: its own text, unchanged
        errors[:0] = [f"Test file `{rel}` failed:\n{text}" for rel, text in entry_errors]
        if errors:
            return False, "\n\n".join(errors)
        return True, ""

    def _docker_runner(self, root: Path):
        """
        Inputs: root (Path) - resolved working folder.
        Output: (runner, problem) - a docker_env.DockerRunner for this agent's image
        and "" when the check should run in Docker; (None, "") when it runs on this
        machine (no "Run in Docker", or a language without an image: web runs its
        browser in Docker itself); (None, text for the LLM) when docker/ cannot be read
        or the image cannot be built. Builds the image only when docker/ changed
        (docker_env.ensure_image); raises docker_env.DockerUnavailable when Docker
        cannot be used at all.
        """
        kind = self.docker_kind
        if not self.docker_on or kind not in docker_env.IMAGE_KINDS:
            return None, ""
        # Runtime version: Manual (the GUI) wins over docker/<lang>-version.txt.
        versions = getattr(self.bot, "docker_versions", None) or None
        tag, problem = docker_env.ensure_image(kind, root, self._session_dir() / "docker",
                                               versions)
        if problem or not tag:
            return None, problem
        # Python / Node packages are installed at check time, not built into the image.
        runner = docker_env.DockerRunner(tag, root, kind)
        problem = runner.install_packages(*docker_env.package_lists(root, [kind]))
        if problem:
            return None, problem
        return runner, ""

    def _run_check(self, root: Path, target_path: Path | None,
                   ledger: TestLedger, timeout: int) -> tuple[bool, str, dict]:
        """
        Inputs: root (Path); target_path (Path|None); ledger (TestLedger);
        timeout (int, sec).
        Output: (ok, error_text, info) - _check_project()'s result plus
        self.last_check (a subclass that fails before reaching the shared
        check, e.g. a Go build error, counts as an entry failure). Tests that
        passed are frozen in the ledger. With "Run in Docker" the check runs with
        the agent's DockerRunner installed (safe_run.using_runner); a docker/ problem
        or a failed image build is an entry failure with that text, and a failure
        caused by a missing package gets a note naming the docker/ file to add it
        to (docker_env.missing_hint). Runs in a worker thread.
        """
        self.last_check = None
        self.last_test_results = []
        runner, problem = self._docker_runner(root)
        if problem:
            print(f"\n[Docker] {problem.splitlines()[0]}")
            return False, problem, {"entry_failed": True, "failed_ids": set(),
                                    "suite_failed": False}
        if runner is not None:
            print(f"\n[Docker] Running the check in {runner.image}.")
        with safe_run.using_runner(runner):
            ok, error_text = self._check_project(root, target_path, ledger.as_dict(), timeout)
        if runner is not None and not ok:
            error_text += docker_env.missing_hint(self.docker_kind, error_text)
        info = self.last_check or {"entry_failed": not ok, "failed_ids": set(),
                                   "suite_failed": False}
        ledger.mark_results(self.last_test_results)
        return ok, error_text, info

    @staticmethod
    def _result_text(ok: bool, info: dict) -> str:
        """
        Inputs: ok (bool) - the check passed; info (dict) - _run_check()'s info.
        Output: str - the check's result for meta.json's "last_check": "everything
        passing", "a test file (or the build) failed", "N failing check(s)" (failing
        tests plus 1 for a failing project suite) or, with none of those counted,
        "the check failed".
        """
        if ok:
            return "everything passing"
        if info.get("entry_failed"):
            return "a test file (or the build) failed"
        failures = len(info.get("failed_ids") or ()) + int(bool(info.get("suite_failed")))
        return f"{failures} failing check(s)" if failures else "the check failed"

    # ------------------------------------------------------------------
    # The shared code pipeline
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Timeout reports (every agent that runs programs)
    # ------------------------------------------------------------------
    # A program stopped by its timeout still hands over what it printed (on
    # subprocess.TimeoutExpired: .stdout/.output and .stderr). _timeout_report turns
    # that into the error the LLM gets: which step timed out and its command, the
    # usual causes (TIMEOUT_HINTS, with the language's BLOCKING_HINT), then the end of
    # stdout and stderr. TIMEOUT_OUTPUT_CHARS per stream keeps the whole report under
    # TEST_OUTPUT_CHARS (3000), which keeps only the END of a test's failure text.
    TIMEOUT_PREFIX = "TIMEOUT while"
    TIMEOUT_OUTPUT_CHARS = 800
    TIMEOUT_STEPS = {
        "build": "building the project",
        "entry": "running the entry point",
        "test": "running a test program",
        "suite": "running the project's own test suite",
    }
    # Language-specific things that never return, put into the "entry" and "test"
    # hints (a short list ending in a comma); set per agent.
    BLOCKING_HINT = ""
    TIMEOUT_HINTS = {
        "build": (
            "The build did not finish. Usual causes: dependencies are being downloaded "
            "(slow or no network), a package source that does not answer, or a very "
            "large project. A build never waits for input."),
        "entry": (
            "The program started but never ended by itself. Every check runs it with NO "
            "input (stdin is empty) and NO display, so it must finish on its own. Usual "
            "causes: {blocking} a main / game loop without an exit, waiting for input that "
            "never comes (stop when the input ends), a server or listener, sleep loops, "
            "or a deadlock. Keep the interactive part out of what the check runs: put the "
            "logic in code the tests call, and start a GUI / server only when it is really "
            "wanted."),
        "test": (
            "The test program did not finish. Usual causes: the code under test waits for "
            "input, opens a window, loops forever or deadlocks ({blocking} ...); or the test "
            "itself starts a GUI, server or main loop. A test must call the logic directly "
            "and end in seconds."),
        "suite": (
            "The project's own test suite did not finish: one of its tests hangs (it waits "
            "for input, opens a window, loops forever or deadlocks), or the suite is too slow."),
    }

    @staticmethod
    def _as_text(data) -> str:
        """
        Inputs: data (str|bytes|None) - captured output of a stopped program.
        Output: str - decoded as UTF-8 (bad bytes replaced); "" for None.
        """
        if data is None:
            return ""
        if isinstance(data, bytes):
            return data.decode("utf-8", errors="replace")
        return str(data)

    @classmethod
    def _timeout_output(cls, exc) -> tuple[str, str]:
        """
        Inputs: exc (subprocess.TimeoutExpired) - a stopped program.
        Output: (stdout, stderr) - what it printed before it was stopped, as text.
        """
        out = getattr(exc, "stdout", None)
        if out is None:
            out = getattr(exc, "output", None)
        return cls._as_text(out), cls._as_text(getattr(exc, "stderr", None))

    def _timeout_hint(self, what: str) -> str:
        """
        Inputs: what (str) - "build", "entry", "test" or "suite".
        Output: str - TIMEOUT_HINTS[what] (the "entry" one for an unknown step) with
        this language's BLOCKING_HINT filled in.
        """
        hint = self.TIMEOUT_HINTS.get(what) or self.TIMEOUT_HINTS["entry"]
        blocking = self.BLOCKING_HINT.strip()
        # the "(... e.g. ...)" form first: the plain form below would also match it
        hint = hint.replace(" ({blocking} ...)",
                            f" (e.g. {blocking.rstrip(',')})" if blocking else "")
        return hint.replace("{blocking} ", (blocking + " ") if blocking else "")

    def _timeout_report(self, cmd, cwd, root, what: str, timeout,
                        out: str = "", err: str = "") -> str:
        """
        Inputs: cmd (list|str) - the command that was stopped; cwd (Path|str|None);
        root (Path|None) - the project folder (paths in the command are shown
        relative to it, else to cwd); what (str) - "build", "entry", "test" or
        "suite"; timeout (int|float, sec); out, err (str) - what it printed before
        it was stopped.
        Output: str - starting with TIMEOUT_PREFIX: which step timed out and its
        command, the usual causes (_timeout_hint), then the end of its stdout and
        stderr (TIMEOUT_OUTPUT_CHARS each, "(nothing)" when empty, so it is clear
        whether it hung before printing anything).
        """
        words = shlex.split(cmd) if isinstance(cmd, str) else [str(a) for a in cmd]
        base = Path(root or cwd or ".").resolve()

        def shown(arg: str) -> str:
            """Inputs: arg (str) - one command word. Output: str - project paths made relative."""
            if not os.path.isabs(arg):
                return arg
            try:
                return Path(arg).resolve().relative_to(base).as_posix()
            except (ValueError, OSError):
                return arg

        def tail(text: str) -> str:
            """Inputs: text (str). Output: str - its end, or "(nothing)"."""
            text = (text or "").rstrip()
            if not text:
                return "(nothing)"
            if len(text) > self.TIMEOUT_OUTPUT_CHARS:
                return "...(earlier output cut)...\n" + text[-self.TIMEOUT_OUTPUT_CHARS:]
            return text

        step = self.TIMEOUT_STEPS.get(what, "running a program")
        command = " ".join(shown(w) for w in words)
        print(f"[{self.pipeline_name}] Timeout after {timeout}s while {step}: {command}")
        return (f"{self.TIMEOUT_PREFIX} {step}: `{command}` was stopped after {timeout}s "
                "because it had not finished.\n"
                f"{self._timeout_hint(what)}\n"
                f"--- its last stdout ---\n{tail(out)}\n"
                f"--- its last stderr ---\n{tail(err)}")

    def _timeout_error(self, exc, cmd, cwd, root, what: str, timeout) -> str:
        """
        Inputs: exc (subprocess.TimeoutExpired); cmd, cwd, root, what, timeout - as
        _timeout_report.
        Output: str - _timeout_report with the output exc carries.
        """
        out, err = self._timeout_output(exc)
        return self._timeout_report(cmd, cwd, root, what, timeout, out, err)

    def _is_timeout(self, text: str) -> bool:
        """Inputs: text (str) - an error text. Output: bool - it is a _timeout_report."""
        return (text or "").startswith(self.TIMEOUT_PREFIX)

    def _environment_failure(self, error_text: str) -> bool:
        """
        Inputs: error_text (str) - output of a failed check.
        Output: bool - it matches one of ENV_FAILURE_PATTERNS (the toolchain could not
        start, so the failure says nothing about the code).
        """
        return any(p.search(error_text or "") for p in self.ENV_FAILURE_PATTERNS)

    def _continue_text(self) -> str:
        """
        Inputs: none.
        Output: str - the prompt body for a round where the checks pass but
        the task checklist is missing or not all done.
        """
        if not self.checklist or not self.checklist.received:
            return ("The checks pass, but you have not sent the task checklist yet. "
                    "Send it now: split the task into items and mark each one, and "
                    "send the code and tests for anything still missing.")
        items = "\n".join(f"- {k}: {self.checklist.items[k]}"
                          for k in self.checklist.not_done())
        return ("The checks pass, but these checklist items are not done yet:\n"
                f"{items}\n"
                "Continue with the next one: send its code and its test windows, "
                "then the updated checklist. If an item is in fact done, mark it "
                "done; if it turned out to be unnecessary, drop it from the checklist.")

    def _pending_text(self) -> str:
        """
        Inputs: none.
        Output: str - note listing parts still not applied after the
        resend requests ("" when there are none).
        """
        if not self.pending_apply_notes:
            return ""
        return ("These parts of your last reply were still NOT applied (the files "
                "do not contain them):\n"
                + "\n".join(self._problem_line(rel, msg)
                            for rel, msg in self.pending_apply_notes))

    def _install_need_providers(self, task: str | None, root: Path) -> None:
        """
        Inputs: task (str|None) - the session task; root (Path) - the working folder.
        Output: None. Gives the bot what it answers "### I need: session task /
        current task list / folder hierarchy" with (ChatSession._need_blocks): the
        task text, this run's task checklist (its JSON, None before the LLM sent one)
        and the folder tree now (folders and files only, the Ignore / Include lists
        applied; "(nothing - the folder is empty)" for an empty folder).
        """
        bot = self.bot

        def folder() -> str:
            """Inputs: none. Output: str - the folder tree as it is now."""
            tree = self._tree(root, Path("."), self.ignore_rules) if root.is_dir() else {}
            if not tree:
                return "(nothing - the folder is empty)"
            return self._folder_cascade(root, with_outlines=False)

        def task_list() -> str | None:
            """Inputs: none. Output: str|None - the checklist JSON, None when none came yet."""
            if self.checklist is None or not self.checklist.received:
                return None
            return self.checklist.as_json()

        bot.session_task = task
        bot.folder_hierarchy_provider = folder
        bot.task_list_provider = task_list

    def _history(self, root: Path):
        """
        Inputs: root (Path) - the run's project folder.
        Output: FileHistory|None - the session's file history (bot.file_history) with
        its project folder set to root, so the copies of every round are kept by their
        path inside it; None when the bot has none. Errors are printed, never raised.
        """
        history = getattr(self.bot, "file_history", None)
        if history is not None:
            try:
                history.set_root(root)
            except Exception as e:
                print(f"[History] Could not set the project folder: {e}")
        return history

    def _visible_files(self, root: Path) -> list[Path]:
        """
        Inputs: root (Path) - the project folder.
        Output: list[Path] - every file the LLM can see there (the Ignore and Include
        lists applied: ignore_rules), sorted; [] when the folder does not exist.
        """
        if not root.is_dir():
            return []
        return sorted(root / rel for rel in self.ignore_rules.iter_files(root)
                      if (root / rel).is_file())

    @staticmethod
    def _task_key(text: str | None) -> str:
        """
        Inputs: text (str|None) - a task text.
        Output: str - the text with every run of whitespace made one space and the ends
        trimmed, so line-ending or indentation changes alone do not count as a new task.
        """
        return " ".join((text or "").split())

    def _previous_task(self, history) -> str:
        """
        Inputs: history (FileHistory|None) - the session's file history (it holds the
        task adopted from the chat's earlier session, if any).
        Output: str - the task text this resumed chat was last given: the file
        history's session task, else bot.previous_task_text() (meta.json
        "last_task_text" of the chat's earlier session, or the resume token's); "" when
        neither knows it. Never raises.
        """
        old = (getattr(history, "session_task", None) or "").strip()
        if old:
            return old
        lookup = getattr(self.bot, "previous_task_text", None)
        try:
            return ((lookup() if callable(lookup) else None) or "").strip()
        except Exception as e:
            print(f"[Pipeline] Could not read the chat's last task: {e}")
            return ""

    def _first_prompt(self, task: str, root: Path, task_prompt, apply=None) -> str:
        """
        Inputs: task (str); root (Path) - the project folder; task_prompt (callable) -
        () -> the usual first task message (make_prompt(first=True)); apply (callable|
        None) - the run's reply applier, used to apply a resumed chat's last reply that
        was never applied (None = not done).
        Output: str - the run's first message. A new chat gets the task message. A
        resumed chat (bot.resumed) gets the resume notice instead
        (resume_protocol.resume_prompt): every script / text file changed since the chat
        was left, as a diff against the baseline its earlier session kept
        (FileHistory.offline_changes), the folder hierarchy and the acknowledgement to
        reply with - or "no file has changed, keep doing your task"; plus the task when
        it differs from the chat's earlier one (_previous_task; whitespace-only changes
        do not count, _task_key). Files added or deleted offline are not sent (the
        folder hierarchy shows them). What the LLM asked for before the chat was left
        and never got (bot.pending_requests: send records still "asked") is kept in
        self._resume_pending and answered by _ask with this message (or after the
        acknowledgement); such a file changed offline is taken out of the diff and sent
        in full instead. Only files the LLM has seen (bot.seen_files: sent to it, in
        part or whole, or written by it) are compared: one changed offline gets its
        unified diff, one deleted offline a line; files it never saw, and new files,
        are not mentioned (the folder hierarchy shows them). Nothing of that changed:
        the short "no file has changed" notice. When the chat's last reply was never applied (the chat was
        left before or while applying it, bot.unapplied_last_reply), it is applied now,
        after the offline changes were read, leaving out what is already in place
        (_replay_last_reply), and the notice says so. Afterwards the baseline
        (FileHistory.snapshot_tree) and the session task are set to now, and the task
        is recorded as the chat's last task (bot.remember_task_text: meta.json
        "last_task_text" and the resume token). History errors are printed and never
        stop the run.
        """
        bot = self.bot
        history = getattr(bot, "file_history", None)
        if not getattr(bot, "resumed", False) or history is None:
            prompt = task_prompt()
        else:
            try:
                changes = history.offline_changes(root, self._visible_files(root))
            except Exception as e:
                print(f"[History] Could not compare the files with the last session: {e}")
                changes = {}
            old_task = self._previous_task(history)
            changed = bool(old_task) and self._task_key(old_task) != self._task_key(task)
            new_task = task if changed else None
            if changed:
                print("[Pipeline] The task text differs from this chat's last task; "
                      "sending the new task with the resume notice.")
            elif not old_task:
                print("[Pipeline] This chat's last task is not known; the task is not "
                      "compared.")
            provider = getattr(bot, "folder_hierarchy_provider", None)
            folder = provider() if callable(provider) else ""
            seen_of = getattr(bot, "seen_files", None)
            if callable(seen_of):              # only files the LLM has seen get a diff
                seen = seen_of(root)
                changes = {**changes,
                           "modified": [it for it in changes.get("modified") or []
                                        if it["rel"] in seen],
                           "binary": [r for r in changes.get("binary") or [] if r in seen],
                           "deleted": [r for r in changes.get("deleted") or [] if r in seen],
                           "new": []}
            lookup = getattr(bot, "pending_requests", None)
            pending = lookup(root) if callable(lookup) else {}
            changed = ({it["rel"] for it in changes.get("modified") or []}
                       | set(changes.get("binary") or []))
            whole = [rel for rel in pending if rel in changed]
            if whole:                          # sent in full instead of as a diff
                changes = {**changes,
                           "modified": [it for it in changes.get("modified") or []
                                        if it["rel"] not in whole],
                           "binary": [r for r in changes.get("binary") or []
                                      if r not in whole]}
            replay = self._replay_last_reply(apply, root) if apply is not None else ""
            prompt, needs_ack = resume_prompt(changes, folder, new_task, list(pending), whole,
                                              replay=replay)
            self._resume_pending = (pending, whole, needs_ack) if pending else None
            print(f"[Pipeline] Resumed chat: {len(changes.get('modified') or [])} file(s) "
                  f"changed offline, sent as a diff ({len(changes.get('binary') or [])} "
                  f"other changed, {len(changes.get('new') or [])} new and "
                  f"{len(changes.get('deleted') or [])} deleted file(s) not sent)"
                  + (f"; {len(pending)} file(s) asked for before the chat was left are sent "
                     f"({len(whole)} of them changed offline, sent in full)" if pending else "")
                  + ("; asking for the acknowledgement." if needs_ack else "."))
        if history is not None:
            try:
                history.snapshot_tree(root, self._visible_files(root))
                history.set_session_task(task)
                register = getattr(bot, "register_send_files", None)
                if callable(register):         # every visible file starts as "unsent"
                    register(self._visible_files(root))
            except Exception as e:
                print(f"[History] Could not record the files of this run: {e}")
        remember = getattr(bot, "remember_task_text", None)
        if callable(remember):
            try:
                remember(task)
            except Exception as e:
                print(f"[Log] Could not record the chat's task: {e}")
        return prompt

    async def _run_check_loop(
        self,
        task: str,
        root: Path,
        target_path: Path | None,
        max_extra_rounds: int = 3,
        extra_prompt: str | None = None,
        include_source: bool = True,
        include_cascade: bool = True,
        timeout: int = 120,
        del_chat_after_finish: bool = False,
        resume_url: str | None = None,
        acceptance_tests: list[str | Path] | None = None,
    ) -> bool:
        """
        Inputs: task (str); root (Path) - resolved working folder (exists);
        target_path (Path|None) - file whose source goes in every prompt;
        max_extra_rounds (int) - cap on consecutive extra-file requests;
        extra_prompt (str|None); include_source, include_cascade (bool);
        timeout (int, sec) - per run; del_chat_after_finish (bool);
        resume_url (str|None); acceptance_tests (list|None) - user test
        program files (default: bot.acceptance_tests, if set).
        Output: bool - True when the check passes and every task-checklist
        item is done (prompts without a checklist: the check passes after a
        reply changed something or said the task is finished). False when
        bot.max_retries follow-up rounds were used up; the folder keeps the
        last attempt. A reply that changes nothing, or cannot
        be used (format, file-request or external-action limit), does not end
        the run: it costs its round and the next prompt says so. Only the
        user skipping an external action, an environment failure or an
        exception (including Stop) ends it earlier.
        A "### task finished" reply is never taken on trust: the project is
        checked first. A check that fails because the toolchain itself could not
        start (ENV_FAILURE_PATTERNS, e.g. dotnet's NuGet-Migrations mutex) ends
        the run at once with ENV_FAILURE_NOTE: nothing is sent to the LLM (it
        could only ask for an external action). A check that is worse than an
        earlier one changes nothing: the next round goes on from the folder as it
        is. Follow-up prompts repeat the task text unless
        bot.resend_task is False (default True).
        Side effect: while it runs, bot.record_run_progress() keeps
        log/<time>/meta.json at "status": "running" with "phase", "attempt",
        "last_check", "last_error", "checklist", "tests" and "tests_removed",
        updated at the start,
        before and after every check and before every LLM round. At the end
        bot.record_run_result() sets "status" ("success"/"fail") and, on
        failure, "error" (the reason, with the last check error when there is
        one), keeping those fields. Exceptions (including a Stop / cancel)
        are recorded as "fail", then re-raised.
        """
        self.run_root = Path(root)
        bot = self.bot
        name = self.pipeline_name
        rounds = bot.max_retries
        ledger = TestLedger()
        self.checklist = bot.new_checklist()
        self.checklist_note = ""
        self.pending_apply_notes = []
        self._round = 0
        need_checklist = self.requires_checklist

        def make_prompt(error_text: str = "", notes=(), status_text: str = "",
                        first: bool = False) -> str:
            """
            Inputs: error_text (str) - latest failure output; notes (Iterable[str])
            - short notes (parts not applied, checklist reminder);
            status_text (str) - body for a round whose checks pass; first (bool)
            - the opening prompt.
            Output: str - the prompt. The FIRST one holds the extra prompt, "### This
            is my folder hierarchy:" (and, as "### This is my file content: <path>",
            the target file and the run's input files, read from disk now), the
            acceptance tests and "### This is my session task:". Every later one holds
            only what this round is about: "### This is my current error:" + the
            error, or the status text of a round whose checks pass; then the notes.
            No other text is added. The task,
            the folder, the code, the tests and the checklist are not sent again:
            the LLM asks for them with "### I need: ..." (ChatSession.upload_local_files).
            """
            parts = []
            if first:
                if extra_prompt:
                    parts.append(extra_prompt.strip())
                context = self._folder_context(root, target_path, include_source,
                                               include_cascade)
                if context:
                    parts.append(context)
                acceptance = ledger.acceptance_text()
                if acceptance:
                    parts.append(acceptance)
                parts.append(f"### This is my session task:\n{task.strip()}")
                return "\n\n".join(parts)

            if error_text:
                parts.append(f"### This is my current error:\n{error_text.rstrip()}")
            elif status_text:
                parts.append(status_text.strip())
            parts += [n.strip() for n in notes if n and n.strip()]
            return "\n\n".join(parts)

        changed: list[bool] = []      # non-empty once a reply wrote a file or a test

        def apply(solution: str) -> list[Path]:
            """Inputs: solution (str). Output: list[Path] - files the reply wrote."""
            files = self._apply_solution(solution, root, ledger)
            if files or self.tests_updated:
                changed.append(True)
            return files

        def unused_reply(status: str, written: list[Path]) -> str:
            """
            Inputs: status (str), written (list[Path]) - what _ask_apply returned.
            Output: str - note for the next prompt when that reply could not be
            used ("stop": why) or changed nothing (_nudge_prompt()); "" otherwise.
            """
            if status == "stop":
                print(f"[Pipeline] {self.stop_reason} Going on with the next round.")
                return f"Your last reply was not used: {self.stop_reason}"
            if status == "ok" and not (written or self.tests_updated
                                       or self.pending_apply_notes):
                print("[Pipeline] The reply changed no files; going on.")
                return self._nudge_prompt()
            return ""

        def removed_tests() -> list[dict]:
            """Inputs: none. Output: list[dict] - {"id", "path", "reason"} per test the LLM removed."""
            return [{"id": t["id"], "path": t["path"], "reason": t["reason"]}
                    for t in ledger.removed]

        def progress(phase: str, **fields) -> None:
            """
            Inputs: phase (str) - what the run is doing now; fields - extra
            progress fields (attempt, last_check, last_error, ...).
            Output: None. Writes the run's current state (folder, checklist, test
            count, removed tests) to meta.json with "status": "running"
            (bot.record_run_progress), so it is there even when the run is killed
            before finish(). Never raises.
            """
            record = getattr(bot, "record_run_progress", None)
            if record is None:
                return
            try:
                record(name, phase, folder=str(root),
                       tests=len(ledger.ids()),
                       tests_removed=removed_tests(), **fields)
            except Exception as e:
                print(f"[Log] Could not record progress: {e}")

        def finish(ok: bool, error: str | None = None) -> bool:
            """
            Inputs: ok (bool); error (str|None) - failure reason.
            Output: bool - ok, after recording the result in meta.json (over the
            progress fields). The folder is left as the last attempt made it.
            """
            bot.record_run_result(
                name, ok, error, folder=str(root),
                tests=len(ledger.ids()),
                tests_removed=removed_tests(),
            )
            return ok

        def with_last_error(reason: str, error_text: str) -> str:
            """
            Inputs: reason (str); error_text (str) - latest check output.
            Output: str - reason followed by the last check error, if any.
            """
            if error_text:
                return f"{reason}\n\nLast check error:\n{error_text}"
            return reason

        try:
            ledger.add_acceptance(acceptance_tests if acceptance_tests is not None
                                  else getattr(bot, "acceptance_tests", None))
            self._install_need_providers(task, root)
            self._history(root)
            progress("starting the chat")
            await self._start_session(root.name, resume_url)

            # ---- step 1: task -> files (a resumed chat: the resume notice) ---
            first_prompt = self._first_prompt(task, root, lambda: make_prompt(first=True),
                                              apply=apply)
            progress("sending the task to the LLM")
            print("\n[Pipeline] Sending the task to the LLM...")
            status, written = await self._ask_apply(
                first_prompt, "Querying LLM...", root, max_extra_rounds, apply)
            last_status = status
            if status == "stop" and self.stop_final:
                return finish(False, self.stop_reason)
            reply_note = unused_reply(status, written)
            if status == "finished":
                print("[Pipeline] Finish signal on the first reply; checking the "
                      "project before accepting it.")
            elif written or self.tests_updated:
                print(f"[Pipeline] Task applied to: {[self._rel(p, root) for p in written]} "
                      f"(+{self.tests_updated} test program(s))")

            # ---- steps 2-3: check / continue or repair ----------------------
            ok, error_text = False, ""
            for attempt in range(1, rounds + 2):
                print(f"\n[Pipeline] Check {attempt}")
                progress(f"check {attempt}: running", attempt=attempt)
                bot.full_tracebacks = []       # "### I need: full traceback" answers this check's
                ok, error_text, info = await asyncio.to_thread(
                    self._run_check, root, target_path, ledger, timeout)
                if not ok and self._environment_failure(error_text):
                    print(f"\n[Pipeline] Check {attempt}: the toolchain crashed before any "
                          "project code ran (environment problem); stopping without "
                          "asking the LLM.")
                    print("--- Check output (end) ---\n" + (error_text or "")[-2000:]
                          + "\n--------------------------")
                    progress(f"check {attempt}: environment problem", attempt=attempt,
                             last_error=error_text or None)
                    finished_note = (
                        " The LLM had already sent '### task finished' with every "
                        "checklist item done." if last_status == "finished"
                        and self.checklist.all_done() else "")
                    return finish(False, self.ENV_FAILURE_NOTE.format(
                        name=self.pipeline_name, finished=finished_note,
                        error=error_text[-3000:]))

                progress(f"check {attempt}: {'pass' if ok else 'fail'}",
                         attempt=attempt,
                         last_check={"attempt": attempt, "ok": ok,
                                     "result": self._result_text(ok, info)},
                         last_error=error_text or None)

                if ok:
                    done = (self.checklist.all_done() if need_checklist
                            else bool(changed) or last_status == "finished")
                    if done:
                        print("\n[Pipeline] Success! The project ran cleanly"
                              + (" and every checklist item is done." if need_checklist
                                 else "."))
                        return finish(True)
                    state = (f"checklist {self.checklist.counts() if self.checklist.received else 'not sent yet'}"
                             if need_checklist else "the task is not confirmed done yet")
                    print(f"\n[Pipeline] Checks pass; {state}.")
                else:
                    print(f"\n[Pipeline] Failure detected on check {attempt}!")
                    print(f"\n--- Error ---\n{error_text}")
                if attempt > rounds:
                    break

                notes = [reply_note, self._pending_text(), self.checklist_note]
                if ok:
                    print("\n[Pipeline] Asking the LLM to continue the task...")
                    prompt = make_prompt(notes=notes, status_text=(
                        self._continue_text() if need_checklist else "The checks pass."))
                    label = f"Round {attempt}/{rounds}: continuing the task..."
                else:
                    print("\n[Pipeline] Sending the project state and error to the LLM...")
                    prompt = make_prompt(error_text, notes)
                    label = f"Attempt {attempt}/{rounds}: querying LLM..."

                progress(f"round {attempt}/{rounds}: waiting for the LLM", attempt=attempt)
                status, written = await self._ask_apply(prompt, label, root,
                                                        max_extra_rounds, apply)
                last_status = status
                if status == "stop" and self.stop_final:
                    return finish(False, with_last_error(self.stop_reason, error_text))
                reply_note = unused_reply(status, written)
                if status == "finished":
                    print("[Pipeline] Finish signal received; checking again.")
                elif written or self.tests_updated:
                    print(f"[Pipeline] Applied changes to: "
                          f"{[self._rel(p, root) for p in written]} "
                          f"(+{self.tests_updated} test program(s)).")

            if ok and not need_checklist:
                print(f"\n[Pipeline] Reached the round limit ({rounds}); the checks pass "
                      "but the task was not confirmed done.")
                return finish(False, f"Reached the round limit ({rounds}): the checks pass "
                                     "but no reply changed a file or finished the task.")
            if ok:
                left = self.checklist.not_done() if self.checklist.received else []
                print(f"\n[Pipeline] Reached the round limit ({rounds}); the checks pass "
                      "but the checklist is not done.")
                return finish(False, (
                    f"Reached the round limit ({rounds}): the checks pass but the task "
                    "checklist is not done"
                    + (": " + "; ".join(left) if left else " (no checklist was sent).")))
            print(f"\n[Pipeline] Reached maximum retries ({rounds}). "
                  "Project remains unresolved.")
            return finish(False, with_last_error(
                f"Reached maximum retries ({rounds}); the project still fails.",
                error_text))
        except BaseException as e:
            bot.record_run_result(name, False, bot.describe_error(e), folder=str(root))
            raise
        finally:
            if del_chat_after_finish:
                await bot.delete_current_chat()

    # ------------------------------------------------------------------
    # The shared document pipeline (LaTeX)
    # ------------------------------------------------------------------
    async def _run_rounds(
        self,
        title: str,
        search_root: Path,
        make_prompt,
        apply,
        max_rounds: int = 3,
        max_extra_rounds: int = 3,
        del_chat_after_finish: bool = False,
        resume_url: str | None = None,
    ) -> bool:
        """
        Inputs: title (str) - chat-title suffix; search_root (Path) - where extra
        files the LLM asks for are searched; make_prompt (callable(int) -> str) -
        builds round i's prompt (1-based), read from disk at that moment so it
        holds every earlier round's edits; apply (callable(str) -> list) - applies
        one reply and returns the files it wrote; max_rounds (int) - number of
        modification rounds; max_extra_rounds (int) - cap on consecutive
        extra-file requests per round; del_chat_after_finish (bool);
        resume_url (str|None) - existing chat to continue.
        Output: bool - True when every round was applied or the LLM sent
        "### task finished:"; False if a round stopped (external action skipped,
        extra-file or reply-format limit reached) or a reply changed no file.
        Nothing is run or compiled between rounds. A task checklist in a
        reply is saved too (these prompts do not ask for one).
        Side effect: while it runs, bot.record_run_progress() keeps
        log/<time>/meta.json at "status": "running" with "phase" and "round";
        at the end bot.record_run_result() writes "status" and, on failure,
        "error". Exceptions (including a Stop / cancel) are recorded as
        "fail", then re-raised.
        """
        bot = self.bot
        name = self.pipeline_name
        search_root = Path(search_root)
        self.run_root = search_root
        self.checklist = bot.new_checklist()
        self.checklist_note = ""
        self._round = 0

        def finish(ok: bool, error: str | None = None) -> bool:
            """
            Inputs: ok (bool); error (str|None) - failure reason.
            Output: bool - ok, after recording it in meta.json.
            """
            bot.record_run_result(name, ok, error, folder=str(search_root))
            return ok

        def progress(phase: str, **fields) -> None:
            """
            Inputs: phase (str) - what the run is doing now; fields - extra
            progress fields (round, ...).
            Output: None. Writes "status": "running" plus these fields to
            meta.json (bot.record_run_progress), so a run killed before
            finish() still shows how far it got. Never raises.
            """
            record = getattr(bot, "record_run_progress", None)
            if record is None:
                return
            try:
                record(name, phase, folder=str(search_root), **fields)
            except Exception as e:
                print(f"[Log] Could not record progress: {e}")

        try:
            self._history(search_root)
            progress("starting the chat")
            await self._start_session(title, resume_url)

            for i in range(1, max_rounds + 1):
                progress(f"round {i}/{max_rounds}: waiting for the LLM", round=i)
                print(f"\n[Pipeline] Round {i}/{max_rounds}: sending the prompt to the LLM...")
                status, written = await self._ask_apply(
                    make_prompt(i), f"Round {i}/{max_rounds}: querying LLM...",
                    search_root, max_extra_rounds, apply)
                if status == "finished":
                    return finish(True)
                if status != "ok":
                    return finish(False, self.stop_reason or f"Round {i} stopped.")
                if not written:
                    print(f"[Pipeline] Round {i} created or changed no files; stopping.")
                    return finish(False, f"Round {i}: the reply created or changed no files.")
                print(f"[Pipeline] Round {i} applied to: {[str(p) for p in written]}")

            print(f"\n[Pipeline] All {max_rounds} round(s) applied.")
            return finish(True)
        except BaseException as e:
            bot.record_run_result(name, False, bot.describe_error(e), folder=str(search_root))
            raise
        finally:
            if del_chat_after_finish:
                await bot.delete_current_chat()
