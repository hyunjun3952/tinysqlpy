import math
import operator
import re
from collections.abc import Callable
from decimal import Decimal
from functools import partial
from typing import Any

from .errors import SQLError
from .keywords import Keyword as K
from .nodes import (
    Affinity,
    Between,
    Binary,
    BoundColumn,
    Call,
    Case,
    Cast,
    Collate,
    Expr,
    In,
    Like,
    Literal,
    Unary,
    explicit_name,
)
from .patterns import glob_pattern, like_pattern
from .text import decode_text, encode_text
from .tokens import TokenKind as T
from .values import MAX_INT, MIN_INT, Record, Value

NUMBER_PREFIX = re.compile(r"[ \t\n\v\f\r]*([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)")
NUMBER_TEXT = re.compile(NUMBER_PREFIX.pattern + r"[ \t\n\v\f\r]*")
INTEGER_PREFIX = re.compile(r"[ \t\n\v\f\r]*([+-]?[0-9]+)")
COMPARISONS: dict[K | T, Callable[[Any, Any], Any]] = {
    T.EQ: operator.eq, T.NE: operator.ne, T.LT: operator.lt, T.LTE: operator.le, T.GT: operator.gt, T.GTE: operator.ge,
}
ARITHMETIC = {T.PLUS: operator.add, T.MINUS: operator.sub, T.STAR: operator.mul, T.SLASH: operator.truediv}
BITWISE = {T.AMP, T.PIPE, T.SHL, T.SHR}
NUMERIC_AFFINITIES = {Affinity.NUMERIC, Affinity.INTEGER, Affinity.REAL}
NUMBER_TYPES = (int, float)
KEPT_TYPES: dict[Affinity, type] = {Affinity.TEXT: str, Affinity.NUMERIC: int, Affinity.INTEGER: int, Affinity.REAL: float}


def fold(name: str) -> str: return name.encode(errors="surrogatepass").lower().decode(errors="surrogatepass")


COLLATIONS: dict[str, Callable[[str], str]] = {"binary": str, "nocase": fold, "rtrim": lambda text: text.rstrip(" ")}


def find_collation(name: str) -> str:
    if (key := fold(name)) in COLLATIONS: return key
    raise SQLError(f"no such collation sequence: {name}")


def collate(value: Value, collation: str) -> Value: return COLLATIONS[collation](value) if isinstance(value, str) else value


def clamp(number: int | float) -> int | float: return max(MIN_INT, min(MAX_INT, number))


def wrap(number: int) -> int: return (number - MIN_INT) % (1 << 64) + MIN_INT


def parse_int(raw: str) -> int:
    digits = raw.lstrip("+-").lstrip("0")
    magnitude = 1 << 64 if len(digits) > 19 else int(digits or "0")
    return -magnitude if raw.startswith("-") else magnitude


def real_text(number: float) -> str:
    if math.isinf(number): return "Inf" if number > 0 else "-Inf"
    if number == 0: return "0.0"
    if float(text := f"{number:.15g}") != number: text = f"{number:.17g}"
    mantissa, _, exponent = text.partition("e")
    if exponent and 0 < int(exponent) < 17: mantissa, exponent = format(Decimal(text), "f"), ""
    if "." not in mantissa: mantissa += ".0"
    return f"{mantissa}e{exponent}" if exponent else mantissa


def as_text(value: Value) -> str:
    if isinstance(value, bytes): return decode_text(value)
    if isinstance(value, float): return real_text(value)
    return str(value)


def to_number(value: Value) -> int | float:
    if isinstance(value, int | float): return value
    if not (match := NUMBER_PREFIX.match(as_text(value))): return 0
    if any(c in (raw := match[1]) for c in ".eE"): return float(raw)
    if MIN_INT <= (number := parse_int(raw)) <= MAX_INT: return number
    return float(raw)


def to_int(value: Value) -> int:
    if isinstance(value, int | float): return int(clamp(value))
    if not (match := INTEGER_PREFIX.match(as_text(value))): return 0
    return int(clamp(parse_int(match[1])))


def sort_key(value: Value) -> tuple[int, Value]:
    if value is None: return -1, value
    if isinstance(value, bytes): return 2, value
    if isinstance(value, str): return 1, encode_text(value)
    return 0, value


def truth(value: Value) -> bool | None: return None if value is None else to_number(value) != 0


def logic(op: K, left: Value, right: Value) -> int | None:
    values = truth(left), truth(right)
    if (deciding := op is K.OR) in values: return int(deciding)
    if None in values: return None
    return int(not deciding)


def remainder(left: Value, right: Value) -> int | float | None:
    if not (divisor := to_int(right)): return None
    result = abs(dividend := to_int(left)) % abs(divisor)
    if dividend < 0: result = -result
    if float in (type(to_number(left)), type(to_number(right))): return float(result)
    return result


def integer_arithmetic(op: T, a: int, b: int) -> int:
    if op is T.SLASH: return abs(a) // abs(b) * (-1 if (a < 0) != (b < 0) else 1)
    return ARITHMETIC[op](a, b)


def arithmetic(op: T, left: Value, right: Value) -> int | float | None:
    a, b = to_number(left), to_number(right)
    if op is T.SLASH and b == 0: return None
    if isinstance(a, int) and isinstance(b, int) and MIN_INT <= (result := integer_arithmetic(op, a, b)) <= MAX_INT: return result
    return None if math.isnan(result := ARITHMETIC[op](float(a), float(b))) else result


def bitwise(op: T, a: int, b: int) -> int:
    if op is T.AMP: return a & b
    if op is T.PIPE: return a | b
    if (shift := b if op is T.SHL else -b) >= 64: return 0
    if shift >= 0: return wrap(a << shift)
    return a >> min(-shift, 63)


def unary(op: K | T, value: Value) -> Value:
    if op is T.PLUS or value is None: return value
    if op is K.NOT: return int(not truth(value))
    if op is T.TILDE: return ~to_int(value)
    return arithmetic(T.MINUS, 0, value)


def same(left: Value, right: Value) -> int: return int(sort_key(left) == sort_key(right))


def compared(comparison: Callable[[Any, Any], Any], left: Value, right: Value) -> int:
    return int(comparison(sort_key(left), sort_key(right)))


def concat(left: Value, right: Value) -> str: return decode_text(encode_text(as_text(left)) + encode_text(as_text(right)))


def bitwise_values(op: T, left: Value, right: Value) -> int: return bitwise(op, to_int(left), to_int(right))


def skip_null(run: Callable[[Any, Any], Value]) -> Callable[[Value, Value], Value]:
    return lambda left, right: None if left is None or right is None else run(left, right)


OPERATIONS: dict[K | T, Callable[[Value, Value], Value]] = {
    K.IS: same, K.AND: partial(logic, K.AND), K.OR: partial(logic, K.OR),
    **{op: skip_null(partial(compared, comparison)) for op, comparison in COMPARISONS.items()},
    T.CONCAT: skip_null(concat), T.PERCENT: skip_null(remainder),
    **{op: skip_null(partial(arithmetic, op)) for op in ARITHMETIC},
    **{op: skip_null(partial(bitwise_values, op)) for op in BITWISE},
}


def operation(op: K | T) -> Callable[[Value, Value], Value]:
    if (run := OPERATIONS.get(op)) is None: raise SQLError(f"unsupported operator: {op.name}")
    return run


def binary(op: K | T, left: Value, right: Value) -> Value: return operation(op)(left, right)


def column_affinity(type_name: str | None) -> Affinity:
    if not (declared := (type_name or "").upper()): return Affinity.BLOB
    if "INT" in declared: return Affinity.INTEGER
    if any(word in declared for word in ("CHAR", "CLOB", "TEXT")): return Affinity.TEXT
    if "BLOB" in declared: return Affinity.BLOB
    if any(word in declared for word in ("REAL", "FLOA", "DOUB")): return Affinity.REAL
    return Affinity.NUMERIC


def apply_affinity(value: Value, affinity: Affinity) -> Value:
    if value is None or isinstance(value, bytes) or affinity is Affinity.BLOB: return value
    if affinity is Affinity.TEXT: return as_text(value)
    if isinstance(value, str) and not NUMBER_TEXT.fullmatch(value): return value
    number = to_number(value)
    if affinity is Affinity.REAL: return float(number)
    if isinstance(number, float) and MIN_INT < number < MAX_INT and number.is_integer(): return int(number)
    return number


def skip_collate(node: Expr) -> Expr: return skip_collate(node.operand) if isinstance(node, Collate) else node


def comparison_affinity(left: Expr, right: Expr) -> Affinity:
    found = [node.affinity for node in map(skip_collate, (left, right)) if isinstance(node, BoundColumn)]
    if NUMERIC_AFFINITIES.intersection(found): return Affinity.NUMERIC
    if found == [Affinity.TEXT]: return Affinity.TEXT
    return Affinity.BLOB


def explicit_collation(node: Expr) -> str | None:
    if (name := explicit_name(node)) is None: return None
    return find_collation(name)


def column_collation(node: Expr) -> str | None:
    match node:
        case BoundColumn(): return node.collation
        case Unary(T.PLUS, operand): return column_collation(operand)
        case _: return None


def comparison_collation(left: Expr, right: Expr) -> str:
    return explicit_collation(left) or explicit_collation(right) or column_collation(left) or column_collation(right) or "binary"


def comparison_rules(left: Expr, right: Expr) -> tuple[Affinity, str]:
    return comparison_affinity(left, right), comparison_collation(left, right)


def convert(value: Value, affinity: Affinity, collation: str) -> Value:
    if type(value) is KEPT_TYPES.get(affinity) and collation == "binary": return value
    return collate(apply_affinity(value, affinity), collation)


def binary_rules(node: Binary) -> tuple[Affinity, str]:
    if (rules := node.rules) is not None: return rules
    node.rules = rules = comparison_rules(node.left, node.right)
    return rules


def compare(op: K | T, a: Value, b: Value, rules: tuple[Affinity, str]) -> Value:
    affinity, collation = rules
    a, b = convert(a, affinity, collation), convert(b, affinity, collation)
    if op is not K.IS and type(a) in NUMBER_TYPES and type(b) in NUMBER_TYPES: return int(COMPARISONS[op](a, b))
    return binary(op, a, b)


def between(node: Between, row: Record) -> int | None:
    value = walk(node.operand, row)
    return logic(
        K.AND, compare(T.GTE, value, walk(node.low, row), comparison_rules(node.operand, node.low)),
        compare(T.LTE, value, walk(node.high, row), comparison_rules(node.operand, node.high)),
    )


def contains(node: In, row: Record) -> int | None:
    affinity, collation = comparison_rules(node.operand, Literal(None))
    value = convert(walk(node.operand, row), affinity, collation)
    results = [binary(T.EQ, value, convert(walk(item, row), affinity, collation)) for item in node.items]
    if 1 in results: return 1
    return None if None in results else 0


def pattern_match(node: Like, row: Record) -> int | None:
    if node.op not in (K.LIKE, K.GLOB): raise SQLError(f"unsupported operator: {node.op.name}")
    if node.op is K.GLOB and node.escape is not None: raise SQLError("wrong number of arguments to function glob()")
    escape = None
    if node.escape is not None:
        if (raw := walk(node.escape, row)) is None: return None
        if len(escape := as_text(raw)) != 1: raise SQLError("ESCAPE expression must be a single character")
    value, pattern = walk(node.operand, row), walk(node.pattern, row)
    if value is None or pattern is None: return None
    regex = like_pattern(as_text(pattern), escape) if node.op is K.LIKE else glob_pattern(as_text(pattern))
    return int(regex.fullmatch(as_text(value)) is not None)


def cast(value: Value, type_name: str) -> Value:
    if value is None: return None
    match column_affinity(type_name):
        case Affinity.BLOB: return value if isinstance(value, bytes) else encode_text(as_text(value))
        case Affinity.TEXT: return as_text(value)
        case Affinity.INTEGER: return to_int(value)
        case Affinity.REAL: return float(to_number(value))
        case _: pass
    if isinstance(value, int | float): return value
    number = to_number(value)
    return int(number) if isinstance(number, float) and MIN_INT < number < MAX_INT and number.is_integer() else number


def case(node: Case, row: Record) -> Value:
    base = None if node.base is None else walk(node.base, row)
    for when, then in node.whens:
        condition = walk(when, row)
        if node.base is None: matched = truth(condition) is True
        else: matched = compare(T.EQ, base, condition, comparison_rules(node.base, when)) == 1
        if matched: return walk(then, row)
    return None if node.other is None else walk(node.other, row)


def upper(text: str) -> str: return text.encode(errors="surrogatepass").upper().decode(errors="surrogatepass")


def func_abs(value: Value) -> Value:
    if value is None: return None
    if not isinstance(value, int): return abs(float(to_number(value)))
    if value == MIN_INT: raise SQLError("integer overflow")
    return abs(value)


def func_length(value: Value) -> Value:
    if value is None or isinstance(value, bytes): return None if value is None else len(value)
    return len(as_text(value).split("\0")[0])


def func_substr(value: Value, start: Value, *rest: Value) -> Value:
    if value is None or start is None or (rest and rest[0] is None): return None
    data = value if isinstance(value, bytes) else as_text(value)
    first, size = to_int(start), to_int(rest[0]) if rest else 1 << 62
    backward = size < 0
    size = abs(size)
    if first < 0:
        first += len(data)
        if first < 0: size, first = max(0, size + first), 0
    elif first > 0: first -= 1
    elif size > 0: size -= 1
    if backward:
        first -= size
        if first < 0: size, first = size + first, 0
    return data[first:first + size]


def trimmer(strip: Callable[[str, str], str]) -> Callable[..., Value]:
    def run(value: Value, chars: Value = " ") -> Value:
        if value is None or chars is None: return None
        return strip(as_text(value), as_text(chars))
    return run


def func_replace(value: Value, old: Value, new: Value) -> Value:
    if value is None or old is None or new is None: return None
    return as_text(value) if not (target := as_text(old)) else as_text(value).replace(target, as_text(new))


def func_instr(value: Value, part: Value) -> Value:
    if value is None or part is None: return None
    if isinstance(value, bytes) and isinstance(part, bytes): return value.find(part) + 1
    return as_text(value).find(as_text(part)) + 1


def func_round(value: Value, digits: Value = 0) -> Value:
    if value is None or digits is None: return None
    number = float(to_number(value))
    if (places := max(0, min(30, to_int(digits)))) and math.isfinite(number): return float(f"{number:.{places}f}")
    if places or not abs(number) < 1 << 52: return number
    return float(int(number + (0.5 if number >= 0 else -0.5)))


def extreme(pick: Callable[..., Value]) -> Callable[..., Value]:
    def run(*values: Value) -> Value: return None if None in values else pick(values, key=sort_key)
    return run


def func_typeof(value: Value) -> Value: return TYPE_NAMES[type(value)]


def func_lower(value: Value) -> Value: return None if value is None else fold(as_text(value))


def func_upper(value: Value) -> Value: return None if value is None else upper(as_text(value))


def func_coalesce(*values: Value) -> Value: return next((value for value in values if value is not None), None)


def func_ifnull(value: Value, other: Value) -> Value: return other if value is None else value


def func_nullif(left: Value, right: Value) -> Value:
    if left is None or right is None: return left
    return None if same(left, right) else left


def func_iif(condition: Value, yes: Value, no: Value) -> Value: return yes if truth(condition) else no


TYPE_NAMES = {type(None): "null", int: "integer", float: "real", str: "text", bytes: "blob"}
UNBOUNDED = 127
FUNCTIONS: dict[str, tuple[int, int, Callable[..., Value]]] = {
    "abs": (1, 1, func_abs), "length": (1, 1, func_length), "typeof": (1, 1, func_typeof),
    "lower": (1, 1, func_lower), "upper": (1, 1, func_upper),
    "substr": (2, 3, func_substr), "substring": (2, 3, func_substr),
    "trim": (1, 2, trimmer(str.strip)), "ltrim": (1, 2, trimmer(str.lstrip)), "rtrim": (1, 2, trimmer(str.rstrip)),
    "replace": (3, 3, func_replace), "instr": (2, 2, func_instr), "round": (1, 2, func_round),
    "coalesce": (2, UNBOUNDED, func_coalesce), "ifnull": (2, 2, func_ifnull), "nullif": (2, 2, func_nullif),
    "iif": (3, 3, func_iif), "min": (2, UNBOUNDED, extreme(min)), "max": (2, UNBOUNDED, extreme(max)),
}


def call(node: Call, row: Record) -> Value:
    if (entry := FUNCTIONS.get(fold(node.name))) is None: raise SQLError(f"no such function: {node.name}")
    return entry[2](*[walk(arg, row) for arg in node.args])


def walk(node: Expr, row: Record) -> Value:
    match node:
        case Call(): return call(node, row)
        case Cast(operand, type_name): return cast(walk(operand, row), type_name)
        case Case(): return case(node, row)
        case BoundColumn(index): return row[index]
        case Literal(value) if not isinstance(value, K): return value
        case Literal(K() as keyword): raise SQLError(f"unsupported expression: {keyword.name}")
        case Collate(operand): return walk(operand, row)
        case Unary(op, operand): return unary(op, walk(operand, row))
        case Binary(op, left, right) if op is K.IS or op in COMPARISONS:
            return compare(op, walk(left, row), walk(right, row), binary_rules(node))
        case Binary(op, left, right): return binary(op, walk(left, row), walk(right, row))
        case Between(): return between(node, row)
        case In(): return contains(node, row)
        case Like(): return pattern_match(node, row)
    raise SQLError(f"unsupported expression: {type(node).__name__}")


def evaluate(node: Expr, row: Record = ()) -> Value:
    try: return walk(node, row)
    except RecursionError: raise SQLError("expression tree is too large") from None


def raiser(error: SQLError) -> Callable[[Record], Value]:
    def fail(row: Record) -> Value: raise error
    return fail


def constant(value: Value) -> Callable[[Record], Value]: return lambda row: value


def build(node: Expr) -> Callable[[Record], Value]:
    try: return make(node)
    except SQLError as error: return raiser(error)


def make(node: Expr) -> Callable[[Record], Value]:
    match node:
        case BoundColumn(index): return operator.itemgetter(index)
        case Literal(value) if not isinstance(value, K): return constant(value)
        case Collate(operand): return build(operand)
        case Unary(op, operand):
            run = build(operand)
            return lambda row: unary(op, run(row))
        case Binary(op, left, right) if op is K.IS or op in COMPARISONS:
            rules, run_left, run_right = binary_rules(node), build(left), build(right)
            return lambda row: compare(op, run_left(row), run_right(row), rules)
        case Binary(op, left, right):
            run, run_left, run_right = operation(op), build(left), build(right)
            return lambda row: run(run_left(row), run_right(row))
        case _: return lambda row: walk(node, row)


def compile_expr(node: Expr) -> Callable[[Record], Value]:
    try: run = build(node)
    except RecursionError: raise SQLError("expression tree is too large") from None

    def evaluate_row(row: Record) -> Value:
        try: return run(row)
        except RecursionError: raise SQLError("expression tree is too large") from None
    return evaluate_row
