from agents.text_doc_agent import TextDocAgent
from llm.protocols.text_doc_protocol import MARKDOWN_AGENT_PROMPT


class MarkdownAgent(TextDocAgent):
    """
    Markdown (.md) agent. One entry point:

        ok = await agent.run(task, target_filename, folder_name)

      folder_name     : project folder (created if missing); every file the LLM
                        creates/changes is relative to it.
      target_filename : optional .md file (relative to folder_name, or a full
                        path) whose full text is always in the prompt.

    Whole-file edits only (newfile / modified / added at the end), no section
    paths; nothing is built or run. Flow and rules: see TextDocAgent.
    """

    AGENT_PROMPT = MARKDOWN_AGENT_PROMPT
    PROJECT_EXTS = (".md", ".markdown")
    KIND = "Markdown"
    SKIP_DIRS = TextDocAgent.SKIP_DIRS | {"_site", "site", ".obsidian"}
