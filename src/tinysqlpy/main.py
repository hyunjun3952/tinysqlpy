import io
import sys

from .database import Database
from .errors import SQLError


def repl(database: Database) -> None:
    while True:
        try:
            if not (sql := input("sql> ")).strip(): continue
            for row in database.execute(sql) or []: print(row)
        except SQLError as error: print(error)
        except KeyboardInterrupt: print()
        except EOFError: print(); return


def main() -> None:
    if isinstance(sys.stdin, io.TextIOWrapper): sys.stdin.reconfigure(errors="surrogateescape")
    if isinstance(sys.stdout, io.TextIOWrapper): sys.stdout.reconfigure(errors="backslashreplace")
    if len(arguments := sys.argv[1:]) > 1: sys.exit("usage: tinysqlpy [database]")
    try: database = Database(arguments[0] if arguments else None)
    except SQLError as error: sys.exit(str(error))
    try: repl(database)
    finally: database.close()
