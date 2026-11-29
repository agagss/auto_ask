import asyncio
import re
from pathlib import Path

from .llm_session import ChatSession

class ClaudeSession(ChatSession):
    BASE_URL = "https://claude.ai"
    NEW_CHAT_URL = "https://claude.ai/new"
    START_URL = NEW_CHAT_URL
    HOST = "claude.ai"
    LOGIN_ALWAYS = True               # claude.ai has no guest mode

    # A chat's address: https://claude.ai/chat/<id>.
    CHAT_ID_RE = re.compile(r"/chat/([^/]+)")
    CHAT_URL_PATH = "/chat/{id}"

    DEFAULT_DEBUG_PORT = 9223         # ChatGPTSession uses 9222, so both can run together
    # Its own profile, so it never locks out ChatGPT's Chrome (or the other way round);
    # made once as a copy of ChatGPT's (ChatSession._seed_profile), keeping its sign-ins.
    PROFILE_DIR_NAME = "playwright-chrome-claude"

    NEW_TURN_TIMEOUT_SEC = 300       # wait for the reply to the sent prompt to start
    RESPONSE_TIMEOUT_MS = 900000     # wait for that reply to finish
    # login wait: ChatSession._wait_for_login (login_wait_sec sets the windowed limit)

    COMPOSER_SELECTORS = [
        "div[data-testid='chat-input'][contenteditable='true']",
        "div.ProseMirror[contenteditable='true']",
        "[contenteditable='true'][role='textbox']",
        "fieldset div[contenteditable='true']",
    ]
    COMPOSER_PICK = "last"

    SEND_BUTTON_SELECTORS = [
        "button[aria-label='Send message']",
        "button[aria-label*='Send']",
    ]

    STOP_BUTTON_SELECTORS = [
        "button[aria-label='Stop response']",
        "button[aria-label*='Stop']",
    ]

    # New layout: the reply's action bar is div[data-testid='message-actions']
    # (role=toolbar) and its Copy button has only aria-label="Copy" (no testid).
    COPY_BUTTON_SELECTORS = [
        "[data-testid='message-actions'] button[aria-label='Copy']",
        "button[data-testid='action-bar-copy']",
        "button[aria-label='Copy']",
    ]
    MESSAGE_ACTIONS = "[data-testid='message-actions']"

    # One element per reply; data-is-streaming is "true" while generating. A turn
    # holding a user message is never counted, so reply number k is the k-th match.
    MESSAGE_SELECTOR = "[data-is-streaming]:not(:has([data-testid='user-message']))"
    # Any message turn of an open chat (ChatSession._chat_has_history): a saved chat
    # that shows none of these was deleted or not found.
    HISTORY_SELECTOR = "[data-is-streaming], [data-testid='user-message']"

    # The reply = the first reply after your last message (wait_reply_after_prompt).
    USER_MSG_SELECTOR = "[data-testid='user-message']"
    REPLY_MSG_SELECTOR = MESSAGE_SELECTOR
    # The reply's own Copy button, in its action bar (code-block buttons are "Copy to
    # clipboard", never matched). There, with no Stop button = the reply is done.
    REPLY_COPY_SELECTOR = ("[data-testid='message-actions'] button[aria-label='Copy'], "
                           "button[data-testid='action-bar-copy']")
    STOP_BUTTON_APPEAR_TIMEOUT_MS = 10000   # after sending: give Stop this long to show up
    SEND_CONFIRM_SEC = 60                   # wait for proof that the prompt went out

    def __init__(
        self,
        headless: bool = False,
        login_to_claude: bool = False,
        profile_dir: str | Path | None = None,
        debug_port: int | None = None,
        agent_skill: str | None = None,
        chat_title: str | None = None,
        login_wait_sec: int = 300,
        project_name: str | None = None,
        project_sync: list[str] | None = None,
        project_sync_root: str | Path | None = None,
        project_sync_exclude: list[str] | None = None,
    ):
        """
        Inputs: headless (bool), login_to_claude (bool, True = launch Chrome
        with a persistent profile and attach over CDP so the login survives),
        profile_dir (str|Path|None), debug_port (int|None, None = 9223),
        agent_skill (str|None), chat_title (str|None), login_wait_sec (int,
        manual-login wait), project_name (str|None) - project mode: run the chat
        inside the claude.ai project of this name (found or created, see
        open_project_chat); project_sync (list[str]|None) - expand_patterns patterns
        of the files uploaded to that project first; project_sync_root
        (str|Path|None) - folder the patterns are relative to (None = current
        folder); project_sync_exclude (list[str]|None) - names/globs never synced
        (None = SEARCH_SKIP_DIRS).
        Output: None (configures the instance).
        """
        super().__init__(
            headless=headless,
            agent_skill=agent_skill,
            chat_title=chat_title,
            login=login_to_claude,
            profile_dir=profile_dir,
            debug_port=debug_port,
        )
        self.login_wait_sec = login_wait_sec

        # Project mode (None = normal chats).
        self.project_name = " ".join((project_name or "").split()) or None
        self.project_sync = list(project_sync or [])
        self.project_sync_root = project_sync_root
        self.project_sync_exclude = project_sync_exclude
        self.project_url: str | None = None
        self.project_info: dict = {}

    async def _initialize_provider(self):
        """
        Inputs: none.
        Output: None. Opens claude.ai and waits for the sign-in
        (ChatSession._initialize_provider), gives the page a moment (logging in may
        reload it into a different layout), then in project mode finds/creates the
        project, syncs the files and leaves the page on the project, ready for a new
        chat (open_project_chat).
        """
        await super()._initialize_provider()
        await self.page.wait_for_timeout(1500)
        if self.project_name:
            await self.open_project_chat()

    async def is_logged_in(self) -> bool:
        """
        Inputs: none.
        Output: bool — True if on a claude.ai page that shows the composer.
        """
        self.ensure_running()

        url = self.page.url.lower()

        if any(x in url for x in ("/login", "/signup", "/logout")):
            return False

        if "claude.ai" not in url:
            return False

        for selector in self.COMPOSER_SELECTORS:
            try:
                if await self.page.locator(selector).count() > 0:
                    return True
            except Exception:
                continue

        return False

    async def send_prompt(self, prompt_text: str) -> str:
        """
        Inputs: prompt_text (str).
        Output: str — Claude's reply to THIS prompt (markdown, code fences
        intact). Picks the reply's index first (reply_slot: round_idx, checked
        against the page), sends, waits up to NEW_TURN_TIMEOUT_SEC for that reply
        to appear, then reads exactly that reply (get_response).
        """
        self.ensure_running()

        composer = await self.get_composer()
        await self.wait_composer_ready(composer)

        print("[Claude] Prompt length:", len(prompt_text))

        # The reply to this prompt is reply number index + 1 on the page.
        index = await self.reply_slot(self.MESSAGE_SELECTOR, "reply")

        # Insert the complete prompt (ChatSession._insert_prompt: chunked paste; it
        # clears the composer first and raises if the prompt did not land, so no
        # separate check, which could block 30 s on a frozen page, is needed).
        composer = await self._insert_prompt(composer, prompt_text)

        print("[Claude] Prompt filled.")

        # check pause (after fill, before clicking send)
        await self.pause_before_next_send(composer)

        # Your messages already in the page: none of them is this prompt.
        before = await self.mark_old_prompts()

        sent = False

        for selector in self.SEND_BUTTON_SELECTORS:
            send_button = self.page.locator(selector).last

            try:
                await send_button.wait_for(
                    state="visible",
                    timeout=5000,
                )

                if await send_button.is_enabled():
                    await send_button.click()
                    sent = True
                    break

            except Exception:
                continue

        if not sent:
            await composer.press("Enter")

        print(f"[Claude] Prompt submitted; waiting for reply #{index + 1}.")

        async def prompt_shown() -> bool:
            """Inputs: none. Output: bool - more messages of yours than before the send."""
            return await self._count(self.USER_MSG_SELECTOR) > before

        # Proof it went out: the composer emptied (checked first), else Stop / your message.
        try:
            how = await self.wait_prompt_sent(
                composer, self.SEND_CONFIRM_SEC,
                also=[("stop button", self._generating), ("your message shown", prompt_shown)],
                blocked=self._raise_if_blocked)
        except RuntimeError as exc:
            raise RuntimeError(f"Claude prompt was not answered: {exc}") from exc
        print(f"[Claude] Prompt sent ({how}).")

        # The reply = the first reply after your last message (scrolled to the bottom);
        # done = no Stop button AND its own Copy button is there.
        try:
            turn, copy = await self.wait_reply_after_prompt(
                prompt_text, before, self.REPLY_COPY_SELECTOR,
                start_timeout_ms=self.NEW_TURN_TIMEOUT_SEC * 1000,
                timeout_ms=self.RESPONSE_TIMEOUT_MS,
                appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS,
                blocked=self._raise_if_blocked, what=f"Claude reply #{index + 1}")
        except RuntimeError as exc:
            raise RuntimeError(f"Claude prompt was not answered: {exc}") from exc

        return await self.get_response(index, prompt_text, turn=turn, copy=copy)

    # Banners claude.ai shows instead of a reply (length / usage limits, errors).
    REPLY_BLOCKED_RE = re.compile(
        r"maximum length|length limit|too long|usage limit|reached your limit|"
        r"message limit|out of (free )?messages|something went wrong|"
        r"response was interrupted|capacity constraints",
        re.I,
    )
    RESEND_AFTER_SEC = 20          # prompt still in the composer this long -> click Send again

    async def _composer_text(self, composer) -> str:
        """
        Inputs: composer (Locator) - the chat input.
        Output: str - its current text, stripped ("" if it cannot be read).
        """
        try:
            return (await composer.inner_text(timeout=2000)).strip()
        except Exception:
            return ""

    async def _blocking_banner(self) -> str | None:
        """
        Inputs: none.
        Output: str|None - text of a visible alert/banner matching REPLY_BLOCKED_RE
        (a length/usage limit or an error shown instead of a reply), else None.
        """
        loc = self.page.locator(
            "[role='alert'], [role='status'], [data-testid*='error' i], "
            "[class*='error' i], [class*='banner' i]"
        ).filter(has_text=self.REPLY_BLOCKED_RE)
        try:
            n = await loc.count()
            for i in range(n):
                el = loc.nth(i)
                if await el.is_visible():
                    return " ".join((await el.inner_text()).split())[:300]
        except Exception:
            pass
        return None

    async def _raise_if_blocked(self) -> None:
        """
        Inputs: none.
        Output: None. Raises RuntimeError("claude.ai says: ...") when a blocking
        banner is shown (_blocking_banner), so a limit or an error stops the wait at
        once instead of timing out.
        """
        banner = await self._blocking_banner()
        if banner:
            raise RuntimeError(f"claude.ai says: {banner}")

    async def get_response(self, index: int | None = None,
                           prompt_text: str | None = None,
                           turn=None, copy=None) -> str:
        """
        Inputs: index (int | None) - 0-based reply number (logging and round_idx;
        None = the newest reply); prompt_text (str | None) - the prompt it answers,
        used to make sure the prompt itself was not copied; turn, copy (Locator |
        None) - the reply and its Copy button found by send_prompt
        (wait_reply_after_prompt: already finished).
        Output: str — that reply, read through its Copy button (copy_with_button) so
        code fences survive; falls back to the reply's text (_read_turn_text).
        Without `turn` (called on its own): the reply at position index, waited for
        until no Stop button is shown AND its own Copy button is there
        (wait_reply_done). The reply is pinned by its data-turn-key before it is
        read. Sets round_idx to index + 1 (finish_round).
        """
        self.ensure_running()

        if index is None:
            index = (self.round_idx if turn is not None
                     else max(await self._count(self.MESSAGE_SELECTOR) - 1, 0))

        if turn is None:
            turn = await self.wait_nth(self.MESSAGE_SELECTOR, index,
                                       self.RESPONSE_TIMEOUT_MS, "the Claude reply")
            await self.wait_reply_done(turn.locator(self.REPLY_COPY_SELECTOR).first,
                                       self.RESPONSE_TIMEOUT_MS,
                                       what=f"Claude reply #{index + 1}")
        print(f"[Claude] Reply #{index + 1} finished.")
        await self.refresh_reply_marks()      # the marks again, in case of a redraw

        # Pin the reply by its data-turn-key (div[data-testid='assistant-message']
        # carries it): nth(index) can point elsewhere or at nothing once claude.ai
        # re-renders the list, the key stays with this reply.
        try:
            key = await turn.get_attribute("data-turn-key", timeout=5000)
        except Exception:
            key = None
        if key:
            pinned = self.page.locator(f"[data-turn-key='{key}']").first
            try:
                await pinned.wait_for(state="attached", timeout=5000)
                turn = pinned
                print(f"[Claude] Reply #{index + 1} pinned by data-turn-key.")
            except Exception:
                pass

        # Hover this reply so its action bar (Copy) is rendered.
        try:
            await turn.scroll_into_view_if_needed(timeout=5000)
            await turn.hover()
        except Exception:
            pass

        # Its Copy button: inside the reply, else (for the newest reply only) the
        # page's last one, which then belongs to it.
        # "<=": claude.ai may re-render the turn after streaming, so for a moment
        # fewer turns match; the reply we waited for is then still the newest one.
        is_last = await self._count(self.MESSAGE_SELECTOR) <= index + 1
        copy_button = None

        for selector in self.COPY_BUTTON_SELECTORS:
            for locator in (([copy] if copy is not None else [])
                            + [turn.locator(selector).last]
                            # The action bar may sit after the turn instead of in it:
                            # take the first toolbar following the reply (newest only,
                            # so it cannot be a later reply's toolbar).
                            + ([turn.locator(
                                f"xpath=following::*[@data-testid='message-actions'][1]"
                                f"//button[@aria-label='Copy']").first] if is_last else [])
                            + ([self.page.locator(selector).last] if is_last else [])):
                try:
                    await locator.wait_for(state="visible", timeout=5000)
                    copy_button = locator
                    print(f"[Claude] Copy button found: {selector}")
                    break
                except Exception:
                    continue
            if copy_button is not None:
                break

        text = ""
        if copy_button is not None:
            text = await self.copy_with_button(copy_button, f"reply #{index + 1}")

        if not text:
            print(
                "[Claude] Copy button unavailable or clipboard empty; "
                "falling back to inner_text."
            )

            text = await self._read_turn_text(turn, index)

            if not text:
                raise RuntimeError(
                    f"Could not read Claude reply #{index + 1}."
                )

        if self.same_as_prompt(text, prompt_text):
            raise RuntimeError(
                f"Reading Claude reply #{index + 1} gave back the prompt itself; "
                "check ClaudeSession.MESSAGE_SELECTOR."
            )

        self.finish_round(index)
        return text

    async def _read_turn_text(self, turn, index: int) -> str:
        """
        Inputs: turn (Locator) - the reply located while it streamed; index (int)
        - its 0-based reply index.
        Output: str - the reply's visible text, stripped ("" if none found).
        claude.ai can replace a reply's element once it finishes, which leaves
        `turn` (nth(index)) pointing at nothing and inner_text() hanging 30 s.
        So: try `turn` for 5 s; then wait up to 10 s for nth(index) to come back;
        then take the newest matching reply; then the newest [data-is-streaming]
        element of any kind. Prints which one was used.
        """
        async def grab(loc, what, timeout):
            try:
                await loc.wait_for(state="attached", timeout=timeout)
                t = (await loc.inner_text(timeout=5000)).strip()
                if t:
                    print(f"[Claude] Reply #{index + 1} read from {what}.")
                return t
            except Exception:
                return ""

        text = await grab(turn, "its own element", 5000)
        if text:
            return text

        count = await self._count(self.MESSAGE_SELECTOR)
        print(f"[Claude] Reply #{index + 1} element is gone ({count} replies match "
              f"now); looking for it again.")
        msgs = self.page.locator(self.MESSAGE_SELECTOR)
        text = await grab(msgs.nth(index), "a re-rendered element", 10000)
        if text:
            return text
        if count:
            text = await grab(msgs.last, "the newest reply", 3000)
            if text:
                return text
        return await grab(self.page.locator("[data-is-streaming]").last,
                          "the newest message turn", 3000)

    async def _resume_chat(self, chat_title: str) -> bool:
        """
        Inputs: chat_title (str).
        Output: bool — as ChatSession._resume_chat, but always False in project
        mode: every project run starts a new chat inside the project (the page is
        already on the project).
        """
        if self.project_name:
            print(f"[Claude] Project mode: starting a new chat in project "
                  f"'{self.project_name}'.")
            return False
        return await super()._resume_chat(chat_title)



    # --------------------------
    # project mode: find / create a project, sync, new chat in it
    # --------------------------
    PROJECTS_URL = "https://claude.ai/projects"
    PROJECT_CREATE_URL = "https://claude.ai/projects/create"
    # One link per project card on claude.ai/projects ('/projects/create' does not match).
    PROJECT_LINK = "a[href^='/project/']"
    PROJECT_SEARCH = "input[placeholder*='Search' i], input[type='search']"
    # Name field of the "create project" form (selectors not verified on every layout).
    PROJECT_NAME_INPUT = (
        "input#project-name, input[name='name'], "
        "input[placeholder*='name' i], input[placeholder*='working on' i]"
    )
    PROJECT_DESC_INPUT = "textarea"
    PROJECT_CREATE_BUTTON = re.compile(r"^\s*create project\s*$", re.I)
    PROJECT_NEW_BUTTON = re.compile(r"new project|create project", re.I)
    PROJECT_URL_RE = re.compile(r"/project/([0-9A-Za-z-]+)")

    async def find_project(self, name: str) -> str | None:
        """
        Inputs: name (str) - project name; compared exactly after collapsing
        whitespace.
        Output: str|None - URL (https://claude.ai/project/<id>) of the first
        project on claude.ai/projects whose card shows that name as one of its
        lines (or as its aria-label), else None. Types the name into the page's
        search box first, if there is one, so projects beyond the first screen
        are found too.
        """
        self.ensure_running()
        want = " ".join(name.split())
        print(f"[Claude] Looking for project: '{want}'")

        await self.page.goto(self.PROJECTS_URL, wait_until="domcontentloaded")
        links = self.page.locator(self.PROJECT_LINK)
        try:
            await links.first.wait_for(state="attached", timeout=8000)
        except Exception:
            pass                                   # no project yet, or a slow page

        search = self.page.locator(self.PROJECT_SEARCH).first
        try:
            if await search.count() and await search.is_visible():
                await search.fill(want)
                await self.page.wait_for_timeout(1500)
        except Exception:
            pass

        try:
            cards = await links.evaluate_all(
                "els => els.map(e => [e.getAttribute('href') || '', "
                "e.innerText || '', e.getAttribute('aria-label') || ''])"
            )
        except Exception:
            cards = []

        for href, text, label in cards:
            match = self.PROJECT_URL_RE.search(href)
            if not match:
                continue
            lines = {" ".join(line.split()) for line in text.splitlines() if line.strip()}
            if label.strip():
                lines.add(" ".join(label.split()))
            if want in lines:
                url = f"{self.BASE_URL}/project/{match.group(1)}"
                print(f"[Claude] Project found: {url}")
                return url

        print(f"[Claude] No project named '{want}'.")
        return None

    async def create_project(self, name: str, description: str = "") -> str:
        """
        Inputs: name (str) - new project's name; description (str) - optional
        "what are you working on" text.
        Output: str - URL of the new project (https://claude.ai/project/<id>).
        Opens claude.ai/projects/create (falls back to the "New project" button
        on claude.ai/projects), fills the form, clicks "Create project" and
        waits for the project page. Raises RuntimeError if the form, the button
        or the new project page does not appear.
        """
        self.ensure_running()
        print(f"[Claude] Creating project: '{name}'")

        name_input = self.page.locator(self.PROJECT_NAME_INPUT).first
        await self.page.goto(self.PROJECT_CREATE_URL, wait_until="domcontentloaded")
        try:
            await name_input.wait_for(state="visible", timeout=10000)
        except Exception:
            await self.page.goto(self.PROJECTS_URL, wait_until="domcontentloaded")
            new_button = self.page.get_by_role("link", name=self.PROJECT_NEW_BUTTON).or_(
                self.page.get_by_role("button", name=self.PROJECT_NEW_BUTTON)
            ).first
            try:
                await new_button.click(timeout=10000)
                await name_input.wait_for(state="visible", timeout=10000)
            except Exception as e:
                raise RuntimeError(
                    f"[Claude] Could not open the 'create project' form: {e}"
                ) from e

        await name_input.fill(name)
        if description:
            try:
                await self.page.locator(self.PROJECT_DESC_INPUT).first.fill(
                    description, timeout=3000
                )
            except Exception:
                pass

        create = self.page.get_by_role("button", name=self.PROJECT_CREATE_BUTTON).first
        try:
            await create.click(timeout=10000)
        except Exception as e:
            raise RuntimeError(f"[Claude] No 'Create project' button: {e}") from e

        try:
            await self.page.wait_for_url(self.PROJECT_URL_RE, timeout=30000)
        except Exception as e:
            raise RuntimeError(
                f"[Claude] The new project did not open (still on {self.page.url}): {e}"
            ) from e

        match = self.PROJECT_URL_RE.search(self.page.url)
        url = f"{self.BASE_URL}/project/{match.group(1)}"
        print(f"[Claude] Project created: {url}")
        await self.page.wait_for_timeout(1500)
        return url

    async def open_project_chat(self) -> str:
        """
        Inputs: none (uses project_name, project_sync, project_sync_root and
        project_sync_exclude).
        Output: str - the project URL (also stored in self.project_url).
        Finds the project named project_name on claude.ai (creates it when none
        exists), uploads the project_sync files to its project files (new or
        changed ones only, via the shared hash manifest), then opens the project
        page so the next prompt starts a NEW chat inside the project. The
        outcome is stored in self.project_info and, during a run, written to
        meta.json via record_run_progress. Missing / unsupported / not-listed
        files are printed as warnings, not raised; browser errors are raised.
        """
        name = self.project_name
        url = await self.find_project(name)
        created = url is None
        if created:
            url = await self.create_project(name)
        self.project_url = url

        result: dict = {}
        if self.project_sync:
            root = Path(self.project_sync_root or ".").resolve()
            print(f"[Claude] Syncing {len(self.project_sync)} pattern(s) from {root} "
                  f"to project '{name}'...")
            result = await self._sync_project_files(
                list(self.project_sync), root, url, force=False, dry_run=False,
                exclude=self.project_sync_exclude,
            )
            for key, label in (("missing", "not found locally / not uploaded"),
                               ("unsupported", "extension not accepted by claude.ai"),
                               ("upload_failed", "uploaded but not listed afterwards")):
                if result.get(key):
                    print(f"[Claude] Sync warning - {label}: {result[key]}")
        else:
            print("[Claude] No files to sync for this project.")

        # A fresh project page: its composer starts a new chat inside the project.
        await self.page.goto(url, wait_until="domcontentloaded")
        await self.page.wait_for_timeout(1500)
        await self.get_composer()
        print(f"[Claude] Project ready; the task starts a new chat in {url}")

        self.project_info = {
            "project_name": name,
            "project_url": url,
            "project_created": created,
            "project_sync": result,
        }
        if self.run_status.get("status") == "running":
            self.record_run_progress(
                self.run_status.get("pipeline") or "auto",
                "project ready: starting a new chat",
                **self.project_info,
            )
        return url


    # --------------------------
    # sync project
    # --------------------------
    SUPPORTS_PROJECT_FILES = True
    PROJECT_FILE_EXTS = ChatSession.TEXT_PROJECT_EXTS

    PROJECT_UPLOAD_INPUT = "input[data-testid='project-doc-upload']"
    # Empty project: no "Show files/context" button yet, only "Add files", whose
    # menu is: Upload from device > / Add text content / GitHub.
    PROJECT_ADD_FILES = "button[aria-label='Add files']"
    PROJECT_UPLOAD_FROM_DEVICE = re.compile(r"^\s*upload from device\s*$", re.I)
    # Any of these opens the project's file list (claude.ai has used both layouts).
    PROJECT_SHOW_FILES = (
        "button[aria-label='Show files']",     # older layout: "Files" dialog
        "button[aria-label='Show context']",   # newer layout: "Context" row -> "Context" dialog
    )
    # One row per project file, per layout.
    PROJECT_ROW = (
        "div.group\\/frow",                                          # older "Files" dialog
        "[role='region'][aria-label='Context files'] tbody > tr",    # newer "Context" dialog (table)
    )
    # The button whose aria-label is the exact filename, per layout.
    PROJECT_ROW_NAME = (
        "div.group\\/frow > button[aria-label]",
        "[role='region'][aria-label='Context files'] tbody > tr > td:first-child > button[aria-label]",
    )

    # The project's file list, recognised by what it holds first (the upload
    # input, the "Context files" table) and by its heading only as a fallback,
    # because the heading text and level change between layouts.
    PROJECT_DIALOG = (
        "[role='dialog']:has(input[data-testid='project-doc-upload']), "
        "[role='dialog']:has([role='region'][aria-label='Context files']), "
        "[role='dialog']:has(:is(h1, h2, h3):text-matches('^(files|context)', 'i'))"
    )
    # The same list when it opens as a side panel instead of a [role=dialog].
    PROJECT_FILES_PANEL = "[role='region'][aria-label='Context files']"
    # A folder row's name button is labelled "Open folder <name>", not a filename.
    PROJECT_FOLDER_LABEL_PREFIX = "Open folder "

    async def _open_project_files(self, project_url):
        """
        Inputs: project_url (str|None) - project page to open (None = current page).
        Output: None, or False for an empty project (only "Add files" is shown, so
        there is no list to open yet). Opens the project, clicks whichever
        PROJECT_SHOW_FILES button the page has ('Show files' or 'Show context') and
        waits for the Files/Context dialog. Raises RuntimeError if neither button
        or the dialog appears.
        """
        if project_url:
            await self.page.goto(project_url, wait_until="domcontentloaded")
            await self.page.wait_for_timeout(1500)

        # One CSS union: waits for the files button OR the empty-project "Add files".
        button = self.page.locator(", ".join(self.PROJECT_SHOW_FILES)).first
        either = self.page.locator(
            ", ".join(self.PROJECT_SHOW_FILES + (self.PROJECT_ADD_FILES,))).first
        try:
            await either.wait_for(state="visible", timeout=15000)
        except Exception as e:
            raise RuntimeError(
                f"[Claude] No project files button found (tried {self.PROJECT_SHOW_FILES}): {e}"
            )
        if not await button.is_visible():
            print("[Claude] Project has no files yet (only 'Add files' is shown).")
            return False
        label = await button.get_attribute("aria-label")
        opened = self.page.locator(f"{self.PROJECT_DIALOG}, {self.PROJECT_FILES_PANEL}").first

        await button.click()
        try:
            await opened.wait_for(state="visible", timeout=5000)
        except Exception:
            # The first click can land before the page is hydrated and do nothing:
            # give it a moment and click once more (only if nothing opened).
            await self.page.wait_for_timeout(1000)
            if not await opened.is_visible() and await button.is_visible():
                await button.click()
            try:
                await opened.wait_for(state="visible", timeout=10000)
            except Exception as e:
                raise RuntimeError(
                    f"[Claude] Clicked '{label}' but the files dialog did not open: {e}\n"
                    + await self._describe_open_panels()
                )

        print(f"[Claude] Project files opened via '{label}'.")
        await self.page.wait_for_timeout(800)

    async def _describe_open_panels(self) -> str:
        """
        Inputs: none.
        Output: str - for error messages: the page URL, how many
        project-doc-upload inputs exist, and one line per visible dialog /
        region / aside (tag, role, aria-label, first heading, whether it holds
        the upload input), so a changed claude.ai layout can be matched from
        the log alone. Never raises.
        """
        try:
            info = await self.page.evaluate(
                """() => {
                    const sel = "[role='dialog'], [role='region'], aside";
                    const panels = [];
                    for (const el of document.querySelectorAll(sel)) {
                        const r = el.getBoundingClientRect();
                        if (!r.width || !r.height) continue;
                        const h = el.querySelector("h1, h2, h3, [role='heading']");
                        panels.push({
                            tag: el.tagName.toLowerCase(),
                            role: el.getAttribute('role') || '',
                            label: el.getAttribute('aria-label') || '',
                            heading: h ? h.innerText.trim().slice(0, 60) : '',
                            upload: !!el.querySelector("input[data-testid='project-doc-upload']"),
                        });
                    }
                    return {
                        uploads: document.querySelectorAll(
                            "input[data-testid='project-doc-upload']").length,
                        panels: panels.slice(0, 15),
                    };
                }"""
            )
        except Exception as e:
            return f"(could not inspect the page: {e})"

        lines = [f"Page: {self.page.url} - project-doc-upload inputs: {info['uploads']}"]
        if not info["panels"]:
            lines.append("No dialog, region or aside is visible.")
        for p in info["panels"]:
            lines.append(f"  <{p['tag']} role={p['role']!r} aria-label={p['label']!r}> "
                         f"heading={p['heading']!r} upload_input={p['upload']}")
        return "\n".join(lines)

    async def _upload_first_project_file(self, item):
        """
        Inputs: item - one (remote_name, local_path) pair.
        Output: None. Empty-project path: clicks 'Add files' -> 'Upload from device'
        (and the submenu's file entry if one opens), feeds the file chooser this one
        file, then waits until the normal Show files/context button appears.
        Raises RuntimeError if the menu, chooser or button never appears.
        """
        name = item[0]
        payload = self._upload_payload([item])[0]

        await self.page.locator(self.PROJECT_ADD_FILES).first.click()
        device = self.page.get_by_role("menuitem", name=self.PROJECT_UPLOAD_FROM_DEVICE).first
        try:
            await device.wait_for(state="visible", timeout=5000)
        except Exception as e:
            raise RuntimeError(f"[Claude] 'Add files' menu has no 'Upload from device': {e}")

        chooser = asyncio.ensure_future(
            self.page.wait_for_event("filechooser", timeout=15000))
        await device.click()
        await self.page.wait_for_timeout(800)
        if not chooser.done():
            # "Upload from device" has a submenu (aria-haspopup): pick its file entry.
            sub = (self.page.get_by_role("menuitem")
                   .filter(has_text=re.compile(r"file", re.I))
                   .filter(has_not_text=re.compile(r"folder", re.I))).last
            if await sub.count():
                await sub.click()
        try:
            fc = await chooser
        except Exception as e:
            await self.page.keyboard.press("Escape")
            raise RuntimeError(f"[Claude] 'Upload from device' opened no file chooser: {e}")
        await fc.set_files(payload)
        print(f"[Claude] First project file uploaded via 'Add files': {name}")

        try:
            await self.page.locator(", ".join(self.PROJECT_SHOW_FILES)).first.wait_for(
                state="visible", timeout=30000)
        except Exception as e:
            raise RuntimeError(
                f"[Claude] Uploaded {name} but no files button appeared: {e}\n"
                + await self._describe_open_panels())

    async def _upload_project_files(self, items):
        """
        Inputs: items - (remote_name, local_path) pairs.
        Output: None. Uploads to PROJECT FILES only: assumes the Files dialog is
        open (see _open_project_files), sets the dialog's own hidden input
        (data-testid=project-doc-upload) and never touches the chat composer. An
        empty project gets its first file through 'Add files'
        (_upload_first_project_file); empty local files are skipped (claude.ai
        rejects them). Raises RuntimeError if the dialog or its input is missing.
        """
        items = list(items)
        empty = [n for n, p in items if p.stat().st_size == 0]
        if empty:
            print(f"[Claude] Skipping empty file(s), claude.ai rejects them: {empty}")
            items = [(n, p) for n, p in items if p.stat().st_size > 0]
        if not items:
            return

        list_open = (await self.page.locator(self.PROJECT_DIALOG).first.is_visible()
                     or await self.page.locator(self.PROJECT_FILES_PANEL).first.is_visible())
        if (not list_open
                and await self.page.locator(self.PROJECT_ADD_FILES).first.is_visible()):
            await self._upload_first_project_file(items[0])
            items = items[1:]
            await self._open_project_files(None)   # the same button again, old method
            if not items:
                return

        dialog = self.page.locator(self.PROJECT_DIALOG).first
        if await dialog.is_visible():
            inp = dialog.locator(self.PROJECT_UPLOAD_INPUT)
        elif await self.page.locator(self.PROJECT_FILES_PANEL).first.is_visible():
            # Side-panel layout (no [role=dialog]): the page's own project-upload input.
            inp = self.page.locator(self.PROJECT_UPLOAD_INPUT)
        elif await self.page.locator("[role='dialog'], [role='region'], aside").filter(
                has=self.page.locator(self.PROJECT_UPLOAD_INPUT)).first.is_visible():
            # Empty-project layout: the panel has no "Context files" table yet.
            inp = self.page.locator(self.PROJECT_UPLOAD_INPUT)
        else:
            raise RuntimeError(
                "[Claude] Files dialog is not open.\n" + await self._describe_open_panels()
            )

        found = await inp.count()
        if found != 1:
            raise RuntimeError(
                f"[Claude] Expected 1 project-doc-upload input, found {found}.\n"
                + await self._describe_open_panels()
            )

        payload = self._upload_payload(items)
        for start in range(0, len(payload), 10):
            batch = payload[start:start + 10]
            await inp.set_input_files(batch)
            await asyncio.sleep(2 + len(batch))

    async def _list_project_files(self):
        """
        Inputs: none.
        Output: list[str] - exact filenames (from the name button's aria-label)
        in the open Files/Context dialog, either layout. Duplicates appear once
        per copy. Folder rows ("Open folder <name>") are skipped: they are not
        files, and the sync can neither compare nor delete them.
        """
        labels = await self.page.locator(", ".join(self.PROJECT_ROW_NAME)).evaluate_all(
            "els => els.map(e => e.getAttribute('aria-label'))"
        )
        files, folders = [], []
        for label in labels:
            if not label:
                continue
            if label.startswith(self.PROJECT_FOLDER_LABEL_PREFIX):
                folders.append(label[len(self.PROJECT_FOLDER_LABEL_PREFIX):])
            else:
                files.append(label)
        if folders:
            print(f"[Claude] Skipping project folder(s), not synced: {folders}")
        return files

    def _project_rows_named(self, name):
        """
        Inputs: name (str) - exact remote filename.
        Output: Locator of every file row (either layout) whose name button's
        aria-label equals name exactly ('More options for <name>' does not match).
        """
        rows = self.page.locator(", ".join(self.PROJECT_ROW))
        return rows.filter(has=self.page.get_by_label(name, exact=True))

    async def _delete_project_file(self, name):
        """
        Inputs: name (str) - exact remote filename.
        Output: None. Deletes every copy of that file: hovers its row, opens
        'More options for <name>', clicks the Delete/Remove menu item, confirms
        if a confirm dialog appears, then waits until the row count drops.
        Raises RuntimeError if the menu item is missing or a copy is still
        listed 10 s after its delete. The menu-item and confirm wording are
        unverified (the menu was closed in the captured HTML).
        """
        if name.startswith(self.PROJECT_FOLDER_LABEL_PREFIX):
            raise RuntimeError(f"[Claude] {name!r} is a folder row, not a file; not deleting it.")

        rows = self._project_rows_named(name)

        for _ in range(10):                          # cap, in case a delete fails
            before = await rows.count()
            if before == 0:
                break

            row = rows.first
            await row.scroll_into_view_if_needed()
            await row.hover()                        # the ⋯ button only shows on hover

            more = row.get_by_label(f"More options for {name}", exact=True)
            if await more.count() == 0:              # older layout: button may sit outside the row
                more = self.page.get_by_label(f"More options for {name}", exact=True)
            try:
                await more.first.click(timeout=10000)
            except Exception as e:
                raise RuntimeError(
                    f"[Claude] No 'More options for {name}' button on its row: {e}"
                ) from e

            item = self.page.get_by_role(
                "menuitem", name=re.compile(r"delete|remove", re.I)
            ).first
            try:
                await item.wait_for(state="visible", timeout=5000)
            except Exception as e:
                await self.page.keyboard.press("Escape")
                raise RuntimeError(f"[Claude] No Delete/Remove item in the menu for {name}: {e}")
            await item.click()

            try:                                     # confirm dialog, if one appears
                await self.page.get_by_role(
                    "button", name=re.compile(r"^(delete|remove|confirm)", re.I)
                ).last.click(timeout=2000)
            except Exception:
                pass

            for _ in range(20):                      # wait for this copy to disappear
                if await rows.count() < before:
                    break
                await asyncio.sleep(0.5)
            else:
                raise RuntimeError(f"[Claude] {name} is still listed after delete")

            print(f"[Claude] Deleted project file: {name}")


    async def delete_current_chat_from_recents(self) -> None:
        """
        Inputs: none.
        Output: None on success. Deletes the open claude.ai conversation via its
        sidebar "More options" menu. Raises RuntimeError if the conversation
        can't be identified, deleted, or verified as gone from Recents.
        """

        self.ensure_running()
        page = self.page

        # 1. Identify the current conversation from the URL (/chat/<id>).
        conversation_id = self._current_chat_id()
        print(f"[Claude] Preparing to delete conversation {conversation_id} from Recents.")

        # 2. Locate the exact conversation in the sidebar.
        link_selector = f"a[href='/chat/{conversation_id}']"
        chat_link = page.locator(link_selector).first

        try:
            await chat_link.wait_for(state="visible", timeout=10000)
        except Exception as exc:
            raise RuntimeError(
                "The current conversation was not found in the Claude sidebar. "
                f"Conversation ID: {conversation_id}"
            ) from exc

        # 3. Open the conversation's "More options" menu (shown on hover).
        try:
            title = (await chat_link.inner_text()).strip()
            await chat_link.hover()

            row = chat_link.locator("xpath=ancestor::li[1]")
            menu_button = row.get_by_role("button", name=re.compile(r"more options", re.I)).first
            if await menu_button.count() == 0:
                menu_button = page.get_by_label(f"More options for {title}", exact=True).first

            await menu_button.wait_for(state="visible", timeout=5000)
            await menu_button.click()
        except Exception as exc:
            raise RuntimeError(
                f"Could not open the More options menu for conversation {conversation_id}."
            ) from exc

        # 4. Click Delete in the context menu.
        try:
            delete_item = page.get_by_role("menuitem", name=re.compile(r"^delete$", re.I)).first
            await delete_item.wait_for(state="visible", timeout=5000)
            await delete_item.click()
        except Exception as exc:
            raise RuntimeError("Could not locate or click Delete in the conversation menu.") from exc

        # 5. Confirm in the dialog.
        try:
            dialog = page.get_by_role("dialog")
            await dialog.wait_for(state="visible", timeout=5000)
            confirm_button = dialog.get_by_role("button", name=re.compile(r"^delete$", re.I)).last
            await confirm_button.wait_for(state="visible", timeout=5000)
            await confirm_button.click()
        except Exception as exc:
            raise RuntimeError(
                f"Could not confirm deletion of conversation {conversation_id}. "
                "Check the browser state."
            ) from exc

        # 6. Verify it disappeared from Recents.
        await self._wait_link_gone(link_selector, conversation_id)
