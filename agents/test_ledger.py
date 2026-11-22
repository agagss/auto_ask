from collections.abc import Iterable
from pathlib import Path


class TestLedger:
    """
    Every test program of one run, so the LLM cannot grade its own work by
    quietly swapping a failing test for an easy one.

      * each test gets an id (#1, #2, ...) shown to the LLM with its results
      * a new `### Test case:{file}` window ADDS a test; it never replaces one
        (an identical resend is ignored)
      * `### Test case:{file}%%N` rewrites test #N, but only while it has never
        passed; once it has passed it is frozen
      * `### Test removed:N` (the window's content = the reason) drops test #N;
        a removal without a reason is refused; removals are kept in .removed
      * acceptance tests (files given by the user) can never be changed or removed
    """

    __test__ = False          # not a pytest test class, despite the name

    def __init__(self):
        """Inputs: none. Output: None. Starts with no tests."""
        self.tests: dict[int, dict] = {}
        self.removed: list[dict] = []
        self._next_id = 1

    def _new_id(self) -> int:
        """Inputs: none. Output: int - the next unused test id."""
        tid = self._next_id
        self._next_id += 1
        return tid

    def add_acceptance(self, files: Iterable[str | Path] | None) -> None:
        """
        Inputs: files (Iterable[str|Path]|None) - test program files written
        by the user (same form as the LLM's test programs: exit code 0 = pass).
        Output: None. Adds each as a read-only acceptance test. Raises
        FileNotFoundError for a file that cannot be read (a setup error, not
        something the LLM can fix).
        """
        for f in files or []:
            path = Path(f).expanduser().resolve()
            try:
                body = path.read_text(encoding="utf-8")
            except OSError as e:
                raise FileNotFoundError(f"acceptance test {f}: {e}") from e
            tid = self._new_id()
            self.tests[tid] = {"id": tid, "path": path.name, "body": body,
                               "acceptance": True, "passed_once": False,
                               "source": str(path)}

    def apply_reply(self, items: list[dict]) -> tuple[int, list[str]]:
        """
        Inputs: items (list[dict]) - ReplyProtocol.parse_code_reply() output;
        only "test" and "test_removed" items are used.
        Output: (changed, problems) - number of tests added or rewritten, and
        one message per test request that was refused (sent back to the LLM).
        """
        changed, problems = 0, []
        for it in items:
            if it["kind"] == "test":
                if not it["body"].strip():
                    continue                       # legacy header-only test
                rid = it.get("replaces")
                if rid is not None:
                    problem = self._rewrite(rid, it)
                    if problem:
                        problems.append(problem)
                    else:
                        changed += 1
                    continue
                if any(t["path"] == it["path"] and t["body"] == it["body"]
                       for t in self.tests.values()):
                    continue                       # resent unchanged
                tid = self._new_id()
                self.tests[tid] = {"id": tid, "path": it["path"], "body": it["body"],
                                   "acceptance": False, "passed_once": False}
                print(f"[Tests] Added test #{tid} for {it['path']}")
                changed += 1
            elif it["kind"] == "test_removed":
                problem = self._remove(it["id"], it.get("reason", ""))
                if problem:
                    problems.append(problem)
        return changed, problems

    def _rewrite(self, rid: int, item: dict) -> str | None:
        """
        Inputs: rid (int) - id of the test to rewrite; item (dict) - the new test.
        Output: str|None - why the rewrite was refused, or None when test
        #rid now holds the new program.
        """
        t = self.tests.get(rid)
        if t is None:
            return (f"Test #{rid} does not exist, so nothing was rewritten; send it as "
                    f"a new test with '### Test case:{item['path']}' (no %%).")
        if t["acceptance"]:
            return f"Test #{rid} is an acceptance test; it cannot be changed. Fix the code."
        if t["passed_once"]:
            return (f"Test #{rid} has passed before, so it is frozen and was NOT "
                    f"rewritten. Fix the code instead; if the test itself is wrong, "
                    f"remove it with '### Test removed:{rid}' plus the reason, and "
                    f"add a new test.")
        t["body"], t["path"] = item["body"], item["path"]
        print(f"[Tests] Rewrote test #{rid} ({item['path']})")
        return None

    def _remove(self, rid: int, reason: str) -> str | None:
        """
        Inputs: rid (int); reason (str) - why the LLM drops it.
        Output: str|None - why the removal was refused, or None when test
        #rid was removed (kept in self.removed with the reason).
        """
        t = self.tests.get(rid)
        if t is None:
            return f"Test #{rid} does not exist; nothing was removed."
        if t["acceptance"]:
            return f"Test #{rid} is an acceptance test; it cannot be removed."
        if not reason.strip():
            return (f"Test #{rid} was NOT removed: put the reason it is wrong or "
                    f"obsolete as the content of the '### Test removed:{rid}' window.")
        self.removed.append({**t, "reason": reason.strip()})
        del self.tests[rid]
        print(f"[Tests] Removed test #{rid} ({t['path']}): {reason.strip()[:200]}")
        return None

    def as_dict(self) -> dict[str, list[dict]]:
        """
        Inputs: none.
        Output: dict - {path under test: [test items]} in id order, the form
        _check_project()/run_tests() take; every item carries "id" and
        "acceptance".
        """
        out: dict[str, list[dict]] = {}
        for tid in sorted(self.tests):
            t = self.tests[tid]
            out.setdefault(t["path"], []).append(t)
        return out

    def ids(self) -> set[int]:
        """Inputs: none. Output: set[int] - ids of the current tests."""
        return set(self.tests)

    def mark_results(self, results: list[dict]) -> None:
        """
        Inputs: results (list[dict]) - run_tests() output ({"id", "passed", ...}).
        Output: None. Tests that passed are marked passed_once (frozen).
        """
        for r in results:
            t = self.tests.get(r.get("id"))
            if t is not None and r.get("passed"):
                t["passed_once"] = True

    def describe(self) -> str:
        """
        Inputs: none.
        Output: str - one line per test with its id, file and whether it can
        still be rewritten; "" when there are no tests.
        """
        lines = []
        for tid in sorted(self.tests):
            t = self.tests[tid]
            if t["acceptance"]:
                state = "acceptance test (cannot be changed or removed)"
            elif t["passed_once"]:
                state = "frozen (has passed; can only be removed, with a reason)"
            else:
                state = f"not passed yet (rewrite with ### Test case:{t['path']}%%{tid})"
            lines.append(f"#{tid} {t['path']}: {state}")
        return "\n".join(lines)

    def acceptance_text(self) -> str:
        """
        Inputs: none.
        Output: str - prompt section showing every acceptance test program
        in full; "" when there are none.
        """
        parts = [f"#{t['id']} `{t['path']}`:\n{t['body'].rstrip()}"
                 for t in self.tests.values() if t["acceptance"]]
        if not parts:
            return ""
        return ("### Acceptance tests (written by the user; run on every check; "
                "they must pass and can never be changed or removed)\n"
                + "\n\n".join(parts))
