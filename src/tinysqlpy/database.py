from collections.abc import Iterable
from graphlib import CycleError, TopologicalSorter
from typing import Any

from .binder import bind, column_indexes, is_constant
from .evaluator import (
    MAX_INT,
    Record,
    Value,
    apply_affinity,
    collate,
    comparison_collation,
    evaluate,
    find_collation,
    fold,
    sort_key,
    truth,
)
from .lexer import SQLError
from .nodes import (
    Affinity,
    Collate,
    Column,
    ColumnDef,
    CreateTable,
    Delete,
    DropTable,
    Expr,
    Insert,
    Literal,
    OrderTerm,
    ResultColumn,
    Select,
    Star,
    Unary,
    Update,
)
from .parser import parse_stmt
from .table import ROWID_NAMES, Table
from .tokens import TokenKind as T

type Rows = list[Record]

ROWID = -1


def check_column(column: ColumnDef) -> None:
    if column.generated is not None:
        if column.default is not None: raise SQLError("cannot use DEFAULT on a generated column")
        if column.primary_key: raise SQLError("generated columns cannot be part of the PRIMARY KEY")
    if column.default is None: return
    if not is_constant(column.default): raise SQLError(f"default value of column [{column.name}] is not constant")
    evaluate(bind(column.default, None))


def generation_order(table: Table) -> list[tuple[int, Expr]]:
    exprs = {
        position: bind(column.generated, table)
        for position, column in enumerate(table.columns) if column.generated is not None
    }
    graph: dict[int, list[int]] = {}
    for position, expr in exprs.items():
        if 0 in (indexes := column_indexes(expr)): raise SQLError("no such column: rowid")
        graph[position] = [index - 1 for index in indexes if index - 1 in exprs]
    try: return [(position, exprs[position]) for position in TopologicalSorter(graph).static_order()]
    except CycleError as error:
        raise SQLError(f'generated column loop on "{table.columns[error.args[1][0]].name}"') from None


def target(table: Table, name: str, action: str, missing: str) -> int:
    if (position := table.position(name)) is None:
        if fold(name) in ROWID_NAMES: return ROWID
        raise SQLError(missing)
    if (column := table.columns[position]).generated is not None:
        raise SQLError(f'cannot {action} generated column "{column.name}"')
    return ROWID if position == table.rowid_column else position


def assign(positions: list[int], exprs: list[Expr]) -> dict[int, Expr]:
    given: dict[int, Expr] = {}
    for position, expr in zip(positions, exprs, strict=True):
        if position == ROWID: given[position] = expr
        else: given.setdefault(position, expr)
    return given


def require_integer(value: Value) -> int:
    if isinstance(number := apply_affinity(value, Affinity.INTEGER), int): return number
    raise SQLError("datatype mismatch")


def new_rowid(expr: Expr | None, last: int | None) -> int:
    if expr is not None and (value := evaluate(expr)) is not None: return require_integer(value)
    if last == MAX_INT: raise SQLError("database or disk is full")
    return 1 if last is None else last + 1


def build_row(table: Table, rowid: int, given: dict[int, Expr]) -> Record:
    values: list[Value] = []
    for position, column in enumerate(table.columns):
        if position == table.rowid_column: values.append(rowid); continue
        if column.generated is not None: values.append(None); continue
        expr = given.get(position) or bind(column.default or Literal(None), None)
        values.append(apply_affinity(evaluate(expr), table.affinities[position]))
    return finish_row(table, rowid, values)


def change_row(table: Table, rowid: int, old: Record, changes: dict[int, Expr]) -> tuple[int, Record]:
    row = (rowid, *old)
    new = {position: evaluate(expr, row) for position, expr in changes.items()}
    if ROWID in new: rowid = require_integer(new[ROWID])
    values = [apply_affinity(new[position], table.affinities[position]) if position in new else value
              for position, value in enumerate(old)]
    if table.rowid_column is not None: values[table.rowid_column] = rowid
    return rowid, finish_row(table, rowid, values)


def finish_row(table: Table, rowid: int, values: list[Value]) -> Record:
    for position, expr in table.generated:
        values[position] = apply_affinity(evaluate(expr, (rowid, *values)), table.affinities[position])
    for column, value in zip(table.columns, values, strict=True):
        if value is None and (column.not_null or column.primary_key):
            raise SQLError(f"NOT NULL constraint failed: {table.name}.{column.name}")
    for label, check in table.checks:
        if truth(evaluate(check, (rowid, *values))) is False: raise SQLError(f"CHECK constraint failed: {label}")
    return tuple(values)


def unique_error(table: Table, column_name: str) -> SQLError:
    return SQLError(f"UNIQUE constraint failed: {table.name}.{column_name}")


def rowid_error(table: Table) -> SQLError:
    return unique_error(table, "rowid" if table.rowid_column is None else table.columns[table.rowid_column].name)


def add_keys(table: Table, seen: dict[int, set[Value]], values: Record) -> None:
    for position, keys in seen.items():
        if (key := collate(values[position], table.collations[position])) is None: continue
        if key in keys: raise unique_error(table, table.columns[position].name)
        keys.add(key)


def remove_keys(table: Table, seen: dict[int, set[Value]], values: Record) -> None:
    for position, keys in seen.items(): keys.discard(collate(values[position], table.collations[position]))


def unique_keys(table: Table, rows: Iterable[Record]) -> dict[int, set[Value]]:
    seen: dict[int, set[Value]] = {
        position: set() for position, column in enumerate(table.columns)
        if (column.unique or column.primary_key) and position != table.rowid_column
    }
    for values in rows: add_keys(table, seen, values)
    return seen


def bind_optional(node: Expr | None, table: Table | None, aliases: dict[str, Expr] | None = None) -> Expr | None:
    return None if node is None else bind(node, table, aliases)


def matches(where: Expr | None, row: Record) -> bool: return where is None or truth(evaluate(where, row)) is True


def column_number(node: Expr) -> int | None:
    match node:
        case Literal(int() as number): return number
        case Unary(T.PLUS, operand): return column_number(operand)
        case Unary(T.MINUS, operand): return None if (number := column_number(operand)) is None else -number
        case _: return None


def ordinal(number: int) -> str:
    if number % 100 in (11, 12, 13): return f"{number}th"
    return f"{number}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th') }"


def bind_order(node: Expr, term: int, table: Table | None, results: list[Expr], aliases: dict[str, Expr]) -> Expr:
    match node:
        case Collate(operand, name): return Collate(bind_order(operand, term, table, results, aliases), find_collation(name))
        case Column((name,)) if alias := aliases.get(fold(name)): return alias
        case _: pass
    if (number := column_number(node)) is None: return bind(node, table, aliases)
    if 1 <= number <= len(results): return results[number - 1]
    raise SQLError(f"{ordinal(term)} ORDER BY term out of range - should be between 1 and {len(results)}")


def sort_rows(rows: list[Record], term: OrderTerm, expr: Expr) -> None:
    collation = comparison_collation(expr, Literal(None))
    nulls_high = term.nulls_first is not None and term.nulls_first == term.descending
    def key(row: Record) -> tuple[bool, Any]:
        value = evaluate(expr, row)
        return (value is None) == nulls_high, sort_key(collate(value, collation))
    rows.sort(key=key, reverse=term.descending)


def limit_rows(rows: list[Record], limit: Expr | None, offset: Expr | None) -> list[Record]:
    start = 0 if offset is None else max(require_integer(evaluate(offset)), 0)
    if limit is None or (count := require_integer(evaluate(limit))) < 0: return rows[start:]
    return rows[start:start + count]


class Database:
    def __init__(self) -> None: self.tables: dict[str, Table] = {}

    def execute(self, sql: str) -> Rows | None:
        statement = parse_stmt(sql)
        try:
            match statement:
                case CreateTable(): self.create_table(statement); return None
                case DropTable(): self.drop_table(statement); return None
                case Insert(): self.insert(statement); return None
                case Update(): self.update(statement); return None
                case Delete(): self.delete(statement); return None
                case Select(): return self.select(statement)
        except RecursionError: raise SQLError("expression tree is too large") from None

    def table(self, name: str) -> Table:
        if (table := self.tables.get(fold(name))) is not None: return table
        raise SQLError(f"no such table: {name}")

    def create_table(self, statement: CreateTable) -> None:
        if (key := fold(statement.name)) in self.tables:
            if statement.if_not_exists: return
            raise SQLError(f"table {statement.name} already exists")
        seen = set()
        for column in statement.columns:
            if (name := fold(column.name)) in seen: raise SQLError(f"duplicate column name: {column.name}")
            seen.add(name); check_column(column)
        if sum(column.primary_key for column in statement.columns) > 1:
            raise SQLError(f'table "{statement.name}" has more than one primary key')
        if all(column.generated is not None for column in statement.columns):
            raise SQLError("must have at least one non-generated column")
        table = Table(statement.name, statement.columns)
        table.generated = generation_order(table)
        table.checks = [(check.label, bind(check.expr, table)) for column in statement.columns for check in column.checks]
        self.tables[key] = table

    def drop_table(self, statement: DropTable) -> None:
        if self.tables.pop(fold(statement.name), None) is not None or statement.if_exists: return
        raise SQLError(f"no such table: {statement.name}")

    def insert(self, statement: Insert) -> None:
        table = self.table(statement.table)
        names = statement.columns or tuple(column.name for column in table.columns if column.generated is None)
        positions = [
            target(table, name, "INSERT into", f"table {statement.table} has no column named {name}") for name in names
        ]
        bound_rows = [[bind(expr, None) for expr in row] for row in statement.rows]
        if (count := len(bound_rows[0])) != len(positions):
            if statement.columns: raise SQLError(f"{count} values for {len(positions)} columns")
            raise SQLError(f"table {statement.table} has {len(positions)} columns but {count} values were supplied")
        existing = dict(table.scan())
        seen = unique_keys(table, existing.values())
        last = max(existing, default=None)
        rows: dict[int, Record] = {}
        for exprs in bound_rows:
            given = assign(positions, exprs)
            rowid = new_rowid(given.get(ROWID), last)
            values = build_row(table, rowid, given)
            if rowid in existing or rowid in rows: raise rowid_error(table)
            add_keys(table, seen, values)
            rows[rowid] = values; last = rowid if last is None else max(last, rowid)
        table.insert(rows)

    def update(self, statement: Update) -> None:
        table = self.table(statement.table)
        changes = {
            target(table, name, "UPDATE", f"no such column: {name}"): bind(expr, table)
            for name, expr in statement.assignments
        }
        where = bind_optional(statement.where, table)
        rows = dict(table.scan())
        matched = {rowid: values for rowid, values in rows.items() if matches(where, (rowid, *values))}
        rowids, seen = set(rows), unique_keys(table, rows.values())
        updated: dict[int, Record] = {}
        for rowid, old in matched.items():
            new_id, values = change_row(table, rowid, old, changes)
            rowids.remove(rowid); remove_keys(table, seen, old)
            if new_id in rowids: raise rowid_error(table)
            add_keys(table, seen, values)
            rowids.add(new_id); updated[new_id] = values
        table.delete(matched); table.insert(updated)

    def delete(self, statement: Delete) -> None:
        table = self.table(statement.table)
        where = bind_optional(statement.where, table)
        table.delete([rowid for rowid, values in table.scan() if matches(where, (rowid, *values))])

    def select(self, statement: Select) -> Rows:
        table = None if statement.table is None else self.table(statement.table)
        if table is None and Star() in statement.columns: raise SQLError("no tables specified")
        results: list[Expr] = []
        aliases: dict[str, Expr] = {}
        for column in statement.columns:
            match column:
                case Star() if table is not None:results.extend(table.bound(position) for position in range(len(table.columns)))
                case ResultColumn(expr, alias):
                    results.append(bound := bind(expr, table))
                    if alias is not None: aliases.setdefault(fold(alias), bound)
        where = bind_optional(statement.where, table, aliases)
        order = [
            (term, bind_order(term.expr, number, table, results, aliases))
            for number, term in enumerate(statement.order_by, 1)
        ]
        limit, offset = bind_optional(statement.limit, None), bind_optional(statement.offset, None)
        source = [()] if table is None else ((rowid, *values) for rowid, values in table.scan())
        rows: list[Record] = [row for row in source if matches(where, row)]
        for term, expr in reversed(order): sort_rows(rows, term, expr)
        return [tuple(evaluate(result, row) for result in results) for row in limit_rows(rows, limit, offset)]
