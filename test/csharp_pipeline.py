from test.utils import cli, run_test

OUT_DIR = "output/test/csharp"

DEFAULT_TASK = '''
Create a headless Snake game engine in C# in the folder SnakeGame/ (relative to ./).
Create exactly these 5 files, every type public:

1. SnakeGame/SnakeGame.csproj   - net8.0 console app (OutputType Exe, Nullable enable)
2. SnakeGame/Vec2.cs            - public readonly record struct Vec2(int X, int Y) with
                                  operator +, and static Up/Down/Left/Right directions
                                  (y grows downward: Up = (0,-1), Down = (0,1))
3. SnakeGame/Snake.cs           - public class Snake: body as a deque of Vec2 (head first),
                                  Head, Length, Direction; Move(bool grow) advances the head
                                  one cell; the tail is removed unless grow is true
4. SnakeGame/Game.cs            - public class Game(int width, int height, IReadOnlyList<Vec2> foodQueue)
                                  - starts with a snake of length 3 at head (2,4), body (1,4),(0,4),
                                    direction Right, score 0, alive
                                  - Step(char cmd): 'U','D','L','R'; a command that is the exact
                                    opposite of the current direction is ignored; then move one cell
                                  - eating the current food: grow by 1, score += 10, next food from
                                    foodQueue (none left = no food)
                                  - dies (IsAlive = false) on leaving the board or hitting its own
                                    body; a dead game ignores Step
                                  - properties: Score, IsAlive, Snake
5. SnakeGame/Program.cs         - static Main, non-interactive, no ReadKey/Sleep, no randomness:
                                  plays one fixed demo game (the first game below) and prints
                                  "score: <Score>" once at the end

Add a ### Test case window for SnakeGame/Game.cs whose test program checks:
var g = new Game(8, 8, new[] { new Vec2(4,4), new Vec2(4,2), new Vec2(6,2) });
foreach (var c in "RRUURR") g.Step(c);
g.Score == 30, g.Snake.Length == 6, g.Snake.Head == new Vec2(6,2)
foreach (var c in "RR") g.Step(c);
g.IsAlive == false
var h = new Game(8, 8, new Vec2[0]); h.Step('L');
h.Snake.Head == new Vec2(3,4)   (L is opposite of Right, so it is ignored)
Add a ### Test case window for SnakeGame/Snake.cs checking that Move(false) keeps the
length and Move(true) adds one.

One class per file.
'''


async def main(bot_name: str, task: str) -> None:
    """Inputs: bot_name (str); task (str). Output: None. No target file -> agent named."""
    await run_test(bot_name, OUT_DIR, task, title="csharp_pipeline",
                   folder_name=f"{OUT_DIR}/snake", agent="csharp",
                   include_source=False, timeout=180)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
