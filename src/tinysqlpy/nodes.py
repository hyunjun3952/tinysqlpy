from dataclasses import dataclass, field
from enum import Enum, auto

from .keywords import Keyword as K
from .tokens import QuoteKind
from .tokens import TokenKind as T


class Affinity(Enum):
    __hash__ = object.__hash__
    TEXT = auto()
    NUMERIC = auto()
    INTEGER = auto()
    REAL = auto()
    BLOB = auto()

type Expr = Literal | Param | Column | BoundColumn | Unary | Binary | Collate | Between | In | Like | Row | Call | Cast | Case

def explicit_name(node: Expr) -> str | None:
    if isinstance(node, Collate): return node.collation
    if isinstance(node, Unary | Binary): return node.explicit
    return None

@dataclass
class Literal:  # constant value
    value: int | float | str | bytes | K | None

@dataclass
class Param:  # bind parameter such as ? or :name
    number: int
    name: str | None = None

@dataclass
class Column:  # column name not yet resolved
    parts: tuple[str, ...]
    quote: QuoteKind | None = None

@dataclass
class BoundColumn:  # column resolved to a row position
    index: int
    affinity: Affinity
    collation: str = "binary"

@dataclass
class Unary:  # operator with one operand
    op: K | T
    operand: Expr
    explicit: str | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None: self.explicit = explicit_name(self.operand)

@dataclass
class Binary:  # operator with two operands
    op: K | T
    left: Expr
    right: Expr
    explicit: str | None = field(init=False, repr=False, compare=False)
    rules: tuple[Affinity, str] | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None: self.explicit = explicit_name(self.left) or explicit_name(self.right)

@dataclass
class Collate:  # expression with a collate clause
    operand: Expr
    collation: str

@dataclass
class Between:  # x between low and high
    operand: Expr
    low: Expr
    high: Expr

@dataclass
class In:  # x in (a, b, ...)
    operand: Expr
    items: tuple[Expr, ...]

@dataclass
class Like:  # pattern match such as like or glob
    op: K
    operand: Expr
    pattern: Expr
    escape: Expr | None = None

@dataclass
class Row:  # row value such as (a, b)
    items: tuple[Expr, ...]

@dataclass
class Call:  # function call such as count(*) or sum(a)
    name: str
    args: tuple[Expr, ...] = ()
    star: bool = False

@dataclass
class Cast:  # cast(x as type)
    operand: Expr
    type_name: str

@dataclass
class Case:  # case [base] when a then b ... else c end
    base: Expr | None
    whens: tuple[tuple[Expr, Expr], ...]
    other: Expr | None = None

@dataclass
class ForeignKey:  # references clause
    table: str
    columns: tuple[str, ...] = ()
    on_delete: str | None = None
    on_update: str | None = None
    deferred: bool = False

@dataclass
class Check:
    expr: Expr
    label: str

@dataclass
class ColumnDef:  # column definition in create table
    name: str
    type_name: str | None = None
    not_null: bool = False
    primary_key: bool = False
    unique: bool = False
    default: Expr | None = None
    checks: tuple[Check, ...] = ()
    collation: str | None = None
    references: tuple[ForeignKey, ...] = ()
    generated: Expr | None = None
    stored: bool = False

@dataclass
class TableForeignKey:  # foreign key (a, b) references ...
    columns: tuple[str, ...]
    key: ForeignKey

@dataclass
class CreateTable:  # create table statement
    name: str
    columns: tuple[ColumnDef, ...]
    if_not_exists: bool = False
    primary_key: tuple[str, ...] = ()
    primary_slot: int = 0
    uniques: tuple[tuple[str, ...], ...] = ()
    checks: tuple[Check, ...] = ()
    foreign_keys: tuple[TableForeignKey, ...] = ()

@dataclass
class DropTable:
    name: str
    if_exists: bool = False

@dataclass
class Insert:  # insert ... values statement
    table: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Expr, ...], ...]

@dataclass
class Update:
    table: str
    assignments: tuple[tuple[str, Expr], ...]
    where: Expr | None = None

@dataclass
class Delete:
    table: str
    where: Expr | None = None

@dataclass
class Star:  # * or table.* in the select list
    table: str | None = None

@dataclass
class ResultColumn:  # select list expression with optional alias
    expr: Expr
    alias: str | None = None

@dataclass
class OrderTerm:
    expr: Expr
    descending: bool = False
    nulls_first: bool | None = None

@dataclass
class TableRef:  # table name in from with optional alias
    name: str
    alias: str | None = None

@dataclass
class Join:  # joined table, with on condition and left outer flag
    table: TableRef
    on: Expr | None = None
    left: bool = False

@dataclass
class Select:
    columns: tuple[ResultColumn | Star, ...]
    table: TableRef | None = None
    where: Expr | None = None
    order_by: tuple[OrderTerm, ...] = ()
    limit: Expr | None = None
    offset: Expr | None = None
    group_by: tuple[Expr, ...] = ()
    joins: tuple[Join, ...] = ()

@dataclass
class Begin: pass

@dataclass
class Commit: pass  # commit or end

@dataclass
class Rollback: pass

@dataclass
class IndexColumn:
    name: str
    collation: str | None = None
    descending: bool = False

@dataclass
class CreateIndex:
    name: str
    table: str
    columns: tuple[IndexColumn, ...]
    unique: bool = False
    if_not_exists: bool = False

@dataclass
class DropIndex:
    name: str
    if_exists: bool = False

type Stmt = CreateTable | CreateIndex | DropTable | DropIndex | Insert | Update | Delete | Select | Begin | Commit | Rollback
