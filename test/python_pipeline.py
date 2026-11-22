from test.utils import cli, run_test


OUT_DIR = "output/test/python"

DEFAULT_TASK = """
Create model.py with an object-oriented gradient descent implementation:
- class Quadratic(a, b, c): f(x) = a*x^2 + b*x + c, with value(x) and grad(x)
- class GradientDescent(lr, steps): minimize(func, x0) returns the final x
model.py is a library: no __main__ block, no prints.

Add a ### Test case window for model.py whose test program checks:
- Quadratic(1, -4, 3).value(1) == 0 and Quadratic(1, -4, 3).grad(0) == -4
- round(GradientDescent(lr=0.1, steps=200).minimize(Quadratic(1, -4, 3), x0=0.0), 3) == 2.0
- GradientDescent(lr=0.1, steps=0).minimize(Quadratic(1, -4, 3), x0=5.0) == 5.0
"""


async def main(bot_name: str, task: str) -> None:
    """Inputs: bot_name (str); task (str). Output: None. model.py -> PythonAgent."""
    await run_test(bot_name, OUT_DIR, task, title="python_pipeline",
                   target_filename="model.py", folder_name=f"{OUT_DIR}/gd_project",
                   include_source=False, timeout=120)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
