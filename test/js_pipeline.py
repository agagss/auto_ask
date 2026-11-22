from test.utils import cli, run_test

OUT_DIR = "output/test/js"

DEFAULT_TASK = """
Create a small utilities library in Node.js (CommonJS, no npm packages), one class per file:

  lru_cache.js     - class LRUCache(capacity): get(key) (marks it most recently used),
                     set(key, value) (evicts the least recently used over capacity),
                     has(key), size, keys() ordered from least to most recently used. Use a Map.
  event_emitter.js - class EventEmitter: on(name, fn), off(name, fn),
                     emit(name, ...args) -> number of listeners called; once(name, fn).
                     Do not extend Node's EventEmitter.
Both files only export their class: no main.js, no prints, no require.main block.

Add a ### Test case window for lru_cache.js whose test program checks:
  const c = new LRUCache(2); c.set("a",1); c.set("b",2); c.get("a"); c.set("c",3);
  c.keys() deep-equals ["a","c"], c.has("b") is false, c.size is 2
Add a ### Test case window for event_emitter.js whose test program checks:
  const e = new EventEmitter(); let total = 0; const fn = n => { total += n; };
  e.on("add", fn); e.once("add", n => { total += 100 * n; });
  e.emit("add", 1) is 2, then e.emit("add", 2) is 1, then total is 103;
  after e.off("add", fn), e.emit("add", 3) is 0 and total is still 103
"""


async def main(bot_name: str, task: str) -> None:
    """Inputs: bot_name (str); task (str). Output: None. lru_cache.js -> JsAgent."""
    await run_test(bot_name, OUT_DIR, task, title="js_pipeline",
                   target_filename="lru_cache.js", folder_name=f"{OUT_DIR}/utils_lib",
                   include_source=False, timeout=60)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
