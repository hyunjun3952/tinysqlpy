from dataclasses import dataclass

from .keywords import Keyword as K
from .tokens import QuoteKind
from .tokens import TokenKind as T

type Expr = Literal | Param | Column | Unary | Binary | Collate | Between | In | Like | Row

@dataclass
class Literal:
    value: int | float | str | bytes | K | None

@dataclass
class Param:
    number: int
    name: str | None = None

@dataclass
class Column:
    parts: tuple[str, ...]
    quote: QuoteKind | None = None

@dataclass
class Unary:
    op: K | T
    operand: Expr

@dataclass
class Binary:
    op: K | T
    left: Expr
    right: Expr

@dataclass
class Collate:
    operand: Expr
    collation: str

@dataclass
class Between:
    operand: Expr
    low: Expr
    high: Expr

@dataclass
class In:
    operand: Expr
    items: tuple[Expr, ...]

@dataclass
class Like:
    op: K
    operand: Expr
    pattern: Expr
    escape: Expr | None = None

@dataclass
class Row:
    items: tuple[Expr, ...]

@dataclass
class ForeignKey:
    table: str
    columns: tuple[str, ...] = ()
    on_delete: str | None = None
    on_update: str | None = None
    deferred: bool = False

@dataclass
class ColumnDef:
    name: str
    type_name: str | None = None
    not_null: bool = False
    primary_key: bool = False
    unique: bool = False
    default: Expr | None = None
    checks: tuple[Expr, ...] = ()
    collation: str | None = None
    references: tuple[ForeignKey, ...] = ()
    generated: Expr | None = None
    stored: bool = False

@dataclass
class CreateTable:
    name: str
    columns: tuple[ColumnDef, ...]
    if_not_exists: bool = False
