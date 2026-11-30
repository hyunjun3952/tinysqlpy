import re

from .kw import lookup
from .tk import QuoteKind, Token, TokenKind

NUMBER_PATTERN = re.compile(r"0[xX][0-9a-fA-F]+|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
OPERATORS = {
    "->>": TokenKind.ARROW2,
    "->": TokenKind.ARROW, "||": TokenKind.CONCAT, "<<": TokenKind.SHL, ">>": TokenKind.SHR,
    "==": TokenKind.EQ, "!=": TokenKind.NE, "<>": TokenKind.NE, "<=": TokenKind.LTE, ">=": TokenKind.GTE,
    "+": TokenKind.PLUS, "-": TokenKind.MINUS, "*": TokenKind.STAR, "/": TokenKind.SLASH, "%": TokenKind.PERCENT,
    "&": TokenKind.AMP, "|": TokenKind.PIPE, "~": TokenKind.TILDE,
    "=": TokenKind.EQ, "<": TokenKind.LT, ">": TokenKind.GT,
    "(": TokenKind.LPAREN, ")": TokenKind.RPAREN, ",": TokenKind.COMMA, ".": TokenKind.DOT, ";": TokenKind.SEMICOLON,
}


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

    def skip_trivia(self):
        while True:
            match self.peek():
                case None: return
                case c if c.isspace(): self.pos += 1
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
        while self.peek() is not None and (self.peek().isalnum() or self.peek() in "_$"):
            self.pos += 1
        text = self.src[start:self.pos]
        keyword = lookup(text)
        if keyword is not None: return TokenKind.KEYWORD, keyword
        return TokenKind.IDENT, None

    def string_literal(self):
        self.pos += 1; value = []
        while self.peek() is not None:
            if self.peek() != "'": value.append(self.take_char())
            elif self.peek_at(1) == "'": value.append("'"); self.pos += 2
            else: self.pos += 1; return "".join(value)
        raise ValueError("unterminated string literal")

    def quoted_ident(self, delimiter):
        self.pos += 1; value = []
        while self.peek() is not None:
            if self.peek() == delimiter:
                if self.peek_at(1) == delimiter: value.append(delimiter); self.pos += 2
                else: self.pos += 1; return "".join(value)
            else: value.append(self.take_char())
        raise ValueError("unterminated quoted identifier")

    def number(self):
        match = NUMBER_PATTERN.match(self.src, self.pos)
        if not match: raise ValueError("malformed number")
        raw = match.group()
        self.pos += len(raw)
        if self.peek() is not None and (self.peek().isalpha() or self.peek() == "_"):
            raise ValueError("unrecognized token: number followed by identifier character")
        if raw.lower().startswith("0x"): return int(raw, 16)
        if any(c in raw for c in ".eE"): return float(raw)
        value = int(raw)
        # i64 range check
        if value > (1 << 63) - 1: return float(raw)
        return value

    def blob_literal(self):
        self.pos += 2; start = self.pos
        while self.peek() is not None and self.peek() != "'":
            if self.peek() not in "0123456789abcdefABCDEF": raise ValueError("malformed blob literal")
            self.pos += 1
        if self.peek() is None: raise ValueError("unterminated blob literal")
        raw = self.src[start:self.pos]
        self.pos += 1
        if len(raw) % 2 != 0: raise ValueError("odd number of hex digits")
        return bytes.fromhex(raw)

    def bind_param(self, sigil):
        if sigil == "?":
            self.pos += 1; start = self.pos
            while self.peek() is not None and self.peek().isdigit(): self.pos += 1
            if start == self.pos: return ("anonymous", None)
            return ("numbered", int(self.src[start:self.pos]))
        start = self.pos; self.pos += 1
        while self.peek() is not None and (self.peek().isalnum() or self.peek() == "_" or ord(self.peek()) >= 128): self.pos += 1
        if self.pos == start + 1: raise ValueError(f"bind parameter '{sigil}' has no name")
        return ("named", self.src[start:self.pos])

    def operator(self):
        for length in (3, 2, 1):
            text = self.src[self.pos:self.pos + length]
            if text in OPERATORS:
                self.pos += len(text)
                return OPERATORS[text]
        raise ValueError(f"unrecognized token: {self.peek()!r}")

    def next_kind(self, c):
        next_c = self.peek_at(1) or ""
        match c:
            case "'": return TokenKind.STR, self.string_literal()
            case "x" | "X" if next_c == "'": return TokenKind.BLOB, self.blob_literal()
            case '"': return TokenKind.QUOTED_IDENT, (self.quoted_ident('"'), QuoteKind.DOUBLE)
            case "`": return TokenKind.QUOTED_IDENT, (self.quoted_ident("`"), QuoteKind.Backtick)
            case "[": return TokenKind.QUOTED_IDENT, (self.quoted_ident("]"), QuoteKind.Bracket)
            case "?" | ":" | "@" | "$": return TokenKind.PARAM, self.bind_param(c)
            case _ if c in "0123456789" or (c == "." and "0" <= next_c <= "9"):
                value = self.number()
                return (TokenKind.REAL if isinstance(value, float) else TokenKind.INTEGER), value
            case _ if c.isalpha() or c == "_": return self.ident_or_keyword()
            case _: return self.operator(), None

    def tokenize(self):
        tokens = []
        while True:
            self.skip_trivia()
            start = self.pos; c = self.peek()
            if c is None: tokens.append(Token(TokenKind.EOF, start, start)); return tokens
            kind, value = self.next_kind(c)
            tokens.append(Token(kind, start, self.pos, value))
