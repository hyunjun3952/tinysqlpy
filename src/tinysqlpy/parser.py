from .keywords import Keyword as K
from .keywords import can_be_identifier, is_join_keyword
from .lexer import MAX_PARAM_NUMBER, Lexer, SQLError
from .nodes import Between, Binary, Collate, Column, ColumnDef, CreateTable, ForeignKey, In, Like, Literal, Param, Row, Unary
from .tokens import Token
from .tokens import TokenKind as T

AND_LEVEL, NOT_LEVEL, PREDICATE_LEVEL, UNARY_LEVEL = 2, 3, 4, 11
CONSTANTS = {T.INTEGER, T.REAL, T.STR, T.BLOB, K.NULL, K.CURRENT_DATE, K.CURRENT_TIME, K.CURRENT_TIMESTAMP}
PREDICATES = {K.NOT, K.IS, K.IN, K.LIKE, K.GLOB, K.REGEXP, K.MATCH, K.BETWEEN, K.ISNULL, K.NOTNULL}
LEVELS = {
    K.OR: 1, K.AND: AND_LEVEL, T.EQ: PREDICATE_LEVEL, T.NE: PREDICATE_LEVEL, **dict.fromkeys(PREDICATES, PREDICATE_LEVEL),
    T.LT: 5, T.LTE: 5, T.GT: 5, T.GTE: 5, T.AMP: 6, T.PIPE: 6, T.SHL: 6, T.SHR: 6,
    T.PLUS: 7, T.MINUS: 7, T.STAR: 8, T.SLASH: 8, T.PERCENT: 8,
    T.CONCAT: 9, T.ARROW: 9, T.ARROW2: 9, K.COLLATE: 10,
}


class Parser:
    def __init__(self, text: str):
        self.src = text; self.tokens = Lexer(text).tokenize(); self.pos = 0
        self.max_param = 0; self.param_names = {}; self.semantic_error = None

    def peek(self) -> Token: return self.tokens[self.pos]

    def advance(self) -> Token:
        if (token := self.peek()).kind is not T.EOF: self.pos += 1
        return token

    @staticmethod
    def key(token: Token): return token.value if token.kind is T.KEYWORD else token.kind

    def accept(self, key) -> Token | None: return self.advance() if self.key(self.peek()) is key else None

    def expect(self, key):
        if not self.accept(key): raise self.error()

    def error(self, token: Token | None = None) -> SQLError:
        if (token := token or self.peek()).kind is T.EOF: return SQLError("incomplete input")
        return SQLError(f'near "{token.text(self.src)}": syntax error')

    def expr(self, min_level: int = 1):
        left = self.prefix()
        while (level := LEVELS.get(key := self.key(self.peek()), 0)) >= min_level:
            if key is K.COLLATE: self.advance(); left = Collate(left, self.name())
            elif key in PREDICATES: left = self.predicate(left)
            else: self.advance(); left = Binary(key, left, self.expr(level + 1))
        return left

    def prefix(self):
        if self.accept(K.NOT): return Unary(K.NOT, self.expr(NOT_LEVEL))
        if self.accept(T.MINUS): return self.negation()
        for op in (T.PLUS, T.TILDE):
            if self.accept(op): return Unary(op, self.expr(UNARY_LEVEL))
        return self.primary()

    def negation(self):
        if (token := self.peek()).kind is not T.REAL or token.text(self.src).lstrip("0") != str(1 << 63):
            return Unary(T.MINUS, self.expr(UNARY_LEVEL))
        self.advance(); return Literal(-(1 << 63))

    def predicate(self, left):
        token = self.advance()
        if negated := token.value is K.NOT: token = self.advance()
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

    def expr_list(self) -> tuple:
        self.expect(T.LPAREN)
        if self.accept(T.RPAREN): return ()
        items = [self.expr()]
        while self.accept(T.COMMA): items.append(self.expr())
        self.expect(T.RPAREN)
        return tuple(items)

    def primary(self):
        match (token := self.peek()).kind:
            case T.INTEGER | T.REAL | T.STR | T.BLOB: self.advance(); return Literal(token.value)
            case T.PARAM: self.advance(); return self.param(token.value)
            case T.LPAREN: self.advance(); return self.group()
        match token.value:
            case K.NULL: self.advance(); return Literal(None)
            case K.CURRENT_DATE | K.CURRENT_TIME | K.CURRENT_TIMESTAMP: self.advance(); return Literal(token.value)
            case K.CAST | K.RAISE: self.advance(); raise self.error()
        return self.column()

    def group(self):
        items = [self.expr()]
        while self.accept(T.COMMA): items.append(self.expr())
        self.expect(T.RPAREN)
        if len(items) == 1: return items[0]
        return Row(tuple(items))

    def wrapped(self):
        self.expect(T.LPAREN); node = self.expr(); self.expect(T.RPAREN)
        return node

    def name(self) -> str:
        match (token := self.peek()).kind:
            case T.IDENT: text = token.text(self.src)
            case T.QUOTED_IDENT: text = token.value[0]
            case T.STR: text = token.value
            case T.KEYWORD if can_be_identifier(token.value): text = token.text(self.src)
            case _: raise self.error()
        self.advance()
        return text

    def column(self) -> Column:
        first = self.peek(); parts = [self.name()]
        while len(parts) < 3 and self.accept(T.DOT): parts.append(self.name())
        quote = first.value[1] if first.kind is T.QUOTED_IDENT and len(parts) == 1 else None
        return Column(tuple(parts), quote)

    def param(self, value: tuple) -> Param:
        kind, detail = value
        if kind == "numbered": self.max_param = max(self.max_param, detail); return Param(detail)
        if number := self.param_names.get(detail): return Param(number, detail)
        if self.max_param >= MAX_PARAM_NUMBER: raise SQLError("too many SQL variables")
        self.max_param += 1
        if kind == "named": self.param_names[detail] = self.max_param
        return Param(self.max_param, detail)

    def create_table(self) -> CreateTable:
        self.expect(K.CREATE); self.expect(K.TABLE)
        if if_not_exists := self.accept(K.IF) is not None: self.expect(K.NOT); self.expect(K.EXISTS)
        name = self.name(); self.expect(T.LPAREN)
        columns = [self.column_def()]
        while self.accept(T.COMMA): columns.append(self.column_def())
        self.expect(T.RPAREN)
        return CreateTable(name, tuple(columns), if_not_exists)

    def column_def(self) -> ColumnDef:
        column = ColumnDef(self.name(), self.type_name())
        while True:
            match self.key(self.peek()):
                case K.NOT:
                    self.advance()
                    if self.key(self.peek()) is K.DEFERRABLE: self.defer_clause(column, negated=True)
                    else: self.expect(K.NULL); column.not_null = True
                case K.NULL: self.advance()
                case K.PRIMARY: self.advance(); self.expect(K.KEY); column.primary_key = True
                case K.UNIQUE: self.advance(); column.unique = True
                case K.DEFAULT: self.advance(); column.default = self.default_value()
                case K.CONSTRAINT: self.advance(); self.name()
                case K.CHECK: self.advance(); column.checks += (self.wrapped(),)
                case K.COLLATE: self.advance(); column.collation = self.collation_name()
                case K.REFERENCES: self.advance(); column.references += (self.foreign_key(),)
                case K.DEFERRABLE: self.defer_clause(column, negated=False)
                case K.GENERATED: self.advance(); self.expect(K.ALWAYS); self.expect(K.AS); self.generated(column)
                case K.AS: self.advance(); self.generated(column)
                case _: return column

    def collation_name(self) -> str:
        if not (self.is_word() or self.peek().kind is T.STR): raise self.error()
        return self.name()

    def generated(self, column: ColumnDef):
        column.generated = self.wrapped()
        if not self.is_word(): return
        if (storage := self.name().lower()) not in ("stored", "virtual"):
            self.semantic_error = SQLError(f'error in generated column "{column.name}"')
        column.stored = storage == "stored"

    def foreign_key(self) -> ForeignKey:
        key = ForeignKey(self.name())
        if self.accept(T.LPAREN):
            columns = [self.name()]
            while self.accept(T.COMMA): columns.append(self.name())
            self.expect(T.RPAREN); key.columns = tuple(columns)
        while True:
            if self.accept(K.MATCH): self.name(); continue
            if not self.accept(K.ON): return key
            if self.accept(K.DELETE): key.on_delete = self.foreign_action()
            elif self.accept(K.UPDATE): key.on_update = self.foreign_action()
            else: self.expect(K.INSERT); self.foreign_action()

    def foreign_action(self) -> str:
        if self.accept(K.SET):
            if self.accept(K.NULL): return "SET NULL"
            self.expect(K.DEFAULT); return "SET DEFAULT"
        if self.accept(K.CASCADE): return "CASCADE"
        if self.accept(K.RESTRICT): return "RESTRICT"
        self.expect(K.NO); self.expect(K.ACTION)
        return "NO ACTION"

    def defer_clause(self, column: ColumnDef, negated: bool):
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
        return can_be_identifier(token.value) and not is_join_keyword(token.value)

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

    def signed_number(self):
        if not self.accept(T.PLUS): self.accept(T.MINUS)
        if not (self.accept(T.INTEGER) or self.accept(T.REAL)): raise self.error()

    def default_value(self):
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


def parse_stmt(text: str) -> CreateTable:
    parser = Parser(text)
    try: node = parser.create_table()
    except RecursionError: raise SQLError("parser stack overflow") from None
    parser.accept(T.SEMICOLON); parser.expect(T.EOF)
    if parser.semantic_error: raise parser.semantic_error
    return node


def parse_expr(text: str):
    parser = Parser(text)
    try: node = parser.expr()
    except RecursionError: raise SQLError("parser stack overflow") from None
    parser.expect(T.EOF)
    return node
