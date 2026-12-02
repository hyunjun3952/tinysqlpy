# inspired by https://raw.githubusercontent.com/cursor/minisqlite/refs/heads/main/crates/minisqlite-sql/src/token.rs
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any

type ParamValue = tuple[str, Any]


class QuoteKind(Enum):
    DOUBLE = auto()
    BRACKET = auto()
    BACKTICK = auto()

class TokenKind(Enum):
    __hash__ = object.__hash__
    INTEGER = auto()       # 42, 0x2A
    REAL = auto()          # 1.5, .5, 1e3
    STR = auto()           # 'abc'
    BLOB = auto()          # x'0AFF'
    IDENT = auto()         # users
    QUOTED_IDENT = auto()  # "a b", `a b`, [a b]
    KEYWORD = auto()       # SELECT, from
    PARAM = auto()         # ?, ?1, :name, @name, $name
    PLUS = auto()          # +
    MINUS = auto()         # -
    STAR = auto()          # *
    SLASH = auto()         # /
    PERCENT = auto()       # %
    CONCAT = auto()        # ||
    AMP = auto()           # &
    PIPE = auto()          # |
    TILDE = auto()         # ~
    SHL = auto()           # <<
    SHR = auto()           # >>
    ARROW = auto()         # ->
    ARROW2 = auto()        # ->>
    EQ = auto()            # =, ==
    NE = auto()            # !=, <>
    LT = auto()            # <
    LTE = auto()           # <=
    GT = auto()            # >
    GTE = auto()           # >=
    LPAREN = auto()        # (
    RPAREN = auto()        # )
    COMMA = auto()         # ,
    DOT = auto()           # .
    SEMICOLON = auto()     # ;
    EOF = auto()

@dataclass(slots=True)
class Token:
    kind: TokenKind
    start: int
    end: int
    value: Any = None

    def text(self, src: str) -> str: return src[self.start:self.end]
