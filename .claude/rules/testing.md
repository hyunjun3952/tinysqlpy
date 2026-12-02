# Testing

## Writing tests

- Write the tests yourself, in the existing style.
- Use `unittest.TestCase` classes run by pytest.
- Put each file's helpers in its own `*TestCase`.
- Reuse the file's `assert_*` helpers.
- Use `LexerTestCase` helpers in lexer tests.
- Declare shared SQL in a class-level `setup` list.
- Make tests table-driven, several cases per line.
- Wrap each case in `subTest`.
- Assert the error message, not only its type.
- Compare rows with `sqlite3`, types included.
- Check written files with `PRAGMA integrity_check`.
- Count `Table.scan` calls to prove index use.
- Test that a failed statement changes nothing.
- Clean up temp files with `addCleanup`.

## Workflow

- Write the tests in the same change as the code.
- Confirm a bug's test fails before the fix.
- Run the touched test file, then all of `pytest`.
- Run `ruff check` and `pyrefly check`.
- Tick the `TODO.md` item the change finishes.
- Commit and push once every check passes.
- Commit unrelated changes separately.
