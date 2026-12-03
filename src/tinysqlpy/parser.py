from collections.abc import Callable
from typing import cast

from .errors import SQLError
from .keywords import JOIN_KEYWORDS, RESERVED_KEYWORDS
from .keywords import Keyword as K
from .lexer import MAX_PARAM_NUMBER, Lexer
from .nodes import (
    Begin,
    Between,
    Binary,
    Call,
    Case,
    Cast,
    Check,
    Collate,
    Column,
    ColumnDef,
    Commit,
    CreateIndex,
    CreateTable,
    Delete,
    DropIndex,
    DropTable,
    Expr,
    ForeignKey,
    In,
    IndexColumn,
    Insert,
    Join,
    Like,
    Literal,
    OrderTerm,
    Param,
    ResultColumn,
    Rollback,
    Row,
    Select,
    Star,
    Stmt,
    TableForeignKey,
    TableRef,
    Unary,
    Update,
)
from .tokens import ParamValue, Token
from .tokens import TokenKind as T

AND_LEVEL, NOT_LEVEL, PREDICATE_LEVEL, UNARY_LEVEL = 2, 3, 4, 11
MAX_NESTING = 100
CONSTANTS = {T.INTEGER, T.REAL, T.STR, T.BLOB, K.NULL, K.CURRENT_DATE, K.CURRENT_TIME, K.CURRENT_TIMESTAMP}
PLAIN_LITERALS = {T.INTEGER, T.REAL, T.STR, T.BLOB}
LIST_ENDS = {T.COMMA, T.RPAREN}
TABLE_CONSTRAINTS = {K.CONSTRAINT, K.PRIMARY, K.UNIQUE, K.CHECK, K.FOREIGN}
PREDICATES = {K.NOT, K.IS, K.IN, K.LIKE, K.GLOB, K.REGEXP, K.MATCH, K.BETWEEN, K.ISNULL, K.NOTNULL}
LEVELS: dict[K | T, int] = {
    K.OR: 1, K.AND: AND_LEVEL, T.EQ: PREDICATE_LEVEL, T.NE: PREDICATE_LEVEL, **dict.fromkeys(PREDICATES, PREDICATE_LEVEL),
    T.LT: 5, T.LTE: 5, T.GT: 5, T.GTE: 5, T.AMP: 6, T.PIPE: 6, T.SHL: 6, T.SHR: 6,
    T.PLUS: 7, T.MINUS: 7, T.STAR: 8, T.SLASH: 8, T.PERCENT: 8,
    T.CONCAT: 9, T.ARROW: 9, T.ARROW2: 9, K.COLLATE: 10,
}


class Parser:
    def __init__(self, text: str) -> None:
        self.src = text; self.tokens = Lexer(text).tokenize(); self.pos = 0
        self.max_param = 0; self.param_names: dict[str, int] = {}; self.semantic_error: SQLError | None = None
        self.nesting = 0

    def peek(self) -> Token: return self.tokens[self.pos]

    def advance(self) -> Token:
        if (token := self.peek()).kind is not T.EOF: self.pos += 1
        return token

    @staticmethod
    def key(token: Token) -> K | T: return cast(K, token.value) if token.kind is T.KEYWORD else token.kind

    def accept(self, key: K | T) -> Token | None: return self.advance() if self.key(self.peek()) is key else None

    def expect(self, key: K | T) -> None:
        if not self.accept(key): raise self.error()

    def error(self, token: Token | None = None) -> SQLError:
        if (token := token or self.peek()).kind is T.EOF: return SQLError("incomplete input")
        return SQLError(f'near "{token.text(self.src)}": syntax error')

    def expr(self, min_level: int = 1) -> Expr:
        if self.nesting >= MAX_NESTING: raise SQLError("parser stack overflow")
        if (token := self.tokens[self.pos]).kind in PLAIN_LITERALS and self.tokens[self.pos + 1].kind in LIST_ENDS:
            self.pos += 1; return Literal(token.value)
        self.nesting += 1
        left = self.prefix()
        while (level := LEVELS.get(key := self.key(self.peek()), 0)) >= min_level:
            if key is K.COLLATE: self.advance(); left = Collate(left, self.name()); continue
            if key in PREDICATES: left = self.predicate(left); continue
            self.advance(); left = Binary(key, left, self.expr(level + 1))
        self.nesting -= 1
        return left

    def prefix(self) -> Expr:
        if self.accept(K.NOT): return Unary(K.NOT, self.expr(NOT_LEVEL))
        if self.accept(T.MINUS): return self.negation()
        for op in (T.PLUS, T.TILDE):
            if self.accept(op): return Unary(op, self.expr(UNARY_LEVEL))
        return self.primary()

    def negation(self) -> Expr:
        if (token := self.peek()).kind is not T.REAL or token.text(self.src).lstrip("0") != str(1 << 63):
            return Unary(T.MINUS, self.expr(UNARY_LEVEL))
        self.advance(); return Literal(-(1 << 63))

    def predicate(self, left: Expr) -> Expr:
        token = self.advance()
        if negated := token.value is K.NOT: token = self.advance()
        node: Expr
        match token.value:
            case K.ISNULL if not negated: node = Binary(K.IS, left, Literal(None))
            case K.NOTNULL if not negated: node = Binary(K.IS, left, Literal(None)); negated = True
            case K.NULL if negated: node = Binary(K.IS, left, Literal(None))
            case K.IS if not negated:
                negated = self.accept(K.NOT) is not None
                if self.accept(K.DISTINCT): self.expect(K.FROM); negated = not negated
                node = Binary(K.IS, left, self.expr(PREDICATE_LEVEL + 1))
            case K.BETWEEN:
                low = self.expr(NOT_LEVEL)
                while self.accept(K.OR): low = Binary(K.OR, low, self.expr(AND_LEVEL))
                self.expect(K.AND)
                node = Between(left, low, self.expr(PREDICATE_LEVEL + 1))
            case K.IN: node = In(left, self.expr_list())
            case K.LIKE | K.GLOB | K.REGEXP | K.MATCH:
                pattern = self.expr(PREDICATE_LEVEL + 1)
                escape = self.expr(PREDICATE_LEVEL + 1) if self.accept(K.ESCAPE) else None
                node = Like(token.value, left, pattern, escape)
            case _: raise self.error(token)
        return Unary(K.NOT, node) if negated else node

    def expr_list(self) -> tuple[Expr, ...]:
        self.expect(T.LPAREN)
        if self.accept(T.RPAREN): return ()
        items = [self.expr()]
        while self.accept(T.COMMA): items.append(self.expr())
        self.expect(T.RPAREN)
        return tuple(items)

    def primary(self) -> Expr:
        match (token := self.peek()).kind:
            case T.INTEGER | T.REAL | T.STR | T.BLOB: self.advance(); return Literal(token.value)
            case T.PARAM: self.advance(); return self.param(token.value)
            case T.LPAREN: self.advance(); return self.group()
            case _: pass
        match token.value:
            case K.NULL: self.advance(); return Literal(None)
            case K.CURRENT_DATE | K.CURRENT_TIME | K.CURRENT_TIMESTAMP: self.advance(); return Literal(token.value)
            case K.CAST: self.advance(); return self.cast()
            case K.CASE: self.advance(); return self.case()
            case K.RAISE: self.advance(); raise self.error()
        node = self.column()
        if len(node.parts) == 1 and self.peek().kind is T.LPAREN: return self.call(node.parts[0])
        return node

    def call(self, name: str) -> Call:
        self.expect(T.LPAREN)
        if self.accept(T.STAR): self.expect(T.RPAREN); return Call(name, star=True)
        if self.accept(T.RPAREN): return Call(name)
        args = self.comma_list(self.expr); self.expect(T.RPAREN)
        return Call(name, args)

    def cast(self) -> Cast:
        self.expect(T.LPAREN); operand = self.expr(); self.expect(K.AS)
        if (type_name := self.type_name()) is None: raise self.error()
        self.expect(T.RPAREN)
        return Cast(operand, type_name)

    def case(self) -> Case:
        base = None if self.key(self.peek()) is K.WHEN else self.expr()
        whens: list[tuple[Expr, Expr]] = []
        while self.accept(K.WHEN):
            condition = self.expr(); self.expect(K.THEN); whens.append((condition, self.expr()))
        if not whens: raise self.error()
        other = self.expr() if self.accept(K.ELSE) else None
        self.expect(K.END)
        return Case(base, tuple(whens), other)

    def group(self) -> Expr:
        items = [self.expr()]
        while self.accept(T.COMMA): items.append(self.expr())
        self.expect(T.RPAREN)
        if len(items) == 1: return items[0]
        return Row(tuple(items))

    def wrapped(self) -> Expr:
        self.expect(T.LPAREN); node = self.expr(); self.expect(T.RPAREN)
        return node

    def name(self) -> str:
        match (token := self.peek()).kind:
            case T.IDENT: text = token.text(self.src)
            case T.QUOTED_IDENT: text = token.value[0]
            case T.STR: text = token.value
            case T.KEYWORD if token.value not in RESERVED_KEYWORDS: text = token.text(self.src)
            case _: raise self.error()
        self.advance()
        return text

    def column(self) -> Column:
        first = self.peek(); parts = [self.name()]
        while len(parts) < 3 and self.accept(T.DOT): parts.append(self.name())
        quote = first.value[1] if first.kind is T.QUOTED_IDENT and len(parts) == 1 else None
        return Column(tuple(parts), quote)

    def param(self, value: ParamValue) -> Param:
        kind, detail = value
        if kind == "numbered": self.max_param = max(self.max_param, detail); return Param(detail)
        if number := self.param_names.get(detail): return Param(number, detail)
        if self.max_param >= MAX_PARAM_NUMBER: raise SQLError("too many SQL variables")
        self.max_param += 1
        if kind == "named": self.param_names[detail] = self.max_param
        return Param(self.max_param, detail)

    def statement(self) -> Stmt:
        match self.key(self.peek()):
            case K.CREATE: return self.create_index() if self.following(K.UNIQUE, K.INDEX) else self.create_table()
            case K.DROP: return self.drop_index() if self.following(K.INDEX) else self.drop_table()
            case K.INSERT: return self.insert()
            case K.UPDATE: return self.update()
            case K.DELETE: return self.delete()
            case K.SELECT: return self.select()
            case K.BEGIN: return self.begin()
            case K.COMMIT | K.END: self.advance(); self.transaction_name(); return Commit()
            case K.ROLLBACK: self.advance(); self.transaction_name(); return Rollback()
            case _: raise self.error()

    def begin(self) -> Begin:
        self.expect(K.BEGIN)
        if not (self.accept(K.DEFERRED) or self.accept(K.IMMEDIATE)): self.accept(K.EXCLUSIVE)
        self.transaction_name()
        return Begin()

    def transaction_name(self) -> None:
        if self.accept(K.TRANSACTION) and self.peek().kind not in (T.SEMICOLON, T.EOF): self.name()

    def comma_list[Item](self, item: Callable[[], Item]) -> tuple[Item, ...]:
        items = [item()]
        while self.accept(T.COMMA): items.append(item())
        return tuple(items)

    def parenthesized[Item](self, item: Callable[[], Item]) -> tuple[Item, ...]:
        self.expect(T.LPAREN); items = self.comma_list(item); self.expect(T.RPAREN)
        return items

    def insert(self) -> Insert:
        self.expect(K.INSERT); self.expect(K.INTO)
        table = self.name()
        columns = self.parenthesized(self.name) if self.peek().kind is T.LPAREN else ()
        self.expect(K.VALUES)
        rows = self.comma_list(lambda: self.parenthesized(self.expr))
        if len({len(row) for row in rows}) > 1: self.semantic_error = SQLError("all VALUES must have the same number of terms")
        return Insert(table, columns, rows)

    def select(self) -> Select:
        self.expect(K.SELECT)
        columns = self.comma_list(self.result_column)
        table = self.table_ref() if self.accept(K.FROM) else None
        joins: list[Join] = []
        while table and (join := self.join()): joins.append(join)
        where, group_by, order_by = self.where(), self.group_by(), self.order_by()
        return Select(columns, table, where, order_by, *self.limit(), group_by, tuple(joins))

    def table_ref(self) -> TableRef:
        name = self.name()
        if self.accept(K.AS) or self.is_word(): return TableRef(name, self.name())
        return TableRef(name)

    def join(self) -> Join | None:
        if self.accept(T.COMMA): return Join(self.table_ref())
        start = self.pos
        if left := self.accept(K.LEFT) is not None: self.accept(K.OUTER)
        elif not self.accept(K.INNER): self.accept(K.CROSS)
        if not self.accept(K.JOIN):
            if self.pos != start: raise self.error()
            return None
        table = self.table_ref()
        return Join(table, self.expr() if self.accept(K.ON) else None, left)

    def group_by(self) -> tuple[Expr, ...]:
        if not self.accept(K.GROUP): return ()
        self.expect(K.BY)
        return self.comma_list(self.expr)

    def limit(self) -> tuple[Expr | None, Expr | None]:
        if not self.accept(K.LIMIT): return None, None
        first = self.expr()
        if self.accept(K.OFFSET): return first, self.expr()
        if self.accept(T.COMMA): return self.expr(), first
        return first, None

    def order_by(self) -> tuple[OrderTerm, ...]:
        if not self.accept(K.ORDER): return ()
        self.expect(K.BY)
        return self.comma_list(self.order_term)

    def order_term(self) -> OrderTerm:
        node = self.expr()
        if not (descending := self.accept(K.DESC) is not None): self.accept(K.ASC)
        if not self.accept(K.NULLS): return OrderTerm(node, descending)
        if self.accept(K.FIRST): return OrderTerm(node, descending, True)
        self.expect(K.LAST)
        return OrderTerm(node, descending, False)

    def update(self) -> Update:
        self.expect(K.UPDATE)
        table = self.name(); self.expect(K.SET)
        assignments = self.comma_list(self.assignment)
        return Update(table, assignments, self.where())

    def assignment(self) -> tuple[str, Expr]:
        name = self.name(); self.expect(T.EQ)
        return name, self.expr()

    def delete(self) -> Delete:
        self.expect(K.DELETE); self.expect(K.FROM)
        return Delete(self.name(), self.where())

    def where(self) -> Expr | None: return self.expr() if self.accept(K.WHERE) else None

    def result_column(self) -> ResultColumn | Star:
        if self.accept(T.STAR): return Star()
        if self.is_word() and self.tokens[self.pos + 1].kind is T.DOT and self.tokens[self.pos + 2].kind is T.STAR:
            table = self.name(); self.pos += 2
            return Star(table)
        node = self.expr()
        if self.accept(K.AS) or self.is_word() or self.peek().kind is T.STR: return ResultColumn(node, self.name())
        return ResultColumn(node)

    def create_table(self) -> CreateTable:
        self.expect(K.CREATE); self.expect(K.TABLE)
        if if_not_exists := self.accept(K.IF) is not None: self.expect(K.NOT); self.expect(K.EXISTS)
        name = self.name(); self.expect(T.LPAREN)
        columns = [self.column_def()]
        while self.accept(T.COMMA):
            if self.key(self.peek()) in TABLE_CONSTRAINTS: break
            columns.append(self.column_def())
        table = CreateTable(name, tuple(columns), if_not_exists)
        if self.key(self.peek()) in TABLE_CONSTRAINTS:
            self.table_constraint(table)
            while self.accept(T.COMMA): self.table_constraint(table)
        self.expect(T.RPAREN)
        return table

    def table_constraint(self, table: CreateTable) -> None:
        constraint = self.name() if self.accept(K.CONSTRAINT) else None
        match self.key(self.peek()):
            case K.PRIMARY:
                self.advance(); self.expect(K.KEY); columns = self.parenthesized(self.name)
                if table.primary_key: self.semantic_error = SQLError(f'table "{table.name}" has more than one primary key')
                table.primary_key = columns; table.primary_slot = len(table.uniques)
            case K.UNIQUE: self.advance(); table.uniques += (self.parenthesized(self.name),)
            case K.CHECK: self.advance(); table.checks += (self.check(constraint),)
            case K.FOREIGN:
                self.advance(); self.expect(K.KEY); columns = self.parenthesized(self.name); self.expect(K.REFERENCES)
                table.foreign_keys += (TableForeignKey(columns, self.foreign_key()),)
            case _: raise self.error()

    def following(self, *keys: K) -> bool: return self.key(self.tokens[self.pos + 1]) in keys

    def create_index(self) -> CreateIndex:
        self.expect(K.CREATE); unique = self.accept(K.UNIQUE) is not None; self.expect(K.INDEX)
        if if_not_exists := self.accept(K.IF) is not None: self.expect(K.NOT); self.expect(K.EXISTS)
        name = self.name(); self.expect(K.ON); table = self.name()
        return CreateIndex(name, table, self.parenthesized(self.index_column), unique, if_not_exists)

    def index_column(self) -> IndexColumn:
        name = self.name()
        collation = self.name() if self.accept(K.COLLATE) else None
        if not (descending := self.accept(K.DESC) is not None): self.accept(K.ASC)
        return IndexColumn(name, collation, descending)

    def drop_index(self) -> DropIndex:
        self.expect(K.DROP); self.expect(K.INDEX)
        if if_exists := self.accept(K.IF) is not None: self.expect(K.EXISTS)
        return DropIndex(self.name(), if_exists)

    def drop_table(self) -> DropTable:
        self.expect(K.DROP); self.expect(K.TABLE)
        if if_exists := self.accept(K.IF) is not None: self.expect(K.EXISTS)
        return DropTable(self.name(), if_exists)

    def column_def(self) -> ColumnDef:
        column = ColumnDef(self.name(), self.type_name())
        constraint = None
        while True:
            match self.key(self.peek()):
                case K.NOT:
                    self.advance()
                    if self.key(self.peek()) is K.DEFERRABLE: self.defer_clause(column, negated=True); continue
                    self.expect(K.NULL); column.not_null = True
                case K.NULL: self.advance()
                case K.PRIMARY: self.advance(); self.expect(K.KEY); column.primary_key = True
                case K.UNIQUE: self.advance(); column.unique = True
                case K.DEFAULT: self.advance(); column.default = self.default_value()
                case K.CONSTRAINT: self.advance(); constraint = self.name()
                case K.CHECK: self.advance(); column.checks += (self.check(constraint),)
                case K.COLLATE:
                    self.advance()
                    if not (self.is_word() or self.peek().kind is T.STR): raise self.error()
                    column.collation = self.name()
                case K.REFERENCES: self.advance(); column.references += (self.foreign_key(),)
                case K.DEFERRABLE: self.defer_clause(column, negated=False)
                case K.GENERATED: self.advance(); self.expect(K.ALWAYS); self.expect(K.AS); self.generated(column)
                case K.AS: self.advance(); self.generated(column)
                case _: return column

    def check(self, name: str | None) -> Check:
        start = self.pos + 1; expr = self.wrapped()
        return Check(expr, name or self.src[self.tokens[start].start:self.tokens[self.pos - 2].end])

    def generated(self, column: ColumnDef) -> None:
        column.generated = self.wrapped()
        if not self.is_word(): return
        if (storage := self.name().lower()) not in ("stored", "virtual"):
            self.semantic_error = SQLError(f'error in generated column "{column.name}"')
        column.stored = storage == "stored"

    def foreign_key(self) -> ForeignKey:
        key = ForeignKey(self.name())
        if self.peek().kind is T.LPAREN: key.columns = self.parenthesized(self.name)
        while True:
            if self.accept(K.MATCH): self.name(); continue
            if not self.accept(K.ON): return key
            if self.accept(K.DELETE): key.on_delete = self.foreign_action(); continue
            if self.accept(K.UPDATE): key.on_update = self.foreign_action(); continue
            self.expect(K.INSERT); self.foreign_action()

    def foreign_action(self) -> str:
        if self.accept(K.SET):
            if self.accept(K.NULL): return "SET NULL"
            self.expect(K.DEFAULT); return "SET DEFAULT"
        if self.accept(K.CASCADE): return "CASCADE"
        if self.accept(K.RESTRICT): return "RESTRICT"
        self.expect(K.NO); self.expect(K.ACTION)
        return "NO ACTION"

    def defer_clause(self, column: ColumnDef, negated: bool) -> None:
        self.expect(K.DEFERRABLE)
        deferred = False
        if self.accept(K.INITIALLY):
            if self.accept(K.DEFERRED): deferred = True
            else: self.expect(K.IMMEDIATE)
        if not column.references: return
        column.references[-1].deferred = deferred and not negated

    def is_word(self) -> bool:
        if (token := self.peek()).kind in (T.IDENT, T.QUOTED_IDENT): return True
        if token.kind is not T.KEYWORD or token.value is K.INDEXED: return False
        return token.value not in RESERVED_KEYWORDS and token.value not in JOIN_KEYWORDS

    def type_name(self) -> str | None:
        start = self.pos
        while self.is_word() or self.peek().kind is T.STR: self.advance()
        if (end := self.pos) == start: return None
        if self.accept(T.LPAREN):
            self.signed_number()
            if self.accept(T.COMMA): self.signed_number()
            self.expect(T.RPAREN); end = self.pos
        elif [self.key(token) for token in self.tokens[start:end][-2:]] == [K.GENERATED, K.ALWAYS]: end -= 2
        if end == start: return None
        return self.src[self.tokens[start].start:self.tokens[end - 1].end]

    def signed_number(self) -> None:
        if not self.accept(T.PLUS): self.accept(T.MINUS)
        if not (self.accept(T.INTEGER) or self.accept(T.REAL)): raise self.error()

    def default_value(self) -> Expr:
        if self.peek().kind is T.LPAREN: return self.wrapped()
        if sign := self.accept(T.PLUS) or self.accept(T.MINUS):
            if self.key(self.peek()) not in CONSTANTS: raise self.error()
            return self.negation() if sign.kind is T.MINUS else Unary(T.PLUS, self.primary())
        if self.key(self.peek()) in CONSTANTS: return self.primary()
        if not (self.is_word() or self.key(self.peek()) is K.INDEXED): raise self.error()
        word = self.peek().text(self.src).lower()
        text = self.name()
        if word in ("true", "false"): return Literal(int(word == "true"))
        return Literal(text)


def parse_stmt(text: str) -> Stmt:
    parser = Parser(text)
    node = parser.statement()
    parser.accept(T.SEMICOLON); parser.expect(T.EOF)
    if parser.semantic_error: raise parser.semantic_error
    return node


def parse_expr(text: str) -> Expr:
    parser = Parser(text)
    node = parser.expr()
    parser.expect(T.EOF)
    return node
