import asyncio
from pathlib import Path
from playwright.async_api import async_playwright

PROFILE = Path.home() / ".config" / "playwright-chrome"

async def main():
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE),
            channel="chrome",        # use installed Google Chrome; remove for bundled Chromium
            headless=False,
            chromium_sandbox=True,
        )
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://chatgpt.com", wait_until="domcontentloaded")

        input("Log in if needed, then press Enter to close...")
        await context.close()

asyncio.run(main())
