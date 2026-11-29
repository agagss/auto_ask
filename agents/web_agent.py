import contextlib
import functools
import json
import re
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from agents.pipeline_agent import PipelineAgent
from llm.protocols.web_protocol import WEB_AGENT_PROMPT

# Static import / dynamic import() specifiers in a script (relative ones are followed).
IMPORT_RE = re.compile(
    r"""(?:^|[\s;])(?:import|export)\s[^'"]*?from\s*['"]([^'"]+)['"]"""
    r"""|^\s*import\s*['"]([^'"]+)['"]"""
    r"""|\bimport\(\s*['"]([^'"]+)['"]\s*\)""",
    re.MULTILINE,
)
# A file with top-level import/export statements is an ES module.
ESM_RE = re.compile(r"""^\s*(?:export\s|import\s+[\w{*'"])""", re.MULTILINE)
# `### Browser test for index.html` / `### Browser test:index.html` -> `### Test case:index.html`
BROWSER_TEST_RE = re.compile(
    r"^([ \t]*)###[ \t]*browser[ \t]+test(?:[ \t]+case)?(?:[ \t]+for)?[ \t]*:?[ \t]*",
    re.IGNORECASE | re.MULTILINE,
)

HELPERS_URL = "autotest-helpers.js"

# Installed in the page as window.__autotest before every test (see WEB_TESTS_PROMPT).
HELPERS_JS = r"""
(() => {
  const KEY_CODES = { Enter: 13, Escape: 27, Tab: 9, Backspace: 8, Delete: 46, ' ': 32,
                      ArrowLeft: 37, ArrowUp: 38, ArrowRight: 39, ArrowDown: 40 };

  // AssertionError(message): Error subclass thrown by failed checks.
  class AssertionError extends Error {
    constructor(message) { super(message); this.name = 'AssertionError'; }
  }

  // show(value) -> string: JSON text of value (String(value) when not serialisable).
  const show = (v) => {
    try { const s = JSON.stringify(v); return s === undefined ? String(v) : s; }
    catch (e) { return String(v); }
  };
  // settle() -> Promise: resolves after pending tasks (handlers' follow-up work) ran.
  const settle = () => new Promise((r) => setTimeout(r, 0));
  // sleep(ms) -> Promise: resolves after ms milliseconds.
  const sleep = (ms = 0) => new Promise((r) => setTimeout(r, ms));
  // $(sel) -> Element: first match; throws AssertionError when nothing matches.
  const $ = (sel) => {
    const el = document.querySelector(sel);
    if (!el) throw new AssertionError(`no element matches ${show(sel)}`);
    return el;
  };
  // $$(sel) -> Element[]: every match (maybe empty).
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));
  // text(sel) -> string: trimmed textContent of the first match.
  const text = (sel) => $(sel).textContent.trim();
  // assert(cond, message) -> undefined: throws AssertionError(message) when cond is falsy.
  const assert = (cond, message = 'assertion failed') => {
    if (!cond) throw new AssertionError(message);
  };
  // assertEqual(got, want, message) -> undefined: deep compare by JSON, throws on mismatch.
  const assertEqual = (got, want, message = '') => {
    if (show(got) !== show(want)) {
      throw new AssertionError(`${message ? message + ': ' : ''}expected ${show(want)}, got ${show(got)}`);
    }
  };
  // click(sel) -> Promise: clicks the element, then lets the page settle.
  const click = async (sel) => { $(sel).click(); await settle(); };
  // fill(sel, value) -> Promise: sets value (or text of a contenteditable), fires input + change.
  const fill = async (sel, value) => {
    const el = $(sel);
    el.focus();
    if (el.isContentEditable) el.textContent = String(value); else el.value = String(value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    await settle();
  };
  // keyEvent(type, key) -> KeyboardEvent: with key, code and the legacy keyCode/which set.
  const keyEvent = (type, key) => {
    const single = key.length === 1;
    const code = key === ' ' ? 'Space' : single ? (/\d/.test(key) ? 'Digit' + key : 'Key' + key.toUpperCase()) : key;
    const ev = new KeyboardEvent(type, { key, code, bubbles: true, cancelable: true });
    const kc = KEY_CODES[key] || (single ? key.toUpperCase().charCodeAt(0) : 0);
    Object.defineProperty(ev, 'keyCode', { get: () => kc });
    Object.defineProperty(ev, 'which', { get: () => kc });
    return ev;
  };
  // press(sel, key) -> Promise: keydown/keypress/keyup on the element; Enter in a form input
  // also submits the form (unless a handler called preventDefault).
  const press = async (sel, key) => {
    const el = $(sel);
    el.focus();
    let go = el.dispatchEvent(keyEvent('keydown', key));
    if (go) go = el.dispatchEvent(keyEvent('keypress', key));
    el.dispatchEvent(keyEvent('keyup', key));
    if (go && key === 'Enter' && el.form && el.tagName === 'INPUT') el.form.requestSubmit();
    await settle();
  };
  // waitFor(what, timeout) -> Promise<truthy>: polls a selector or a (async) function until
  // it gives a truthy value; throws after timeout ms.
  const waitFor = async (what, timeout = 2000) => {
    const start = Date.now();
    for (;;) {
      let ok;
      try { ok = typeof what === 'function' ? await what() : document.querySelector(what); }
      catch (e) { ok = false; }
      if (ok) return ok;
      if (Date.now() - start > timeout) {
        const label = typeof what === 'function' ? what.toString().slice(0, 80) : show(what);
        throw new AssertionError(`waitFor timed out after ${timeout}ms: ${label}`);
      }
      await sleep(25);
    }
  };

  window.__autotest = { $, $$, text, click, fill, press, sleep, waitFor, assert, assertEqual };
})();
//# sourceURL=""" + HELPERS_URL

# Runs a script string in the page's global scope (syntax errors throw back to Python).
EVAL_JS = "(src) => { (0, eval)(src); }"


class _QuietHandler(SimpleHTTPRequestHandler):
    """Static file handler: no request logging, no caching, JavaScript served as text/javascript."""

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
        ".json": "application/json", ".svg": "image/svg+xml", ".wasm": "application/wasm",
    }

    def log_message(self, format, *args) -> None:
        """Inputs: format (str), args - log values. Output: None (requests are not logged)."""

    def end_headers(self) -> None:
        """Inputs: none. Output: None. Adds Cache-Control: no-store, then ends the headers."""
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


class StaticServer:
    """
    Serves one folder on 127.0.0.1 (random free port) from a background thread,
    so pages load over http:// (ES modules and fetch() do not work from file://).

        with StaticServer(root) as base_url:   # "http://127.0.0.1:54321/"
            ...
    """

    def __init__(self, root: Path):
        """Inputs: root (Path) - folder to serve. Output: None (not started yet)."""
        self.root = Path(root)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        """Inputs: none. Output: str - base URL ending in '/'. Starts the server thread."""
        handler = functools.partial(_QuietHandler, directory=str(self.root))
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}/"

    def __exit__(self, *exc) -> None:
        """Inputs: exc - exception info (ignored). Output: None. Stops the server."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        self._server = self._thread = None


class _RefParser(HTMLParser):
    """Collects the URLs an HTML page loads (src/href of script, link, img, ...) and inline scripts."""

    TAGS = {"script", "link", "img", "source", "iframe", "audio", "video", "embed", "object"}

    def __init__(self):
        """Inputs: none. Output: None."""
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []
        self.inline_scripts: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag, attrs) -> None:
        """Inputs: tag (str), attrs (list[(name, value)]). Output: None; records src/href/data."""
        if tag not in self.TAGS:
            return
        a = dict(attrs)
        for key in ("src", "href", "data"):
            if a.get(key):
                self.urls.append(a[key])
        self._in_script = tag == "script" and not a.get("src")

    def handle_endtag(self, tag) -> None:
        """Inputs: tag (str). Output: None."""
        if tag == "script":
            self._in_script = False

    def handle_data(self, data) -> None:
        """Inputs: data (str) - text content. Output: None; keeps inline script text."""
        if self._in_script and data.strip():
            self.inline_scripts.append(data)


@dataclass
class _PageLog:
    """What one opened page reported: errors (fail the check), console output, blocked URLs."""

    errors: list[str] = field(default_factory=list)
    console: list[str] = field(default_factory=list)
    blocked: set[str] = field(default_factory=set)


@dataclass
class _TestTarget:
    """Where a test program runs: page (URL path) or problem (why it cannot run); module_url for `mod`."""

    page: str | None = None
    module_url: str | None = None
    problem: str = ""


class WebAgent(PipelineAgent):
    """
    Web (HTML + CSS + browser JavaScript) coding agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder (created if missing); every file the LLM
                        creates/changes is relative to it.
      target_filename : optional file (relative to folder_name, or a full path)
                        whose full source is put in every prompt; an .html target
                        is also the page that is opened.

    Flow (see PipelineAgent._run_check_loop): prompt -> apply -> serve the folder
    on 127.0.0.1 and open the main page in headless Chromium (Playwright) ->
    run every `### Test case:` browser test -> on failure send state + errors
    back -> retry, up to bot.max_retries times.

    Run in Docker (bot.run_in_docker): the browser is not launched here but runs
    in the official Playwright image of the installed Playwright version
    (local/docker_env.PlaywrightServer, on the host network), and the agent
    connects to it; the page is still served from this machine. A web project has
    no docker/ files.

    A page fails when it raises an uncaught error, logs console.error, requests a
    missing (HTTP >= 400) file, requests anything outside the local server (unless
    allow_network) or does not finish loading in time.

    A test program is the body of an async function that is run inside a fresh
    copy of its page (see WEB_TESTS_PROMPT for the helpers in scope); it passes
    when it finishes without throwing and the page reported no error meanwhile.
    Test programs live in <folder>/.autotest/ while they run.
    """

    AGENT_PROMPT = WEB_AGENT_PROMPT
    PAGE_EXTS = (".html", ".htm")
    SCRIPT_EXTS = (".js", ".mjs")
    PROJECT_EXTS = (".html", ".htm", ".css", ".js", ".mjs")
    OUTLINE_EXTS = (".js", ".mjs", ".jsx")
    SKIP_DIRS = PipelineAgent.SKIP_DIRS | {"dist", "build", "coverage", ".cache"}
    TEST_SUFFIX = ".js"
    ENTRY_NAMES = ("index.html", "index.htm", "main.html", "app.html")
    IGNORED_PATHS = {"favicon.ico"}       # requested by the browser itself
    MAX_CONSOLE_LINES = 40
    CONNECT_TIMEOUT_MS = 60_000           # connecting to the Playwright server in Docker

    # A browser that cannot be started (not downloaded for this Playwright version,
    # Playwright missing, Docker unusable) is not something the LLM can fix: the check
    # fails with BROWSER_MISSING_MARK first, which ENV_FAILURE_PATTERNS matches, so the
    # pipeline stops the run with the install command instead of asking the LLM.
    BROWSER_MISSING_MARK = "[Web] The browser for the page checks could not be started:"
    ENV_FAILURE_PATTERNS = (re.compile(r"^" + re.escape(BROWSER_MISSING_MARK), re.MULTILINE),)

    NO_ENTRY_MESSAGE = ("No page to open was found in the target folder: add an "
                        "index.html, or a ### Test case window.")

    def __init__(
        self,
        bot,
        base_dir: str | Path = ".",
        browser: str = "chromium",
        headless: bool = True,
        allow_network: bool = False,
        settle_ms: int = 200,
        viewport: tuple[int, int] = (1280, 800),
    ):
        """
        Inputs: bot (ChatSession); base_dir (str|Path) - root written paths stay inside;
        browser (str) - "chromium", "firefox" or "webkit" (Playwright browser);
        headless (bool) - hide the browser window; allow_network (bool) - let pages
        reach hosts other than the local server (else such requests are blocked and
        reported); settle_ms (int) - wait after "load" so DOMContentLoaded/late
        errors arrive; viewport ((width, height)) - page size.
        Output: None.
        """
        super().__init__(bot, base_dir)
        self.browser_name = browser
        self.headless = headless
        self.allow_network = allow_network
        self.settle_ms = settle_ms
        self.viewport = {"width": viewport[0], "height": viewport[1]}
        self._browser = None          # Playwright Browser, only during _check_project
        self._base_url = ""           # local server URL, only during _check_project
        self._test_targets: dict[Path, _TestTarget] = {}

    # ------------------------------------------------------------------
    # Reply parsing: accept `### Browser test` as a test header
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_headers(text: str) -> str:
        """
        Inputs: text (str) - raw LLM reply.
        Output: str - the reply with `### Browser test[ for][:] path` lines turned
        into `### Test case:path`, so the shared parser reads them as tests.
        """
        return BROWSER_TEST_RE.sub(r"\1### Test case:", text)

    def parse_code_reply(self, text: str) -> list[dict]:
        """Inputs: text (str). Output: list[dict] - ReplyProtocol.parse_code_reply of the normalized reply."""
        return super().parse_code_reply(self._normalize_headers(text))

    def format_problem(self, text: str) -> str:
        """Inputs: text (str). Output: str - ReplyProtocol.format_problem of the normalized reply."""
        return super().format_problem(self._normalize_headers(text))

    # ------------------------------------------------------------------
    # Pages and what they load
    # ------------------------------------------------------------------
    def _pages(self, root: Path) -> list[Path]:
        """Inputs: root (Path). Output: list[Path] - every .html/.htm project file."""
        return [p for p in self.project_files(root) if p.suffix.lower() in self.PAGE_EXTS]

    @staticmethod
    def _local_target(url: str, base_dir: Path, root: Path) -> Path | None:
        """
        Inputs: url (str) - src/href/import specifier; base_dir (Path) - folder it is
        relative to; root (Path) - project folder ('/x' means root/x).
        Output: Path|None - the local file it names; None for other hosts, data:,
        bare package names and #fragments.
        """
        url = url.strip()
        if not url or url.startswith(("#", "//")) or re.match(r"^[a-zA-Z][\w+.-]*:", url):
            return None
        path = unquote(urlparse(url).path)
        if not path:
            return None
        if path.startswith("/"):
            return (root / path.lstrip("/")).resolve()
        return (base_dir / path).resolve()

    def _html_refs(self, page: Path, root: Path) -> set[Path]:
        """
        Inputs: page (Path) - an .html file; root (Path).
        Output: set[Path] - local files it loads: src/href of script, link, img, ...
        and relative imports of its inline module scripts. Unreadable page -> set().
        """
        parser = _RefParser()
        try:
            parser.feed(page.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            return set()
        refs = {self._local_target(u, page.parent, root) for u in parser.urls}
        for script in parser.inline_scripts:
            refs |= self._import_refs(script, page.parent, root)
        return {r for r in refs if r is not None}

    def _import_refs(self, text: str, base_dir: Path, root: Path) -> set[Path]:
        """
        Inputs: text (str) - JavaScript source; base_dir (Path) - folder of that
        script; root (Path).
        Output: set[Path] - files named by its relative (./, ../, /) imports.
        """
        refs = set()
        for groups in IMPORT_RE.findall(text):
            for spec in groups:
                if spec and spec.startswith((".", "/")):
                    target = self._local_target(spec, base_dir, root)
                    if target is not None:
                        refs.add(target)
        return refs

    def _reachable(self, page: Path, root: Path) -> set[Path]:
        """
        Inputs: page (Path); root (Path).
        Output: set[Path] - every local file the page loads, following the
        relative imports of the scripts it loads (any depth).
        """
        seen: set[Path] = set()
        stack = list(self._html_refs(page, root))
        while stack:
            path = stack.pop()
            if path in seen:
                continue
            seen.add(path)
            if path.suffix.lower() in self.SCRIPT_EXTS and path.is_file():
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                stack.extend(self._import_refs(text, path.parent, root) - seen)
        return seen

    def _pages_loading(self, source: Path, root: Path) -> list[Path]:
        """
        Inputs: source (Path) - a .js/.css file; root (Path).
        Output: list[Path] - pages that load it (directly or through imports),
        main-page names (index.html, ...) first, then shallowest.
        """
        source = source.resolve()
        pages = [p for p in self._pages(root) if source in self._reachable(p, root)]
        pages.sort(key=lambda p: (p.name.lower() not in self.ENTRY_NAMES,
                                  len(p.relative_to(root).parts), str(p)))
        return pages

    @staticmethod
    def _is_module(path: Path) -> bool:
        """Inputs: path (Path) - a script. Output: bool - .mjs, or has top-level import/export."""
        if path.suffix.lower() == ".mjs":
            return True
        try:
            return bool(ESM_RE.search(path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            return False

    def _url_path(self, path: Path, root: Path) -> str:
        """Inputs: path (Path) - file inside root; root (Path). Output: str - URL path, e.g. '/js/app.js'."""
        return "/" + quote(self._rel(path, root))

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    def _find_entry(self, root: Path, target_path: Path | None,
                    tests: dict[str, list[dict]]) -> Path | None:
        """
        Inputs: root (Path); target_path (Path|None); tests (dict) - unused.
        Output: Path|None - the page to open, first match of:
          1. target_path, if it is an .html file that exists
          2. the first page that loads target_path (a .js/.css target)
          3. a page named index/main/app.html (shallowest first)
          4. the shallowest .html file
        """
        if target_path and target_path.exists():
            if target_path.suffix.lower() in self.PAGE_EXTS:
                return target_path
            loading = self._pages_loading(target_path, root)
            if loading:
                return loading[0]

        pages = self._pages(root)
        named = [p for p in pages if p.name.lower() in self.ENTRY_NAMES]
        named.sort(key=lambda p: (len(p.relative_to(root).parts),
                                  self.ENTRY_NAMES.index(p.name.lower()), str(p)))
        if named:
            return named[0]
        pages.sort(key=lambda p: (len(p.relative_to(root).parts), str(p)))
        return pages[0] if pages else None

    # ------------------------------------------------------------------
    # Browser session (one browser + one local server per check)
    # ------------------------------------------------------------------
    def _open_browser(self, pw, stack: contextlib.ExitStack):
        """
        Inputs: pw (Playwright) - a started sync Playwright; stack (ExitStack) - closes
        what this opens (the Docker container) when the session ends.
        Output: Browser - launched here, or, with "Run in Docker", connected to a
        Playwright server in the Playwright image (docker_env.PlaywrightServer).
        Raises RuntimeError (with what to install or check) when neither works: that
        is not something the LLM can fix; docker_env.DockerUnavailable (a
        RuntimeError) when Docker cannot be used.
        """
        browser_type = getattr(pw, self.browser_name)
        if self.docker_on:
            from local.docker_env import PlaywrightServer
            endpoint = stack.enter_context(PlaywrightServer())
            try:
                return browser_type.connect(endpoint, timeout=self.CONNECT_TIMEOUT_MS)
            except Exception as e:
                raise RuntimeError(f"Could not connect to {self.browser_name} in the "
                                   f"Playwright container ({endpoint}): {e}") from e
        try:
            return browser_type.launch(headless=self.headless)
        except Exception as e:
            raise RuntimeError(
                f"Could not launch {self.browser_name}: {e}\n"
                f"Install it for this Python (the one running Agent Console):\n"
                f"    {sys.executable} -m playwright install {self.browser_name}\n"
                "(needed again after every Playwright update), or tick \"Run in Docker\" "
                "to use the Playwright image instead.") from e

    @contextmanager
    def _browser_session(self, root: Path):
        """
        Inputs: root (Path) - folder to serve.
        Output: context manager; while open, self._browser is a Playwright browser
        (launched here, or in Docker - see _open_browser) and self._base_url the
        local server URL. Raises RuntimeError (with the install command) if
        Playwright or the browser is not installed: that is not something the LLM
        can fix.
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise RuntimeError("The web agent needs Playwright: "
                               "pip install playwright && playwright install chromium") from e

        with contextlib.ExitStack() as stack:
            base_url = stack.enter_context(StaticServer(root))
            pw = stack.enter_context(sync_playwright())
            browser = self._open_browser(pw, stack)
            self._browser, self._base_url = browser, base_url
            try:
                yield
            finally:
                self._browser, self._base_url = None, ""
                try:
                    browser.close()
                except Exception:
                    pass

    def _check_project(self, root: Path, target_path: Path | None,
                       tests: dict[str, list[dict]], timeout: int):
        """
        Inputs/Output: as PipelineAgent._check_project. Opens the browser and the
        local server once, runs the shared check (main page, then every test)
        inside them, and closes both.
        """
        if self._find_entry(root, target_path, tests) is None and not tests:
            return super()._check_project(root, target_path, tests, timeout)
        self._test_targets.clear()
        session = contextlib.ExitStack()
        try:
            session.enter_context(self._browser_session(root))
        except RuntimeError as e:            # no browser: an environment problem
            return self._browser_missing(e)
        with session:
            return super()._check_project(root, target_path, tests, timeout)

    def _browser_missing(self, exc: Exception) -> tuple[bool, str]:
        """
        Inputs: exc (Exception) - why the browser could not be started (_open_browser,
        _browser_session).
        Output: (False, text) - a failed check (an entry failure in self.last_check)
        whose text starts with BROWSER_MISSING_MARK and says what to install, so the
        pipeline ends the run as an environment problem (ENV_FAILURE_PATTERNS) rather
        than sending it to the LLM or raising.
        """
        text = f"{self.BROWSER_MISSING_MARK}\n{exc}"
        print(f"\n{text}")
        self.last_check = {"entry_failed": True, "failed_ids": set(), "suite_failed": False}
        return False, text

    def _short(self, text: str) -> str:
        """Inputs: text (str). Output: str - with the local server URL removed ('app.js:3:5')."""
        return (text or "").replace(self._base_url, "") if self._base_url else (text or "")

    # ------------------------------------------------------------------
    # Opening a page
    # ------------------------------------------------------------------
    def _route(self, route, log: _PageLog) -> None:
        """
        Inputs: route (playwright Route); log (_PageLog).
        Output: None. Lets requests to the local server through; aborts the rest
        and records them as errors.
        """
        url = route.request.url
        if url.startswith(self._base_url):
            route.continue_()
            return
        log.blocked.add(url)
        log.errors.append(f"Blocked network request: {url} (only local files are allowed; "
                          f"copy the file into the project and link it with a relative path)")
        route.abort("blockedbyclient")

    def _watch(self, page, log: _PageLog) -> None:
        """
        Inputs: page (playwright Page); log (_PageLog).
        Output: None. Records uncaught errors, console output, failed / HTTP >= 400
        local requests and dialogs (which are dismissed) into log.
        """
        def on_error(err) -> None:
            """Inputs: err (playwright Error). Output: None; records an uncaught page error."""
            stack = err.stack or f"{err.name}: {err.message}"
            log.errors.append("Uncaught " + self._short(stack).strip())

        def on_console(msg) -> None:
            """Inputs: msg (ConsoleMessage). Output: None; keeps output, records console.error."""
            text = self._short(msg.text)
            if msg.type == "error":
                if "Failed to load resource" in text:      # reported by on_response
                    return
                loc = msg.location or {}
                where = self._short(loc.get("url", ""))
                if where:
                    where = f" ({where}:{int(loc.get('lineNumber', 0)) + 1})"
                log.errors.append(f"console.error: {text}{where}")
            elif msg.type in ("log", "info", "warning", "debug"):
                prefix = "[warn] " if msg.type == "warning" else ""
                log.console.append(prefix + text)

        def on_response(resp) -> None:
            """Inputs: resp (Response). Output: None; records local HTTP >= 400 responses."""
            if resp.status < 400 or not resp.url.startswith(self._base_url):
                return
            rel = unquote(urlparse(resp.url).path).lstrip("/")
            if rel in self.IGNORED_PATHS:
                return
            hint = " (the file does not exist)" if resp.status == 404 else ""
            log.errors.append(f"HTTP {resp.status} for {rel}{hint}, "
                              f"loaded as {resp.request.resource_type}")

        def on_failed(req) -> None:
            """Inputs: req (Request). Output: None; records failed requests not blocked on purpose."""
            if req.url in log.blocked:
                return
            rel = unquote(urlparse(req.url).path).lstrip("/")
            if rel in self.IGNORED_PATHS:
                return
            log.errors.append(f"Request failed: {self._short(req.url)} ({req.failure})")

        def on_dialog(dialog) -> None:
            """Inputs: dialog (Dialog). Output: None; notes and dismisses alert/confirm/prompt."""
            log.console.append(f"[{dialog.type}() dismissed] {dialog.message}")
            try:
                dialog.dismiss()
            except Exception:
                pass

        page.on("pageerror", on_error)
        page.on("console", on_console)
        page.on("response", on_response)
        page.on("requestfailed", on_failed)
        page.on("dialog", on_dialog)

    def _open(self, url_path: str, timeout: int):
        """
        Inputs: url_path (str) - e.g. '/index.html'; timeout (int, sec) - load limit.
        Output: (context, page, log) - a fresh browser context (empty storage)
        holding the loaded page, and what it reported. Load failures are put in
        log.errors, never raised. The caller closes the context.
        """
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        log = _PageLog()
        context = self._browser.new_context(viewport=self.viewport, bypass_csp=True,
                                            service_workers="block")
        context.set_default_timeout(timeout * 1000)
        if not self.allow_network:
            context.route("**/*", lambda route: self._route(route, log))
        page = context.new_page()
        self._watch(page, log)

        try:
            page.goto(self._base_url + url_path.lstrip("/"), wait_until="load",
                      timeout=timeout * 1000)
            try:
                page.wait_for_load_state("networkidle", timeout=3000)
            except PlaywrightTimeout:
                pass
            page.wait_for_timeout(self.settle_ms)
        except PlaywrightTimeout:
            log.errors.append(f"TimeoutError: {url_path.lstrip('/')} did not finish "
                              f"loading within {timeout}s")
        except PlaywrightError as e:
            log.errors.append(f"Could not open {url_path.lstrip('/')}: {self._short(e.message)}")
        return context, page, log

    def _report(self, head: str, log: _PageLog, first: str = "") -> str:
        """
        Inputs: head (str) - first line; log (_PageLog); first (str) - the main
        error, put before the page's own errors.
        Output: str - head, the errors (duplicates dropped) and the last console lines.
        """
        lines = [head]
        if first:
            lines.append(first)
        lines += list(dict.fromkeys(log.errors))
        if log.console:
            lines += ["", "console output:", *log.console[-self.MAX_CONSOLE_LINES:]]
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Check hooks
    # ------------------------------------------------------------------
    def _execute(self, entry: Path, root: Path, timeout: int):
        """
        Inputs: entry (Path) - the page to open; root (Path); timeout (int, sec).
        Output: (ok, console_lines, error_text). ok is False when the page reported
        any error (see _watch) or did not load; error_text lists them.
        """
        rel = self._rel(entry, root)
        context, page, log = self._open(self._url_path(entry, root), timeout)
        try:
            title = page.title() if not log.errors else ""
        except Exception:
            title = ""
        finally:
            context.close()

        if log.errors:
            return False, log.console, self._report(
                f"Opening {rel} in the browser ({self.browser_name}) reported errors:", log)
        print(f"[Web] {rel} loaded cleanly" + (f" (title: {title!r})" if title else ""))
        return True, log.console, ""

    def _test_target(self, rel_source: str, root: Path, index: int) -> _TestTarget:
        """
        Inputs: rel_source (str) - the file under test, as in the test header;
        root (Path); index (int) - unique number (names a harness page).
        Output: _TestTarget - the page the test runs in (see WEB_TESTS_PROMPT) and,
        for an ES module, its URL for `mod`. A script no page loads gets a harness
        page in <root>/.autotest/ that loads only it.
        """
        try:
            source = self._resolve(rel_source, root)
        except ValueError as e:
            return _TestTarget(problem=str(e))
        if not source.is_file():
            return _TestTarget(problem=f"{rel_source} does not exist, so its test cannot run.")

        suffix = source.suffix.lower()
        if suffix in self.PAGE_EXTS:
            return _TestTarget(page=self._url_path(source, root))

        module_url = (self._url_path(source, root)
                      if suffix in self.SCRIPT_EXTS and self._is_module(source) else None)
        loading = self._pages_loading(source, root)
        if loading:
            return _TestTarget(page=self._url_path(loading[0], root), module_url=module_url)

        if suffix in self.SCRIPT_EXTS:
            folder = self._test_dir(root)
            folder.mkdir(parents=True, exist_ok=True)
            harness = folder / f"harness_{index}.html"
            script = ("" if module_url else           # a module is loaded by the test's import()
                      f'<script src="{self._url_path(source, root)}"></script>')
            harness.write_text(
                "<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
                f"<title>test of {rel_source}</title></head>\n<body>{script}</body></html>\n",
                encoding="utf-8")
            return _TestTarget(page=self._url_path(harness, root), module_url=module_url)

        entry = self._find_entry(root, None, {})
        if entry is None:
            return _TestTarget(problem=f"No page loads {rel_source}, so its test has no page to run in.")
        return _TestTarget(page=self._url_path(entry, root))

    def _write_test(self, item: dict, root: Path, index: int) -> Path:
        """
        Inputs/Output: as PipelineAgent._write_test (the program is written to
        <root>/.autotest/test_<index>_<stem>.js). Also decides which page it runs
        in, kept for _execute_test.
        """
        path = super()._write_test(item, root, index)
        self._test_targets[path] = self._test_target(item["path"], root, index)
        return path

    @staticmethod
    def _wrap_test(body: str, name: str, module_url: str | None) -> str:
        """
        Inputs: body (str) - the test program; name (str) - its file name;
        module_url (str|None) - URL of the ES module under test (for `mod`).
        Output: str - a script that runs body as an async function with the
        helpers as parameters (so the test may shadow them) and stores
        {ok, error} in window.__autotestResult. The body starts on line 1, so
        stack lines (autotest/<name>:LINE) match the test window's lines.
        """
        mod = f"await import({json.dumps(module_url)})" if module_url else "undefined"
        head = ("window.__autotestResult = null; setTimeout(async () => { try { "
                "const mod = " + mod + "; "
                "await (async ({$, $$, text, click, fill, press, sleep, waitFor, "
                "assert, assertEqual, mod}) => {{ ")
        tail = ("\n}})({...window.__autotest, mod}); window.__autotestResult = {ok: true}; } "
                "catch (e) { window.__autotestResult = "
                "{ok: false, error: String((e && e.stack) || e)}; } }, 0);\n"
                "//# sourceURL=autotest/" + name)
        return head + body.rstrip() + tail

    def _clean_stack(self, text: str) -> str:
        """Inputs: text (str) - an error stack. Output: str - without helper frames and server URL."""
        lines = [l for l in self._short(text).splitlines() if HELPERS_URL not in l]
        return "\n".join(lines).strip()

    def _execute_test(self, test_path: Path, root: Path, timeout: int) -> tuple[bool, str]:
        """
        Inputs: test_path (Path) - test program in <root>/.autotest/; root (Path);
        timeout (int, sec) - for loading the page and for the test itself.
        Output: (passed, output). Opens a fresh copy of the test's page, installs
        the helpers, runs the program and waits for its result. passed when it
        finished without throwing and the page reported no error; output holds
        the console output, the failure and the page's errors.
        """
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        target = self._test_targets.pop(test_path, None) or _TestTarget(
            problem="internal error: the test's page was not decided")
        if target.page is None:
            return False, target.problem

        page_name = target.page.lstrip("/")
        context, page, log = self._open(target.page, timeout)
        try:
            if log.errors:
                return False, self._report(
                    f"The page {page_name} did not load cleanly, so the test did not run:", log)
            try:
                page.evaluate(EVAL_JS, HELPERS_JS)
                page.evaluate(EVAL_JS, self._wrap_test(
                    test_path.read_text(encoding="utf-8"), test_path.name, target.module_url))
            except PlaywrightError as e:
                return False, self._report(f"The test program could not start in {page_name}:",
                                           log, first=self._clean_stack(e.message))
            try:
                page.wait_for_function("() => window.__autotestResult != null",
                                       polling=50, timeout=timeout * 1000)
                result = page.evaluate("() => window.__autotestResult")
            except PlaywrightTimeout:
                result = {"ok": False, "error": (
                    f"TimeoutError: the test did not finish within {timeout}s "
                    "(endless loop, an await that never resolves, or the page navigated/"
                    "reloaded, e.g. a form submit without preventDefault)")}
            except PlaywrightError as e:
                result = {"ok": False, "error": self._short(e.message)}
            page.wait_for_timeout(50)                 # let late errors arrive
        finally:
            context.close()

        if result.get("ok") and not log.errors:
            return True, ""
        failure = "" if result.get("ok") else self._clean_stack(result.get("error", ""))
        head = f"Browser test (in {page_name}) failed:"
        if result.get("ok"):
            head += " the test finished, but the page reported errors meanwhile:"
        return False, self._report(head, log, first=failure)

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
        goes in every prompt (relative to folder_name, or a full path); an .html
        target is the page that is opened; folder_name (str|Path|None) - project
        folder, created if missing (default: the target file's folder);
        max_rounds (int) - cap on consecutive extra-file requests; timeout (int,
        sec) - per page load and per test; other inputs as in
        PipelineAgent._run_check_loop.
        Output: bool - True when the main page opens without errors and every
        browser test passes.
        """
        root, rel_file = self.split_target(target_filename, folder_name)
        self.base_dir = root                      # paths the LLM writes stay inside it
        root.mkdir(parents=True, exist_ok=True)
        target_path = self._resolve(rel_file, root) if rel_file else None

        return await self._run_check_loop(
            task=task, root=root, target_path=target_path,
            max_extra_rounds=max_rounds, extra_prompt=extra_prompt,
            include_source=include_source, include_cascade=include_cascade,
            timeout=timeout, del_chat_after_finish=del_chat_after_finish,
            resume_url=resume_url,
        )
