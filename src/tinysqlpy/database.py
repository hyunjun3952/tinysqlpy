import random
import sys
import threading
from collections.abc import Callable, Container, Generator
from contextlib import contextmanager
from typing import Any

from .aggregates import compute, representative
from .binder import Scope, bind, find_call, lift, require_shallow
from .btree import BTree
from .catalog import AUTO_INDEX, auto_index, build_index, build_table, index_sql, require_supported, schema_row, schema_sql
from .errors import SQLError, malformed
from .evaluator import (
    apply_affinity,
    collate,
    comparison_collation,
    compile_expr,
    evaluate,
    find_collation,
    fold,
    sort_key,
    truth,
)
from .index import Index, IndexTree, staged
from .keywords import Keyword as K
from .nodes import (
    Affinity,
    Begin,
    Binary,
    BoundColumn,
    Call,
    Collate,
    Column,
    Commit,
    CreateIndex,
    CreateTable,
    Delete,
    DropIndex,
    DropTable,
    Expr,
    Insert,
    Literal,
    OrderTerm,
    ResultColumn,
    Rollback,
    Select,
    Star,
    Stmt,
    TableRef,
    Unary,
    Update,
)
from .pager import SCHEMA_COOKIE, Pager
from .parser import parse_stmt
from .planner import plan
from .record import encode_record
from .table import ROWID, ROWID_NAMES, Table
from .tokens import TokenKind as T
from .values import MAX_INT, Record, Value

type Rows = list[Record]

ENGINE_FRAMES = 1000
RECURSION_LOCK = threading.Lock()


def change_recursion_limit(frames: int) -> None:
    with RECURSION_LOCK: sys.setrecursionlimit(sys.getrecursionlimit() + frames)


@contextmanager
def engine_stack() -> Generator[None]:
    change_recursion_limit(0)
    change_recursion_limit(ENGINE_FRAMES)
    try: yield
    finally: change_recursion_limit(-ENGINE_FRAMES)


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
        if position == ROWID: given[position] = expr; continue
        given.setdefault(position, expr)
    return given


def require_integer(value: Value) -> int:
    if isinstance(number := apply_affinity(value, Affinity.INTEGER), int): return number
    raise SQLError("datatype mismatch")


def new_rowid(expr: Expr | None, last: int | None, existing: Container[int], added: Container[int]) -> int:
    if expr is not None and (value := evaluate(expr)) is not None: return require_integer(value)
    if last is None: return 1
    if last < MAX_INT: return last + 1
    for _ in range(100):
        if (rowid := random.randint(1, MAX_INT)) not in existing and rowid not in added: return rowid
    raise SQLError("database or disk is full")


def build_row(table: Table, rowid: int, old: Record, new: dict[int, Value]) -> tuple[int, Record]:
    if ROWID in new: rowid = require_integer(new[ROWID])
    values = [apply_affinity(new[position], table.affinities[position]) if position in new else value
              for position, value in enumerate(old)]
    if table.rowid_column is not None: values[table.rowid_column] = rowid
    return rowid, finish_row(table, rowid, values)


def finish_row(table: Table, rowid: int, values: list[Value]) -> Record:
    for position, expr in table.generated:
        values[position] = apply_affinity(evaluate(expr, (rowid, *values)), table.affinities[position])
    for position, (column, value) in enumerate(zip(table.columns, values, strict=True)):
        if value is None and (column.not_null or position in table.primary_key):
            raise SQLError(f"NOT NULL constraint failed: {table.name}.{column.name}")
    for label, check in table.checks:
        if truth(evaluate(check, (rowid, *values))) is False: raise SQLError(f"CHECK constraint failed: {label}")
    return tuple(values)


def unique_error(table: Table, column_name: str) -> SQLError:
    return SQLError(f"UNIQUE constraint failed: {table.name}.{column_name}")


def rowid_error(table: Table) -> SQLError:
    return unique_error(table, "rowid" if table.rowid_column is None else table.columns[table.rowid_column].name)


def bind_optional(
    node: Expr | None, table: Scope | Table | None, aliases: dict[str, Expr] | None = None, aggregated: bool = False
) -> Expr | None:
    return None if node is None else bind(node, table, aliases, aggregated=aggregated)


def predicate(where: Expr | None) -> Callable[[Record], bool]:
    if where is None: return lambda row: True
    run = compile_expr(where)
    return lambda row: truth(run(row)) is True


def integer_literal(node: Expr) -> int | None:
    match node:
        case Literal(int() as number): return number
        case Unary(T.PLUS, operand): return integer_literal(operand)
        case Unary(T.MINUS, operand): return None if (number := integer_literal(operand)) is None else -number
        case _: return None


def rowid_key(where: Expr | None, table: Table) -> int | None:
    match where:
        case Binary(K.AND, left, right):
            return rowid_key(right, table) if (key := rowid_key(left, table)) is None else key
        case Binary(T.EQ, BoundColumn(index), other) | Binary(T.EQ, other, BoundColumn(index)) if table.is_rowid(index):
            return integer_literal(other)
        case _: return None


def ordinal(number: int) -> str:
    if number % 100 in (11, 12, 13): return f"{number}th"
    return f"{number}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th') }"


def bind_order(
    node: Expr, term: int, table: Scope | Table | None, results: list[Expr], aliases: dict[str, Expr], clause: str
) -> Expr:
    require_shallow(node)
    match node:
        case Collate(operand, name):
            return Collate(bind_order(operand, term, table, results, aliases, clause), find_collation(name))
        case Column((name,)) if alias := aliases.get(fold(name)): return alias
        case _: pass
    if (number := integer_literal(node)) is None: return bind(node, table, aliases, calls=True)
    if 1 <= number <= len(results): return results[number - 1]
    raise SQLError(f"{ordinal(term)} {clause} BY term out of range - should be between 1 and {len(results)}")


def group_rows(rows: list[Record], keys: list[Expr]) -> list[list[Record]]:
    if not keys: return [rows]
    collations = [comparison_collation(key, Literal(None)) for key in keys]
    groups: dict[tuple[Any, ...], list[Record]] = {}
    for row in rows:
        key = tuple(sort_key(collate(evaluate(expr, row), collation)) for expr, collation in zip(keys, collations, strict=True))
        groups.setdefault(key, []).append(row)
    return [groups[key] for key in sorted(groups)]


def aggregate_rows(groups: list[list[Record]], keys: list[Expr], calls: list[Call], width: int) -> list[Record]:
    rows: list[Record] = []
    for group in groups:
        row = representative(group, calls, width)
        rows.append((*row, *(evaluate(key, row) for key in keys), *(compute(c, group) for c in calls)))
    return rows


def join_rows(rows: list[Record], table: Table, offset: int, on: Expr | None, left: bool) -> list[Record]:
    lookup = plan(on, table, offset)
    inner: list[Record] = [] if lookup else [(rowid, *values) for rowid, values in table.scan()]
    padding = (None,) * (len(table.columns) + 1)
    joined: list[Record] = []
    accepts = predicate(on)
    for row in rows:
        others = [(rowid, *values) for rowid, values in lookup.rows(table, row)] if lookup else inner
        found = [pair for other in others if accepts(pair := (*row, *other))]
        joined.extend(found or ([(*row, *padding)] if left else []))
    return joined


def sort_rows(rows: list[Record], term: OrderTerm, expr: Expr) -> None:
    collation = comparison_collation(expr, Literal(None))
    nulls_high = term.nulls_first is not None and term.nulls_first == term.descending
    run = compile_expr(expr)

    def key(row: Record) -> tuple[bool, Any]:
        value = run(row)
        return (value is None) == nulls_high, sort_key(collate(value, collation))
    rows.sort(key=key, reverse=term.descending)


def limit_rows(rows: list[Record], limit: Expr | None, offset: Expr | None) -> list[Record]:
    start = 0 if offset is None else max(require_integer(evaluate(offset)), 0)
    if limit is None or (count := require_integer(evaluate(limit))) < 0: return rows[start:]
    return rows[start:start + count]


class Database:
    @engine_stack()
    def __init__(self, path: str | None = None) -> None:
        self.pager, self.stale, self.closed = Pager(path), True, False
        self.in_transaction = False
        self.tables: dict[str, Table] = {}
        self.unsupported: dict[str, str] = {}
        self.other_names: dict[str, str] = {}
        try: self.transaction(self.load)
        except BaseException: self.close(); raise

    def close(self) -> None: self.closed = True; self.pager.close()

    @engine_stack()
    def execute(self, sql: str) -> Rows | None:
        if self.closed: raise SQLError("cannot operate on a closed database")
        statement = parse_stmt(sql)

        def action() -> Rows | None:
            if not isinstance(statement, Commit | Rollback): self.refresh()
            return self.run(statement, sql)
        return self.transaction(action)

    def transaction[Result](self, action: Callable[[], Result]) -> Result:
        self.pager.start_statement()
        try:
            result = action()
            if not self.in_transaction: self.pager.commit()
        except BaseException as error:
            self.revert()
            if not isinstance(error, OSError): raise
            raise SQLError(f"disk I/O error: {error.strerror or type(error).__name__}") from error
        return result

    def revert(self) -> None:
        if not self.in_transaction:
            if self.pager.rollback(): self.stale = True
            return
        try:
            if self.pager.undo_statement(): self.stale = True
        except BaseException: self.abort(); raise

    def abort(self) -> None:
        self.stale = True
        self.pager.rollback()
        self.in_transaction = False

    def refresh(self) -> None:
        if not self.in_transaction:
            if self.stale or self.pager.modified(): self.load()
            return
        self.require_unchanged()
        if self.stale: self.read_schema()

    def require_unchanged(self) -> None:
        try: changed = self.pager.modified()
        except (SQLError, OSError): self.abort(); raise
        if not changed: return
        self.abort()
        raise SQLError("database is locked")

    def begin(self) -> None:
        if self.in_transaction: raise SQLError("cannot start a transaction within a transaction")
        self.pager.start_statement()
        self.in_transaction = True

    def commit(self) -> None:
        if not self.in_transaction: raise SQLError("cannot commit - no transaction is active")
        if self.pager.dirty: self.require_unchanged()
        self.in_transaction = False

    def rollback(self) -> None:
        if not self.in_transaction: raise SQLError("cannot rollback - no transaction is active")
        self.abort()

    def run(self, statement: Stmt, sql: str) -> Rows | None:
        match statement:
            case CreateTable(): self.create_table(statement, sql); return None
            case DropTable(): self.drop_table(statement); return None
            case CreateIndex(): self.create_index(statement, sql); return None
            case DropIndex(): self.drop_index(statement); return None
            case Insert(): self.insert(statement); return None
            case Update(): self.update(statement); return None
            case Delete(): self.delete(statement); return None
            case Select(): return self.select(statement)
            case Begin(): self.begin(); return None
            case Commit(): self.commit(); return None
            case Rollback(): self.rollback(); return None

    def schema(self) -> BTree: return BTree(self.pager, 1)

    def load(self) -> None:
        self.stale = True
        self.pager.open()
        if not self.pager.size: BTree.create(self.pager); self.pager.commit()
        self.read_schema()

    def read_schema(self) -> None:
        rows = [schema_row(payload) for _, payload in self.schema().scan()]
        roots = [root for kind, _, _, root, _ in rows if kind in ("table", "index") and root]
        if len(set(roots)) != len(roots): raise malformed()
        guarded = {fold(owner) for kind, _, owner, _, _ in rows if kind == "trigger"}
        self.tables.clear(); self.unsupported.clear()
        self.other_names = {fold(name): kind for kind, name, _, _, _ in rows if kind in ("index", "view")}
        for kind, name, _, root, sql in rows:
            if kind != "table": continue
            key = fold(name)
            try: table = self.load_table(root, sql)
            except SQLError as error: self.unsupported[key] = f"unsupported table {name}: {error}"
            else: self.tables[key] = table
        for kind, name, owner, root, sql in rows:
            if kind != "index" or (table := self.tables.get(key := fold(owner))) is None: continue
            try: table.indexes.append(self.load_index(table, name, root, sql))
            except SQLError: guarded.add(key)
        for key, table in self.tables.items():
            automatic = sorted(index.positions for index in table.indexes if fold(index.name).startswith(AUTO_INDEX))
            if automatic != sorted(table.unique_keys): guarded.add(key)
        for key in guarded:
            if key in self.tables: self.tables[key].read_only = True
        self.stale = False

    def load_index(self, table: Table, name: str, root: Value, sql: Value) -> Index:
        if sql is None: return self.load_auto_index(table, name, root)
        if not isinstance(sql, str) or not isinstance(statement := parse_stmt(sql), CreateIndex):
            raise SQLError("unsupported index")
        if not isinstance(root, int) or root < 2: raise malformed()
        return build_index(statement, table, lambda order: IndexTree(self.pager, root, order))

    def load_auto_index(self, table: Table, name: str, root: Value) -> Index:
        if not isinstance(root, int) or root < 2: raise malformed()
        suffix = fold(name).removeprefix(fold(f"{AUTO_INDEX}{table.name}_"))
        if not suffix.isdigit() or not 1 <= (number := int(suffix)) <= len(table.unique_keys):
            raise SQLError("unsupported index")
        return auto_index(table, number, lambda order: IndexTree(self.pager, root, order))

    def load_table(self, root: Value, sql: Value) -> Table:
        if not isinstance(sql, str) or not isinstance(statement := parse_stmt(sql), CreateTable): raise malformed()
        if not isinstance(root, int) or root < 2: raise malformed()
        return build_table(statement, BTree(self.pager, root))

    def table(self, name: str) -> Table:
        if (table := self.tables.get(key := fold(name))) is not None: return table
        raise SQLError(self.unsupported.get(key, f"no such table: {name}"))

    def writable(self, name: str) -> Table:
        if not (table := self.table(name)).read_only: return table
        raise SQLError(f"cannot modify {table.name}: its triggers and indexes are not supported yet")

    def create_table(self, statement: CreateTable, sql: str) -> None:
        if (key := fold(statement.name)).startswith("sqlite_"):
            raise SQLError(f"object name reserved for internal use: {statement.name}")
        if (kind := self.other_names.get(key)) == "index":
            raise SQLError(f"there is already an index named {statement.name}")
        if kind or key in self.tables or key in self.unsupported:
            if statement.if_not_exists: return
            raise SQLError(f"{kind or 'table'} {statement.name} already exists")
        table = build_table(statement, BTree(self.pager, 0))
        require_supported(statement, table)
        table.tree = BTree.create(self.pager)
        schema = self.schema()
        rowid = max((rowid for rowid, _ in schema.scan()), default=0) + 1
        row = ("table", statement.name, statement.name, table.tree.root, schema_sql(sql, statement))
        schema.put(rowid, encode_record(row))
        for number in range(1, len(table.unique_keys) + 1):
            index = auto_index(table, number, lambda order: IndexTree.create(self.pager, order))
            schema.put(rowid + number, encode_record(("index", index.name, table.name, index.tree.root, None)))
            table.indexes.append(index)
            self.other_names[fold(index.name)] = "index"
        self.pager.set_header(SCHEMA_COOKIE, self.pager.header(SCHEMA_COOKIE) + 1)
        self.tables[key] = table

    def drop_table(self, statement: DropTable) -> None:
        if (key := fold(statement.name)) not in self.tables and key not in self.unsupported:
            if statement.if_exists: return
            raise SQLError(f"no such table: {statement.name}")
        table = self.writable(statement.name)
        if key.startswith("sqlite_"): raise SQLError(f"table {table.name} may not be dropped")
        schema = self.schema()
        for rowid, payload in list(schema.scan()):
            kind, name, owner, *_ = schema_row(payload)
            if (kind == "table" and fold(name) == key) or (kind == "index" and fold(owner) == key): schema.delete(rowid)
        for index in table.indexes:
            index.tree.destroy()
            del self.other_names[fold(index.name)]
        table.tree.destroy()
        self.pager.set_header(SCHEMA_COOKIE, self.pager.header(SCHEMA_COOKIE) + 1)
        del self.tables[key]

    def create_index(self, statement: CreateIndex, sql: str) -> None:
        if fold(statement.table) not in self.tables and fold(statement.table) not in self.unsupported:
            raise SQLError(f"no such table: main.{statement.table}")
        table = self.writable(statement.table)
        if (key := fold(statement.name)).startswith("sqlite_"):
            raise SQLError(f"object name reserved for internal use: {statement.name}")
        if kind := self.other_names.get(key) or ("table" if key in self.tables or key in self.unsupported else None):
            if statement.if_not_exists and kind == "index": return
            if kind == "index": raise SQLError(f"index {statement.name} already exists")
            raise SQLError(f"there is already a {kind} named {statement.name}")
        index = build_index(statement, table, lambda order: IndexTree.create(self.pager, order))
        with staged([index]):
            for rowid, values in table.scan(): index.add(rowid, values)
        row =("index", statement.name, table.name, index.tree.root, index_sql(sql, statement))
        schema = self.schema()
        schema.put(max((rowid for rowid, _ in schema.scan()), default=0) + 1, encode_record(row))
        self.pager.set_header(SCHEMA_COOKIE, self.pager.header(SCHEMA_COOKIE) + 1)
        table.indexes.append(index)
        self.other_names[key] = "index"

    def drop_index(self, statement: DropIndex) -> None:
        if self.other_names.get(key := fold(statement.name)) != "index":
            if statement.if_exists: return
            raise SQLError(f"no such index: {statement.name}")
        if key.startswith(AUTO_INDEX): raise SQLError("index associated with UNIQUE or PRIMARY KEY constraint cannot be dropped")
        owned = ((table, index) for table in self.tables.values() for index in table.indexes if fold(index.name) == key)
        if (found := next(owned, None)) is None: raise SQLError(f"cannot drop index {statement.name}: not supported yet")
        table, index = found
        self.writable(table.name)
        schema = self.schema()
        for rowid, payload in list(schema.scan()):
            kind, name, *_ = schema_row(payload)
            if kind == "index" and fold(name) == key: schema.delete(rowid)
        index.tree.destroy()
        self.pager.set_header(SCHEMA_COOKIE, self.pager.header(SCHEMA_COOKIE) + 1)
        table.indexes.remove(index)
        del self.other_names[key]

    def insert(self, statement: Insert) -> None:
        table = self.writable(statement.table)
        names = statement.columns or tuple(column.name for column in table.columns if column.generated is None)
        positions = [
            target(table, name, "INSERT into", f"table {statement.table} has no column named {name}") for name in names
        ]
        bound_rows = [[bind(expr, None) for expr in row] for row in statement.rows]
        if (count := len(bound_rows[0])) != len(positions):
            if statement.columns: raise SQLError(f"{count} values for {len(positions)} columns")
            raise SQLError(f"table {statement.table} has {len(positions)} columns but {count} values were supplied")
        last = table.last_rowid()
        rows: dict[int, Record] = {}
        with staged(table.indexes):
            for exprs in bound_rows:
                given = assign(positions, exprs)
                rowid = new_rowid(given.pop(ROWID, None), last, table, rows)
                new = {position: evaluate(expr) for position, expr in given.items()}
                _, values = build_row(table, rowid, table.defaults, new)
                if rowid in table or rowid in rows: raise rowid_error(table)
                for index in table.indexes: index.add(rowid, values)
                rows[rowid] = values; last = rowid if last is None else max(last, rowid)
            table.insert(rows)

    def update(self, statement: Update) -> None:
        table = self.writable(statement.table)
        changes = {
            target(table, name, "UPDATE", f"no such column: {name}"): bind(expr, table)
            for name, expr in statement.assignments
        }
        where = bind_optional(statement.where, table)
        runs = {position: compile_expr(expr) for position, expr in changes.items()}
        accepts = predicate(where)
        rows = dict(table.scan(None if ROWID in changes else rowid_key(where, table)))
        matched = {rowid: values for rowid, values in rows.items() if accepts((rowid, *values))}
        rowids = set(rows)
        updated: dict[int, Record] = {}
        with staged(table.indexes):
            for rowid, old in matched.items():
                row = (rowid, *old)
                new_id, values = build_row(table, rowid, old, {position: run(row) for position, run in runs.items()})
                rowids.remove(rowid)
                if new_id in rowids: raise rowid_error(table)
                rowids.add(new_id); updated[new_id] = values
                for index in table.indexes: index.replace(rowid, old, new_id, values)
            table.delete(matched.keys() - updated); table.insert(updated)

    def delete(self, statement: Delete) -> None:
        table = self.writable(statement.table)
        where = bind_optional(statement.where, table)
        rows, accepts = table.scan(rowid_key(where, table)), predicate(where)
        matched = {rowid: values for rowid, values in rows if accepts((rowid, *values))}
        with staged(table.indexes):
            table.delete(matched)
            for index in table.indexes: index.remove(matched.items())

    def select(self, statement: Select) -> Rows:
        scope = Scope()
        refs: list[TableRef] = [] if statement.table is None else [statement.table, *(join.table for join in statement.joins)]
        tables = [self.table(ref.name) for ref in refs]
        for table, ref in zip(tables, refs, strict=True): scope.add(table, ref.alias)
        if not tables and Star() in statement.columns: raise SQLError("no tables specified")
        results: list[Expr] = []
        aliases: dict[str, Expr] = {}
        for column in statement.columns:
            match column:
                case Star(qualifier): results.extend(scope.star(qualifier))
                case ResultColumn(expr, alias):
                    results.append(bound := bind(expr, scope, calls=True))
                    if alias is not None: aliases.setdefault(fold(alias), bound)
        sorted_by = [term.expr for term in statement.order_by]
        for expr in sorted_by: require_shallow(expr)
        aggregated = any(map(find_call, [*results, *sorted_by]))
        ons = [bind_optional(join.on, scope, aggregated=aggregated) for join in statement.joins]
        where = bind_optional(statement.where, scope, aliases, aggregated)
        keys = [bind_order(expr, number, scope, results, aliases, "GROUP") for number, expr in enumerate(statement.group_by, 1)]
        if any(map(find_call, keys)): raise SQLError("aggregate functions are not allowed in the GROUP BY clause")
        order = [
            (term, bind_order(term.expr, number, scope, results, aliases, "ORDER"))
            for number, term in enumerate(statement.order_by, 1)
        ]
        calls: list[Call] = []
        width = scope.width
        slots: list[Expr] = [key for key in keys if not isinstance(key, BoundColumn)]
        results = [lift(result, calls, slots, width) for result in results]
        order = [(term, lift(expr, calls, slots, width)) for term, expr in order]
        limit, offset = bind_optional(statement.limit, None), bind_optional(statement.offset, None)
        source: list[Record] = [()]
        if tables:
            key = None if statement.joins else rowid_key(where, tables[0])
            lookup = plan(where, tables[0], 0) if key is None and not statement.joins else None
            found = lookup.rows(tables[0], ()) if lookup else tables[0].scan(key)
            source = [(rowid, *values) for rowid, values in found]
        for join, on, inner in zip(statement.joins, ons, scope.sources[1:], strict=True):
            source = join_rows(source, inner.table, inner.offset, on, join.left)
        accepts = predicate(where)
        rows: list[Record] = [row for row in source if accepts(row)]
        if calls or keys: rows = aggregate_rows(group_rows(rows, keys), slots, calls, width)
        for term, expr in reversed(order): sort_rows(rows, term, expr)
        runs = [compile_expr(result) for result in results]
        return [tuple(run(row) for run in runs) for row in limit_rows(rows, limit, offset)]
