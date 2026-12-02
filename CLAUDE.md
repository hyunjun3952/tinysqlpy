# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Working rules

- Write the tests yourself, in the existing code style.
- Do not write comments in code.
- Always use early return.
- Use the walrus operator (`:=`) where it removes a separate assignment or a repeated expression; keep a plain assignment when `:=` would bury the name inside a larger expression.
- Do only what was asked.
- When a task is finished and its checks pass, commit and push without asking. Any other git operation that changes the repository or the remote needs explicit request or approval.
- Never run `git reset`, `git rebase`, `git commit --amend`, `git checkout` on a commit, or any other command that moves `HEAD` or rewrites commits, unless the user asks for it by name. A `git reset --soft HEAD~1` once ran after a commit that had not been made and dropped the user's last commit from `HEAD`. Never chain a commit with a reset or hide the output of `git commit`. After every commit, read `git log --oneline -3` and `git status --short` and do not guess whether it worked.
- Follow the existing commit messages: one short imperative subject line starting in lowercase, with no prefix, period, body or trailer. Commit unrelated changes separately.

## Commands

```sh
uv sync
uv run pytest
uv run pytest tests/test_lexer.py
uv run pytest tests/test_lexer.py::NumberTest::test_integers
uv run ruff check
uv run pyrefly check
uv run pre-commit install
uv run pre-commit run --all-files
uv run tinysqlpy
uv run tinysqlpy test.db
uv run python bench.py
uv run python bench.py --rows 5000 --repeat 3
uv build
```

The pre-commit hook runs `ruff check` and `pyrefly check`, not the tests.

## Architecture

A SQLite tokenizer, expression parser and expression evaluator in Python (3.12+, no runtime dependencies). The tokenizer and parser are modeled on the `minisqlite-sql` crate linked at the top of `keywords.py` and `tokens.py`. Lexing, parsing and evaluation behavior follows SQLite where it makes sense (see Scope).

`Lexer(sql).tokenize()` in `lexer.py` returns a list of `Token` (`tokens.py`) that always ends with `EOF`. Whitespace and comments are dropped. Identifier-like words are classified through `lookup()` in `keywords.py`, which also defines which keywords are reserved or join keywords.

`start` and `end` on a `Token` index into the source string, and `token.text(src)` returns the raw slice. `value` holds the decoded form, and its type depends on `kind`:

| `kind` | `value` |
| --- | --- |
| `KEYWORD` | `Keyword` |
| `INTEGER`, `REAL` | `int`, `float` |
| `STR` | `str` with quotes removed and escapes resolved |
| `BLOB` | `bytes` |
| `QUOTED_IDENT` | `(str, QuoteKind)` |
| `PARAM` | `("anonymous", None)`, `("numbered", int)` or `("named", str)`, where the name keeps its sigil |
| `IDENT`, operators, `EOF` | `None` |

Lexing and parsing errors are raised as `SQLError` (a `ValueError` subclass in `errors.py`) with SQLite's message wording, and tests match on the message text.

Operators are matched longest first from the `OPERATORS` table (up to 3 characters), so a new operator needs a `TokenKind` member and a table entry.

`parse_expr(text)` in `parser.py` parses a single expression into the AST dataclasses of `nodes.py`, where `Expr` is their union. It uses precedence climbing driven by the `LEVELS` table, so a new binary operator also needs an entry there. Negated predicates such as `NOT IN` and `IS NOT` are wrapped in `Unary(K.NOT, ...)`. Function calls parse into `Call`, and only the aggregates `count`, `sum`, `total`, `avg`, `min` and `max` run, and only in a `SELECT` list or `ORDER BY`. Not supported yet: other functions, `CAST`, `CASE`, `EXISTS`, `RAISE`, subqueries, `x IN table`, `'t'.col` and statements other than `CREATE TABLE`, `DROP TABLE`, `CREATE INDEX`, `DROP INDEX`, `INSERT`, `UPDATE`, `DELETE`, `SELECT`, `BEGIN`, `COMMIT` (or `END`) and `ROLLBACK`.

`parse_stmt(text)` parses one statement into `Stmt`. `SELECT result, ... [FROM name] [WHERE expr] [GROUP BY expr, ...] [ORDER BY term, ...] [LIMIT expr [OFFSET expr]]` (or `LIMIT offset, limit`) becomes `Select`, where a result is `Star` or a `ResultColumn` with an optional alias and a term is an `OrderTerm` (`expr [ASC|DESC] [NULLS FIRST|LAST]`). `FROM name [[AS] alias]` takes `, name`, `[INNER|CROSS] JOIN name [ON expr]` and `LEFT [OUTER] JOIN name [ON expr]` into `Select.joins`, and `table.*` becomes `Star(table)`. `DISTINCT`, `USING`, `NATURAL`, `RIGHT` and `FULL` joins, `HAVING`, compound and sub-queries are not supported yet. `INSERT INTO name [(columns)] VALUES (...), ...` becomes `Insert`. Other `INSERT` forms such as `OR REPLACE`, `DEFAULT VALUES`, `INSERT ... SELECT`, upsert and `RETURNING` are not supported yet. `CREATE TABLE` becomes `CreateTable` with a `ColumnDef` per column. Supported column constraints are `NOT NULL`, `NULL`, `PRIMARY KEY`, `UNIQUE`, `DEFAULT`, `CONSTRAINT`, `CHECK`, `COLLATE`, `REFERENCES`, `DEFERRABLE` and generated columns. Not supported yet: `TEMP`, `schema.table`, table constraints, table options, `AS SELECT`, `ON CONFLICT`, `AUTOINCREMENT` and `PRIMARY KEY ASC/DESC`. Semantic checks such as duplicate column names are not done by the parser. Expressions nested more than 100 deep are a parser stack overflow, and `binder.py` rejects trees more than 250 deep. `Database` raises the process recursion limit by 1000 while it runs, so these depths also work from a deep call stack. `CREATE [UNIQUE] INDEX [IF NOT EXISTS] name ON table (column [COLLATE name] [ASC|DESC], ...)` becomes `CreateIndex` and `DROP INDEX [IF EXISTS] name` becomes `DropIndex`. Partial and expression indexes are not supported. `DROP TABLE [IF EXISTS] name` becomes `DropTable`, `DELETE FROM name [WHERE expr]` becomes `Delete` and `UPDATE name SET column = expr, ... [WHERE expr]` becomes `Update`. `BEGIN [DEFERRED|IMMEDIATE|EXCLUSIVE]`, `COMMIT`, `END` and `ROLLBACK`, each with an optional `TRANSACTION [name]`, become `Begin`, `Commit` and `Rollback`. `SAVEPOINT`, `RELEASE` and `ROLLBACK TO` are not supported yet. `UPDATE OR ...`, `UPDATE ... FROM`, row assignments, `RETURNING` and `ORDER BY` or `LIMIT` on `UPDATE` and `DELETE` are not supported yet.

`evaluate(node)` in `evaluator.py` computes the value of an AST as a plain `int`, `float`, `str`, `bytes` or `None`. It supports `Literal` (except keyword literals), `Unary`, `Binary` (except `->` and `->>`), `Between`, `In` and `Like` (`LIKE` and `GLOB`, translated to regular expressions in `patterns.py`), and raises `SQLError` for unsupported nodes. A new binary operator also needs an entry in `OPERATIONS`, which `compile_expr()` resolves once per statement. Column values are read from `row` through `BoundColumn(index)`, where index 0 is the rowid.
A join runs as nested loops over the tables' rows in `FROM` order, each row being the tables' `(rowid, *values)` pieces joined end to end, and `Scope` in `binder.py` gives each table its offset in that row, resolves `table.col` and raises `ambiguous column name`. `Database(path=None).execute(sql)` in `database.py` runs one statement and returns a list of row tuples for `SELECT`, otherwise `None`. `binder.py` resolves column names to `BoundColumn` before any row is read, so name errors appear on empty tables too. `Table` in `table.py` converts rows to records in a B-tree, and the rest of the code reaches them only through `insert`, `delete`, `scan`, `last_rowid` and `in`. `catalog.py` checks a `CREATE TABLE` statement, builds its `Table` and reads schema rows. Value types are in `values.py`, and `text.py` converts text to and from bytes without changing invalid `UTF-8`. `INSERT` and `UPDATE` apply all of their rows or none, and a `DELETE` finds every matching row before removing any. `UPDATE` evaluates assignments against the old row and checks uniqueness row by row in rowid order as SQLite does, so `SET id = id + 1` fails when it collides with a row that has not moved yet. `NOT NULL`, `DEFAULT`, `PRIMARY KEY`, `UNIQUE`, `CHECK` and generated columns are applied, and `REFERENCES` is ignored as in SQLite's default setting. `CREATE TABLE` rejects `CHECK` and generated expressions that the evaluator cannot run, while tables already in a file stay readable. Generated values are computed at insert and update time in dependency order. `STORED` values are written to the record, and `VIRTUAL` values are computed again when a row is read. An `INTEGER PRIMARY KEY` column is an alias of the rowid, and a `PRIMARY KEY` column rejects `NULL` (unlike SQLite). `scan` yields rows in rowid order, or only the row with a given rowid. A `WHERE` that has `rowid = integer literal`, alone or joined by `AND`, reads only that row; other comparisons read the whole table. Every `UNIQUE` and non-integer `PRIMARY KEY` column has an automatic index named `sqlite_autoindex_<table>_<n>`, and `INSERT`, `UPDATE` and `DELETE` keep every index of the table current inside the statement, so a failed statement is undone with the pages. A unique index checks a row against the index when the row is written, and `NULL` never collides. An `UPDATE` that assigns the rowid always reads the whole table. Column type affinity follows SQLite: `database.py` converts values as they are stored, and comparisons convert their operands according to the affinity that `BoundColumn` carries. Comparisons also apply a collation (`binary`, `nocase` or `rtrim`): an explicit `COLLATE` first, then the column's, with the left operand taking precedence. In `ORDER BY`, an integer term picks a result column by position and a bare name matches a result alias before a table column, while names inside a larger expression resolve to table columns first. Rows are sorted and then limited before the result columns are evaluated. An aggregate query groups the filtered rows by `GROUP BY` keys (compared like `ORDER BY` values, groups in key order, one group when there is no `GROUP BY`), computes each distinct `Call` once per group in `aggregates.py`, and appends the values to the group's first row, where `lift()` in `binder.py` has replaced every `Call` by a `BoundColumn` that points at them. Bare columns therefore read the first row of the group, unlike SQLite's rule for `min` and `max`. `GROUP BY` takes result positions and aliases like `ORDER BY`. `LIMIT` and `OFFSET` cannot reference columns and must convert losslessly to an integer, a negative limit means no limit and a negative offset means 0.

Storage uses the SQLite file format. `record.py` encodes varints and records, `pager.py` owns the file header, the page cache and the freelist, and `btree.py` implements table B-trees keyed by rowid, applying sorted changes leaf by leaf, rewriting each changed page whole and keeping the root page number fixed. `index.py` implements index B-trees keyed by whole records `(columns..., rowid)`, ordered by `Order` (collation and `DESC` per column), where entries are found by their order key and changed with splits and merges. A statement collects the changes of each index (`Index.add`, `drop`, `replace`) and applies them once, so a statement writes only the pages it changes, and a uniqueness check sees the rows already collected. Decoded keys and parsed pages are cached by their bytes. `Index` pairs a tree with the table columns it covers. `planner.py` turns `col = value` conditions, alone or joined by `AND`, into an index lookup when the comparison affinity and collation match the index, in `WHERE` of a single-table `SELECT` and in the `ON` of the inner side of a join; an equality on the rowid or an `INTEGER PRIMARY KEY` column becomes a rowid lookup there as well, and a `<`, `<=`, `>` or `>=` against the index column after the equality columns reads only that range of the index (not for a `DESC` column or a different collation, and `BETWEEN` is not planned). There are no statistics, so a range that matches most of the table is slower than a full scan. The condition is still evaluated on every row found. Parsed pages are cached in the pager keyed by their bytes, start offset and usable size, so the cache needs no invalidation, and anything else `BTree.parse` reads must join the key. The cache is limited by the total bytes of its pages, and a page whose cells overlap is not cached. Without a path the pager keeps pages in memory, so both cases share one code path. Outside a transaction each `execute` is its own transaction: it commits on success and rolls back on any error. Between `BEGIN` and `COMMIT` changed pages stay in memory, a failed statement undoes only its own page changes (`Pager.start_statement` and `undo_statement`) and the schema is read again from the pages. The transaction ends without saving when undoing is interrupted, when `COMMIT` fails, or when the file was changed from outside, which is reported as locked by the next statement, or by a `COMMIT` that has changes. All three lock types behave the same, and closing the database discards the transaction. A commit writes the original pages to a SQLite-format rollback journal (`<path>-journal`) before changing the file, and a journal left behind by a failed or killed commit is replayed the next time the file is opened, which happens before the next statement after a failed write. A journal is hot only when it starts with the journal magic, and other journals are left alone as SQLite does with those kept by `journal_mode=TRUNCATE` and `PERSIST`. A journal that cannot be removed is emptied instead. A file without write permission is opened read-only, and is rejected while it has a hot journal. The schema lives in `sqlite_schema` on page 1 as the original `CREATE TABLE` text, which is parsed again on load. File contents are untrusted, and damage is reported as `SQLError`, but only for the pages that a statement reads. Tables with triggers, with an index whose SQL does not parse (partial and expression indexes), or without the automatic indexes their `UNIQUE` columns need are read-only, and tables whose SQL does not parse are rejected when used. WAL mode, auto-vacuum, `UTF-16` and `WITHOUT ROWID` are not supported. There is no file locking, so only one process may have a file open. Changes made between two statements are detected through the header change counter, read through a second open handle, and a replaced file through its identity. Either reloads the file, and a changed file with a hot journal is reported as locked. Storage tests compare against the standard `sqlite3` module and check files with `PRAGMA integrity_check`.

## Scope

Build a small database that works end to end first, then widen it step by step. minisqlite covers almost all of the SQLite grammar and is a structural reference, not the target. This is not a SQLite replacement: follow SQLite behavior where it is logical, and do not copy quirks such as which of several errors is reported first, or `0 AND unknown_column` evaluating to 0.

1. `CREATE TABLE`, `INSERT ... VALUES` and single-table `SELECT` with `WHERE`, run against in-memory tables.
2. `DROP TABLE`, `UPDATE`, `DELETE`, `ORDER BY` and `LIMIT`.
3. The storage layer (file format, pager, B-tree, rollback journal) replacing the in-memory tables, in Python.
4. Transactions, aggregates with `GROUP BY`, `JOIN` and `CREATE INDEX`.

Everything else, such as triggers, views, CTEs, window functions, subqueries, `ALTER`, `PRAGMA`, `ATTACH`, upsert and WAL, waits until it is asked for.

## Style

- Code is hand-formatted: the Ruff formatter is disabled for all Python files, so do not run it. Line length is 130.
- One-line compound statements (`if x: return y`, `a; b`) are used deliberately (`E701` and `E702` are ignored).
- Pyrefly runs with the `strict` preset. Test parameters may stay unannotated.
- Tests are `unittest.TestCase` classes run by pytest. They are table-driven, with several cases per line and `subTest` for each case. Lexer tests extend `LexerTestCase` and use its `lex`, `assert_token` and `assert_error` helpers.
