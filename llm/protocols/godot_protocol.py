from llm.protocols.protocol_mixin import (
    CODE_WINDOW_PROMPT,
    code_tests_prompt,
)

GODOT_SCRIPT_RULES = """
GODOT / GDSCRIPT (.gd, .tscn, .tres, project.godot, .gdshader)
- Use Godot 4 and GDScript 2.0 syntax.
- A project is rooted at project.godot. Preserve existing scene/resource references,
  node paths, signal connections, input actions, and autoload configuration.
- GDScript uses indentation, not braces. Use tabs consistently with the surrounding
  file. Use `extends`, `class_name`, `signal`, `enum`, `const`, `var`, and `func`
  declarations in idiomatic GDScript.
- Titles in the structure tree: [class, Name], [function, name], [signal, name],
  [enum, Name], [variable, name], [constant, name]. Methods are nested under
  their class when the structure tree shows that nesting.
- Do not add test-only functions or debug output to project files.
- The project is checked with Godot headless editor import/parse. If project.godot
  configures run/main_scene, that scene is also launched headlessly.
- Tests are standalone .gd scripts extending SceneTree. Use `_initialize()` or
  `_init()` to run assertions, call `quit(0)` on success, and `quit(1)` on failure.
  Print a useful expected/actual message before failing. Do not create windows,
  await timers, start servers, or wait for user input.
- A test script can load project resources with `load("res://path")` and instantiate
  scenes with `PackedScene.instantiate()`. Use `assert` only when the test runner's
  exit status is guaranteed to reflect failure; otherwise explicitly call `quit(1)`.
"""

GODOT_TEST_RULES = """
GDScript test program rules:
- The test file must be a complete standalone `.gd` script extending `SceneTree`.
- Implement `_initialize()` and finish synchronously.
- For each failed check, print the expected and actual values and call `quit(1)`.
- On success, call `quit(0)`.
- Use `load("res://...")` for project resources. Do not depend on a running editor.
"""

GODOT_AGENT_PROMPT = (
    "GODOT AGENT\n"
    + CODE_WINDOW_PROMPT
    + "\n"
    + GODOT_SCRIPT_RULES
    + code_tests_prompt("GDScript", GODOT_TEST_RULES)
)
