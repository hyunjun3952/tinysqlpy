class SQLError(ValueError): pass


def malformed() -> SQLError: return SQLError("database disk image is malformed")
