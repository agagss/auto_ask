import re
import textwrap
from difflib import SequenceMatcher
from pathlib import Path

from agents.pipeline_agent import PipelineAgent
from local.document_manager.latex_helper import LatexHelper
from llm.protocols.latex_protocol import LATEX_AGENT_PROMPT


class LatexAgent(PipelineAgent):
    """
    Document (LaTeX) agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      target_filename : the .tex file to extend (relative to folder_name, or a
                        full path; created if missing). Optional: without it
                        no file is sent and the LLM writes new .tex files
                        into folder_name.
      folder_name     : its folder (or the output folder), also the chat-title suffix.

    Flow: send hierarchy + source -> apply reply -> repeat on the new file, for
    up to max_rounds rounds (or until the LLM sends "### task finished:").
    The document is never compiled.

    Edits are located by hierarchy path (as shown in the tree sent to the LLM),
    never by line numbers:
        ### This is a modified code: f.tex%%%[[section, A], [theorem, T]] ###
        ### This is a added code: f.tex%%%[[section, A]] ###
        ### This is a newfile code: f.tex
    A reply may hold one window with every part (the LaTeX prompt's format) or
    one window per part (the combined all-language format); both are read.
    """

    AGENT_PROMPT = LATEX_AGENT_PROMPT

    # Any "### label: spec" line, optionally commented out with "%".
    # Whether the label is a real header is decided by header_kind().
    HEADER_RE = re.compile(
        r"^[ \t%]*###[ \t]*([^:\r\n]+?)[ \t]*:[ \t]*([^\r\n]*)$",
        re.MULTILINE,
    )
    HEADER_PHRASES = {
        "this is a modified code": "document",
        "this is a added code": "added",
        "this is a newfile code": "newfile",
    }
    HEADER_MIN_SIMILARITY = 0.90

    # First '''...''' block anywhere in a body, with optional "%" prefixes.
    README_ANYWHERE_RE = re.compile(
        r"(?:^[ \t]*%+[ \t]*)?'''(.*?)(?:%+[ \t]*)?'''[ \t]*\r?\n?",
        re.DOTALL | re.MULTILINE,
    )

    @classmethod
    def header_kind(cls, label: str) -> str | None:
        """
        Inputs: label (str) - text between ### and the first colon.
        Output: "document" | "added" | "newfile" for the canonical phrase the
        label resembles (similarity > HEADER_MIN_SIMILARITY, case and spacing
        ignored); None if it resembles none of them.
        """
        label = " ".join(label.lower().split())
        score, kind = max(
            (SequenceMatcher(None, label, phrase).ratio(), kind)
            for phrase, kind in cls.HEADER_PHRASES.items()
        )
        return kind if score > cls.HEADER_MIN_SIMILARITY else None

    @staticmethod
    def _hierarchy_instructions(fname: str) -> str:
        """
        Inputs: fname (str) - target file name.
        Output: str - per-round instructions for hierarchy-path headers.
        """
        return (
            "Locate every edit with the hierarchy path of the tree above, "
            "never with line numbers. Copy titles exactly as shown: tree node "
            "`[section, Analysis]` becomes [section, Analysis]; an untitled "
            "environment such as `proof` becomes [proof].\n"
            f"- Replace a node: ### This is a modified code: {fname}"
            "%%%[[section, A], [subsection, B]] ###\n"
            "  The body is the COMPLETE new node, including its \\section{...} "
            "line or its \\begin{...}/\\end{...}.\n"
            f"- Insert AFTER a node, inside the same parent: ### This is a "
            f"added code: {fname}%%%[[section, A], [theorem, T]] ###\n"
            "  Use %%%[] to append at the end of the document body.\n"
            f"- New file: ### This is a newfile code: {fname}\n"
            "Put the ''' README ''' directly under the header, before any "
            "LaTeX. Do not comment out the ### header or the ''' README.\n"
        )

    # ------------------------------------------------------------------
    # Parse reply
    # ------------------------------------------------------------------
    def parse_document_agent_response(self, text: str) -> list[dict]:
        """
        Inputs: text (str) - LLM reply following the LaTeX agent prompt.
        Output: list[dict] in reply order, each
            {"kind": "document"|"added"|"newfile", "path", "hierarchy":
             list[str]|None, "readme", "body"}
        "document" = modified code, "added" = added code. hierarchy None means
        no locator (whole file / end of document).
        Every code window is read (the task-checklist window is dropped first,
        control windows are skipped); a reply without fences is read as one
        window. Within a window each header opens a part that runs to the next
        header or the window's end, so a part never spills into the next window.
        """
        text = self.split_checklist(text)[0]
        windows = self.extract_windows(text) or [self.extract_code_window(text)]

        blocks = []
        for window in windows:
            if self.control_window(window):
                continue
            matches = [m for m in self.HEADER_RE.finditer(window)
                       if self.header_kind(m.group(1))]
            blocks += [
                (m, window[m.end(): matches[i + 1].start() if i + 1 < len(matches)
                           else len(window)])
                for i, m in enumerate(matches)
            ]

        if not blocks:
            print("[Agent] No document or new-file headers found.")
            return []

        items = []
        for m, raw_body in blocks:
            kind = self.header_kind(m.group(1))
            spec = re.sub(r"\s*###\s*$", "", m.group(2).strip())
            if "'''" in spec:  # README on the header line
                spec, raw_body = self.split_header_spec(spec, raw_body)

            path, _, rest = spec.partition("%%%")
            path, rest = path.strip(), rest.strip()
            if not path or (kind == "newfile" and rest) \
                    or (rest and not rest.startswith("[")):
                print(f"[Agent] Malformed {kind} header: {spec!r}")
                continue

            raw_body = raw_body.strip("\r\n")
            r = self.README_ANYWHERE_RE.search(raw_body)
            if r:
                readme = r.group(1).strip()
                body = raw_body[:r.start()] + raw_body[r.end():]
            else:
                readme, body = "", raw_body

            items.append({
                "kind": kind,
                "path": path,
                "hierarchy": self.parse_hierarchy(rest) if rest else None,
                "readme": readme,
                "body": body.lstrip("\r\n"),
            })
        return items

    # ------------------------------------------------------------------
    # Apply
    # ------------------------------------------------------------------
    def apply_document_modifications(self, items: list[dict],
                                     target_path: str | Path | None = None,
                                     root: str | Path | None = None) -> list[str]:
        """
        Inputs: items (list[dict]) - output of parse_document_agent_response();
        target_path (str|Path|None) - the .tex file being edited, or None when
        there is no target file; root (str|Path|None) - folder every path is
        relative to (default: target_path's folder; required without a target).
        Output: list[str] - files written. "document" replaces the node at its
        hierarchy path (no path = whole file); "added" inserts after that node
        (no path = end of the document body); "newfile" creates the file. Each
        edit is applied to the current text, so later paths see earlier edits.
        Paths that cannot be found are skipped. Every edit is written to the
        file as soon as it applies (write_lines: recorded in the file history at
        once). Raises ValueError if neither target_path nor root is given.
        """
        if target_path is None and root is None:
            raise ValueError("apply_document_modifications needs target_path or root")
        target_path = Path(target_path).resolve() if target_path is not None else None
        root = Path(root).resolve() if root is not None else target_path.parent
        self.base_dir = root

        modified: list[str] = [str(p) for p in self.apply_new_files(items)]

        by_path: dict[Path, list[dict]] = {}
        for it in items:
            if it.get("kind") not in ("document", "added"):
                continue
            p = Path(it["path"])
            resolved = (target_path if target_path is not None and p.name == target_path.name
                        else (root / p).resolve())
            if resolved != root and root not in resolved.parents:
                self._apply_error(it["path"], f"the path escapes {root}, so this part "
                                              "was NOT applied.")
                continue
            by_path.setdefault(resolved, []).append(it)

        for path, sections in by_path.items():
            old_text = path.read_text(encoding="utf-8") if path.exists() else ""
            text = old_text
            on_disk = old_text          # what the file holds now ("" = missing or empty)

            for s in sections:
                body, hier = s["body"].strip("\n"), s["hierarchy"]

                if s["kind"] == "document" and not hier:
                    text = body + "\n"
                else:
                    tree = LatexHelper(tex_source=text).build_cascade_structure(
                        return_type="nested")
                    if not hier:
                        pos = tree["end"]
                        text = text[:pos] + "\n\n" + body + text[pos:]
                    else:
                        node = LatexHelper.find_node(tree, hier)
                        if node is None:
                            self._apply_error(self._rel(path, root), (
                                f"{self._hier_text(hier)} was not found in it (copy the "
                                "titles exactly from its structure tree), so this part "
                                "was NOT applied."))
                            continue
                        if s["kind"] == "document":
                            text = text[:node["start"]] + body + text[node["end"]:]
                        else:
                            text = text[:node["end"]] + "\n\n" + body + text[node["end"]:]

                if text != on_disk:     # each edit written as soon as it applies
                    self.write_lines(path, text.splitlines(keepends=True))
                    on_disk = text

            if text == old_text:
                print(f"[Parser] {path.name}: no changes.")
                if hasattr(self, "unchanged_paths"):
                    self.unchanged_paths.append(self._rel(path, root))
                continue

            modified.append(str(path))

        return modified

    # Shared-parser op -> this agent's item kind (see parse_document_agent_response).
    KIND_FOR_OP = {"modified": "document", "added": "added", "newfile": "newfile"}

    def apply_items(self, items: list[dict], root: Path) -> list[Path]:
        """
        Inputs: items (list[dict]) - parse_code_reply() items for .tex files (the shared
        header format: path%%%[[section, A], [theorem, T]]); root (Path) - resolved
        project folder.
        Output: list[Path] - files written. This file type's edit rule: each part is
        located by its hierarchy path in the LaTeX structure tree and applied with
        apply_document_modifications (modified = replace that node, no path = the whole
        file; added = insert after it, no path = end of the document; newfile = create).
        A "deleted" part is refused. self.apply_errors lists every part not applied
        (node not found, path outside the folder); self.unchanged_paths the files left
        exactly as they were.
        """
        self.apply_errors, self.unchanged_paths = [], []
        doc_items = []
        for it in items:
            if it.get("kind") != "code":
                continue
            kind = self.KIND_FOR_OP.get(it.get("op"))
            if kind is None:
                self._apply_error(it["path"], (
                    "'deleted code' is not applied to a LaTeX file: replace the node with "
                    "'### This is a modified code:' instead, or delete the whole file."))
                continue
            doc_items.append({"kind": kind, "path": it["path"],
                              "hierarchy": it.get("hier") or None, "readme": "",
                              "body": it.get("body", "")})
        written = self.apply_document_modifications(doc_items, root=root)
        return [Path(p) for p in written]

    # ------------------------------------------------------------------
    # The pipeline
    # ------------------------------------------------------------------
    def _round_prompt(self, target_path: Path, include_source: bool,
                      extra_prompt: str | None) -> str:
        """
        Inputs: target_path (Path) - the .tex file; include_source (bool);
        extra_prompt (str|None) - task text and extra instructions.
        Output: str - this round's prompt, built from the file as it is on disk
        now (so it contains every earlier round's edits).
        """
        if not target_path.is_file():
            raise RuntimeError(f"Target LaTeX file is missing: {target_path}")

        tex_source = target_path.read_text(encoding="utf-8")
        tree = LatexHelper(tex_source=tex_source).build_cascade_structure(return_type="tree")
        tree = (tree if isinstance(tree, str) else "").strip()
        print(f"[LaTeX] Read {target_path.name} ({len(tex_source)} chars); hierarchy:")
        print(tree or "(empty document)")

        hints = self._hierarchy_instructions(target_path.name)
        if not tex_source.strip():
            source_block = ("### Current source\n"
                            "[THE FILE IS EMPTY: create its complete content with "
                            f"### This is a modified code: {target_path.name} "
                            "(no %%% part).]\n" + hints)
        elif include_source:
            source_block = ("### Current source\n"
                            "Latest version, including all earlier rounds' edits.\n"
                            f"{hints}{tex_source}\n")
        else:
            source_block = ("The complete LaTeX source is not provided.\n"
                            "Use the latest document hierarchy.\n" + hints)

        parts = [textwrap.dedent(f"""\
            You are an expert LaTeX document editor.

            ### Target document

            {target_path.name}

            Use exactly this file name in modification headers.

            ### Current document hierarchy

            {tree or "(empty document)"}

            {source_block}

            ### Objective

            Extend, deepen, and improve the CURRENT version of the document.
            Build on the latest version on disk; do not revert earlier edits.

            1. Expand sections, add deeper subsections, definitions, examples,
            remarks, lemmas, theorems and proofs where appropriate. Avoid
            repetition and unnecessary new sections.

            2. Add a concise "Related sections" paragraph at the end of every
            definition block, linking only genuinely related items with unique
            labels and valid \\ref or \\hyperref targets.

            ### Response requirements

            Use the established document-agent response format and the required
            modification headers. Preserve unrelated content.
            If the document is already complete, reply with
            ### task finished: {{one-line summary}} instead.
            """)]
        if extra_prompt:
            parts.append(extra_prompt.strip())
        return "\n\n".join(parts)

    def _no_target_prompt(self, round_no: int, extra_prompt: str | None) -> str:
        """
        Inputs: round_no (int) - 1-based round number; extra_prompt (str|None) -
        task text and extra instructions.
        Output: str - this round's prompt when there is no target file: no file
        source or hierarchy is sent. Round 1 asks for new .tex files (newfile
        headers, paths relative to the output folder); later rounds ask to
        extend the files written so far, located by the hierarchy of the LLM's
        own earlier replies.
        """
        headers = (
            "- New file: ### This is a newfile code: <name>.tex\n"
            "  (a plain file name or a path relative to the output folder)\n"
            "- Replace a node of a file you wrote: ### This is a modified code: "
            "<name>.tex%%%[[section, A], [subsection, B]] ###\n"
            "  The body is the COMPLETE new node, including its \\section{...} "
            "line or its \\begin{...}/\\end{...}.\n"
            "- Insert AFTER a node, inside the same parent: ### This is a added "
            "code: <name>.tex%%%[[section, A], [theorem, T]] ###\n"
            "  Use %%%[] to append at the end of the document body.\n"
            "Locate edits with hierarchy paths (section/environment titles copied "
            "exactly as you wrote them), never with line numbers. Put the ''' README "
            "''' directly under the header, before any LaTeX. Do not comment out the "
            "### header or the ''' README.\n"
        )
        if round_no == 1:
            objective = (
                "No target document is given. Write the LaTeX document(s) the task "
                "asks for as new files.")
        else:
            objective = (
                "Extend, deepen, and improve the .tex files you wrote in the earlier "
                "rounds (their source is not re-sent: build on your earlier replies; "
                "do not revert earlier edits).")

        parts = [
            "You are an expert LaTeX document editor.",
            "### Objective\n\n" + objective + "\n\n" + textwrap.dedent("""\
                1. Expand sections, add deeper subsections, definitions, examples,
                remarks, lemmas, theorems and proofs where appropriate. Avoid
                repetition and unnecessary new sections.

                2. Add a concise "Related sections" paragraph at the end of every
                definition block, linking only genuinely related items with unique
                labels and valid \\ref or \\hyperref targets."""),
            "### Modification headers\n\n" + headers,
            textwrap.dedent("""\
                ### Response requirements

                Use the established document-agent response format and the required
                modification headers. Preserve unrelated content.
                If the document is already complete, reply with
                ### task finished: {one-line summary} instead."""),
        ]
        if extra_prompt:
            parts.append(extra_prompt.strip())
        return "\n\n".join(parts)

    async def run(
        self,
        task: str,
        target_filename: str | Path | None = None,
        folder_name: str | Path | None = None,
        search_root: str | Path | None = None,
        max_rounds: int = 3,
        max_extra_rounds: int = 3,
        extra_prompt: str | None = None,
        include_source: bool = True,
        del_chat_after_finish: bool = False,
        resume_url: str | None = None,
    ) -> bool:
        """
        Inputs: task (str) - added to every round's prompt; target_filename
        (str|Path|None) - the .tex file (relative to folder_name, or a full
        path; created if missing). None/"" = no target file: no file is sent to
        the LLM and it writes new .tex files into folder_name (then folder_name
        and a task are required); folder_name (str|Path|None) - the target's
        folder (or the output folder without a target), also the chat-title
        suffix; search_root (str|Path|None) - where extra files are searched
        (default: that folder); max_rounds (int) - modification rounds;
        max_extra_rounds (int) - cap on consecutive extra-file requests per
        round; other inputs as in PipelineAgent._run_rounds.
        Output: bool - True if all rounds were applied or the LLM sent
        "### task finished:"; False if the pipeline stopped early.
        Raises ValueError for a non-.tex target, a missing folder or task
        without a target, or bad round limits.
        """
        if max_rounds < 1 or max_extra_rounds < 0:
            raise ValueError("max_rounds must be >= 1 and max_extra_rounds >= 0")
        folder, rel_file = self.split_target(target_filename, folder_name)

        if task and task.strip():
            extra_prompt = "### Task\n" + task.strip() + (
                "\n\n" + extra_prompt.strip() if extra_prompt else "")

        if rel_file is None:                       # no target file: nothing is sent
            if not folder_name:
                raise ValueError("without a target .tex file, folder_name (where the "
                                 "new document is written) is required")
            if not (task and task.strip()):
                raise ValueError("without a target .tex file, a task is required")
            root = folder
            root.mkdir(parents=True, exist_ok=True)
            self.base_dir = root
            print(f"[LaTeX] No target file; new .tex files go to {root}")

            def apply_free(solution: str) -> list[str]:
                """Inputs: solution (str). Output: list[str] - files the reply wrote."""
                return self.apply_document_modifications(
                    self.parse_document_agent_response(solution), root=root)

            return await self._run_rounds(
                title=Path(folder_name).name,
                search_root=Path(search_root).resolve() if search_root else root,
                make_prompt=lambda i: self._no_target_prompt(i, extra_prompt),
                apply=apply_free,
                max_rounds=max_rounds, max_extra_rounds=max_extra_rounds,
                del_chat_after_finish=del_chat_after_finish, resume_url=resume_url,
            )

        target_path = self._resolve(rel_file, folder)
        if target_path.suffix.lower() != ".tex":
            raise ValueError(f"Expected a .tex file, received: {target_path.name}")

        self.base_dir = target_path.parent
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if not target_path.exists():
            target_path.touch()
            print(f"[LaTeX] Created missing file: {target_path}")

        def apply(solution: str) -> list[str]:
            """Inputs: solution (str). Output: list[str] - files the reply wrote."""
            return self.apply_document_modifications(
                self.parse_document_agent_response(solution), target_path=target_path)

        return await self._run_rounds(
            title=Path(folder_name).name if folder_name else target_path.stem,
            search_root=(Path(search_root).resolve() if search_root
                         else target_path.parent),
            make_prompt=lambda i: self._round_prompt(target_path, include_source, extra_prompt),
            apply=apply,
            max_rounds=max_rounds, max_extra_rounds=max_extra_rounds,
            del_chat_after_finish=del_chat_after_finish, resume_url=resume_url,
        )
