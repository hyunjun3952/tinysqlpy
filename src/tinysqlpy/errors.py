class SQLError(Exception): pass


def malformed() -> SQLError: return SQLError("database disk image is malformed")


def read_only() -> SQLError: return SQLError("attempt to write a readonly database")


def unique_error(label: str) -> SQLError: return SQLError(f"UNIQUE constraint failed: {label}")
