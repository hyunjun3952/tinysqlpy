import math

from .errors import SQLError
from .evaluator import FUNCTIONS, apply_affinity, collate, comparison_collation, evaluate, fold, sort_key, to_number
from .nodes import Affinity, Call, Expr, Literal
from .values import MAX_INT, MIN_INT, Record, Value

AGGREGATES = {"count", "sum", "total", "avg", "min", "max"}


def misuse(call: Call, aggregated: bool = False) -> SQLError:
    return SQLError(f"misuse of aggregate: {call.name}()" if aggregated else f"misuse of aggregate function {call.name}()")


def is_aggregate(call: Call) -> bool:
    if (key := fold(call.name)) not in AGGREGATES: return False
    return not (key in ("min", "max") and len(call.args) > 1)


def check_call(call: Call) -> Call:
    if (key := fold(call.name)) not in AGGREGATES and key not in FUNCTIONS: raise SQLError(f"no such function: {call.name}")
    if not is_aggregate(call):
        low, high, _ = FUNCTIONS[key]
        if low <= len(call.args) <= high: return call
        raise SQLError(f"wrong number of arguments to function {call.name}()")
    if key == "count" and len(call.args) <= 1: return call
    if len(call.args) == 1: return call
    raise SQLError(f"wrong number of arguments to function {call.name}()")


def as_number(value: Value) -> int | float:
    if isinstance(value, int | float): return value
    if isinstance(number := apply_affinity(value, Affinity.NUMERIC), int | float): return number
    return float(to_number(value))


def add_integers(numbers: list[int | float]) -> int:
    total = 0
    for number in numbers:
        total += int(number)
        if not MIN_INT <= total <= MAX_INT: raise SQLError("integer overflow")
    return total


def representative(group: list[Record], calls: list[Call], width: int) -> Record:
    if not group: return (None,) * width
    if len(extremes := [call for call in calls if fold(call.name) in ("min", "max")]) != 1: return group[0]
    arg, collation = extremes[0].args[0], comparison_collation(extremes[0].args[0], Literal(None))
    keyed = [(sort_key(collate(value, collation)), row) for row in group if (value := evaluate(arg, row)) is not None]
    if not keyed: return group[0]
    return (min if fold(extremes[0].name) == "min" else max)(keyed, key=lambda pair: pair[0])[1]


def compute(call: Call, rows: list[Record]) -> Value:
    if not call.args: return len(rows)
    arg: Expr = call.args[0]
    values = [value for row in rows if (value := evaluate(arg, row)) is not None]
    key = fold(call.name)
    if key == "count": return len(values)
    if key in ("min", "max"):
        if not values: return None
        collation = comparison_collation(arg, Literal(None))
        return (min if key == "min" else max)(values, key=lambda value: sort_key(collate(value, collation)))
    numbers = [as_number(value) for value in values]
    if not numbers: return 0.0 if key == "total" else None
    if key == "sum" and all(isinstance(number, int) for number in numbers): return add_integers(numbers)
    total = math.fsum(numbers)
    return total / len(numbers) if key == "avg" else total
