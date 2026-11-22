import asyncio
import sys
from pathlib import Path

# Make llm_bot/ importable when running `python test/sync_files.py`
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llm.session.claude_session import ClaudeSession

PROJECT_ROOT = Path(__file__).resolve().parents[1]   # folder that contains llm_bot/

FILES = [
    "agents/*",
]

PROJECT_URL = "https://claude.ai/project/123456abcd"


async def main():
    bot = ClaudeSession(login_to_claude=True)


    # 1. Preview first: no browser action, just compares hashes.
    await bot.sync_project_files(FILES, root=PROJECT_ROOT, dry_run=True)

    # 2. Open the browser (sends no prompt) and run the real sync.
    await bot._initialize_provider()


    try:
        result = await bot.sync_project_files(
            FILES, root=PROJECT_ROOT, project_url=PROJECT_URL
        )
        print("updated:  ", result["updated"])
        print("unchanged:", result["unchanged"])
        print("missing:  ", result["missing"])
    finally:
        await bot.stop()


asyncio.run(main())
