from test.utils import cli, run_test

OUT_DIR = "output/test/auto_route"

DEFAULT_TASK = (
    "Create a small Python module calc.py with a Calculator class "
    "(add, sub, mul, div; div by zero raises ZeroDivisionError). "
    "calc.py is a library: no __main__ block, no prints. "
    "Add a ### Test case window for calc.py whose test program checks "
    "add(2, 3) == 5, div(6, 3) == 2 and that div(1, 0) raises ZeroDivisionError."
)


async def main(bot_name: str, task: str) -> None:
    """Inputs: bot_name (str); task (str). Output: None. No agent, no file: routed by the reply."""
    await run_test(bot_name, OUT_DIR, task, title="auto_route_pipeline",
                   folder_name=f"{OUT_DIR}/proj")


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
