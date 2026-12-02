import random
import re
import unittest
from unittest.mock import patch

from tinysqlpy.errors import SQLError
from tinysqlpy.keywords import Keyword
from tinysqlpy.lexer import Lexer
from tinysqlpy.tokens import QuoteKind, Token
from tinysqlpy.tokens import TokenKind as T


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
        with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, message):
            Lexer(sql).tokenize()

    def assert_unrecognized(self, sql, token):
        """The quoted text is compared too, so a bad token that ends too early or too late is caught."""
        self.assert_error(sql, re.escape(f'unrecognized token: "{token}"'))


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
        self.assert_unrecognized("\v1", "\v")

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

    def test_very_long_integers(self):
        """5000 digits is past the length Python's int() accepts, which must not leak out as an error."""
        self.assert_token("1" * 5000, T.REAL, float("inf"))
        for sql, value in [("0" * 5000, 0), ("0" * 5000 + "7", 7), ("0" * 5000 + "9223372036854775807", 2**63 - 1)]:
            self.assert_token(sql, T.INTEGER, value)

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
        for sql, token in [
            ("1a", "1a"), ("1_000", "1_000"), ("1e", "1e"), ("1e+", "1e"), ("0x", "0x"), ("0xg", "0xg"),
            ("1.5x", "1.5x"), ("1$", "1$"), ("1é", "1é"), ("1abc+2", "1abc"),
        ]:
            self.assert_unrecognized(sql, token)


class StringTest(LexerTestCase):
    def test_strings(self):
        for sql, value in [("''", ""), ("'abc'", "abc"), ("'it''s'", "it's"), ("''''", "'"), ("'a\nb\\'", "a\nb\\")]:
            self.assert_token(sql, T.STR, value)

    def test_unterminated(self):
        for sql in ["'", "'abc", "'abc''", "'''"]:
            self.assert_unrecognized(sql, sql)


class QuotedIdentifierTest(LexerTestCase):
    def test_quote_kinds(self):
        for sql, value in [
            ('"a b"', ("a b", QuoteKind.DOUBLE)), ('"a""b"', ('a"b', QuoteKind.DOUBLE)), ('""', ("", QuoteKind.DOUBLE)),
            ("`select`", ("select", QuoteKind.BACKTICK)), ("`a``b`", ("a`b", QuoteKind.BACKTICK)),
            ("[a b]", ("a b", QuoteKind.BRACKET)), ("[a[b]", ("a[b", QuoteKind.BRACKET)),
        ]:
            self.assert_token(sql, T.QUOTED_IDENT, value)

    def test_unterminated(self):
        for sql in ['"', '"abc', '"abc""', "`abc", "[abc"]:
            self.assert_unrecognized(sql, sql)

    def test_bracket_has_no_escape(self):
        self.assert_unrecognized("[a]]b]", "]")


class BlobTest(LexerTestCase):
    def test_blobs(self):
        for sql, value in [("x''", b""), ("x'00'", b"\x00"), ("X'0aFF'", b"\x0a\xff")]:
            self.assert_token(sql, T.BLOB, value)

    def test_unterminated(self):
        for sql in ["x'", "x'0", "x'0a"]:
            self.assert_unrecognized(sql, sql)

    def test_malformed(self):
        for sql, token in [("x'0g'", "x'0g'"), ("x'0g", "x'0g"), ("x' 00'", "x' 00'"), ("x'0g' 1", "x'0g'")]:
            self.assert_unrecognized(sql, token)

    def test_odd_number_of_digits(self):
        for sql, token in [("x'0'", "x'0'"), ("x'0' 1", "x'0'")]:
            self.assert_unrecognized(sql, token)


class ParameterTest(LexerTestCase):
    def test_question_mark(self):
        self.assert_token("?", T.PARAM, ("anonymous", None))
        for sql, number in [("?1", 1), ("?007", 7), ("?32766", 32766), ("?" + "0" * 5000 + "1", 1)]:
            self.assert_token(sql, T.PARAM, ("numbered", number))

    def test_number_out_of_range(self):
        for sql in ["?0", "?00000", "?32767", "?100000", "?" + "1" * 5000]:
            self.assert_error(sql, r"variable number must be between \?1 and \?32766")

    def test_only_ascii_digits_are_numbers(self):
        self.assertEqual(self.lex("?²"), [(T.PARAM, "?"), (T.IDENT, "²")])

    def test_named(self):
        for sql in [":a", "@a", "$a", ":1", ":a_b", ":a$b", "$a$b", ":é", ":select"]:
            self.assert_token(sql, T.PARAM, ("named", sql))

    def test_missing_name(self):
        for sql, token in [(":", ":"), ("@", "@"), ("$", "$"), (": a", ":"), ("::a", ":")]:
            self.assert_unrecognized(sql, token)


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
            self.assert_unrecognized(sql, sql[0])


class FastPathTest(unittest.TestCase):
    def outcome(self, sql):
        try: return Lexer(sql).tokenize()
        except SQLError as error: return str(error)

    def test_matches_the_character_lexer(self):
        pieces = [
            "a", "x", "X", "e", "0", "9", "1" * 18, "'", '"', "`", "[", "]", ".", "=", "!", "<", ">", "-", "/", "*", "+",
            "(", ")", ",", ";", "?", ":", "$", "_", " ", "\n", "﻿", "ü", "\udcff", "\x00", "--", "/*", "select",
        ]
        source = random.Random(1)
        for _ in range(20_000):
            sql = "".join(source.choices(pieces, k=source.randint(1, 8)))
            with patch.object(Lexer, "simple_token", return_value=None): expected = self.outcome(sql)
            self.assertEqual(self.outcome(sql), expected, repr(sql))


if __name__ == "__main__":
    unittest.main()
