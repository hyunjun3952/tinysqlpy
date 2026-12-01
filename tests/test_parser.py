import re
import unittest

from tinysqlpy.keywords import Keyword as K
from tinysqlpy.lexer import SQLError
from tinysqlpy.nodes import Binary, ColumnDef, CreateTable, ForeignKey, Literal, Row, Unary
from tinysqlpy.parser import parse_expr, parse_stmt
from tinysqlpy.tokens import TokenKind as T


class ParserTestCase(unittest.TestCase):
    def assert_columns(self, cases):
        """Each case is the text between the parentheses and the single column it defines."""
        for body, expected in cases:
            with self.subTest(body=body):
                self.assertEqual(parse_stmt(f"CREATE TABLE t({body})"), CreateTable("t", (expected,)))

    def assert_error(self, sql, message):
        with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, re.escape(message)):
            parse_stmt(sql)


class CreateTableTest(ParserTestCase):
    def test_columns(self):
        self.assertEqual(
            parse_stmt("create table users (id INTEGER, name);"),
            CreateTable("users", (ColumnDef("id", "INTEGER"), ColumnDef("name"))),
        )

    def test_if_not_exists(self):
        self.assertEqual(parse_stmt("CREATE TABLE IF NOT EXISTS t(a)"), CreateTable("t", (ColumnDef("a"),), True))

    def test_names(self):
        for text, name in [
            ('"a b"', "a b"), ("[a b]", "a b"), ("`a b`", "a b"), ("'a b'", "a b"), ("key", "key"), ("left", "left"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_stmt(f"CREATE TABLE {text}({text})"), CreateTable(name, (ColumnDef(name),)))


class ColumnDefTest(ParserTestCase):
    def test_type_names(self):
        self.assert_columns([
            (f"a {text}", ColumnDef("a", text))
            for text in ["TEXT", "VARCHAR(10)", "DECIMAL(10, -2)", "DOUBLE PRECISION", "unsigned big int", "'x y'", "key"]
        ])

    def test_constraints(self):
        self.assert_columns([
            ("a NOT NULL", ColumnDef("a", not_null=True)), ("a NULL", ColumnDef("a")),
            ("a INT PRIMARY KEY", ColumnDef("a", "INT", primary_key=True)), ("a UNIQUE", ColumnDef("a", unique=True)),
            ("a TEXT UNIQUE NOT NULL DEFAULT 'x'", ColumnDef("a", "TEXT", not_null=True, unique=True, default=Literal("x"))),
        ])

    def test_default(self):
        self.assert_columns([
            (f"a DEFAULT {text}", ColumnDef("a", default=expected))
            for text, expected in [
                ("1", Literal(1)), ("1.5", Literal(1.5)), ("'x'", Literal("x")), ("x'00'", Literal(b"\x00")),
                ("NULL", Literal(None)), ("CURRENT_TIME", Literal(K.CURRENT_TIME)), ("+1", Unary(T.PLUS, Literal(1))),
                ("-1", Unary(T.MINUS, Literal(1))), ("-9223372036854775808", Literal(-(1 << 63))),
                ("(1 + 2)", Binary(T.PLUS, Literal(1), Literal(2))), ("abc", Literal("abc")), ('"true"', Literal("true")),
                ("TRUE", Literal(1)), ("false", Literal(0)), ("indexed", Literal("indexed")),
            ]
        ])


class CheckCollateGeneratedTest(ParserTestCase):
    def test_check_collate_constraint(self):
        self.assert_columns([
            ("a CHECK (1) CHECK (2)", ColumnDef("a", checks=(Literal(1), Literal(2)))),
            ("a COLLATE nocase", ColumnDef("a", collation="nocase")), ("a COLLATE 'rtrim'", ColumnDef("a", collation="rtrim")),
            ("a CONSTRAINT c UNIQUE", ColumnDef("a", unique=True)), ("a CONSTRAINT c", ColumnDef("a")),
        ])

    def test_generated(self):
        one = Literal(1)
        self.assert_columns([
            ("a AS (1)", ColumnDef("a", generated=one)),
            ("a INT AS (1) STORED", ColumnDef("a", "INT", generated=one, stored=True)),
            ("a INT GENERATED ALWAYS AS (1) VIRTUAL", ColumnDef("a", "INT", generated=one)),
            ("a GENERATED ALWAYS AS (1)", ColumnDef("a", generated=one)),
            ("a UNIQUE GENERATED ALWAYS AS (1)", ColumnDef("a", unique=True, generated=one)),
            ("a generated", ColumnDef("a", "generated")),
        ])


class ForeignKeyTest(ParserTestCase):
    def test_references(self):
        self.assert_columns([
            (f"a {text}", ColumnDef("a", references=(expected,)))
            for text, expected in [
                ("REFERENCES p", ForeignKey("p")), ("REFERENCES p(x, y)", ForeignKey("p", ("x", "y"))),
                ("REFERENCES p ON DELETE SET NULL ON UPDATE CASCADE", ForeignKey("p", (), "SET NULL", "CASCADE")),
                ("REFERENCES p ON DELETE SET DEFAULT ON UPDATE NO ACTION", ForeignKey("p", (), "SET DEFAULT", "NO ACTION")),
                ("REFERENCES p MATCH full ON INSERT RESTRICT ON DELETE RESTRICT", ForeignKey("p", (), "RESTRICT")),
                ("REFERENCES p DEFERRABLE INITIALLY DEFERRED", ForeignKey("p", deferred=True)),
                ("REFERENCES p NOT DEFERRABLE INITIALLY DEFERRED", ForeignKey("p")),
                ("REFERENCES p DEFERRABLE INITIALLY IMMEDIATE", ForeignKey("p")),
            ]
        ])

    def test_defer_clause_without_references(self):
        self.assert_columns([("a DEFERRABLE", ColumnDef("a")), ("a NOT DEFERRABLE", ColumnDef("a"))])


class RowTest(unittest.TestCase):
    def test_row_value(self):
        self.assertEqual(parse_expr("(1, 2)"), Row((Literal(1), Literal(2))))
        self.assertEqual(parse_expr("(1)"), Literal(1))


class ErrorTest(ParserTestCase):
    def test_constraint_errors(self):
        for body, near in [
            ("a AS", ")"), ("a CHECK", ")"), ("a CHECK (1, 2)", ","), ("a COLLATE", ")"), ("a COLLATE left", "left"),
            ("a CONSTRAINT", ")"), ("a REFERENCES", ")"), ("a REFERENCES p ON x", "x"), ("a DEFERRABLE INITIALLY", ")"),
        ]:
            self.assert_error(f"CREATE TABLE t({body})", f'near "{near}": syntax error')
        self.assert_error("CREATE TABLE t(a AS (1) other)", 'error in generated column "a"')
        self.assert_error("CREATE TABLE t(a AS (1) other x)", 'near "x": syntax error')
        self.assert_error("CREATE TABLE t(a DEFAULT ( (1,2))", "incomplete input")

    def test_syntax_errors(self):
        for sql, near in [
            ("SELECT 1", "SELECT"), ("CREATE INDEX i", "INDEX"), ("CREATE TABLE select(a)", "select"),
            ("CREATE TABLE t()", ")"), ("CREATE TABLE t(a,)", ")"), ("CREATE TABLE t(a NOT 1)", "1"),
            ("CREATE TABLE t(a PRIMARY)", ")"), ("CREATE TABLE t(a INT(x))", "x"), ("CREATE TABLE t(a (1))", "("),
            ("CREATE TABLE t(a DEFAULT ?)", "?"), ("CREATE TABLE t(a DEFAULT -x)", "x"),
            ("CREATE TABLE t(a DEFAULT 1 + 2)", "+"), ("CREATE TABLE t(a); x", "x"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error')

    def test_incomplete(self):
        for sql in [
            "", "CREATE", "CREATE TABLE", "CREATE TABLE t", "CREATE TABLE t(", "CREATE TABLE t(a", "CREATE TABLE t(a DEFAULT",
        ]:
            self.assert_error(sql, "incomplete input")

    def test_too_deep(self):
        self.assert_error(f"CREATE TABLE t(a DEFAULT {'(' * 100_000}1", "parser stack overflow")


if __name__ == "__main__":
    unittest.main()
