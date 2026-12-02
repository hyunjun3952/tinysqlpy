# Code Convention

## Flow

- Do not write comments in code.
- Always use early return.
- Do not put else after return, continue or raise.
- Use `:=` to drop a repeated expression.
- Keep `=` when `:=` would bury the name.
- Prefer lookup tables to long if chains.
- Prefer `match` to dispatch on node types.

## Format

- Format by hand. Never run `ruff format`.
- Line length is 130.
- Use one-line `if x: return y` and `a; b`.
- Write one-expression functions on one line.
- Put two blank lines between top-level defs.
- Break long literals inside their brackets.

## Types

- Annotate every function (Pyrefly strict).
- Use `type X = ...` for aliases.
- Import abstract types from `collections.abc`.
- Use `@dataclass` for AST nodes and records.
- Test parameters may stay unannotated.

## Names and imports

- Name module constants in UPPER_CASE.
- Import siblings relatively: `from .x import y`.
- Alias `Keyword as K` and `TokenKind as T`.
- Keep imports sorted (ruff `I`).

## Errors

- Raise `SQLError` with SQLite's message wording.
- Raise `SQLError` for damaged file contents.
- Match error text in tests.

## Tests

- Write tests yourself, in the existing style.
- Use `unittest.TestCase` classes run by pytest.
- Make tests table-driven, several cases per line.
- Use `subTest` for each case.
- Extend `LexerTestCase` for lexer tests.
- Compare with the `sqlite3` module where possible.
