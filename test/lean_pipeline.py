import shutil
from pathlib import Path

from test.utils import cli, run_test

WORK = Path("output/test/lean").resolve()
INPUT, OUTPUT = WORK / "input", WORK / "output"

DEFAULT_TASK = (
    "In Main.lean (start the file with `import Mathlib`) add:\n"
    "1. Define a probability mass function on a finite sample space X "
    "as a function X → ℝ, with nonnegative values and total mass equal to one.\n"
    "2. Define total variation distance: TV(P,Q) = (1/2) * ∑ x, |P x - Q x|.\n"
    "3. Define an estimator as a function X → ℝ.\n"
    "4. Define squared-error risk: risk(P, θ, δ) = ∑ x, P x * (δ x - θ)^2.\n"
    "5. Prove the two-point minimax lower bound: for pmfs P, Q, parameters θ₀, θ₁ "
    "and every estimator δ, max (risk P θ₀ δ) (risk Q θ₁ δ) ≥ (θ₀ - θ₁)^2 * (1 - TV P Q) / 8.\n"
    "6. Prove TV P Q ≤ 1, and hence the lower bound is nonnegative.\n"
    "Use Finset sums over a Fintype X. Prove all auxiliary lemmas. No `sorry`, no new axioms.\n"
)


def setup() -> None:
    """Inputs: none. Output: None. Fresh input folder with one small def."""
    shutil.rmtree(WORK, ignore_errors=True)
    INPUT.mkdir(parents=True)
    (INPUT / "Main.lean").write_text(
        "def double (n : Nat) : Nat := n + n\n", encoding="utf-8")


def show() -> None:
    """Inputs: none. Output: None. Prints the produced Main.lean."""
    print((OUTPUT / "Main.lean").read_text(encoding="utf-8"))


async def main(bot_name: str, task: str) -> None:
    """Inputs: bot_name (str); task (str). Output: None. Main.lean -> LeanAgent."""
    await run_test(bot_name, WORK, task, setup=setup, after=show,title="lean_pipeline",
                   target_filename="Main.lean", folder_name=INPUT,
                   output_folder=OUTPUT,
                   run_cmd=["lean", "Main.lean"] if shutil.which("lean") else None)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)

