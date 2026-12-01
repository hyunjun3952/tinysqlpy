from .evaluator import evaluate
from .lexer import SQLError
from .parser import parse_expr


def main() -> None:
    try:
        while sql := input("sql> "):
            try: print(repr(evaluate(parse_expr(sql))))
            except SQLError as error: print(error)
    except (EOFError, KeyboardInterrupt): print()
