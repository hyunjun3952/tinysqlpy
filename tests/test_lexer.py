import unittest

from tinysqlpy.kw import Keyword
from tinysqlpy.lx import Lexer
from tinysqlpy.tk import QuoteKind, Token
from tinysqlpy.tk import TokenKind as T


class LexerTestCase(unittest.TestCase):
    def lex(self, sql):
        """(kind, source text) of every token before EOF."""
        return [(t.kind, t.text(sql)) for t in Lexer(sql).tokenize()[:-1]]

    def assert_token(self, sql, kind, value):
        """The whole input is a single token."""
        with self.subTest(sql=sql):
            tokens = Lexer(sql).tokenize()
            self.assertEqual(tokens, [Token(kind, 0, len(sql), value), Token(T.EOF, len(sql), len(sql))])

    def assert_error(self, sql, message):
        with self.subTest(sql=sql), self.assertRaisesRegex(ValueError, message):
            Lexer(sql).tokenize()


class TokenizeTest(LexerTestCase):
    def test_empty_input_is_only_eof(self):
        self.assertEqual(Lexer("").tokenize(), [Token(T.EOF, 0, 0)])
        self.assertEqual(Lexer(" \n").tokenize(), [Token(T.EOF, 2, 2)])

    def test_positions(self):
        tokens = Lexer("SELECT a, 'x' FROM t;").tokenize()
        self.assertEqual(
            [(t.kind, t.start, t.end) for t in tokens],
            [
                (T.KEYWORD, 0, 6), (T.IDENT, 7, 8), (T.COMMA, 8, 9), (T.STR, 10, 13),
                (T.KEYWORD, 14, 18), (T.IDENT, 19, 20), (T.SEMICOLON, 20, 21), (T.EOF, 21, 21),
            ],
        )

    def test_statement_without_spaces(self):
        self.assertEqual(
            self.lex("select*from t where a>=?1"),
            [
                (T.KEYWORD, "select"), (T.STAR, "*"), (T.KEYWORD, "from"), (T.IDENT, "t"),
                (T.KEYWORD, "where"), (T.IDENT, "a"), (T.GTE, ">="), (T.PARAM, "?1"),
            ],
        )


class TriviaTest(LexerTestCase):
    def test_whitespace(self):
        self.assertEqual(self.lex("\N{ZERO WIDTH NO-BREAK SPACE} \t\n\f\r1"), [(T.INTEGER, "1")])
        self.assert_error("\v1", "unrecognized token")

    def test_line_comment(self):
        self.assertEqual(self.lex("1 -- two ' /*\n3 --"), [(T.INTEGER, "1"), (T.INTEGER, "3")])

    def test_block_comment(self):
        self.assertEqual(self.lex("1/* a\n -- ' * / */2/**/3"), [(T.INTEGER, "1"), (T.INTEGER, "2"), (T.INTEGER, "3")])

    def test_block_comment_does_not_nest(self):
        self.assertEqual(self.lex("/* /* */ 1"), [(T.INTEGER, "1")])

    def test_unterminated_block_comment_runs_to_end(self):
        for sql in ["1 /*", "1 /* open", "1 /* open *"]:
            with self.subTest(sql=sql):
                self.assertEqual(self.lex(sql), [(T.INTEGER, "1")])

    def test_comment_markers_inside_quotes(self):
        self.assertEqual(self.lex("'--' \"/*\""), [(T.STR, "'--'"), (T.QUOTED_IDENT, '"/*"')])


class WordTest(LexerTestCase):
    def test_keywords_ignore_case(self):
        for sql in ["SELECT", "select", "SeLeCt"]:
            self.assert_token(sql, T.KEYWORD, Keyword.SELECT)
        self.assert_token("current_timestamp", T.KEYWORD, Keyword.CURRENT_TIMESTAMP)

    def test_identifiers(self):
        for sql in ["a", "_", "_a1", "a$b", "selects", "x", "X1"]:
            self.assert_token(sql, T.IDENT, None)

    def test_non_ascii_identifiers(self):
        for sql in [
            "é", "한글", "²", "\U0001f600", "a\N{COMBINING ACUTE ACCENT}",
            "\N{NO-BREAK SPACE}", "\N{LATIN SMALL LETTER LONG S}elect",
        ]:
            self.assert_token(sql, T.IDENT, None)


class NumberTest(LexerTestCase):
    def test_integers(self):
        for sql, value in [("0", 0), ("007", 7), ("42", 42), ("9223372036854775807", 2**63 - 1)]:
            self.assert_token(sql, T.INTEGER, value)

    def test_reals(self):
        for sql, value in [("1.5", 1.5), (".5", 0.5), ("2.", 2.0), ("1e3", 1000.0), ("1E+2", 100.0), ("1.e-1", 0.1)]:
            self.assert_token(sql, T.REAL, value)

    def test_integer_too_big_becomes_real(self):
        self.assert_token("9223372036854775808", T.REAL, 2.0**63)

    def test_hex_is_signed_64_bit(self):
        for sql, value in [
            ("0x0", 0), ("0X1f", 31), ("0x7FFFFFFFFFFFFFFF", 2**63 - 1), ("0x8000000000000000", -(2**63)),
            ("0xFFFFFFFFFFFFFFFF", -1), ("0x00000000000000000001", 1),
        ]:
            self.assert_token(sql, T.INTEGER, value)
        self.assert_error("0x10000000000000000", "hex literal too big")

    def test_sign_and_dot_are_separate_tokens(self):
        self.assertEqual(self.lex("-1"), [(T.MINUS, "-"), (T.INTEGER, "1")])
        self.assertEqual(self.lex("1.5.3"), [(T.REAL, "1.5"), (T.REAL, ".3")])
        self.assertEqual(self.lex("a.b"), [(T.IDENT, "a"), (T.DOT, "."), (T.IDENT, "b")])

    def test_number_followed_by_identifier_character(self):
        for sql in ["1a", "1_000", "1e", "1e+", "0x", "0xg", "1.5x", "1$", "1é"]:
            self.assert_error(sql, "number followed by identifier character")


class StringTest(LexerTestCase):
    def test_strings(self):
        for sql, value in [("''", ""), ("'abc'", "abc"), ("'it''s'", "it's"), ("''''", "'"), ("'a\nb\\'", "a\nb\\")]:
            self.assert_token(sql, T.STR, value)

    def test_unterminated(self):
        for sql in ["'", "'abc", "'abc''", "'''"]:
            self.assert_error(sql, "unterminated string literal")


class QuotedIdentifierTest(LexerTestCase):
    # SQLite may read an unresolved "..." name as a string, so the quote style must survive lexing.
    def test_quote_kinds(self):
        for sql, value in [
            ('"a b"', ("a b", QuoteKind.DOUBLE)), ('"a""b"', ('a"b', QuoteKind.DOUBLE)), ('""', ("", QuoteKind.DOUBLE)),
            ("`select`", ("select", QuoteKind.BACKTICK)), ("`a``b`", ("a`b", QuoteKind.BACKTICK)),
            ("[a b]", ("a b", QuoteKind.BRACKET)), ("[a[b]", ("a[b", QuoteKind.BRACKET)),
        ]:
            self.assert_token(sql, T.QUOTED_IDENT, value)

    def test_unterminated(self):
        for sql in ['"', '"abc', '"abc""', "`abc", "[abc"]:
            self.assert_error(sql, "unterminated quoted identifier")

    def test_bracket_has_no_escape(self):
        self.assert_error("[a]]b]", "unrecognized token")


class BlobTest(LexerTestCase):
    def test_blobs(self):
        for sql, value in [("x''", b""), ("x'00'", b"\x00"), ("X'0aFF'", b"\x0a\xff")]:
            self.assert_token(sql, T.BLOB, value)

    def test_unterminated(self):
        for sql in ["x'", "x'0", "x'0a"]:
            self.assert_error(sql, "unterminated blob literal")

    def test_malformed(self):
        for sql in ["x'0g'", "x'0g", "x' 00'"]:
            self.assert_error(sql, "malformed blob literal")

    def test_odd_number_of_digits(self):
        self.assert_error("x'0'", "odd number of hex digits")


class ParameterTest(LexerTestCase):
    def test_question_mark(self):
        self.assert_token("?", T.PARAM, ("anonymous", None))
        for sql, number in [("?1", 1), ("?007", 7), ("?32766", 32766)]:
            self.assert_token(sql, T.PARAM, ("numbered", number))

    def test_number_out_of_range(self):
        for sql in ["?0", "?32767"]:
            self.assert_error(sql, "parameter number out of range")

    def test_only_ascii_digits_are_numbers(self):
        self.assertEqual(self.lex("?²"), [(T.PARAM, "?"), (T.IDENT, "²")])

    def test_named(self):
        for sql in [":a", "@a", "$a", ":1", ":a_b", ":a$b", "$a$b", ":é", ":select"]:
            self.assert_token(sql, T.PARAM, ("named", sql))

    def test_missing_name(self):
        for sql in [":", "@", "$", ": a", "::a"]:
            self.assert_error(sql, "has no name")


class OperatorTest(LexerTestCase):
    def test_each_operator(self):
        for sql, kind in [
            ("+", T.PLUS), ("-", T.MINUS), ("*", T.STAR), ("/", T.SLASH), ("%", T.PERCENT),
            ("&", T.AMP), ("|", T.PIPE), ("~", T.TILDE), ("||", T.CONCAT), ("<<", T.SHL), (">>", T.SHR),
            ("=", T.EQ), ("==", T.EQ), ("!=", T.NE), ("<>", T.NE),
            ("<", T.LT), ("<=", T.LTE), (">", T.GT), (">=", T.GTE), ("->", T.ARROW), ("->>", T.ARROW2),
            ("(", T.LPAREN), (")", T.RPAREN), (",", T.COMMA), (".", T.DOT), (";", T.SEMICOLON),
        ]:
            self.assert_token(sql, kind, None)

    def test_longest_operator_wins(self):
        self.assertEqual(self.lex("->>>"), [(T.ARROW2, "->>"), (T.GT, ">")])
        self.assertEqual(self.lex("<<="), [(T.SHL, "<<"), (T.EQ, "=")])
        self.assertEqual(self.lex("|||"), [(T.CONCAT, "||"), (T.PIPE, "|")])

    def test_unknown_characters(self):
        for sql in ["!", "! =", "^", "{", "]", "#", "\\", "\x00"]:
            self.assert_error(sql, "unrecognized token")


if __name__ == "__main__":
    unittest.main()
