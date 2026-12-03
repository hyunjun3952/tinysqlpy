class SQLError(Exception): pass


def malformed() -> SQLError: return SQLError("database disk image is malformed")


def not_a_database() -> SQLError: return SQLError("file is not a database")


def unsupported_format(detail: str = "") -> SQLError:
    return SQLError(f"unsupported file format: {detail}" if detail else "unsupported file format")


def read_only() -> SQLError: return SQLError("attempt to write a readonly database")


def locked() -> SQLError: return SQLError("database is locked")


def syntax_error(near: str | None = None) -> SQLError:
    return SQLError("incomplete input" if near is None else f'near "{near}": syntax error')


def unrecognized_token(text: str) -> SQLError: return SQLError(f'unrecognized token: "{text}"')


def no_such(kind: str, name: str) -> SQLError: return SQLError(f"no such {kind}: {name}")


def wrong_arguments(name: str) -> SQLError: return SQLError(f"wrong number of arguments to function {name}()")


def misuse_of_aggregate(name: str, aggregated: bool = False) -> SQLError:
    return SQLError(f"misuse of aggregate: {name}()" if aggregated else f"misuse of aggregate function {name}()")


def unsupported_expression(name: str) -> SQLError: return SQLError(f"unsupported expression: {name}")


def unsupported_operator(name: str) -> SQLError: return SQLError(f"unsupported operator: {name}")


def integer_overflow() -> SQLError: return SQLError("integer overflow")


def tree_too_large() -> SQLError: return SQLError("expression tree is too large")


def unique_error(label: str) -> SQLError: return SQLError(f"UNIQUE constraint failed: {label}")


def not_null_error(label: str) -> SQLError: return SQLError(f"NOT NULL constraint failed: {label}")


def check_error(label: str) -> SQLError: return SQLError(f"CHECK constraint failed: {label}")


def multiple_primary_keys(table: str) -> SQLError: return SQLError(f'table "{table}" has more than one primary key')


def generated_primary_key() -> SQLError: return SQLError("generated columns cannot be part of the PRIMARY KEY")


def reserved_name(name: str) -> SQLError: return SQLError(f"object name reserved for internal use: {name}")
