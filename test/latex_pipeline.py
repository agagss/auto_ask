from test.utils import cli, run_test

OUT_DIR = "output/test/latex"
TOPIC = "gradient_descent"

DEFAULT_TASK = (
    f"write or modify latex file that summarize sota {TOPIC} "
    "theorems/topics/practice architecture,\n"
    "with source url at the end of each item,\n"
    "give related theorems and concise proof.\n"
)


async def main(bot_name: str, task: str) -> None:
    """Inputs: bot_name (str); task (str). Output: None. .tex -> LatexAgent."""
    await run_test(bot_name, OUT_DIR, task,title="latex_pipeline",
                   target_filename=f"{OUT_DIR}/{TOPIC}.tex",
                   extra_prompt="use sota books/papers/articles,\n",
                   include_source=False, max_rounds=3)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
