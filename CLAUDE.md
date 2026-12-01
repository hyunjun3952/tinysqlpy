# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Working rules

- Write the tests yourself, in the existing code style.
- Do not write comments in code.
- Always use early return.
- Use the walrus operator (`:=`) where it removes a separate assignment or a repeated expression; keep a plain assignment when `:=` would bury the name inside a larger expression.
- Do only what was asked.
- No git operations without explicit request or approval.

## Commands

```sh
uv sync
uv run pytest
uv run pytest tests/test_lexer.py
uv run pytest tests/test_lexer.py::NumberTest::test_integers
uv run ruff check
uv run tinysqlpy
uv build
```

Ruff is not a project dependency, so `uv run ruff` relies on a `ruff` found on `PATH`.

## Architecture

A SQLite tokenizer, expression parser and expression evaluator in Python (3.12+, no runtime dependencies). The tokenizer and parser are modeled on the `minisqlite-sql` crate linked at the top of `keywords.py` and `tokens.py`. Lexing, parsing and evaluation behavior follows SQLite.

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

Lexing and parsing errors are raised as `SQLError` (a `ValueError` subclass) with SQLite's message wording, and tests match on the message text.

Operators are matched longest first from the `OPERATORS` table (up to 3 characters), so a new operator needs a `TokenKind` member and a table entry.

`parse_expr(text)` in `parser.py` parses a single expression into the AST dataclasses of `nodes.py`, where `Expr` is their union. It uses precedence climbing driven by the `LEVELS` table, so a new binary operator also needs an entry there. Negated predicates such as `NOT IN` and `IS NOT` are wrapped in `Unary(K.NOT, ...)`. Not supported yet: function calls, `CAST`, `CASE`, `EXISTS`, `RAISE`, subqueries, `x IN table`, `'t'.col` and statements other than `CREATE TABLE`.

`parse_stmt(text)` parses one `CREATE TABLE` statement into `CreateTable` with a `ColumnDef` per column. Supported column constraints are `NOT NULL`, `NULL`, `PRIMARY KEY`, `UNIQUE`, `DEFAULT`, `CONSTRAINT`, `CHECK`, `COLLATE`, `REFERENCES`, `DEFERRABLE` and generated columns. Not supported yet: `TEMP`, `schema.table`, table constraints, table options, `AS SELECT`, `ON CONFLICT`, `AUTOINCREMENT` and `PRIMARY KEY ASC/DESC`. Semantic checks such as duplicate column names are not done by the parser.

`evaluate(node)` in `evaluator.py` computes the value of an AST as a plain `int`, `float`, `str`, `bytes` or `None`. It supports `Literal` (except keyword literals), `Unary` and `Binary` (except `->` and `->>`), and raises `SQLError` for unsupported nodes. A new binary operator also needs handling in `binary()`. Known limit: REAL-to-text conversion differs from SQLite in the trailing digits for some values.

## Scope

Build a small database that works end to end first, then widen it step by step. minisqlite covers almost all of the SQLite grammar and is a structural reference, not the target.

1. `CREATE TABLE`, `INSERT ... VALUES` and single-table `SELECT` with `WHERE`, run against in-memory tables.
2. `DROP TABLE`, `UPDATE`, `DELETE`, `ORDER BY` and `LIMIT`.
3. The storage layer (file format, pager, B-tree, rollback journal) replacing the in-memory tables, in Python.
4. Transactions, aggregates with `GROUP BY`, `JOIN` and `CREATE INDEX`.

Everything else, such as triggers, views, CTEs, window functions, subqueries, `ALTER`, `PRAGMA`, `ATTACH`, upsert and WAL, waits until it is asked for.

## Style

- Code is hand-formatted: the Ruff formatter is disabled for all Python files, so do not run it. Line length is 130.
- One-line compound statements (`if x: return y`, `a; b`) are used deliberately (`E701` and `E702` are ignored).
- Tests are `unittest.TestCase` classes run by pytest. They are table-driven, with several cases per line and `subTest` for each case. Lexer tests extend `LexerTestCase` and use its `lex`, `assert_token` and `assert_error` helpers.
