import io
import sys

from .database import Database
from .lexer import SQLError


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper): sys.stdout.reconfigure(errors="backslashreplace")
    database = Database()
    while True:
        try:
            if not (sql := input("sql> ")).strip(): continue
            for row in database.execute(sql) or []: print(row)
        except SQLError as error: print(error)
        except KeyboardInterrupt: print()
        except EOFError: print(); return
