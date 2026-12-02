# CLAUDE.md

## Working rules

- Write the tests yourself, in the existing code style. Do not write comments in code. Always use early return.
- Use the walrus operator (`:=`) where it removes a separate assignment or a repeated expression; keep a plain assignment when `:=` would bury the name.
- Do only what was asked.
- When a task is finished and its checks pass, commit and push without asking. Any other git operation that changes the repository or the remote needs explicit request or approval.
- Never run `git reset`, `git rebase`, `git commit --amend`, `git checkout` on a commit, or any command that moves `HEAD` or rewrites commits unless the user asks for it by name. Never chain a commit with a reset or hide the output of `git commit`. After every commit, read `git log --oneline -3` and `git status --short`.
- Commit messages: one short imperative subject line starting in lowercase, no prefix, period, body or trailer. Commit unrelated changes separately.

## Commands

```sh
uv sync
uv run pytest [tests/test_lexer.py[::NumberTest::test_integers]]
uv run ruff check
uv run pyrefly check
uv run pre-commit run --all-files
uv run tinysqlpy [test.db]
uv run python bench.py [--rows 5000 --repeat 3]
```

The pre-commit hook runs `ruff check` and `pyrefly check`, not the tests.

## Style

- Code is hand-formatted: the Ruff formatter is disabled, so do not run it. Line length is 130.
- One-line compound statements (`if x: return y`, `a; b`) are used deliberately.
- Pyrefly runs with the `strict` preset. Test parameters may stay unannotated.
- Tests are `unittest.TestCase` classes run by pytest, table-driven with several cases per line and `subTest` for each. Lexer tests extend `LexerTestCase`. Storage and query tests compare against the standard `sqlite3` module.

## Scope

A small SQLite-compatible database in Python 3.12+ with no runtime dependencies, built step by step. It is not a SQLite replacement: follow SQLite where it is logical, and do not copy quirks such as which of several errors is reported first. Done: `CREATE`/`DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, `SELECT` (`WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, joins, aggregates), `CREATE`/`DROP INDEX`, transactions, SQLite file format with rollback journal. Triggers, views, CTEs, window functions, subqueries, `ALTER`, `PRAGMA`, `ATTACH`, upsert, WAL and `WITHOUT ROWID` wait until asked for.

## Architecture

- `lexer.py` and `tokens.py` turn SQL into `Token`s (`start`/`end` index the source, `value` is the decoded form). `keywords.py` classifies words. A new operator needs a `TokenKind` member and an `OPERATORS` entry.
- `parser.py` builds the AST of `nodes.py` (`parse_expr`, `parse_stmt`) by precedence climbing over `LEVELS`, so a new binary operator also needs a `LEVELS` entry. Negated predicates become `Unary(K.NOT, ...)`. Unsupported syntax is listed by the errors it raises.
- Lexing and parsing errors are `SQLError` (`errors.py`) with SQLite's wording, and tests match on the message.
- `binder.py` resolves names to `BoundColumn` before any row is read (index 0 is the rowid), and `Scope` gives each joined table its offset. `lift()` replaces aggregate `Call`s with columns.
- `evaluator.py` compiles expressions to closures once per statement (`compile_expr`), so a new binary operator also needs an `OPERATIONS` entry. Affinity and collation follow SQLite.
- `database.py` runs one statement per `execute`: joins are nested loops, `INSERT` and `UPDATE` apply all rows or none, aggregates are in `aggregates.py`.
- `planner.py` turns `col = value` and one range per index column into index lookups (also `rowid`/`INTEGER PRIMARY KEY` lookups, and the inner side of a join) when the comparison's affinity (or none) and collation match the index. There are no statistics, so a wide range is slower than a scan.
- `table.py`, `catalog.py` and `index.py` keep rows and indexes in B-trees. `btree.py`, `pager.py` and `record.py` implement the SQLite file format, page cache and freelist. The schema lives in `sqlite_schema` as the original SQL.
- Each `execute` outside a transaction commits or rolls back by itself. A commit writes a rollback journal first, and a hot journal is replayed on open. File contents are untrusted: damage must raise `SQLError`. Tables with triggers, partial or expression indexes, or missing automatic indexes are read-only.
- Only one process may have a file open (no file locking), and `Database` raises the recursion limit while it runs (parser depth 100, binder depth 250).
- `bench.py` times inserts, selects, indexes, joins, aggregates and transactions in memory and on disk, and asserts the row counts.
