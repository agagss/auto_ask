"""
apply_web_browser_check.py - a browser the web agent cannot start (not installed for
this Playwright version, Playwright missing, Docker unusable) now ends the run as an
environment problem with the install command, instead of a crash or a round sent to
the LLM.

Run it from the Agent Console folder (the one holding gui/, local/, agents/):

    python apply_web_browser_check.py            # check, then change the file
    python apply_web_browser_check.py --check    # only check that the edits fit

The edits are checked first; if one does not fit nothing is written. The old file is
kept as <file>.orig and the change is written as web_browser_check.patch next to
this script.
"""
import difflib
import json
import sys
from pathlib import Path

EDITS = json.loads(r"""{"agents/web_agent.py": [["import functools\nimport json\nimport re\nimport threading\n", "import functools\nimport json\nimport re\nimport sys\nimport threading\n"], ["    MAX_CONSOLE_LINES = 40\n    CONNECT_TIMEOUT_MS = 60_000           # connecting to the Playwright server in Docker\n", "    MAX_CONSOLE_LINES = 40\n    CONNECT_TIMEOUT_MS = 60_000           # connecting to the Playwright server in Docker\n\n    # A browser that cannot be started (not downloaded for this Playwright version,\n    # Playwright missing, Docker unusable) is not something the LLM can fix: the check\n    # fails with BROWSER_MISSING_MARK first, which ENV_FAILURE_PATTERNS matches, so the\n    # pipeline stops the run with the install command instead of asking the LLM.\n    BROWSER_MISSING_MARK = \"[Web] The browser for the page checks could not be started:\"\n    ENV_FAILURE_PATTERNS = (re.compile(r\"^\" + re.escape(BROWSER_MISSING_MARK), re.MULTILINE),)\n"], ["        try:\n            return browser_type.launch(headless=self.headless)\n        except Exception as e:\n            raise RuntimeError(f\"Could not launch {self.browser_name}: {e}\\n\"\n                               f\"Try: playwright install {self.browser_name}\") from e\n", "        try:\n            return browser_type.launch(headless=self.headless)\n        except Exception as e:\n            raise RuntimeError(\n                f\"Could not launch {self.browser_name}: {e}\\n\"\n                f\"Install it for this Python (the one running Agent Console):\\n\"\n                f\"    {sys.executable} -m playwright install {self.browser_name}\\n\"\n                \"(needed again after every Playwright update), or tick \\\"Run in Docker\\\" \"\n                \"to use the Playwright image instead.\") from e\n"], ["        if self._find_entry(root, target_path, tests) is None and not tests:\n            return super()._check_project(root, target_path, tests, timeout)\n        self._test_targets.clear()\n        with self._browser_session(root):\n            return super()._check_project(root, target_path, tests, timeout)\n", "        if self._find_entry(root, target_path, tests) is None and not tests:\n            return super()._check_project(root, target_path, tests, timeout)\n        self._test_targets.clear()\n        session = contextlib.ExitStack()\n        try:\n            session.enter_context(self._browser_session(root))\n        except RuntimeError as e:            # no browser: an environment problem\n            return self._browser_missing(e)\n        with session:\n            return super()._check_project(root, target_path, tests, timeout)\n\n    def _browser_missing(self, exc: Exception) -> tuple[bool, str]:\n        \"\"\"\n        Inputs: exc (Exception) - why the browser could not be started (_open_browser,\n        _browser_session).\n        Output: (False, text) - a failed check (an entry failure in self.last_check)\n        whose text starts with BROWSER_MISSING_MARK and says what to install, so the\n        pipeline ends the run as an environment problem (ENV_FAILURE_PATTERNS) rather\n        than sending it to the LLM or raising.\n        \"\"\"\n        text = f\"{self.BROWSER_MISSING_MARK}\\n{exc}\"\n        print(f\"\\n{text}\")\n        self.last_check = {\"entry_failed\": True, \"failed_ids\": set(), \"suite_failed\": False}\n        return False, text\n"]]}""")


def main() -> int:
    """
    Inputs: none (sys.argv: --check = only check).
    Output: int - exit code: 0 when applied (or already applied / check passed), 1 when
    an edit does not fit (nothing written then).
    """
    root = Path.cwd()
    check_only = "--check" in sys.argv[1:]
    plans, problems, done = {}, [], []
    for rel, pairs in EDITS.items():
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"{rel}: cannot read it ({exc})")
            continue
        if all(new in text for _, new in pairs):
            done.append(rel)
            continue
        new_text = text
        for n, (old, new) in enumerate(pairs, 1):
            count = new_text.count(old)
            if count != 1:
                first = next((line for line in old.splitlines() if line.strip()), "")
                problems.append(f"{rel}: edit {n} found {count} times (starts with: "
                                f"{first.strip()[:70]!r})")
                break
            new_text = new_text.replace(old, new, 1)
        else:
            plans[rel] = (text, new_text)
    for rel in done:
        print(f"{rel}: already applied")
    if problems:
        print("Nothing was changed - these edits do not fit this version of the files:")
        for p in problems:
            print("  - " + p)
        return 1
    if check_only:
        print(f"Check passed: {len(plans)} file(s) would be changed.")
        return 0
    patch = []
    for rel, (old_text, new_text) in plans.items():
        path = root / rel
        path.with_name(path.name + ".orig").write_text(old_text, encoding="utf-8")
        path.write_text(new_text, encoding="utf-8")
        patch += difflib.unified_diff(old_text.splitlines(keepends=True),
                                      new_text.splitlines(keepends=True),
                                      f"a/{rel}", f"b/{rel}")
        print(f"{rel}: changed (old file kept as {path.name}.orig)")
    if patch:
        out = Path(__file__).resolve().with_name("web_browser_check.patch")
        out.write_text("".join(patch), encoding="utf-8")
        print(f"The changes are in {out}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
