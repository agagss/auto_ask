import re
from pathlib import Path

from agents.cpp_agent import CppAgent
from agents.csharp_agent import CSharpAgent
from agents.go_agent import GoAgent
from agents.godot_agent import GodotAgent
from agents.java_agent import JavaAgent
from agents.js_agent import JsAgent
from agents.latex_agent import LatexAgent
from agents.lean_agent import LeanAgent
from agents.md_agent import MarkdownAgent
from agents.pipeline_agent import PipelineAgent
from agents.python_agent import PythonAgent
from agents.test_ledger import TestLedger
from agents.txt_agent import TextAgent
from agents.web_agent import WebAgent
from llm.protocols.docker_protocol import COMBINED_AGENT_PROMPT
from local import docker_env, docker_multi, safe_run

class MultiAgent(PipelineAgent):
    """
    Runs a task with no agent chosen at the start. Each file is routed to its
    type-specific agent for edits and checks. Agents are created once per run
    and share this agent's Ignore defaults.
    """

    AGENT_PROMPT = COMBINED_AGENT_PROMPT

    CHECK_AGENTS = {
        "python": PythonAgent,
        "cpp": CppAgent,
        "csharp": CSharpAgent,
        "java": JavaAgent,
        "javascript": JsAgent,
        "web": WebAgent,
        "go": GoAgent,
        "godot": GodotAgent,
        "lean": LeanAgent,
    }

    AGENTS = {
        **CHECK_AGENTS,
        "latex": LatexAgent,
        "markdown": MarkdownAgent,
        "text": TextAgent,
    }

    PROJECT_EXTS = tuple(dict.fromkeys(
        [ext for cls in AGENTS.values() for ext in cls.PROJECT_EXTS] + [".tex"]
    ))
    OUTLINE_EXTS = tuple(dict.fromkeys(
        ext for cls in CHECK_AGENTS.values() for ext in cls.OUTLINE_EXTS
    ))
    SKIP_DIRS = set().union(
        PipelineAgent.SKIP_DIRS,
        *(cls.SKIP_DIRS for cls in AGENTS.values()),
    )

    NO_ENTRY_MESSAGE = (
        "Nothing to run was found in the target folder: no language in it "
        "has an entry point (a main script / main function / .csproj / "
        "index.html / a Lean main or lakefile) or a ### Test case window. "
        "Add one of them."
    )
    LEAN_MAIN_RE = re.compile(r"^def\s+main\b", re.MULTILINE)
    FILE_OP_KINDS = ("delete", "move", "file_op_error")

    def __init__(self, bot, base_dir: str | Path = "."):
        super().__init__(bot, base_dir)
        self._agents: dict[str, PipelineAgent] = {}
        self._kinds: list[str] = []

    @staticmethod
    def label(kind: str) -> str:
        return docker_env.LABELS.get(kind, kind)

    def agent_kind_for_path(self, path) -> str | None:
        """Resolve Godot extensions before delegating other extensions."""
        if Path(path).suffix.lower() in GodotAgent.PROJECT_EXTS:
            return "godot"
        return super().agent_kind_for_path(path)

    def project_kinds(self, root: Path, checked_only: bool = True) -> list[str]:
        votes: dict[str, int] = {}
        for path in self.project_files(root):
            kind = self.agent_kind_for_path(path)
            if kind in self.AGENTS:
                votes[kind] = votes.get(kind, 0) + 1

        if "web" in votes and "javascript" in votes:
            votes["web"] += votes.pop("javascript")

        kinds = sorted(votes, key=lambda kind: -votes[kind])
        return [
            kind for kind in kinds
            if not checked_only or kind in self.CHECK_AGENTS
        ]

    def _kind_of(self, path, kinds: list[str]) -> str | None:
        kind = self.agent_kind_for_path(path)
        if kind == "javascript" and "javascript" not in kinds and "web" in kinds:
            kind = "web"
        if kind in kinds:
            return kind
        return kinds[0] if kinds else None

    def _agent(self, kind: str, root: Path) -> PipelineAgent:
        sub = self._agents.get(kind)
        if sub is None:
            sub = self.AGENTS[kind](self.bot)
            sub.SKIP_DIRS = self.SKIP_DIRS
            self._agents[kind] = sub
        sub.base_dir = root
        return sub

    def parse_code_reply(self, text: str) -> list[dict]:
        return super().parse_code_reply(WebAgent._normalize_headers(text))

    def format_problem(self, text: str) -> str:
        return super().format_problem(WebAgent._normalize_headers(text))

    def _apply_solution(
        self,
        solution: str,
        root: Path,
        tests: "TestLedger | dict[str, list[dict]] | None" = None,
    ) -> list[Path]:
        items, refused = self._docker_refused(self.parse_code_reply(solution))
        skipped = [
            (
                "",
                f"window: {line} can't be applied ({reason}), so it was "
                "skipped; the other windows were applied. Resend only this "
                "part, with its header copied exactly from HEADERS.",
            )
            for line, reason in getattr(self, "skipped_windows", [])
        ]

        written: list[Path] = []
        errors: list[tuple[str, str]] = []
        unchanged: list[str] = []

        def collect(agent: PipelineAgent, done) -> None:
            written.extend(
                Path(path) for path in done or [] if Path(path) not in written
            )
            errors.extend(getattr(agent, "apply_errors", []) or [])
            unchanged.extend(getattr(agent, "unchanged_paths", []) or [])

        ops = [
            item for item in items
            if item.get("kind") in self.FILE_OP_KINDS
        ]
        if ops:
            collect(self, self.apply_code_items(ops, root))

        groups: dict[str | None, list[dict]] = {}
        for item in items:
            if item.get("kind") != "code":
                continue
            kind = self.agent_kind_for_path(item.get("path") or "")
            groups.setdefault(kind if kind in self.AGENTS else None, []).append(item)

        for kind, group in groups.items():
            agent = self if kind is None else self._agent(kind, root)
            if kind is not None:
                print(
                    f"[Multi] {len(group)} part(s) for {self.label(kind)} files -> "
                    f"{agent.__class__.__name__}"
                )
            done = (
                self.apply_code_items(group, root)
                if agent is self
                else agent.apply_items(group, root)
            )
            collect(agent, done)

        images = [item for item in items if item.get("kind") == "image"]
        if images:
            self.apply_errors, self.unchanged_paths = [], []
            collect(self, self.apply_image_items(images, root))

        if isinstance(tests, TestLedger):
            changed, problems = tests.apply_reply(items)
            self.tests_updated += changed
            errors.extend(("(tests)", problem) for problem in problems)
        elif tests is not None:
            fresh: dict[str, list[dict]] = {}
            for item in items:
                if item["kind"] == "test" and item["body"].strip():
                    fresh.setdefault(item["path"], []).append(item)
            tests.update(fresh)
            self.tests_updated += sum(len(group) for group in fresh.values())

        self.apply_errors = skipped + refused + errors
        self.unchanged_paths = unchanged
        return written

    def _folder_context(
        self,
        root: Path,
        target_path: Path | None,
        include_source: bool,
        include_cascade: bool,
        error_text: str = "",
    ) -> str:
        context = super()._folder_context(
            root, target_path, include_source, include_cascade, error_text
        )
        kinds = self.project_kinds(root)
        notes = []

        if len(kinds) > 1:
            notes.append(
                "### Checks\nEvery check runs the checks of each language in the "
                "folder: " + ", ".join(self.label(kind) for kind in kinds)
                + ". Each one runs its own entry point and the tests of its files."
            )

        if "go" in kinds:
            go = self._agent("go", root)
            module = go._module_path(root)
            if module:
                notes.append(
                    f"### Go module\nmodule {module} (from go.mod): import a project "
                    f"package as \"{module}/<folder>\"; the package in the project "
                    f"folder itself is \"{module}\"."
                )
            else:
                notes.append(
                    f"### Go module\nThere is no go.mod yet: it will be created as "
                    f"`module {go.module}` before the first build, so import project "
                    f"packages as \"{go.module}/<folder>\". Do not write go.mod or "
                    "go.sum yourself."
                )

        versions = getattr(self.bot, "docker_versions", None) or {}
        if self.docker_on and versions:
            notes.append(
                "### Runtime versions\nSet by the user for this run, so the "
                "docker/<lang>-version.txt files are not used for them: "
                + ", ".join(f"{self.label(kind)} {ver}" for kind, ver in versions.items())
                + "."
            )

        return "\n\n".join([context, *notes]) if context else "\n\n".join(notes)

    def _docker_refused(
        self, items: list[dict]
    ) -> tuple[list[dict], list[tuple[str, str]]]:
        root = Path(self.base_dir)
        kinds = set(self.project_kinds(root)) if root.is_dir() else set()

        for item in items:
            kind = self.agent_kind_for_path(item.get("path") or "")
            if kind in self.CHECK_AGENTS:
                kinds.add(kind)

        image_kinds = docker_multi.image_kinds(kinds)
        allowed = list(dict.fromkeys(
            name
            for kind in image_kinds
            for name in docker_env.allowed_files(kind)
        ))

        kept, refused = [], []
        for item in items:
            path = str(item.get("path") or "")
            if not path or not docker_env.is_docker_path(path):
                kept.append(item)
                continue

            args = (item.get("kind", "code"), item.get("op"), item.get("hier"))
            problems = [
                docker_env.docker_path_problem(path, kind, *args)
                for kind in (image_kinds or [None])
            ]
            if any(problem is None for problem in problems):
                kept.append(item)
                continue

            name = Path(path.replace("\\", "/")).name
            if image_kinds and name not in allowed:
                labels = ", ".join(self.label(kind) for kind in image_kinds)
                problem = (
                    f"{path} can't be written: docker/ is reserved for environment "
                    f"files, and for this project ({labels}) only "
                    + ", ".join(f"docker/{filename}" for filename in allowed)
                    + " may be written there"
                )
            else:
                problem = next(
                    (
                        problem
                        for kind, problem in zip(image_kinds, problems)
                        if name in docker_env.allowed_files(kind)
                    ),
                    problems[0],
                )

            print(f"[Docker] Refused: {problem}")
            refused.append((path, problem))

        return kept, refused

    def _docker_runner(self, root: Path):
        if not self.docker_on:
            return None, ""
        kinds = self._kinds or self.project_kinds(root)
        return docker_multi.project_runner(
            kinds, root, self._session_dir() / "docker",
            getattr(self.bot, "docker_versions", None) or None,
        )

    def _run_check(
        self,
        root: Path,
        target_path: Path | None,
        ledger,
        timeout: int,
    ):
        self._kinds = self.project_kinds(root)
        docs = [
            kind
            for kind in self.project_kinds(root, checked_only=False)
            if kind not in self.CHECK_AGENTS
        ]
        print(
            "\n[Multi] Checked languages: "
            + (", ".join(self.label(kind) for kind in self._kinds) or "none")
            + (
                "; documents (not run): " + ", ".join(self.label(kind) for kind in docs)
                if docs else ""
            )
        )
        return super()._run_check(root, target_path, ledger, timeout)

    def _lean_target(
        self, root: Path, target_path: Path | None
    ) -> Path | None:
        if (
            target_path is not None
            and target_path.suffix == ".lean"
            and target_path.exists()
        ):
            return target_path

        files = sorted(
            (path for path in self.project_files(root) if path.suffix == ".lean"),
            key=lambda path: (len(path.relative_to(root).parts), str(path)),
        )
        mains = [
            path for path in files
            if self.LEAN_MAIN_RE.search(
                path.read_text(encoding="utf-8", errors="replace")
            )
        ]
        return (mains or files or [None])[0]

    def _has_entry(
        self,
        kind: str,
        sub: PipelineAgent,
        root: Path,
        target: Path | None,
        tests: dict,
    ) -> tuple[bool, Path | None]:
        if kind == "lean":
            lake = (
                (root / "lakefile.lean").exists()
                or (root / "lakefile.toml").exists()
            )
            target = self._lean_target(root, target)
            return lake or target is not None, target

        try:
            found = sub._find_entry(root, target, tests) is not None
        except Exception as exc:
            print(
                f"[Multi] {self.label(kind)}: could not look for an entry point "
                f"({exc})."
            )
            found = False

        return found or bool(tests), target

    def _check_project(
        self,
        root: Path,
        target_path: Path | None,
        tests: dict[str, list[dict]],
        timeout: int,
    ):
        kinds = self._kinds or self.project_kinds(root)
        check = {
            "entry_failed": False,
            "failed_ids": set(),
            "suite_failed": False,
        }
        self.last_check = check
        self.last_test_results = []

        if not kinds:
            print(
                "\n[Multi] No language to run in the folder (documents only); "
                "the check passes."
            )
            return True, ""

        groups: dict[str, dict[str, list[dict]]] = {}
        for rel, items in tests.items():
            kind = self._kind_of(rel, kinds)
            if kind is not None:
                groups.setdefault(kind, {})[rel] = items

        active = []
        for kind in kinds:
            sub = self._agent(kind, root)
            target = (
                target_path
                if target_path is not None
                and self._kind_of(target_path, kinds) == kind
                else None
            )
            runnable, target = self._has_entry(
                kind, sub, root, target, groups.get(kind, {})
            )
            if runnable:
                active.append((kind, sub, target))
            else:
                print(
                    f"[Multi] {self.label(kind)}: no entry point and no tests; "
                    "not checked."
                )

        if not active:
            print(f"\n[Pipeline] {self.NO_ENTRY_MESSAGE}")
            check["entry_failed"] = True
            return False, self.NO_ENTRY_MESSAGE

        in_docker = safe_run.current_runner() is not None
        errors = []

        for kind, sub, target in active:
            print(f"\n[Multi] ----- {self.label(kind)} check -----")
            sub.last_check, sub.last_test_results = None, []
            ok, error_text = sub._check_project(
                root, target, groups.get(kind, {}), timeout
            )
            info = sub.last_check or {
                "entry_failed": not ok,
                "failed_ids": set(),
                "suite_failed": False,
            }

            check["entry_failed"] |= bool(info.get("entry_failed"))
            check["failed_ids"] |= set(info.get("failed_ids") or ())
            check["suite_failed"] |= bool(info.get("suite_failed"))
            self.last_test_results += list(sub.last_test_results or [])

            if not ok:
                if in_docker:
                    error_text = (
                        (error_text or "") + docker_env.missing_hint(kind, error_text)
                    )
                errors.append((kind, (error_text or "(no output)").rstrip()))

        if not errors:
            return True, ""
        if len(active) == 1:
            return False, errors[0][1]

        return False, "\n\n".join(
            f"### {self.label(kind)} check failed\n{text}"
            for kind, text in errors
        )

    def _environment_failure(self, error_text: str) -> bool:
        return any(
            pattern.search(error_text or "")
            for cls in self.CHECK_AGENTS.values()
            for pattern in cls.ENV_FAILURE_PATTERNS
        )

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
        acceptance_tests: list[str | Path] | None = None,
        **_ignored,
    ) -> bool:
        root, rel_file = self.split_target(target_filename, folder_name)
        self.base_dir = root
        root.mkdir(parents=True, exist_ok=True)
        target_path = self._resolve(rel_file, root) if rel_file else None
        self._agents, self._kinds = {}, []

        return await self._run_check_loop(
            task=task,
            root=root,
            target_path=target_path,
            max_extra_rounds=max_rounds,
            extra_prompt=extra_prompt,
            include_source=include_source,
            include_cascade=include_cascade,
            timeout=timeout,
            del_chat_after_finish=del_chat_after_finish,
            resume_url=resume_url,
            acceptance_tests=acceptance_tests,
        )
