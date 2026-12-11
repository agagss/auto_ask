import asyncio
import re
import shutil
import tempfile

from pathlib import Path
from urllib.parse import urlparse

from llm.session.llm_session import ChatSession


class GeminiSession(ChatSession):

    BASE_URL = "https://gemini.google.com"
    HOST = "gemini.google.com"

    # A chat's address: /app/<id> (also /u/<n>/app/<id>); a notebook: /notebook/<id>.
    CHAT_ID_RE = re.compile(r"/(?:app|notebook)/([^/]+)")
    CHAT_URL_PATH = "/app/{id}"

    DEFAULT_DEBUG_PORT = 9224         # its own port: ChatGPT 9222, Claude 9223, DeepSeek 9225
    PROFILE_DIR_NAME = "playwright-gemini"

    NEW_TURN_TIMEOUT_SEC = 300              # wait for the reply to the sent prompt to start
    STOP_BUTTON_APPEAR_TIMEOUT_MS = 10000   # wait for the stop button to show up
    RESPONSE_TIMEOUT_SEC = 900              # wait for the stop button to go away (reply done)

    # --------------------------------------------------
    # Selectors
    # --------------------------------------------------

    # The prompt box, from the supplied HTML: <rich-textarea> holds the Quill editor
    # div.ql-editor (contenteditable, role=textbox, aria-label "Enter a prompt for
    # Gemini") AND a hidden div.ql-clipboard that is contenteditable too - so a bare
    # 'rich-textarea div[contenteditable]' can pick the hidden one. Most specific
    # first; get_composer only takes visible matches.
    COMPOSER_SELECTORS = [
        'rich-textarea div.ql-editor[contenteditable="true"]',
        'div.ql-editor[contenteditable="true"][role="textbox"]',
        'div[contenteditable="true"][aria-label*="prompt" i]',
        'div[contenteditable="true"][role="textbox"]',
    ]
    COMPOSER_PICK = "last"

    # From the supplied HTML: div[data-test-id="send-button-container"] >
    # gem-icon-button.send-button > button[aria-label="Send message"]. The container
    # only shows (class "has-input") once Gemini's editor has registered the text.
    SEND_BUTTON_SELECTORS = [
        '[data-test-id="send-button-container"] button[aria-label="Send message"]',
        'gem-icon-button.send-button button',
        'button[aria-label="Send message"]',
        'button[aria-label="Send"]',
        'button[data-test-id="send-button"]',
    ]

    # One element per prompt sent in the chat (counted to see that a send went out).
    USER_TURN_SELECTOR = 'user-query'

    STOP_BUTTON_SELECTORS = [
        'button[aria-label*="Stop"]',
        '[data-test-id="stop-button"]',
        'button[data-test-id="stop-button"]',
    ]

    # Based on the HTML supplied.
    COPY_BUTTON_SELECTORS = [
        'copy-button button[aria-label="Copy"]',
    ]

    # One element per reply, in chat order: reply number k is the k-th one.
    RESPONSE_SELECTOR = 'model-response'

    # The reply = the first reply after your last message (wait_reply_after_prompt).
    USER_MSG_SELECTOR = 'user-query'
    REPLY_MSG_SELECTOR = 'model-response'

    # Any message turn of an open chat (ChatSession._chat_has_history): a saved chat
    # that shows none of these was deleted or not found.
    HISTORY_SELECTOR = 'model-response, user-query'

    # --------------------------------------------------
    # Login detection (is_logged_in)
    # --------------------------------------------------
    # Signed in = the page has the account button: the account picture at the top
    # right links to the account menu (accounts.google.com/SignOutOptions), in every
    # interface language. A signed-out page (it still shows the chat box) has no such
    # link. Same test as document.querySelector(ACCOUNT_BUTTON_SELECTOR) in DevTools.
    ACCOUNT_BUTTON_SELECTOR = 'a[href*="accounts.google.com/SignOutOptions"]'

    # --------------------------------------------------
    # "Log in to access more features" pop-up (signed out)
    # --------------------------------------------------
    # Signed out, Gemini now and then opens a sign-in nudge (<sign-in-nudge-dialog>
    # with "Not now" and "Log in") over the chat. A watcher (_watch_sign_in_nudge)
    # looks for it every SIGN_IN_NUDGE_CHECK_SEC and clicks "Not now"
    # (gem-button[data-test-id="cancel-button"]). Scoped to the nudge dialog, so it never
    # touches another dialog's cancel button (e.g. the delete confirmation).
    SIGN_IN_NUDGE_CHECK_SEC = 10
    SIGN_IN_NUDGE_DISMISS_SELECTORS = [
        'sign-in-nudge-dialog gem-button[data-test-id="cancel-button"] button',
        'sign-in-nudge-dialog [data-test-id="cancel-button"]',
    ]

    # --------------------------------------------------
    # Chat deletion selectors (sidebar "Recent")
    # --------------------------------------------------

    # Unverified against captured HTML: data-test-id selectors are tried
    # first, then role/label fallbacks. Validate against your Gemini UI.
    SIDEBAR_TOGGLE_SELECTORS = [
        'button[data-test-id="side-nav-menu-button"]',
        'button[aria-label="Main menu"]',
    ]

    CHAT_ACTIONS_BUTTON = 'button[data-test-id="actions-menu-button"]'

    CHAT_DELETE_ITEM = 'button[data-test-id="delete-button"]'

    CHAT_DELETE_CONFIRM = 'button[data-test-id="confirm-button"]'

    # --------------------------------------------------
    # Notebook / Sources selectors
    # --------------------------------------------------

    NOTEBOOK_SELECTOR = 'a[href^="/notebook/"]'

    SOURCES_PANEL_SELECTOR = "project-create-sources"

    UPLOAD_MENU_SELECTOR = (
        '[data-test-id="bot-uploader-button"]'
    )

    UPLOAD_LOCAL_SELECTOR = (
        'button[aria-label^="Upload files"]'
    )

    UPLOAD_TRIGGER_SELECTOR = (
        '[data-test-id="hidden-local-file-upload-button"]'
    )

    FILES_AREA_SELECTOR = ".files-preview-area"

    # --------------------------------------------------
    # Attachment chip selectors
    # --------------------------------------------------

    ATTACHMENT_CHIP_SELECTOR = "mat-basic-chip"

    # --------------------------------------------------
    # Supported Notebook file extensions
    # --------------------------------------------------

    # Uploaded as they are (_prepare_upload_file); any other extension in
    # PROJECT_FILE_EXTS goes up as a .txt copy. This is a configurable allowlist,
    # not a guarantee that Google accepts every format in every account.
    SUPPORTED_FILE_EXTENSIONS = {
        ".pdf",
        ".docx",
        ".txt",
        ".md",
        ".csv",
        ".pptx",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".mp3",
        ".wav",
    }

    SUPPORTS_PROJECT_FILES = True

    PROJECT_FILE_EXTS = (
        ".pdf",
        ".docx",
        ".txt",
        ".md",
        ".csv",
        ".pptx",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".mp3",
        ".wav",
        ".py",
        ".js",
        ".json",
        ".html",
        ".css",
        ".java",
        ".cpp",
        ".c",
        ".h",
        ".cs",
        ".go",
        ".rs",
        ".sql",
        ".xml",
        ".yaml",
        ".yml",
        ".toml",
        ".sh",
        ".bat",
    )

    # --------------------------------------------------
    # Initialization
    # --------------------------------------------------

    def __init__(
        self,
        headless: bool = False,
        login_to_gemini: bool = False,
        profile_dir: str | Path | None = None,
        debug_port: int | None = None,
        agent_skill: str | None = None,
        chat_title: str | None = None,
    ):
        """
        Inputs: headless (bool); login_to_gemini (bool) - persistent Chrome profile
        over CDP (Gemini also runs signed out with it off); profile_dir
        (str|Path|None); debug_port (int|None, None = 9224); agent_skill (str|None);
        chat_title (str|None).
        Output: None (configures the instance).
        """
        super().__init__(
            headless=headless,
            agent_skill=agent_skill,
            chat_title=chat_title,
            login=login_to_gemini,
            profile_dir=profile_dir,
            debug_port=debug_port,
        )

        # The last is_logged_in() result printed, so a changed state is logged once.
        self._login_reason: str | None = None

        # The sign-in pop-up watcher (_watch_sign_in_nudge) while the session runs.
        self._nudge_task: asyncio.Task | None = None

    # --------------------------------------------------
    # Login detection
    # --------------------------------------------------

    async def is_logged_in(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the page holds the account button
        (ACCOUNT_BUTTON_SELECTOR, the DOM equivalent of
        document.querySelector('a[href*="accounts.google.com/SignOutOptions"]') !== null);
        False otherwise, also while the page is loading or cannot be read. Prints the
        result whenever it changes, so the log shows why a run is still waiting for a
        sign-in. Raises RuntimeError when the session is not running (ensure_running).
        """
        self.ensure_running()

        try:
            found = await self.page.locator(self.ACCOUNT_BUTTON_SELECTOR).count() > 0
        except Exception:
            found = False

        reason = ("signed in (account button found)" if found
                  else "no account button on the page yet (signed out, or still loading)")
        if reason != self._login_reason:
            self._login_reason = reason
            print(f"[Gemini] Login check: {reason}")
        return found

    # --------------------------------------------------
    # Sign-in pop-up watcher (start-up and shutdown hooks)
    # --------------------------------------------------

    async def dismiss_sign_in_nudge(self) -> bool:
        """
        Inputs: none.
        Output: bool - True when the "Log in to access more features" dialog was open
        and its "Not now" button was clicked; False when it is not shown, or there is
        no page (yet). Never raises.
        """
        page = self.page
        if page is None or page.is_closed():
            return False
        for selector in self.SIGN_IN_NUDGE_DISMISS_SELECTORS:
            try:
                button = page.locator(selector).first
                if not await button.is_visible():
                    continue
                await button.click(timeout=3000)
                print('[Gemini] Closed the "Log in to access more features" pop-up (Not now).')
                return True
            except Exception:
                continue
        return False

    async def _watch_sign_in_nudge(self) -> None:
        """
        Inputs: none.
        Output: None. Runs beside the session until it stops or is cancelled: every
        SIGN_IN_NUDGE_CHECK_SEC it closes the sign-in pop-up when it is open
        (dismiss_sign_in_nudge); while there is no page yet it just waits.
        """
        while self.running:
            await self.dismiss_sign_in_nudge()
            await asyncio.sleep(self.SIGN_IN_NUDGE_CHECK_SEC)

    def _start_sign_in_nudge_watch(self) -> None:
        """
        Inputs: none.
        Output: None. Starts _watch_sign_in_nudge in the running event loop, unless one
        is already running (a finished one is replaced).
        """
        task = self._nudge_task
        if task is None or task.done():
            self._nudge_task = asyncio.create_task(self._watch_sign_in_nudge())

    async def _stop_sign_in_nudge_watch(self) -> None:
        """
        Inputs: none.
        Output: None. Cancels the watcher (if any) and waits for it to end. Never raises
        its errors.
        """
        task, self._nudge_task = self._nudge_task, None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    async def _initialize_provider(self):
        """
        Inputs: none.
        Output: None. Starts the sign-in pop-up watcher first (so a pop-up that shows
        while the site opens, or during the wait for a sign-in, is closed too), then
        ChatSession._initialize_provider. If start-up fails, the watcher is stopped.
        """
        self._start_sign_in_nudge_watch()
        try:
            await super()._initialize_provider()
        except BaseException:
            await self._stop_sign_in_nudge_watch()
            raise

    async def stop(self):
        """
        Inputs: none.
        Output: None. Stops the sign-in pop-up watcher, then shuts the session down as
        ChatSession.stop does.
        """
        await self._stop_sign_in_nudge_watch()
        await super().stop()

    # --------------------------------------------------
    # Submit: ChatSession.submit_prompt (shared); this nudge is its hook
    # --------------------------------------------------

    async def _nudge_composer(self, composer) -> None:
        """
        Inputs: composer (Locator) - the prompt box holding the prompt.
        Output: None. Types a space and deletes it again with real key presses at the
        end of the text, so Gemini's editor (Quill / Angular) registers text that
        fill() put in without key events - that is what makes the Send button
        appear. The prompt is left unchanged. Errors are ignored.
        """
        try:
            await composer.focus()
            await self.page.keyboard.press("Control+End")
            await self.page.keyboard.type(" ")
            await self.page.keyboard.press("Backspace")
            await asyncio.sleep(0.3)
        except Exception:
            pass

    # --------------------------------------------------
    # Send prompt
    # --------------------------------------------------

    async def send_prompt(
        self,
        prompt_text: str,
    ) -> str:
        """
        Inputs: prompt_text (str).
        Output: str - Gemini's reply to THIS prompt. Picks the reply's index first
        (reply_slot: round_idx, checked against the page), sends, waits up to
        NEW_TURN_TIMEOUT_SEC for that reply to appear, then reads exactly that
        reply (get_response).
        """

        self.ensure_running()

        composer = await self.get_composer()
        await self.wait_composer_ready(composer)

        print(
            "[Gemini] Prompt length:",
            len(prompt_text),
        )

        # The reply to this prompt is reply number index + 1 on the page.
        index = await self.reply_slot(self.RESPONSE_SELECTOR, "reply")

        # Insert the complete prompt (ChatSession._insert_prompt: chunked paste; it
        # clears the composer first and raises if the prompt did not land, so no
        # separate check, which could block 30 s on a frozen page, is needed).
        composer = await self._insert_prompt(composer, prompt_text)

        # Preserve the ChatSession pause functionality.
        await self.pause_before_next_send(composer)

        # Your messages already in the page: none of them is this prompt.
        before = await self.mark_old_prompts()

        turns_before = await self._count(self.USER_TURN_SELECTOR)

        async def new_turn() -> bool:
            """Inputs: none. Output: bool - a user turn was added since the send."""
            return await self._count(self.USER_TURN_SELECTOR) > turns_before

        # Shared send (ChatSession.submit_prompt): SEND_ATTEMPTS tries, each checked.
        await self.submit_prompt(
            composer, also=[("new user turn", new_turn), ("stop button", self._generating)])

        print(f"[Gemini] Prompt submitted; waiting for reply #{index + 1}.")

        # The reply = the first model-response after your last message (scrolled to
        # the bottom); done = no Stop button AND its own Copy button is there (inside
        # the reply or right after it: the action bar sits in the response footer).
        try:
            response, copy = await self.wait_reply_after_prompt(
                prompt_text, before, self.COPY_BUTTON_SELECTORS[0],
                start_timeout_ms=self.NEW_TURN_TIMEOUT_SEC * 1000,
                timeout_ms=self.RESPONSE_TIMEOUT_SEC * 1000,
                appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS,
                what=f"Gemini reply #{index + 1}")
        except RuntimeError as exc:
            raise RuntimeError(f"Gemini prompt was not answered: {exc}") from exc

        return await self.get_response(index, prompt_text, response=response, copy=copy)

    # --------------------------------------------------
    # Get response
    # --------------------------------------------------

    async def get_response(self, index: int | None = None,
                           prompt_text: str | None = None,
                           response=None, copy=None) -> str:
        """
        Inputs: index (int | None) - 0-based reply number (logging and round_idx;
        None = the newest reply); prompt_text (str | None) - the prompt it answers,
        used to make sure the prompt itself was not copied; response, copy
        (Locator | None) - the reply and its Copy button found by send_prompt
        (wait_reply_after_prompt: already finished).
        Output: str - that reply, copied with its Copy button (copy_with_button),
        else its page text. Without `response` (called on its own): the reply at
        position index, waited for until no Stop button is shown AND its own Copy
        button is there (wait_reply_done). Sets round_idx to index + 1
        (finish_round). Raises RuntimeError when it cannot be read or the prompt
        came back instead.
        """

        self.ensure_running()

        if index is None:
            index = (self.round_idx if response is not None
                     else max(await self._count(self.RESPONSE_SELECTOR) - 1, 0))

        if response is None:
            response = await self.wait_nth(self.RESPONSE_SELECTOR, index,
                                           self.RESPONSE_TIMEOUT_SEC * 1000, "the Gemini reply")
            await self.wait_reply_done(
                response.locator(self.COPY_BUTTON_SELECTORS[0]).first,
                self.RESPONSE_TIMEOUT_SEC * 1000, appear_ms=self.STOP_BUTTON_APPEAR_TIMEOUT_MS,
                what=f"Gemini reply #{index + 1}")
        print(f"[Gemini] Reply #{index + 1} finished.")

        # Allow Angular to finish rendering, then mark the reply again (a redraw
        # drops the marks).
        await asyncio.sleep(1)
        await self.refresh_reply_marks()

        text = ""
        is_last = (copy is None
                   and await self._count(self.RESPONSE_SELECTOR) == index + 1)

        # Preferred method: copy this response with its own button (the page's last
        # Copy button only when this is the newest response).
        try:
            await response.scroll_into_view_if_needed(timeout=5000)
            await response.hover()
        except Exception:
            pass

        candidates = [copy] if copy is not None else []
        for selector in self.COPY_BUTTON_SELECTORS:
            candidates.append(response.locator(selector).last)
            if is_last:
                candidates.append(self.page.locator(selector).last)

        for button in candidates:
            try:
                await button.wait_for(state="visible", timeout=5000)
            except Exception:
                continue
            text = await self.copy_with_button(button, f"reply #{index + 1}")
            if text:
                break

        # Fallback: extract this response from the DOM.
        if not text:
            text = (await response.inner_text(timeout=10000)).strip()

        if not text:
            raise RuntimeError(
                f"Could not extract Gemini response #{index + 1}."
            )

        if self.same_as_prompt(text, prompt_text):
            raise RuntimeError(
                f"Reading Gemini reply #{index + 1} gave back the prompt itself; "
                "check GeminiSession.RESPONSE_SELECTOR."
            )

        self.finish_round(index)
        return text

    # --------------------------------------------------
    # Chat addresses (chat or notebook)
    # --------------------------------------------------

    def _token_extra(self) -> dict:
        """
        Inputs: none (uses the page URL).
        Output: dict - {"kind": "notebook"} for a notebook page, else {"kind": "chat"};
        stored in the resume token so the right address is opened again.
        """
        is_notebook = "/notebook/" in urlparse(self.page.url).path
        return {"kind": "notebook" if is_notebook else "chat"}

    def chat_url_for(self, urlid: str, token: dict | None = None) -> str:
        """
        Inputs: urlid (str); token (dict|None) - the resume token ("kind").
        Output: str - BASE_URL/notebook/<id> for a notebook, else BASE_URL/app/<id>.
        """
        if (token or {}).get("kind") == "notebook":
            return f"{self.BASE_URL}/notebook/{urlid}"
        return super().chat_url_for(urlid, token)

    # --------------------------------------------------
    # Delete chat
    # --------------------------------------------------

    async def _first_visible(
        self,
        candidates,
        timeout_ms: int = 5000,
    ):

        """
        Inputs: candidates (list[Locator]) - tried in order on every poll;
        timeout_ms (int) - how long to keep polling.
        Output: Locator | None - the first visible match (its .first), or
        None if none became visible in time. Never raises.
        """

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_ms / 1000

        while True:

            for locator in candidates:

                try:

                    if (
                        await locator.count()
                        and await locator.first.is_visible()
                    ):
                        return locator.first

                except Exception:
                    continue

            if loop.time() >= deadline:
                return None

            await asyncio.sleep(0.25)

    async def delete_current_chat_from_recents(self) -> None:

        """
        Inputs: none.
        Output: None on success. Deletes the open Gemini conversation via
        its sidebar actions menu (opens the sidebar first if collapsed),
        then confirms the dialog. Raises RuntimeError if the conversation
        can't be identified, deleted, or verified as gone from the sidebar.
        The selectors are unverified; see the class constants.
        """

        self.ensure_running()

        page = self.page

        # 1. Identify the conversation (/app/<id>).
        conversation_id = self._current_chat_id()

        print(
            f"[Gemini] Preparing to delete conversation {conversation_id}."
        )

        link_selector = f'a[href$="/app/{conversation_id}"]'

        # 2. Find it in the sidebar; open the sidebar if it is collapsed.
        chat_link = await self._first_visible(
            [page.locator(link_selector)],
            timeout_ms=5000,
        )

        if chat_link is None:

            toggle = await self._first_visible(
                [page.locator(s) for s in self.SIDEBAR_TOGGLE_SELECTORS],
                timeout_ms=3000,
            )

            if toggle is not None:

                try:
                    await toggle.click()
                except Exception:
                    pass

            chat_link = await self._first_visible(
                [page.locator(link_selector)],
                timeout_ms=10000,
            )

        if chat_link is None:

            raise RuntimeError(
                "The current conversation was not found in the Gemini sidebar. "
                f"Conversation ID: {conversation_id}"
            )

        # 3. Open its actions menu (shown on hover).
        try:

            await chat_link.hover()

        except Exception:
            pass

        actions_pattern = re.compile(r"more|options|actions", re.I)

        menu_button = await self._first_visible(
            [
                chat_link.locator(self.CHAT_ACTIONS_BUTTON),
                chat_link.locator("xpath=..").locator(self.CHAT_ACTIONS_BUTTON),
                chat_link.locator(
                    "xpath=ancestor::*[.//button[@data-test-id='actions-menu-button']][1]"
                ).locator(self.CHAT_ACTIONS_BUTTON),
                chat_link.locator("xpath=..").get_by_role(
                    "button", name=actions_pattern
                ),
            ],
            timeout_ms=5000,
        )

        if menu_button is None:

            raise RuntimeError(
                "Could not find the actions menu for conversation "
                f"{conversation_id}."
            )

        await menu_button.click()

        # 4. Click Delete in the menu.
        delete_item = await self._first_visible(
            [
                page.locator(self.CHAT_DELETE_ITEM),
                page.get_by_role(
                    "menuitem", name=re.compile(r"^\s*delete", re.I)
                ),
            ],
            timeout_ms=5000,
        )

        if delete_item is None:

            await page.keyboard.press("Escape")

            raise RuntimeError(
                "Could not locate Delete in the conversation menu."
            )

        await delete_item.click()

        # 5. Confirm in the dialog.
        confirm_button = await self._first_visible(
            [
                page.locator(self.CHAT_DELETE_CONFIRM),
                page.locator("[role='dialog'], [role='alertdialog']").get_by_role(
                    "button", name=re.compile(r"^\s*delete", re.I)
                ),
            ],
            timeout_ms=5000,
        )

        if confirm_button is None:

            raise RuntimeError(
                "Could not confirm deletion of conversation "
                f"{conversation_id}. Check the browser state."
            )

        await confirm_button.click()

        # 6. Verify it disappeared from the sidebar.
        await self._wait_link_gone(link_selector, conversation_id)

    # --------------------------------------------------
    # Notebook navigation
    # --------------------------------------------------

    async def _open_project_files(
        self,
        project_name=None,
    ):

        self.ensure_running()

        if project_name:

            if str(project_name).startswith("http"):

                await self.page.goto(
                    project_name,
                    wait_until="domcontentloaded",
                )

            else:

                notebook = self.page.locator(
                    self.NOTEBOOK_SELECTOR
                ).filter(
                    has_text=str(project_name)
                ).first

                await notebook.wait_for(
                    state="visible",
                    timeout=10000,
                )

                await notebook.click()

                await self.page.wait_for_timeout(
                    1000
                )

        await self.page.locator(
            self.SOURCES_PANEL_SELECTOR
        ).wait_for(
            state="visible",
            timeout=15000,
        )

        print(
            "[Gemini] Notebook Sources panel opened."
        )

    # --------------------------------------------------
    # Prepare files for upload
    # --------------------------------------------------

    def _prepare_upload_file(
        self,
        file_path: str | Path,
        temp_dir: Path,
    ) -> tuple[Path, bool]:

        """
        Prepare a local file for Gemini Notebook upload.

        Supported extension:
            Original file is uploaded.

        Unsupported extension:
            A temporary copy is created:

                script.py -> script_py.txt

        Returns:
            (prepared_path, is_temporary)
        """

        source = Path(file_path)

        if not source.is_file():

            raise FileNotFoundError(
                f"File does not exist: {source}"
            )

        extension = source.suffix.lower()

        if extension in self.SUPPORTED_FILE_EXTENSIONS:

            return source, False

        temp_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        extension_name = (
            extension.lstrip(".")
            if extension
            else "file"
        )

        temp_name = (
            f"{source.stem}_{extension_name}.txt"
        )

        temp_path = temp_dir / temp_name

        # Copy the original bytes without modifying the source.
        shutil.copy2(
            source,
            temp_path,
        )

        print(
            f"[Gemini] Unsupported extension: {extension}"
        )

        print(
            f"[Gemini] Temporary upload file: {temp_path.name}"
        )

        return temp_path, True

    # --------------------------------------------------
    # Upload Notebook files
    # --------------------------------------------------

    async def _upload_project_files(
        self,
        items,
    ):

        """
        Upload files to Gemini Notebook Sources.

        Inputs:
            items:
                (remote_name, local_path) pairs.

        Unsupported extensions are uploaded as temporary
        .txt files.

        Temporary files are removed after the upload operation
        finishes, whether successful or unsuccessful.
        """

        self.ensure_running()

        if not items:
            return

        prepared_files = []
        temporary_files = []

        # Use a unique temporary directory for every upload call.
        temp_dir = Path(
            tempfile.mkdtemp(
                prefix="gemini_upload_"
            )
        )

        try:

            # ------------------------------------------
            # Prepare files
            # ------------------------------------------

            for remote_name, local_path in items:

                source = Path(local_path)

                if not source.is_file():

                    raise FileNotFoundError(
                        f"Upload file not found: {source}"
                    )

                prepared_path, is_temporary = (
                    self._prepare_upload_file(
                        source,
                        temp_dir,
                    )
                )

                prepared_files.append(
                    prepared_path
                )

                if is_temporary:

                    temporary_files.append(
                        prepared_path
                    )

            if not prepared_files:
                return

            # ------------------------------------------
            # Open Sources panel
            # ------------------------------------------

            await self.page.locator(
                self.SOURCES_PANEL_SELECTOR
            ).wait_for(
                state="visible",
                timeout=10000,
            )

            # ------------------------------------------
            # Open local upload menu
            # ------------------------------------------

            upload_menu = self.page.locator(
                self.UPLOAD_MENU_SELECTOR
            ).first

            await upload_menu.wait_for(
                state="visible",
                timeout=10000,
            )

            await upload_menu.click()

            upload_local = self.page.locator(
                self.UPLOAD_LOCAL_SELECTOR
            ).first

            await upload_local.wait_for(
                state="visible",
                timeout=5000,
            )

            # ------------------------------------------
            # Trigger file chooser
            # ------------------------------------------

            async with self.page.expect_file_chooser() as chooser_info:

                await self.page.locator(
                    self.UPLOAD_TRIGGER_SELECTOR
                ).click()

            chooser = await chooser_info.value

            await chooser.set_files(
                [str(p) for p in prepared_files]
            )

            print(
                f"[Gemini] Uploaded {len(prepared_files)} file(s)."
            )

            # ------------------------------------------
            # Wait for upload processing
            # ------------------------------------------

            files_area = self.page.locator(
                self.FILES_AREA_SELECTOR
            )

            await files_area.wait_for(
                state="visible",
                timeout=15000,
            )

            # Wait for uploaded names to appear where
            # the UI exposes them.
            expected_names = [
                p.name for p in prepared_files
            ]

            for _ in range(60):

                try:

                    area_text = await files_area.inner_text()

                    if all(
                        name in area_text
                        for name in expected_names
                    ):
                        break

                except Exception:
                    pass

                await asyncio.sleep(1)

            print(
                "[Gemini] Upload operation completed."
            )

        except Exception as exc:

            print(
                f"[Gemini] Upload failed: {exc}"
            )

            raise

        finally:

            # ------------------------------------------
            # Delete temporary files
            # ------------------------------------------

            # This executes after the upload operation
            # completes or raises an exception.
            #
            # Original files are never deleted.

            for temp_file in temporary_files:

                try:

                    temp_file.unlink(
                        missing_ok=True
                    )

                    print(
                        "[Gemini] Deleted temporary file:",
                        temp_file.name,
                    )

                except OSError as exc:

                    print(
                        "[Gemini] Could not delete temporary file:",
                        exc,
                    )

            try:

                shutil.rmtree(
                    temp_dir,
                    ignore_errors=True,
                )

            except Exception:
                pass

    # --------------------------------------------------
    # List Notebook files
    # --------------------------------------------------

    async def _list_project_files(self):

        self.ensure_running()

        files_area = self.page.locator(
            self.FILES_AREA_SELECTOR
        )

        await files_area.wait_for(
            state="visible",
            timeout=10000,
        )

        # The supplied HTML only showed the empty state.
        # This extracts visible text until uploaded-file
        # card markup is available.
        text = await files_area.inner_text()

        return [
            line.strip()
            for line in text.splitlines()
            if line.strip()
        ]

    # --------------------------------------------------
    # Delete attached file
    # --------------------------------------------------

    async def _delete_project_file(
        self,
        name: str,
    ) -> bool:

        """
        Remove an attachment using its mat-basic-chip.

        Based on supplied HTML:

        <mat-basic-chip>
            ...
            <button aria-label="close filename">
        """

        self.ensure_running()

        filename = Path(name).name

        chip = self.page.locator(
            self.ATTACHMENT_CHIP_SELECTOR
        ).filter(
            has=self.page.locator(
                f'button[aria-label="close {filename}"]'
            )
        )

        if await chip.count() == 0:

            print(
                f"[Gemini] Attachment not found: {filename}"
            )

            return False

        delete_button = chip.locator(
            f'button[aria-label="close {filename}"]'
        ).first

        try:

            await delete_button.click()

            await chip.wait_for(
                state="detached",
                timeout=5000,
            )

            print(
                f"[Gemini] Removed attachment: {filename}"
            )

            return True

        except Exception as exc:

            print(
                f"[Gemini] Could not remove {filename}: {exc}"
            )

            return False
