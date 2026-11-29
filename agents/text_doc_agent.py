from pathlib import Path

from agents.pipeline_agent import PipelineAgent


class TextDocAgent(PipelineAgent):
    """
    Shared base of the agents for document types with no structure to locate:
    MarkdownAgent (agents/md_agent.py) and TextAgent (agents/txt_agent.py).
    One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder (created if missing); every file the LLM
                        creates/changes is relative to it.
      target_filename : optional file (relative to folder_name, or a full path)
                        whose full text is always in the prompt; created by the
                        LLM if missing.

    Edits are whole files only - no structure helper, no %%% hierarchy paths:
        ### This is a newfile code:docs/guide.md     a new file
        ### This is a modified code:docs/guide.md    the complete new file
        ### This is an added code:docs/guide.md      text appended at the end
    A part with a hierarchy path (or a deleted part) is refused and reported
    back to the LLM; the other parts are still applied.

    Flow (PipelineAgent._run_rounds): each round sends the folder structure, the
    target file and as many other project files as fit in CONTEXT_CHARS, applies
    the reply, then asks again with the files as they are now - for up to
    max_rounds rounds, or until the LLM sends "### task finished:". Nothing is
    built or run.

    Subclasses set AGENT_PROMPT, PROJECT_EXTS and KIND (shown in the prompt).
    """

    KIND = "document"
    OUTLINE_EXTS: tuple = ()
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {".venv", "venv", ".mypy_cache", ".pytest_cache",
                                           "build", "dist"}
    CONTEXT_CHARS = 40_000      # project files pasted into one prompt (target file first)

    START_NOTE = ("This message holds the task: answer it now in the reply format "
                  "(one window per file), not with OK.")
    NEXT_ROUND_NOTE = ("Round {i} of {n}. The files above already hold every change you "
                       "sent so far. Continue the task: send only the files that still "
                       "need changes (complete files), or ### task finished if nothing "
                       "is left to do.")

    # ------------------------------------------------------------------
    # Reply -> files
    # ------------------------------------------------------------------
    def _apply_whole_files(self, solution: str, root: Path) -> list[Path]:
        """
        Inputs: solution (str) - LLM reply; root (Path) - resolved project folder.
        Output: list[Path] - files written. Whole-file parts (newfile, modified
        without a hierarchy, added at the end) are applied with apply_code_items;
        parts with a hierarchy path, deleted parts and windows without a header
        are refused. Afterwards self.apply_errors lists every refused part, so
        _ask_apply sends them back. Test windows are ignored.
        """
        items = self.parse_code_reply(solution)
        skipped = [("", f"window: {line} can't be applied ({reason}), so it was skipped; "
                        "resend it with a header copied exactly from HEADERS.")
                   for line, reason in getattr(self, "skipped_windows", [])]
        written = self.apply_items(items, root)            # sets self.apply_errors
        self.apply_errors = skipped + list(self.apply_errors)
        return written

    def apply_items(self, items: list[dict], root: Path) -> list[Path]:
        """
        Inputs: items (list[dict]) - parse_code_reply() items; root (Path) - resolved
        project folder.
        Output: list[Path] - files written. This file type's edit rule: whole-file parts
        (newfile, modified without a hierarchy, added at the end) are applied with
        apply_code_items; parts with a hierarchy path and deleted parts are refused, and
        only "code" items are used (no tests, file operations or images). Afterwards
        self.apply_errors lists every refused or failed part.
        """
        refused = []
        for it in items:
            if it["kind"] == "code" and (it["op"] == "deleted" or it["hier"]):
                refused.append((it["path"], (
                    f"'{it['op']} code' with a %%% path was NOT applied: {self.KIND} files "
                    "have no sections to locate. Send the complete file with "
                    f"'### This is a modified code:{it['path']}' (or text to append with "
                    f"'### This is an added code:{it['path']}').")))
        whole = [it for it in items if it["kind"] == "code"
                 and it["op"] != "deleted" and not it["hier"]]
        written = self.apply_code_items(whole, root)       # resets self.apply_errors
        self.apply_errors = refused + list(self.apply_errors)
        return written

    # ------------------------------------------------------------------
    # Prompt
    # ------------------------------------------------------------------
    def _files_block(self, root: Path, target_path: Path | None) -> str:
        """
        Inputs: root (Path) - project folder; target_path (Path|None).
        Output: str - the full text of the target file and of the run's input
        files (bot.context_files, always sent), then of the other project files
        (PROJECT_EXTS, Ignore list applied) until CONTEXT_CHARS is reached; the
        files left out are named, so the LLM can ask for them. A missing target
        is stated explicitly.
        """
        parts, used, left_out = [], 0, []
        first = self._context_paths(root)           # the run's input files, any type
        if target_path is not None and target_path.is_file():
            first = [target_path] + [f for f in first if f != target_path]
        files = first + [f for f in self.project_files(root) if f not in first]
        if target_path is not None:
            if not target_path.is_file():
                parts.append(f"### Target file `{self._rel(target_path, root)}`\n"
                             "It does not exist yet: create it with "
                             "'### This is a newfile code'.")
        for f in files:
            text = f.read_text(encoding="utf-8", errors="replace")
            block = (f"### Current content of `{self._rel(f, root)}`\n"
                     + (text if text.strip() else "[THIS FILE IS EMPTY]"))
            if used and used + len(block) > self.CONTEXT_CHARS and f not in first:
                left_out.append(self._rel(f, root))
                continue
            parts.append(block)
            used += len(block)
        if left_out:
            parts.append("Not included (message size): " + ", ".join(left_out)
                         + ". Ask with '### extra file needed' if you need them.")
        return "\n\n".join(parts)

    def _round_prompt(self, i: int, n: int, task: str, root: Path,
                      target_path: Path | None, extra_prompt: str | None) -> str:
        """
        Inputs: i (int) - round number (1-based); n (int) - number of rounds;
        task (str); root (Path); target_path (Path|None); extra_prompt (str|None).
        Output: str - round i's prompt, read from disk now (so it holds every
        earlier round's edits): folder structure, file contents, the task and
        what to do this round.
        """
        files = self.project_files(root)
        exts = "/".join(self.PROJECT_EXTS)
        parts = [extra_prompt.strip()] if extra_prompt else []
        parts.append("### Structure of the target folder (paths relative to it)\n"
                     + self._folder_cascade(root, with_outlines=False)
                     + ("" if files else f"\n(no {exts} files yet: create what the task "
                                         "needs with '### This is a newfile code')"))
        block = self._files_block(root, target_path)
        if block:
            parts.append(block)
        if i == 1:
            parts += [f"### Task\n{task.strip()}", self.START_NOTE]
        else:
            parts += [f"### Task (for reference)\n{task.strip()}",
                      self.NEXT_ROUND_NOTE.format(i=i, n=n)]
        return "\n\n".join(parts) + "\n"

    # ------------------------------------------------------------------
    # The pipeline
    # ------------------------------------------------------------------
    async def run(
        self,
        task: str,
        target_filename: str | Path | None = None,
        folder_name: str | Path | None = None,
        max_rounds: int = 3,
        max_extra_rounds: int = 3,
        extra_prompt: str | None = None,
        del_chat_after_finish: bool = False,
        resume_url: str | None = None,
        **_ignored,
    ) -> bool:
        """
        Inputs: task (str); target_filename (str|Path|None) - file whose text is in
        every prompt (relative to folder_name, or a full path); folder_name
        (str|Path|None) - project folder, created if missing (default: the target
        file's folder); max_rounds (int) - modification rounds; max_extra_rounds
        (int) - cap on consecutive extra-file requests per round; extra_prompt
        (str|None); del_chat_after_finish (bool); resume_url (str|None); other
        keyword arguments of the code agents (timeout, include_source, ...) are
        accepted and ignored.
        Output: bool - True when every round was applied or the LLM sent
        "### task finished:"; False if a round stopped or changed no file.
        """
        if not (task or "").strip():
            raise ValueError("a task is required")
        if max_rounds < 1 or max_extra_rounds < 0:
            raise ValueError("max_rounds must be >= 1 and max_extra_rounds >= 0")
        root, rel_file = self.split_target(target_filename, folder_name)
        self.base_dir = root                      # paths the LLM writes stay inside it
        root.mkdir(parents=True, exist_ok=True)
        target_path = self._resolve(rel_file, root) if rel_file else None
        if target_path is not None and target_path.suffix.lower() not in self.PROJECT_EXTS:
            print(f"[{self.KIND}] Note: {target_path.name} is not a "
                  f"{'/'.join(self.PROJECT_EXTS)} file; it is edited as text anyway.")

        return await self._run_rounds(
            title=root.name or str(root),
            search_root=root,
            make_prompt=lambda i: self._round_prompt(i, max_rounds, task, root,
                                                     target_path, extra_prompt),
            apply=lambda solution: self._apply_whole_files(solution, root),
            max_rounds=max_rounds, max_extra_rounds=max_extra_rounds,
            del_chat_after_finish=del_chat_after_finish, resume_url=resume_url,
        )
