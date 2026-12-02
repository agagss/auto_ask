"""
table_helper.py - read parts of tables for the LLM: SQL "table queries" run by
DuckDB in a locked-down subprocess, and a table's structure. There is no Python
query: code the LLM writes for a table is never run, only one read-only SQL
statement is.

1. Table query (SQL, DuckDB) - the LLM replies with one window:

       ### This is a table query: data/sales.xlsx
       SELECT date, amount
       FROM read_xlsx('data/sales.xlsx', sheet = '2024')
       WHERE region = 'EU'

   run_sql() runs ONE read-only statement (SELECT / WITH / FROM / DESCRIBE /
   SUMMARIZE / SHOW / PIVOT / UNPIVOT / VALUES / TABLE / EXPLAIN) in a separate
   process with DuckDB, the project root as working folder. Files are read in
   place: read_csv / read_parquet / read_json / read_xlsx (or FROM 'file.csv').
   Database files named on the header line are attached read-only, by their
   stem: .duckdb / .db (DuckDB or SQLite) / .sqlite / .sqlite3 -> sales.orders.
   A .sql script named there is loaded into the in-memory database first, so
   its tables can be queried by name. Locked down before the query runs:
   external access off except the root folder (allowed_directories),
   configuration locked, so the query can only read files under the root and
   cannot write, attach, install or change settings.

2. schema() - the structure of a table / database file (sheets / tables, row
   counts, columns with types, first rows, the SQL source to query each with).

Needs duckdb (pip install duckdb). Reading .xlsx loads its excel extension and
.sqlite its sqlite extension, each downloaded once on first use. Old .xls
workbooks cannot be read by DuckDB: they are not tables here (sent as files).
When duckdb is missing the error text says so.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from local.data_preview import MAX_ROW_DISPLAY

# Files whose structure is sent instead of their data when asked for without [all].
TABLE_EXTS = (".csv", ".tsv", ".xlsx", ".xlsm", ".parquet",
              ".duckdb", ".sqlite", ".sqlite3", ".db")
TEXT_TABLE_EXTS = (".csv", ".tsv")              # sent whole when short
DB_EXTS = (".duckdb", ".sqlite", ".sqlite3", ".db")
SCRIPT_EXTS = (".sql",)                         # loaded into memory when named on a query

QUERY_TIMEOUT_SEC = 60      # a query running longer is stopped
MAX_ROWS = 200              # result rows sent back
MAX_CHARS = 12_000          # characters of a result sent back
MAX_SHEETS = 20             # sheets / tables described per file
HEAD_ROWS = 5               # first rows shown per table in schema()

# First keyword of an allowed SQL statement (after comments / brackets).
READ_ONLY_SQL = ("select", "with", "from", "describe", "summarize", "show",
                 "pivot", "unpivot", "values", "table", "explain")

# ---------------------------------------------------------------------------
# DuckDB runner: runs in the subprocess; argv = job file (JSON), result file.
# ---------------------------------------------------------------------------
_DUCKDB_RUNNER = r'''
import csv, io, json, re, sys, traceback, zipfile
from pathlib import Path

job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
out_file = sys.argv[2]
root, max_rows, max_chars = job["root"], job["max_rows"], job["max_chars"]
res = {"ok": False}


def q(text):
    """Inputs: text (str). Output: str - an SQL string literal."""
    return "'" + str(text).replace("'", "''") + "'"


def ident(text):
    """Inputs: text (str) - a file stem. Output: str - a safe SQL identifier."""
    name = re.sub(r"\W", "_", text) or "db"
    return name if not name[0].isdigit() else "_" + name


def to_csv(columns, rows):
    """Inputs: columns (list[str]), rows (list[tuple]). Output: str - CSV text."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for row in rows:
        w.writerow(["" if v is None else v for v in row])
    return buf.getvalue()


def load_ext(con, name):
    """Inputs: con, name (str) - extension. Output: None; loads it, installs once."""
    try:
        con.execute(f"LOAD {name}")
    except Exception:
        try:
            con.execute(f"INSTALL {name}")
            con.execute(f"LOAD {name}")
        except Exception:
            pass                                   # the query will say what is missing


def is_sqlite(path):
    """Inputs: path (Path). Output: bool - the file starts with the SQLite header."""
    try:
        with open(path, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def attach(con, rel):
    """Inputs: con; rel (str) - a database file. Output: str - its catalog name."""
    p = Path(rel)
    name = ident(p.stem)
    if p.suffix.lower() in (".sqlite", ".sqlite3") or is_sqlite(p):
        load_ext(con, "sqlite")
        con.execute(f"ATTACH {q(rel)} AS {name} (TYPE sqlite, READ_ONLY)")
    else:
        con.execute(f"ATTACH {q(rel)} AS {name} (READ_ONLY)")
    return name


def lock(con):
    """Inputs: con. Output: None. Only files under root stay readable; config locked."""
    con.execute(f"SET allowed_directories = [{q(root.rstrip('/').rstrip(chr(92)) + '/')}]")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")


def sheets_of(rel):
    """Inputs: rel (str) - an .xlsx/.xlsm file. Output: list[str] - its sheet names."""
    try:
        with zipfile.ZipFile(rel) as z:
            xml = z.read("xl/workbook.xml").decode("utf-8", "replace")
    except Exception:
        return []
    return [re.sub(r"&amp;", "&", n) for n in re.findall(r'<sheet\b[^>]*\bname="([^"]*)"', xml)]


def readers(rel):
    """Inputs: rel (str). Output: list[(title, SQL source)] - the tables of a data file."""
    ext = Path(rel).suffix.lower()
    if ext in (".csv", ".tsv"):
        return [(f"[table, {rel}]", f"read_csv({q(rel)})")]
    if ext == ".parquet":
        return [(f"[table, {rel}]", f"read_parquet({q(rel)})")]
    if ext in (".json", ".jsonl", ".ndjson"):
        return [(f"[table, {rel}]", f"read_json({q(rel)})")]
    if ext in (".xlsx", ".xlsm"):
        names = sheets_of(rel) or [None]
        return [(f"[sheet, {n}]" if n else f"[table, {rel}]",
                 f"read_xlsx({q(rel)}, sheet = {q(n)})" if n else f"read_xlsx({q(rel)})")
                for n in names[:job["max_sheets"]]]
    return []


def describe(con, title, source, lines):
    """Inputs: con; title (str); source (str) - SQL table source; lines (list).
    Output: None; appends the table's size, columns and first rows to lines."""
    try:
        cols = con.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()
        count = con.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
        cur = con.execute(f"SELECT * FROM {source} LIMIT {job['head_rows']}")
        head = to_csv([d[0] for d in cur.description], cur.fetchall()).rstrip("\n")
    except Exception as e:
        lines.append(f"|_ {title}  (could not be read: {str(e).splitlines()[0]})")
        return
    lines.append(f"|_ {title}  ({count:,} rows x {len(cols)} columns) - query it as: "
                 f"SELECT ... FROM {source}")
    for c in cols:
        lines.append(f"  |_ [column, {c[0]}]  {c[1]}")
    lines.append("  first rows:\n    " + head.replace("\n", "\n    "))


def show_rows(con, title, source, lines):
    """Inputs: con; title (str); source (str) - SQL table source; lines (list).
    Output: bool - the table has more than max_display rows; appends its size and
    its first max_display rows (CSV) to lines."""
    n = job["max_display"]
    try:
        count = con.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
        cur = con.execute(f"SELECT * FROM {source} LIMIT {n}")
        cols = [d[0] for d in cur.description]
        body = to_csv(cols, cur.fetchall()).rstrip("\n")
    except Exception as e:
        lines.append(f"|_ {title}  (could not be read: {str(e).splitlines()[0]})")
        return False
    more = count > n
    lines.append(f"|_ {title}  ({count:,} rows x {len(cols)} columns)"
                 + (f" - first {n} rows shown" if more else "") + ":")
    lines.append(body)
    return more


try:
    import duckdb
    con = duckdb.connect(":memory:")
    names = job.get("files", [])
    text = " ".join([job.get("sql", ""), *names]).lower()
    if ".xls" in text:
        load_ext(con, "excel")
    attached = {rel: attach(con, rel) for rel in names
                if Path(rel).suffix.lower() in (".duckdb", ".sqlite", ".sqlite3", ".db")}
    lock(con)
    for rel in names:                              # .sql scripts: load after the lock
        if Path(rel).suffix.lower() == ".sql":
            try:
                con.execute(Path(rel).read_text(encoding="utf-8", errors="replace"))
            except Exception as e:
                raise RuntimeError(f"Could not load {rel} into the database: {e}")

    def tables_of(rel):
        """Inputs: rel (str). Output: list[(title, SQL source)] - the tables of a data
        file, or of an attached database (its tables and views)."""
        if rel not in attached:
            return readers(rel)
        cat = attached[rel]
        tabs = con.execute(
            "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = ? "
            "UNION ALL SELECT schema_name, view_name FROM duckdb_views() "
            "WHERE database_name = ? AND NOT internal ORDER BY 1, 2", [cat, cat]).fetchall()
        out = []
        for schema_name, table in tabs[:job["max_sheets"]]:
            full = f'{cat}."{schema_name}"."{table}"' if schema_name != "main" \
                else f'{cat}."{table}"'
            out.append((f"[table, {full}]", full))
        return out

    if job["mode"] in ("schema", "rows"):
        lines, more = [], False
        for rel in names:
            tabs = tables_of(rel)
            if rel in attached and not tabs:
                lines.append(f"|_ [database, {attached[rel]}]  (no tables)")
            for title, source in tabs:
                if job["mode"] == "schema":
                    describe(con, title, source, lines)
                else:
                    more = show_rows(con, title, source, lines) or more
        text = "\n".join(lines)
        res.update(ok=True, kind=job["mode"], text=text[:max_chars], more=more,
                   cut=len(text) > max_chars)
    else:
        cur = con.execute(job["sql"])
        columns = [d[0] for d in (cur.description or [])]
        rows = cur.fetchmany(max_rows + 1) if columns else []
        more = len(rows) > max_rows
        rows = rows[:max_rows]
        total = len(rows)
        if more:
            total = None
            try:
                total = con.execute(f"SELECT count(*) FROM ({job['sql'].rstrip().rstrip(';')}) "
                                    "AS _q").fetchone()[0]
            except Exception:
                pass
        text = to_csv(columns, rows) if columns else "(no result columns)"
        res.update(ok=True, kind="table", rows=total, more=more, shown=len(rows),
                   cols=len(columns), text=text[:max_chars], cut=len(text) > max_chars)
except ModuleNotFoundError as e:
    res["error"] = (f"{e}. Install it in the Python that runs the bot: "
                    "pip install duckdb")
except BaseException as e:
    msg = str(e).strip() or type(e).__name__
    if "allowed_directories" in msg or "unrecognized configuration" in msg.lower():
        msg += "\n(Update DuckDB: pip install -U duckdb - the sandbox needs allowed_directories.)"
    res["error"] = f"{type(e).__name__}: {msg}"[-max_chars:]
Path(out_file).write_text(json.dumps(res, default=str), encoding="utf-8")
'''

def is_table(path: str | Path) -> bool:
    """
    Inputs: path (str|Path) - a file name.
    Output: bool - True for the table / database files in TABLE_EXTS.
    """
    return Path(path).suffix.lower() in TABLE_EXTS


def check_sql(sql: str) -> str | None:
    """
    Inputs: sql (str) - the LLM's SQL.
    Output: str | None - why it is refused (more than one statement, or not a
    read-only statement: see READ_ONLY_SQL), or None when it may run. The DuckDB
    lock-down is the real protection; this keeps COPY / EXPORT / ATTACH / SET and
    the like out even inside the root folder.
    """
    text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S).strip()
    body = text.rstrip().rstrip(";")
    if not body:
        return "The query is empty."
    no_strings = re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", "''", body)
    if ";" in no_strings:
        return "Send ONE statement per table query (no ';' between statements)."
    first = re.match(r"[\s(]*([A-Za-z]+)", body)
    if not first or first.group(1).lower() not in READ_ONLY_SQL:
        return ("Only read-only statements run here: " + ", ".join(
            k.upper() for k in READ_ONLY_SQL) + ".")
    return None


def _run(runner: str, args: list[str], root: str | Path, timeout: int,
         files: dict[str, str] | None = None) -> dict:
    """
    Inputs: runner (str) - the runner script's code; args (list[str]) - its
    arguments ("{tmp}" is replaced by the temporary folder); root (str|Path) -
    working folder; timeout (int, s); files (dict[str, str] | None) - extra files
    (name -> text) written to the temporary folder first.
    Output: dict - the runner's JSON result (result.json), or {"ok": False,
    "error": ...} on timeout, start failure or a missing result. The temporary
    folder is always removed.
    """
    tmp = Path(tempfile.mkdtemp(prefix="table_query_"))
    try:
        (tmp / "runner.py").write_text(runner, encoding="utf-8")
        for name, text in (files or {}).items():
            (tmp / name).write_text(text, encoding="utf-8")
        argv = [sys.executable, str(tmp / "runner.py"),
                *[a.replace("{tmp}", str(tmp)) for a in args]]
        try:
            proc = subprocess.run(argv, cwd=str(Path(root).resolve()), capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"The query ran longer than {timeout} s and was "
                                          "stopped. Make it cheaper (fewer rows or columns, "
                                          "filter early, LIMIT)."}
        except OSError as e:
            return {"ok": False, "error": f"Could not start Python: {e}"}
        try:
            return json.loads((tmp / "result.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            tail = (proc.stderr or proc.stdout or "").strip()[-MAX_CHARS:]
            return {"ok": False, "error": tail or f"The query exited with code "
                                                  f"{proc.returncode} and wrote no result."}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _duckdb_job(root: str | Path, mode: str, sql: str = "", files=(),
                timeout: int = QUERY_TIMEOUT_SEC) -> dict:
    """
    Inputs: root (str|Path); mode (str) - "query" or "schema"; sql (str);
    files (Iterable[str]) - root-relative files to attach / load / describe;
    timeout (int, s).
    Output: dict - the DuckDB runner's result.
    """
    job = {"root": str(Path(root).resolve()), "mode": mode, "sql": sql,
           "files": list(files), "max_rows": MAX_ROWS, "max_chars": MAX_CHARS,
           "max_sheets": MAX_SHEETS, "head_rows": HEAD_ROWS,
           "max_display": MAX_ROW_DISPLAY}
    return _run(_DUCKDB_RUNNER, ["{tmp}/job.json", "{tmp}/result.json"], root, timeout,
                files={"job.json": json.dumps(job)})


def run_sql(sql: str, root: str | Path, files=(), timeout: int = QUERY_TIMEOUT_SEC) -> dict:
    """
    Inputs: sql (str) - one read-only statement; root (str|Path) - the project
    root (working folder; the only folder the query may read); files
    (Iterable[str]) - root-relative files named on the query's header line:
    database files are attached read-only (by stem), .sql scripts are loaded
    into the in-memory database; timeout (int, s).
    Output: dict - {"ok", "text" (CSV, header row first), "kind": "table",
    "rows" (total, None if unknown), "shown", "more", "cols", "cut", "error"}.
    Refused statements (check_sql) give ok False without running anything.
    """
    problem = check_sql(sql)
    if problem:
        return {"ok": False, "error": problem}
    return _duckdb_job(root, "query", sql.strip().rstrip(";"), files, timeout)


def schema(rel_path: str, root: str | Path) -> dict:
    """
    Inputs: rel_path (str) - the table / database file, relative to root; root.
    Output: dict - {"ok", "text", "error"}: per sheet / table its row count,
    columns with types, first HEAD_ROWS rows and the SQL source to query it with
    (DuckDB).
    """
    return _duckdb_job(root, "schema", files=[rel_path])


def rows(rel_path: str, root: str | Path) -> dict:
    """
    Inputs: rel_path (str) - the table / database file, relative to root; root.
    Output: dict - {"ok", "text", "more", "cut", "error"}: per sheet / table its size
    and its rows as CSV - all of them when it has at most MAX_ROW_DISPLAY, else the
    first MAX_ROW_DISPLAY (more = True for some table). For "file content" of a binary
    table (.xlsx, .parquet, databases).
    """
    return _duckdb_job(root, "rows", files=[rel_path])


def result_text(res: dict) -> str:
    """
    Inputs: res (dict) - from run_sql().
    Output: str - a one-line description of the result's size, e.g.
    "1,240 rows x 5 columns; first 200 rows shown"; "cut at N characters" is
    added when the text was shortened.
    """
    if res.get("kind") == "table":
        rows = res.get("rows")
        total = f"{rows:,} rows" if isinstance(rows, int) else f"more than {res.get('shown', 0)} rows"
        desc = f"{total} x {res.get('cols', 0)} columns"
        if res.get("more"):
            desc += f"; first {res.get('shown', 0)} rows shown"
    else:
        desc = res.get("kind") or "result"
    if res.get("cut"):
        desc += f"; cut at {MAX_CHARS:,} characters"
    return desc


def header_files(spec: str) -> list[str]:
    """
    Inputs: spec (str) - the query's header line after the colon, e.g.
    "shop.sqlite, seed.sql" or "`data/sales.xlsx`".
    Output: list[str] - the file names on it (quotes and backticks removed).
    """
    return [p.strip().strip("`'\"") for p in re.split(r"[,\s]+", spec) if p.strip().strip("`'\"")]
