from test.utils import cli, run_test

OUT_DIR = "output/test/web"

DEFAULT_TASK = """
Build a todo list web page (plain HTML/CSS/JavaScript with ES modules, no libraries,
no network), exactly these files:

  index.html  - <input id="new-todo">, <button id="add">Add</button>, <ul id="list">,
                <span id="count">, <button id="clear-done">Clear done</button>;
                links style.css and loads the app with
                <script type="module" src="js/app.js"></script> (relative paths)
  style.css   - minimal styling; li.done has line-through text
  js/store.js - export class TodoStore, pure logic, no DOM access:
                  add(text) -> the new item {id, text, done: false} with the text trimmed,
                               or null for blank text
                  toggle(id) flips done; clearDone() -> number of items removed
                  items() -> copies of the items in insertion order
                  remaining() -> number of items not done
  js/app.js   - import { TodoStore } from './store.js'; class TodoApp(document, store):
                  * clicking #add (or Enter in #new-todo) adds an <li> with the trimmed
                    text and empties the input; blank text adds nothing
                  * clicking an <li> toggles class "done"
                  * #count shows "N items left" ("1 item left", "0 items left") and stays up to date
                  * #clear-done removes every done <li>
                the module ends with: new TodoApp(document, new TodoStore());
                no DOMContentLoaded wrapper is needed (module scripts run after parsing)

Add a ### Test case window for js/store.js that builds its own store with
new mod.TodoStore() (not the page's) and checks:
  add("  a ") returns an item with text "a"; add("   ") returns null;
  after toggling that item remaining() is 0; after add("b") remaining() is 1;
  clearDone() returns 1 and items().map(i => i.text) deep-equals ["b"]
Add a ### Test case window for index.html that drives the page and checks:
  the initial count text is "0 items left"; adding two todos gives 2 <li> and "2 items left";
  a blank input adds nothing; clicking the first <li> gives it class "done" and "1 item left";
  Enter in #new-todo adds a todo; #clear-done removes the done <li> and leaves 2.
"""


async def main(bot_name: str, task: str) -> None:
    """
    Inputs: bot_name (str) - "chatgpt" or "claude"; task (str) - the task prompt.
    Output: None. index.html -> WebAgent: the page is opened in headless Chromium
    and both browser tests (store module through `mod`, page through the DOM) must pass.
    """
    await run_test(bot_name, OUT_DIR, task, title="web_pipeline",
                   target_filename="index.html", folder_name=f"{OUT_DIR}/todo_app",
                   include_source=False, timeout=60)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
