# Test inputs

One subfolder of `test/input/` per task. Load its preset (📂 Load preset → group **test** → `test_input_<name>`), or fill in the ＋ New run form yourself:

- **Input root folder:** `test/input/<name>`
- **Output folder:** `test/output/<name>`. The input is copied there first, so `test/input/` stays unchanged and can be reused.
- **Task:** the text below
- **Include / Ignore:** only where a task lists them

If the presets are missing, run `bash setup.sh --reset-presets`. The same list is in `tasks.json`, for scripts.

Tasks marked **hard** have several bugs in different files, each one hidden behind the one before. They give exact expected output, so you can check a result by running it.

## Basic tasks

### py_new_project

- Preset: `test_input_py_new_project`
- Agent: Python
- Root: `test/input/py_new_project`  Output: `test/output/py_new_project`
- What it tests: Empty folder: the agent is chosen from the LLM's reply. New files, tests written by the LLM.

Task:

```text
Create a Python CLI calc.py that evaluates arithmetic expressions given as an argument (+ - * / and parentheses, no eval()). Print a clear error for bad input or division by zero. Add a README.md.
```

### py_fix_error

- Preset: `test_input_py_fix_error`
- Agent: Python
- Root: `test/input/py_fix_error`  Output: `test/output/py_fix_error`
- What it tests: Existing project with known bugs: python main.py 1 2 3 6 prints mean 4.0 / median 3.0 (should be 3.0 / 2.5); python main.py crashes with IndexError.

Task:

```text
Fix the bugs in stats/basic.py: mean is wrong, median is wrong for an even count, and an empty list crashes. Empty input should raise ValueError with a clear message, and main.py should print that message instead of a traceback.
```

### py_add_feature

- Preset: `test_input_py_add_feature`
- Agent: Python
- Root: `test/input/py_add_feature`  Output: `test/output/py_add_feature`
- What it tests: Change an existing class; partial (per-declaration) edits.

Task:

```text
Add to todo.py: items are saved in todo.json next to the script so they survive between runs, and a new command `python todo.py done N` marks item N as done (shown as [x] in list, open items as [ ]). Keep add and list working.
```

### tex_new

- Preset: `test_input_tex_new`
- Agent: LaTeX
- Root: `test/input/tex_new`  Output: `test/output/tex_new`
- What it tests: Empty folder, task in Chinese: also checks the Chinese log folder name (log/<time>_写一份关于哈希表的_and_more).

Task:

```text
写一份关于哈希表的 LaTeX 笔记 hash_table.tex：定义、冲突解决（链地址法、开放寻址）、装载因子，以及平均查找时间的定理。
```

### tex_edit

- Preset: `test_input_tex_edit`
- Agent: LaTeX
- Root: `test/input/tex_edit`  Output: `test/output/tex_edit`
- What it tests: Edits one environment and adds a subsection by its hierarchy path.

Task:

```text
In sorting.tex: the lower-bound theorem is wrong (it must be Omega(n log n)), fix it. Then add a subsection Quick Sort after Merge Sort, with its definition and a theorem on its average and worst-case running time.
```

### cpp_fix_error

- Preset: `test_input_cpp_fix_error`
- Agent: C++
- Root: `test/input/cpp_fix_error`  Output: `test/output/cpp_fix_error`
- What it tests: Compile error + logic bugs; g++ build and C++ tests.

Task:

```text
Make this C++ project build and give correct results: sum() reads past the end, max_of() has a syntax error and returns 0 for all-negative input, and it must throw std::invalid_argument for an empty vector as the header says.
```

### web_new

- Preset: `test_input_web_new`
- Agent: Web
- Root: `test/input/web_new`  Output: `test/output/web_new`
- What it tests: Empty folder; checked in headless Chromium with page tests.

Task:

```text
Create a static web page index.html with style.css and app.js: a counter with + and - buttons and a Reset button. The count never goes below 0 and is kept in localStorage.
```

### md_edit

- Preset: `test_input_md_edit`
- Agent: Markdown
- Root: `test/input/md_edit`  Output: `test/output/md_edit`
- What it tests: Whole-file Markdown rewrite; no tests.

Task:

```text
Clean up NOTES.md: a proper title, sections Decisions / To-do / Open questions, remove the duplicate to-do item, put the owner in brackets after each to-do, and fix capitalisation.
```

### include_ignore

- Preset: `test_input_include_ignore`
- Agent: Python
- Root: `test/input/include_ignore`  Output: `test/output/include_ignore`
- Include: `*.py`
- Ignore (add): `samples/`, `legacy/`
- What it tests: Include *.py and Ignore samples/ + legacy/ (add them to the default Ignore chips). The LLM must not see samples/big.txt (250 KB) and legacy/ must stay unchanged.

Task:

```text
Improve wordfreq.py: words are counted case-insensitively and without punctuation ("Fast!" and "fast" are the same word), and a --top N option (default 5) sets how many are printed.
```

## Hard tasks

### py_cross_file_fix

- Preset: `test_input_py_cross_file_fix`
- Agent: Python
- Root: `test/input/py_cross_file_fix`  Output: `test/output/py_cross_file_fix`
- What it tests: Five bugs in four files, each hidden behind the one before: a circular import (models <-> services, also used by cli), a call to repo.get() that only exists as find(), dollars parsed to cents with int() (3.50 -> 3), a stray // 10 in the total, and < instead of <= for low stock. Shipped: ImportError. The fix needs edits in at least models.py, cli.py, services.py, repository.py.

Task:

```text
`python -m inventory report data/items.csv` and `python -m inventory show data/items.csv A1` are broken. Find and fix the root causes across the inventory package (do not special-case the data). When fixed, report prints exactly:
total value: $204.45
low stock:   B2, D4
and show A1 prints: A1 Widget ($3.50 x 10). Low stock means qty <= 5. Add tests for the repository (prices in cents) and for every InventoryService method.
```

### py_package_create

- Preset: `test_input_py_package_create`
- Agent: Python
- Root: `test/input/py_package_create`  Output: `test/output/py_package_create`
- What it tests: Empty folder: routing plus a multi-level package with relative imports, a registry filled by import side effects, TYPE_CHECKING-only imports, a data file read via importlib.resources and python -m entry points.

Task:

```text
Create a package textkit (a small text-processing pipeline), with these modules and import rules:
- textkit/__init__.py: re-exports tokenize, Pipeline, register, available and sets __version__ = "0.1.0" and __all__
- textkit/registry.py: register(name) decorator for step functions (list[str] -> list[str]), get(name) (KeyError with the known names for an unknown one), available() sorted names. registry must not import any step module.
- textkit/core/tokens.py: tokenize(text) -> words (letters, digits and apostrophes inside words)
- textkit/core/pipeline.py: class Pipeline(step_names): run(text) -> tokens after every step in order; imports registry with a relative import (..registry); type hints for the step type come from textkit/core/types.py, imported only under TYPE_CHECKING
- textkit/steps/__init__.py imports every step module so their @register calls run; steps: lower (case.py), stopwords (stopwords.py, reads textkit/data/stopwords.txt with importlib.resources, one word per line), stem (stem.py: strips -ing, -ed, -s, leaving at least 3 letters)
- textkit/__main__.py: python -m textkit --steps lower,stopwords,stem "The cats were jumping" prints: cat jump
  python -m textkit --list prints the step names, one per line
Every import inside the package is relative; no import cycles: `python -c "import textkit.core.pipeline"` works on its own. Tests: tokenize, each step, Pipeline order, unknown step error, and the CLI output above.
```

### cpp_cross_file_fix

- Preset: `test_input_cpp_cross_file_fix`
- Agent: C++
- Root: `test/input/cpp_cross_file_fix`  Output: `test/output/cpp_cross_file_fix`
- What it tests: Errors in layers: wrong include name (account.h), void/bool mismatch between header and definition, then after those: money.hpp without #pragma once (redefinition), then a non-inline function defined in a header (multiple definition at link), then wrong output: overdraft allowed, transfer deposits even when refused, cents printed without zero padding / with a minus inside.

Task:

```text
Make this C++ project build (g++ -std=c++17 -I. main.cpp bank/account.cpp bank/ledger.cpp) and print exactly:
alice -> bob $25.50 ok
bob -> alice $1000.00 refused
alice $74.50
bob $30.55
Fix the causes in the headers and sources, keeping the API documented in the headers. Tests: Account (deposit, withdraw refusing an overdraft), Ledger (ok and refused transfers, log lines) and to_string (e.g. 505 -> "$5.05", 100000 -> "$1000.00", -340 -> "-$3.40").
```

### js_cross_module_fix

- Preset: `test_input_js_cross_module_fix`
- Agent: JavaScript
- Root: `test/input/js_cross_module_fix`  Output: `test/output/js_cross_module_fix`
- What it tests: Shipped: 'Cart is not a constructor' (index expects the default export, cart exports { Cart }). Behind it: a require cycle config <-> format, so currency is undefined (prints 'undefined' + Node's circular-dependency warning), and a missing await on the async priceOf (NaN). The cycle needs a design change, e.g. moving currency out of config or formatting lazily.

Task:

```text
`node src/index.js` should print exactly:
subtotal €9.08
tax      €1.82
total    €10.90
free delivery over €20.00
and must not print any warning. Fix the causes across the modules (CommonJS, no npm packages); keep the module structure. Tests: formatMoney, Cart.totals (async) with tax rounding, and that an unknown product rejects with "unknown product: <sku>".
```

### go_cross_package_fix

- Preset: `test_input_go_cross_package_fix`
- Agent: Go
- Root: `test/input/go_cross_package_fix`  Output: `test/output/go_cross_package_fix`
- What it tests: Errors in layers: misspelled import path (example.com/latecny), an import cycle parse <-> report (only for a Unit constant), an unexported stats.mean used from another package, then wrong numbers: bad lines appended as 0, blank lines counted as bad, rank off by one (int instead of ceil, 0-based), and Percentile sorts the caller's slice in place. No network needed.

Task:

```text
`go build ./...` fails. Fix the module so that `go run .` prints exactly:
samples 7 (skipped 1)
mean    207.1 ms
p50     110.0 ms
p95     640.0 ms
Rules: blank lines are not samples and are not counted as skipped; a line that is not a number is skipped and counted; Percentile uses the nearest-rank method and must not reorder the caller's slice. Tests: stats.Mean, stats.Percentile (nearest rank, input slice unchanged) and parse.Samples on a reader with a blank and a bad line.
```

### tex_manual_deep

- Preset: `test_input_tex_manual_deep`
- Agent: LaTeX
- Root: `test/input/tex_manual_deep`  Output: `test/output/tex_manual_deep`
- What it tests: A long document built in many rounds by hierarchy edits (section / environment paths), replacing TODO remarks, with cross-references. Planted errors: 'at least half' must be a strict majority; Log Matching misses 'the same index AND term'. The shipped file compiles with pdflatex; the result should too (check with pdflatex manual.tex, twice for the refs).

Task:

```text
Turn manual.tex into a complete deep-dive manual on the Raft consensus algorithm. Keep the four sections and add: Membership Changes, Log Compaction and Snapshots, Client Interaction (linearizable reads, duplicate requests), Failure Scenarios, and Raft compared with Multi-Paxos. Replace every TODO remark. In each section give at least two definitions, one worked example (e.g. a 5-server cluster through a term change) and remarks on practice. Section Safety must state and prove Election Safety, Leader Append-Only, Log Matching, Leader Completeness and State Machine Safety, each as a theorem with a proof that refers to the definitions and earlier theorems with \ref. Two statements in the file are wrong: find and fix them. Every \ref must point to a \label in the file.
```

### tex_multi_file

- Preset: `test_input_tex_multi_file`
- Agent: LaTeX
- Root: `test/input/tex_multi_file`  Output: `test/output/tex_multi_file`
- What it tests: Edits across files of one document: a wrong \input name, a label defined twice (thm:handshake, so the odd-degree proof refers to itself), a misspelled reference (def:graf), a TODO proof, a new chapter file plus its \input, and a cross-file \ref.

Task:

```text
main.tex does not build. Fix it so that pdflatex main.tex (run twice) gives no errors and no warnings about undefined or multiply defined labels. Then add chapters/04_mst.tex on minimum spanning trees: definitions (spanning tree, cut, light edge), the cut property as a theorem with proof, Kruskal and Prim as theorems with correctness proofs that use the cut property, and an example; include it in main.tex after chapter 3, refer to Definition~\ref{def:graph} in it, and list it in the scope remark of chapter 1. Also write the missing proof of Dijkstra's theorem in chapter 3.
```
