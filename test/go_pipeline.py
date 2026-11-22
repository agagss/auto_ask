from test.utils import cli, run_test

OUT_DIR = "output/test/go"

DEFAULT_TASK = """
Create a small word-statistics tool in Go (standard library only). The module path is
given with the project state; use it for the imports between packages.

  lru/cache.go          - package lru: generic LRU cache
                          type Cache[K comparable, V any] struct (unexported fields)
                          func New[K comparable, V any](capacity int) (*Cache[K, V], error)
                            capacity < 1 returns the error "capacity must be at least 1"
                          (c *Cache[K, V]) Get(k K) (V, bool)  - a hit makes k most recent
                          (c *Cache[K, V]) Put(k K, v V)       - inserting past capacity
                                                                 evicts the least recent key
                          (c *Cache[K, V]) Len() int
                          (c *Cache[K, V]) Keys() []K          - most recent first
  wordfreq/wordfreq.go  - package wordfreq:
                          type Pair struct { Word string; Count int }
                          func Count(text string) map[string]int - lower-cased words made of
                            letters and digits (anything else separates words)
                          func Top(counts map[string]int, n int) []Pair - highest count first,
                            ties by word ascending; n larger than len(counts) returns all
                          (p Pair) String() string -> "word:count"
  main.go               - package main: counts the words of a constant text, prints the
                          top 3 pairs one per line, then puts each of them in an lru.Cache
                          of capacity 2 and prints its Keys(). No input, no flags.

Add a ### Test case window for lru/cache.go whose test checks:
 1. New[string, int](0) returns a non-nil error
 2. with capacity 2: Put a, Put b, Get a, Put c -> Get("b") misses, Len() == 2,
    Keys() == [c a]
 3. Put of an existing key updates its value and makes it most recent
Add a ### Test case window for wordfreq/wordfreq.go whose test checks:
 1. Count("Go, go! GO? stop.") == map[go:3 stop:1]
 2. Top(map[b:2 a:2 c:5], 2) == [{c 5} {a 2}]
 3. Top(map[x:1], 10) has length 1
 4. Pair{"go", 3}.String() == "go:3"
"""


async def main(bot_name: str, task: str) -> None:
    """
    Inputs: bot_name (str) - "chatgpt" or "claude"; task (str) - the task prompt.
    Output: None. main.go -> GoAgent: go.mod is created as `module app`, every
    package must pass `go build ./...`, main runs, and both go test files pass.
    """
    await run_test(bot_name, OUT_DIR, task, title="go_pipeline",
                   target_filename="main.go", folder_name=f"{OUT_DIR}/wordstats",
                   include_source=False, timeout=120)


if __name__ == "__main__":
    cli(DEFAULT_TASK, main)
