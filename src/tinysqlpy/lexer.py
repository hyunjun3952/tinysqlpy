import re
from typing import cast

from .errors import SQLError
from .keywords import Keyword, lookup
from .tokens import ParamValue, QuoteKind, Token, TokenKind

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
IDENT_TAIL = r"[0-9A-Za-z_$\x80-\U0010ffff]"
SIMPLE_TOKEN = re.compile(
    r"[ \t\n\f\r﻿]*(?:"
    rf"([A-WYZa-wyz_]{IDENT_TAIL}*|[xX](?:{IDENT_TAIL}+|(?!')))"
    rf"|([0-9]{{1,18}})(?!\.|{IDENT_TAIL})|('[^']*')(?!')|([(),;*+]|=(?!=)))"
)


class Lexer:
    def __init__(self, text: str) -> None:
        self.src = text
        self.pos = 0

    def peek(self, offset: int = 0) -> str | None:
        if (idx := self.pos + offset) >= len(self.src): return None
        return self.src[idx]

    def take_char(self) -> str | None:
        if (c := self.peek()) is not None: self.pos += 1
        return c

    @staticmethod
    def is_ident_char(c: str | None) -> bool: return c is not None and (c in "_$" or not c.isascii() or c.isalnum())

    def skip_trivia(self) -> None:
        while True:
            match self.peek():
                case None: return
                case " " | "\t" | "\n" | "\f" | "\r" | "\ufeff": self.pos += 1
                case "-" if self.peek(1) == "-":
                    self.pos += 2
                    while self.peek() not in (None, "\n"): self.pos += 1
                case "/" if self.peek(1) == "*":
                    self.pos += 2
                    while self.peek() is not None and (self.peek(), self.peek(1)) != ("*", "/"): self.pos += 1
                    if self.peek() is not None: self.pos += 2
                case _: return

    @staticmethod
    def word_kind(word: str) -> tuple[TokenKind, Keyword | None]:
        if (keyword := lookup(word)) is not None: return TokenKind.KEYWORD, keyword
        return TokenKind.IDENT, None

    def ident_or_keyword(self) -> tuple[TokenKind, Keyword | None]:
        start = self.pos
        while self.is_ident_char(self.peek()): self.pos += 1
        return self.word_kind(self.src[start:self.pos])

    def unrecognized(self, start: int) -> SQLError: return SQLError(f'unrecognized token: "{self.src[start:self.pos]}"')

    def quoted(self, delimiter: str) -> str:
        start = self.pos; self.pos += 1; value = []
        while (c := self.take_char()) is not None:
            if c != delimiter: value.append(c); continue
            if delimiter == "]" or self.peek() != delimiter: return "".join(value)
            value.append(c); self.pos += 1
        raise self.unrecognized(start)

    @staticmethod
    def hex_number(raw: str) -> int:
        if (value := int(raw, 16)) >= 1 << 64: raise SQLError(f"hex literal too big: {raw}")
        if value >= 1 << 63: return value - (1 << 64)
        return value

    def number(self) -> int | float:
        if not (match := NUMBER_PATTERN.match(self.src, self.pos)): raise SQLError("malformed number")
        raw = match.group()
        start = self.pos; self.pos += len(raw)
        if self.is_ident_char(self.peek()):
            while self.is_ident_char(self.peek()): self.pos += 1
            raise self.unrecognized(start)
        if raw.lower().startswith("0x"): return self.hex_number(raw)
        if any(c in raw for c in ".eE"): return float(raw)
        if len(digits := raw.lstrip("0") or "0") > 19 or int(digits) > (1 << 63) - 1: return float(raw)
        return int(digits)

    def blob_literal(self) -> bytes:
        start = self.pos; self.pos += 2
        raw = cast(re.Match[str], HEX_DIGITS_PATTERN.match(self.src, self.pos)).group()
        self.pos += len(raw)
        if self.peek() != "'" or len(raw) % 2 != 0:
            while self.peek() not in (None, "'"): self.pos += 1
            self.take_char()
            raise self.unrecognized(start)
        self.pos += 1
        return bytes.fromhex(raw)

    def question_param(self) -> ParamValue:
        self.pos += 1; start = self.pos
        while "0" <= (self.peek() or "") <= "9": self.pos += 1
        if start == self.pos: return ("anonymous", None)
        digits = self.src[start:self.pos].lstrip("0")
        if not 1 <= (number := int(digits) if 0 < len(digits) <= len(str(MAX_PARAM_NUMBER)) else 0) <= MAX_PARAM_NUMBER:
            raise SQLError(f"variable number must be between ?1 and ?{MAX_PARAM_NUMBER}")
        return ("numbered", number)

    def bind_param(self, sigil: str) -> ParamValue:
        if sigil == "?": return self.question_param()
        start = self.pos; self.pos += 1
        while self.is_ident_char(self.peek()): self.pos += 1
        if self.pos == start + 1: raise self.unrecognized(start)
        return ("named", self.src[start:self.pos])

    def operator(self) -> TokenKind:
        for length in (3, 2, 1):
            if (text := self.src[self.pos:self.pos + length]) in OPERATORS:
                self.pos += len(text)
                return OPERATORS[text]
        start = self.pos; self.pos += 1
        raise self.unrecognized(start)

    def next_kind(self, c: str) -> tuple[TokenKind, object]:
        next_c = self.peek(1) or ""
        match c:
            case "'": return TokenKind.STR, self.quoted("'")
            case "x" | "X" if next_c == "'": return TokenKind.BLOB, self.blob_literal()
            case '"': return TokenKind.QUOTED_IDENT, (self.quoted('"'), QuoteKind.DOUBLE)
            case "`": return TokenKind.QUOTED_IDENT, (self.quoted("`"), QuoteKind.BACKTICK)
            case "[": return TokenKind.QUOTED_IDENT, (self.quoted("]"), QuoteKind.BRACKET)
            case "?" | ":" | "@" | "$": return TokenKind.PARAM, self.bind_param(c)
            case _ if c in "0123456789" or (c == "." and "0" <= next_c <= "9"):
                return (TokenKind.REAL if isinstance(value := self.number(), float) else TokenKind.INTEGER), value
            case _ if self.is_ident_char(c): return self.ident_or_keyword()
            case _: return self.operator(), None

    def simple_token(self) -> Token | None:
        if (found := SIMPLE_TOKEN.match(self.src, self.pos)) is None: return None
        group = found.lastindex or 0
        text, start, self.pos = found[group], found.start(group), found.end()
        if group == 1:
            if (keyword := lookup(text)) is not None: return Token(TokenKind.KEYWORD, start, self.pos, keyword)
            return Token(TokenKind.IDENT, start, self.pos)
        if group == 2: return Token(TokenKind.INTEGER, start, self.pos, int(text))
        if group == 3: return Token(TokenKind.STR, start, self.pos, text[1:-1])
        return Token(OPERATORS[text], start, self.pos)

    def tokenize(self) -> list[Token]:
        tokens: list[Token] = []
        while True:
            if (token := self.simple_token()) is not None: tokens.append(token); continue
            self.skip_trivia()
            start = self.pos
            if (c := self.peek()) is None: tokens.append(Token(TokenKind.EOF, start, start)); return tokens
            kind, value = self.next_kind(c)
            tokens.append(Token(kind, start, self.pos, value))
