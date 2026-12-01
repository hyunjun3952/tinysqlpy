from .binder import bind, is_constant
from .evaluator import Record, apply_affinity, evaluate, truth
from .lexer import SQLError
from .nodes import ColumnDef, CreateTable, Expr, Insert, Literal, ResultColumn, Select, Star
from .parser import parse_stmt
from .table import ROWID_NAMES, Table, fold

type Rows = list[Record]


def check_column(column: ColumnDef) -> None:
    unsupported = {
        "PRIMARY KEY": column.primary_key, "UNIQUE": column.unique, "CHECK": column.checks,
        "COLLATE": column.collation is not None, "generated column": column.generated is not None,
    }
    for label, used in unsupported.items():
        if used: raise SQLError(f"unsupported constraint: {label}")
    if column.default is None: return
    if not is_constant(column.default): raise SQLError(f"default value of column [{column.name}] is not constant")
    evaluate(bind(column.default, None))


def target(table: Table, table_name: str, name: str) -> int:
    if (position := table.position(name)) is not None: return position
    if fold(name) in ROWID_NAMES: raise SQLError("unsupported insert into rowid")
    raise SQLError(f"table {table_name} has no column named {name}")


def build_row(table: Table, given: dict[int, Expr]) -> Record:
    values = []
    for position, column in enumerate(table.columns):
        expr = given[position] if position in given else bind(column.default or Literal(None), None)
        if (value := apply_affinity(evaluate(expr), table.affinities[position])) is None and column.not_null:
            raise SQLError(f"NOT NULL constraint failed: {table.name}.{column.name}")
        values.append(value)
    return tuple(values)


class Database:
    def __init__(self) -> None:
        self.tables: dict[str, Table] = {}

    def execute(self, sql: str) -> Rows | None:
        statement = parse_stmt(sql)
        try:
            match statement:
                case CreateTable(): self.create_table(statement); return None
                case Insert(): self.insert(statement); return None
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
        self.tables[key] = Table(statement.name, statement.columns)

    def insert(self, statement: Insert) -> None:
        table = self.table(statement.table)
        positions = [target(table, statement.table, name) for name in statement.columns] or list(range(len(table.columns)))
        bound_rows = [[bind(expr, None) for expr in row] for row in statement.rows]
        if (count := len(bound_rows[0])) != len(positions):
            if statement.columns: raise SQLError(f"{count} values for {len(positions)} columns")
            raise SQLError(f"table {statement.table} has {len(positions)} columns but {count} values were supplied")
        rows = []
        for exprs in bound_rows:
            given: dict[int, Expr] = {}
            for position, expr in zip(positions, exprs, strict=True): given.setdefault(position, expr)
            rows.append(build_row(table, given))
        table.insert(rows)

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
        where = None if statement.where is None else bind(statement.where, table, aliases)
        source = [()] if table is None else ((rowid, *values) for rowid, values in table.scan())
        return [
            tuple(evaluate(result, row) for result in results)
            for row in source if where is None or truth(evaluate(where, row))
        ]
