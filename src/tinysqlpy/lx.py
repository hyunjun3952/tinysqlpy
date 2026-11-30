import re

from .kw import lookup
from .tk import QuoteKind, Token, TokenKind

NUMBER_PATTERN = re.compile(r"0[xX][0-9a-fA-F]+|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
HEX_DIGITS_PATTERN = re.compile(r"[0-9a-fA-F]*")
OPERATORS = {
    "->>": TokenKind.ARROW2,
    "->": TokenKind.ARROW, "||": TokenKind.CONCAT, "<<": TokenKind.SHL, ">>": TokenKind.SHR,
    "==": TokenKind.EQ, "!=": TokenKind.NE, "<>": TokenKind.NE, "<=": TokenKind.LTE, ">=": TokenKind.GTE,
    "+": TokenKind.PLUS, "-": TokenKind.MINUS, "*": TokenKind.STAR, "/": TokenKind.SLASH, "%": TokenKind.PERCENT,
    "&": TokenKind.AMP, "|": TokenKind.PIPE, "~": TokenKind.TILDE,
    "=": TokenKind.EQ, "<": TokenKind.LT, ">": TokenKind.GT,
    "(": TokenKind.LPAREN, ")": TokenKind.RPAREN, ",": TokenKind.COMMA, ".": TokenKind.DOT, ";": TokenKind.SEMICOLON,
}
MAX_PARAM_NUMBER = 32766


class SQLError(ValueError): pass

class Lexer:
    def __init__(self, text: str):
        self.src = text
        self.pos = 0

    def peek(self):
        return self.peek_at(0)

    def peek_at(self, offset: int):
        idx = self.pos + offset
        if idx >= len(self.src): return None
        return self.src[idx]

    def take_char(self):
        c = self.peek()
        if c is not None: self.pos += 1
        return c

    @staticmethod
    def is_ident_char(c: str | None) -> bool: return c is not None and (c in "_$" or not c.isascii() or c.isalnum())

    def skip_trivia(self):
        while True:
            match self.peek():
                case None: return
                case " " | "\t" | "\n" | "\f" | "\r" | "\ufeff": self.pos += 1
                case "-" if self.peek_at(1) == "-":
                    self.pos += 2
                    while self.peek() not in (None, "\n"): self.pos += 1
                case "/" if self.peek_at(1) == "*":
                    self.pos += 2
                    while self.peek() is not None and (self.peek(), self.peek_at(1)) != ("*", "/"): self.pos += 1
                    if self.peek() is not None: self.pos += 2
                case _: return

    def ident_or_keyword(self):
        start = self.pos
        while self.is_ident_char(self.peek()): self.pos += 1
        text = self.src[start:self.pos]
        keyword = lookup(text)
        if keyword is not None: return TokenKind.KEYWORD, keyword
        return TokenKind.IDENT, None

    def unrecognized(self, start: int) -> SQLError: return SQLError(f'unrecognized token: "{self.src[start:self.pos]}"')

    def string_literal(self):
        start = self.pos; self.pos += 1; value = []
        while self.peek() is not None:
            c = self.take_char()
            if c != "'": value.append(c); continue
            if self.peek() != "'": return "".join(value)
            value.append(c); self.pos += 1
        raise self.unrecognized(start)

    def quoted_ident(self, delimiter):
        start = self.pos; self.pos += 1; value = []
        while self.peek() is not None:
            c = self.take_char()
            if c != delimiter: value.append(c); continue
            if delimiter == "]" or self.peek() != delimiter: return "".join(value)
            value.append(c); self.pos += 1
        raise self.unrecognized(start)

    @staticmethod
    def hex_number(raw: str) -> int:
        value = int(raw, 16)
        if value >= 1 << 64: raise SQLError(f"hex literal too big: {raw}")
        if value >= 1 << 63: return value - (1 << 64)
        return value

    def number(self):
        match = NUMBER_PATTERN.match(self.src, self.pos)
        if not match: raise SQLError("malformed number")
        raw = match.group()
        start = self.pos; self.pos += len(raw)
        if self.is_ident_char(self.peek()):
            while self.is_ident_char(self.peek()): self.pos += 1
            raise self.unrecognized(start)
        if raw.lower().startswith("0x"): return self.hex_number(raw)
        if any(c in raw for c in ".eE"): return float(raw)
        digits = raw.lstrip("0") or "0"
        # i64 range check
        if len(digits) > 19 or int(digits) > (1 << 63) - 1: return float(raw)
        return int(digits)

    def blob_literal(self):
        start = self.pos; self.pos += 2
        raw = HEX_DIGITS_PATTERN.match(self.src, self.pos).group()
        self.pos += len(raw)
        if self.peek() != "'" or len(raw) % 2 != 0:
            while self.peek() not in (None, "'"): self.pos += 1
            self.take_char()
            raise self.unrecognized(start)
        self.pos += 1
        return bytes.fromhex(raw)

    def question_param(self):
        self.pos += 1; start = self.pos
        while "0" <= (self.peek() or "") <= "9": self.pos += 1
        if start == self.pos: return ("anonymous", None)
        digits = self.src[start:self.pos].lstrip("0")
        number = int(digits) if 0 < len(digits) <= len(str(MAX_PARAM_NUMBER)) else 0
        if not 1 <= number <= MAX_PARAM_NUMBER: raise SQLError(f"variable number must be between ?1 and ?{MAX_PARAM_NUMBER}")
        return ("numbered", number)

    def bind_param(self, sigil):
        if sigil == "?": return self.question_param()
        start = self.pos; self.pos += 1
        while self.is_ident_char(self.peek()): self.pos += 1
        if self.pos == start + 1: raise self.unrecognized(start)
        return ("named", self.src[start:self.pos])

    def operator(self):
        for length in (3, 2, 1):
            text = self.src[self.pos:self.pos + length]
            if text in OPERATORS:
                self.pos += len(text)
                return OPERATORS[text]
        start = self.pos; self.pos += 1
        raise self.unrecognized(start)

    def next_kind(self, c):
        next_c = self.peek_at(1) or ""
        match c:
            case "'": return TokenKind.STR, self.string_literal()
            case "x" | "X" if next_c == "'": return TokenKind.BLOB, self.blob_literal()
            case '"': return TokenKind.QUOTED_IDENT, (self.quoted_ident('"'), QuoteKind.DOUBLE)
            case "`": return TokenKind.QUOTED_IDENT, (self.quoted_ident("`"), QuoteKind.BACKTICK)
            case "[": return TokenKind.QUOTED_IDENT, (self.quoted_ident("]"), QuoteKind.BRACKET)
            case "?" | ":" | "@" | "$": return TokenKind.PARAM, self.bind_param(c)
            case _ if c in "0123456789" or (c == "." and "0" <= next_c <= "9"):
                value = self.number()
                return (TokenKind.REAL if isinstance(value, float) else TokenKind.INTEGER), value
            case _ if self.is_ident_char(c): return self.ident_or_keyword()
            case _: return self.operator(), None

    def tokenize(self):
        tokens = []
        while True:
            self.skip_trivia()
            start = self.pos; c = self.peek()
            if c is None: tokens.append(Token(TokenKind.EOF, start, start)); return tokens
            kind, value = self.next_kind(c)
            tokens.append(Token(kind, start, self.pos, value))
