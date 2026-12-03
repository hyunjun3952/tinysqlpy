import re
import unittest

from tinysqlpy.errors import SQLError
from tinysqlpy.keywords import Keyword as K
from tinysqlpy.nodes import (
    Begin,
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
    ForeignKey,
    In,
    IndexColumn,
    Insert,
    Join,
    Literal,
    OrderTerm,
    Param,
    ResultColumn,
    Rollback,
    Row,
    Select,
    Star,
    TableForeignKey,
    TableRef,
    Unary,
    Update,
)
from tinysqlpy.parser import parse_expr, parse_stmt
from tinysqlpy.tokens import TokenKind as T

table_t = TableRef("t")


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

    def test_table_constraints(self):
        a, b = ColumnDef("a"), ColumnDef("b")
        check = Binary(T.GT, Column(("a",)), Literal(0))
        for body, expected in [
            ("a, b, PRIMARY KEY (a, b)", CreateTable("t", (a, b), primary_key=("a", "b"))),
            ("a, b, UNIQUE (a), UNIQUE (b, a)", CreateTable("t", (a, b), uniques=(("a",), ("b", "a")))),
            (
                "a, b, UNIQUE (a), PRIMARY KEY (b), UNIQUE (b, a)",
                CreateTable("t", (a, b), primary_key=("b",), primary_slot=1, uniques=(("a",), ("b", "a"))),
            ),
            (
                "a, b, UNIQUE (b), PRIMARY KEY (a)",
                CreateTable("t", (a, b), primary_key=("a",), primary_slot=1, uniques=(("b",),)),
            ),
            ("a, b, CHECK (a > 0)", CreateTable("t", (a, b), checks=(Check(check, "a > 0"),))),
            ("a, b, CONSTRAINT pos CHECK (a > 0)", CreateTable("t", (a, b), checks=(Check(check, "pos"),))),
            ("a, b, CONSTRAINT k UNIQUE (a)", CreateTable("t", (a, b), uniques=(("a",),))),
            ("a, b, CONSTRAINT k PRIMARY KEY (a)", CreateTable("t", (a, b), primary_key=("a",))),
            (
                "a, b, FOREIGN KEY (a) REFERENCES p(x)",
                CreateTable("t", (a, b), foreign_keys=(TableForeignKey(("a",), ForeignKey("p", ("x",))),)),
            ),
            (
                "a, b, CONSTRAINT f FOREIGN KEY (a, b) REFERENCES p ON DELETE CASCADE, UNIQUE (b)",
                CreateTable(
                    "t", (a, b), uniques=(("b",),),
                    foreign_keys=(TableForeignKey(("a", "b"), ForeignKey("p", (), "CASCADE")),),
                ),
            ),
        ]:
            with self.subTest(body=body):
                self.assertEqual(parse_stmt(f"CREATE TABLE t({body})"), expected)

    def test_table_constraint_errors(self):
        for sql, message in [
            ("CREATE TABLE t(PRIMARY KEY (a))", 'near "PRIMARY": syntax error'),
            ("CREATE TABLE t(a, UNIQUE (a), b)", 'near "b": syntax error'),
            ("CREATE TABLE t(a, UNIQUE (a),)", 'near ")": syntax error'),
            ("CREATE TABLE t(a, UNIQUE a)", 'near "a": syntax error'),
            ("CREATE TABLE t(a, UNIQUE (a DESC))", 'near "DESC": syntax error'),
            ("CREATE TABLE t(a, UNIQUE (a COLLATE nocase))", 'near "COLLATE": syntax error'),
            ("CREATE TABLE t(a, CONSTRAINT k)", 'near ")": syntax error'),
            ("CREATE TABLE t(a, CONSTRAINT k DEFAULT 1)", 'near "DEFAULT": syntax error'),
            ("CREATE TABLE t(a, FOREIGN (a) REFERENCES p)", 'near "(": syntax error'),
            ("CREATE TABLE t(a, FOREIGN KEY (a))", 'near ")": syntax error'),
            ("CREATE TABLE t(a, PRIMARY KEY (a), PRIMARY KEY (a))", 'table "t" has more than one primary key'),
        ]:
            self.assert_error(sql, message)

    def test_names(self):
        for text, name in [
            ('"a b"', "a b"), ("[a b]", "a b"), ("`a b`", "a b"), ("'a b'", "a b"), ("key", "key"), ("left", "left"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_stmt(f"CREATE TABLE {text}({text})"), CreateTable(name, (ColumnDef(name),)))


class TransactionTest(ParserTestCase):
    def test_statements(self):
        for sql, expected in [
            ("BEGIN", Begin()), ("begin;", Begin()), ("BEGIN DEFERRED", Begin()), ("BEGIN IMMEDIATE TRANSACTION", Begin()),
            ("BEGIN EXCLUSIVE TRANSACTION name;", Begin()), ("BEGIN TRANSACTION 'a b'", Begin()), ("COMMIT", Commit()),
            ("END", Commit()), ("end transaction;", Commit()), ("COMMIT TRANSACTION name", Commit()), ("ROLLBACK", Rollback()),
            ("ROLLBACK TRANSACTION", Rollback()), ('rollback transaction "a b";', Rollback()),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_errors(self):
        for sql, near in [
            ("BEGIN name", "name"), ("BEGIN DEFERRED IMMEDIATE", "IMMEDIATE"), ("BEGIN TRANSACTION a b", "b"),
            ("BEGIN TRANSACTION select", "select"), ("COMMIT name", "name"), ("END DEFERRED", "DEFERRED"),
            ("ROLLBACK name", "name"), ("ROLLBACK TO name", "TO"), ("ROLLBACK TRANSACTION TO name", "TO"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error')


class DropTableTest(ParserTestCase):
    def test_drop(self):
        for sql, expected in [
            ("DROP TABLE t", DropTable("t")), ('drop table "a b";', DropTable("a b")),
            ("DROP TABLE IF EXISTS t", DropTable("t", True)),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_errors(self):
        for sql, near in [
            ("DROP t", "t"), ("DROP TABLE select", "select"), ("DROP TABLE t x", "x"),
            ("DROP TABLE IF t", "t"), ("DROP TABLE IF NOT EXISTS t", "NOT"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error')
        for sql in ["DROP", "DROP TABLE", "DROP TABLE IF", "DROP TABLE IF EXISTS"]:
            self.assert_error(sql, "incomplete input")


class UpdateTest(ParserTestCase):
    def test_update(self):
        one, two = Literal(1), Literal(2)
        for sql, expected in [
            ("UPDATE t SET a = 1", Update("t", (("a", one),))),
            ('update "a b" set [c d] == 1, left = 2;', Update("a b", (("c d", one), ("left", two)))),
            ("UPDATE t SET a = 1 WHERE 2", Update("t", (("a", one),), two)),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_errors(self):
        for sql, near in [
            ("UPDATE t a = 1", "a"), ("UPDATE t SET a 1", "1"), ("UPDATE t SET a < 1", "<"), ("UPDATE t SET a = 1,", None),
            ("UPDATE t SET (a) = 1", "("), ("UPDATE t SET a = 1 x y", "x"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error' if near else "incomplete input")
        for sql in ["UPDATE", "UPDATE t", "UPDATE t SET", "UPDATE t SET a", "UPDATE t SET a =", "UPDATE t SET a = 1 WHERE"]:
            self.assert_error(sql, "incomplete input")


class DeleteTest(ParserTestCase):
    def test_delete(self):
        for sql, expected in [
            ("DELETE FROM t", Delete("t")), ('delete from "a b";', Delete("a b")),
            ("DELETE FROM t WHERE 1", Delete("t", Literal(1))),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_errors(self):
        for sql, near in [("DELETE t", "t"), ("DELETE FROM select", "select"), ("DELETE FROM t x", "x")]:
            self.assert_error(sql, f'near "{near}": syntax error')
        for sql in ["DELETE", "DELETE FROM", "DELETE FROM t WHERE"]:
            self.assert_error(sql, "incomplete input")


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
            ("a CHECK (1) CHECK ( 2 )", ColumnDef("a", checks=(Check(Literal(1), "1"), Check(Literal(2), "2")))),
            ("a CONSTRAINT c NOT NULL CHECK (1)", ColumnDef("a", not_null=True, checks=(Check(Literal(1), "c"),))),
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


class CastCaseTest(ParserTestCase):
    def test_nodes(self):
        one, two = Literal(1), Literal(2)
        for sql, expected in [
            ("CAST(1 AS INTEGER)", Cast(one, "INTEGER")), ("cast(1 AS varchar(10))", Cast(one, "varchar(10)")),
            ("CAST(1 AS UNSIGNED BIG INT)", Cast(one, "UNSIGNED BIG INT")), ("abs(1, 2)", Call("abs", (one, two))),
            ("CASE WHEN 1 THEN 2 END", Case(None, ((one, two),))),
            ("CASE 1 WHEN 1 THEN 2 ELSE 1 END", Case(one, ((one, two),), one)),
            ("CASE WHEN 1 THEN 1 WHEN 2 THEN 2 END", Case(None, ((one, one), (two, two)))),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_expr(sql), expected)

    def test_errors(self):
        for sql, near in [
            ("SELECT CAST(1 INTEGER)", "INTEGER"), ("SELECT CAST(1 AS)", ")"), ("SELECT CAST 1", "1"),
            ("SELECT CASE 1 ELSE 2 END", "ELSE")]:
            self.assert_error(sql, f'near "{near}": syntax error')
        for sql in ["SELECT CAST(1 AS INT", "SELECT CASE WHEN 1 THEN 2"]: self.assert_error(sql, "incomplete input")


class InsertTest(ParserTestCase):
    def test_values(self):
        one, two = Literal(1), Literal(2)
        for sql, expected in [
            ("INSERT INTO t VALUES (1)", Insert("t", (), ((one,),))),
            ("insert into t values (1, 2), (2, 1);", Insert("t", (), ((one, two), (two, one)))),
            ("INSERT INTO t(a, b) VALUES (1, 2)", Insert("t", ("a", "b"), ((one, two),))),
            ('INSERT INTO "a b"([c d], left) VALUES (1, 2)', Insert("a b", ("c d", "left"), ((one, two),))),
            ("INSERT INTO t VALUES (1 + 2, NULL)", Insert("t", (), ((Binary(T.PLUS, one, two), Literal(None)),))),
            ("INSERT INTO t VALUES (?), (?)", Insert("t", (), ((Param(1),), (Param(2),)))),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_literal_before_operator(self):
        one, two = Literal(1), Literal(2)
        for values, expected in [
            ("1, 'a', x'01', 1.5", (one, Literal("a"), Literal(b"\x01"), Literal(1.5))),
            ("1 + 2, 2", (Binary(T.PLUS, one, two), two)), ("1 COLLATE nocase, 2", (Collate(one, "nocase"), two)),
            ("1 IN (1, 2), 2", (In(one, (one, two)), two)), ("-1, 2", (Unary(T.MINUS, one), two)), ("(1), (2)", (one, two)),
        ]:
            with self.subTest(values=values):
                self.assertEqual(parse_stmt(f"INSERT INTO t VALUES ({values})"), Insert("t", (), (expected,)))

    def test_syntax_errors(self):
        for sql, near in [
            ("INSERT t VALUES (1)", "t"), ("INSERT INTO select VALUES (1)", "select"), ("INSERT INTO t() VALUES (1)", ")"),
            ("INSERT INTO t(a,) VALUES (1)", ")"), ("INSERT INTO t VALUES ()", ")"), ("INSERT INTO t VALUES (1,)", ")"),
            ("INSERT INTO t VALUES 1", "1"), ("INSERT INTO t VALUES (1),", None), ("INSERT INTO t VALUES (1) x", "x"),
            ("INSERT INTO t VALUES (1), (1, 2) x", "x"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error' if near else "incomplete input")

    def test_incomplete(self):
        for sql in [
            "INSERT", "INSERT INTO", "INSERT INTO t", "INSERT INTO t(a", "INSERT INTO t VALUES", "INSERT INTO t VALUES (1",
        ]:
            self.assert_error(sql, "incomplete input")

    def test_different_number_of_terms(self):
        self.assert_error("INSERT INTO t VALUES (1), (1, 2)", "all VALUES must have the same number of terms")


class SelectTest(ParserTestCase):
    def test_select(self):
        a, one = Column(("a",)), Literal(1)
        all_from_t = Select((Star(),), table_t)
        for sql, expected in [
            ("SELECT * FROM t", all_from_t), ("select * from t;", all_from_t),
            ("SELECT 1", Select((ResultColumn(one),))), ("SELECT 1 WHERE 1", Select((ResultColumn(one),), where=one)),
            ("SELECT a, 1, * FROM t", Select((ResultColumn(a), ResultColumn(one), Star()), table_t)),
            ("SELECT a * 1 FROM t", Select((ResultColumn(Binary(T.STAR, a, one)),), table_t)),
            ('SELECT t.a FROM "t"', Select((ResultColumn(Column(("t", "a"))),), table_t)),
            ("SELECT * FROM t WHERE a > 1", Select((Star(),), table_t, Binary(T.GT, a, one))),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_order_by(self):
        a, one = Column(("a",)), Literal(1)
        for text, terms in [
            ("a", (OrderTerm(a),)), ("a asc", (OrderTerm(a),)), ("a DESC", (OrderTerm(a, True),)),
            ("a, 1 DESC", (OrderTerm(a), OrderTerm(one, True))), ("a NULLS FIRST", (OrderTerm(a, nulls_first=True),)),
            ("a DESC NULLS LAST", (OrderTerm(a, True, False),)), ("asc desc", (OrderTerm(Column(("asc",)), True),)),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_stmt(f"SELECT * FROM t ORDER BY {text}"), Select((Star(),), table_t, order_by=terms))

    def test_order_by_errors(self):
        for sql, near in [
            ("SELECT a ORDER a", "a"), ("SELECT a ORDER BY a ASC DESC", "DESC"), ("SELECT a ORDER BY a NULLS x", "x"),
            ("SELECT a ORDER BY a WHERE 1", "WHERE"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error')
        for sql in ["SELECT a ORDER", "SELECT a ORDER BY", "SELECT a ORDER BY a,", "SELECT a ORDER BY a NULLS"]:
            self.assert_error(sql, "incomplete input")

    def test_calls(self):
        a = Column(("a",))
        for text, call in [
            ("count(*)", Call("count", star=True)), ("count()", Call("count")), ("sum(a)", Call("sum", (a,))),
            ("f(a, 1)", Call("f", (a, Literal(1)))), ("COUNT( * )", Call("COUNT", star=True)),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_stmt(f"SELECT {text}"), Select((ResultColumn(call),)))

    def test_call_errors(self):
        for sql, near in [("SELECT f(*, a)", ","), ("SELECT f(a,)", ")"), ("SELECT t.f(a)", "(")]:
            self.assert_error(sql, f'near "{near}": syntax error')
        for sql in ["SELECT f(", "SELECT f(*", "SELECT f(a,"]:
            self.assert_error(sql, "incomplete input")

    def test_group_by(self):
        a, one = Column(("a",)), Literal(1)
        for text, terms in [("a", (a,)), ("a, 1", (a, one)), ("a + 1", (Binary(T.PLUS, a, one),))]:
            with self.subTest(text=text):
                self.assertEqual(parse_stmt(f"SELECT * FROM t GROUP BY {text}"), Select((Star(),), table_t, group_by=terms))
        self.assertEqual(
            parse_stmt("SELECT * FROM t WHERE 1 GROUP BY a ORDER BY a LIMIT 1"),
            Select((Star(),), table_t, one, (OrderTerm(a),), one, group_by=(a,)),
        )
        for sql, near in [
            ("SELECT a GROUP a", "a"), ("SELECT a ORDER BY a GROUP BY a", "GROUP"), ("SELECT a GROUP BY a HAVING 1", "HAVING"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error')
        for sql in ["SELECT a GROUP", "SELECT a GROUP BY", "SELECT a GROUP BY a,"]: self.assert_error(sql, "incomplete input")

    def test_limit(self):
        one, two = Literal(1), Literal(2)
        for text, limit, offset in [("LIMIT 1", one, None), ("LIMIT 1 OFFSET 2", one, two), ("limit 2, 1", one, two)]:
            with self.subTest(text=text):
                self.assertEqual(parse_stmt(f"SELECT * FROM t {text}"), Select((Star(),), table_t, limit=limit, offset=offset))

    def test_limit_errors(self):
        for sql, near in [
            ("SELECT 1 LIMIT 1 ORDER BY 1", "ORDER"), ("SELECT 1 OFFSET 1 x", "1"), ("SELECT 1 LIMIT 1, 2 OFFSET 3", "OFFSET"),
            ("SELECT 1 LIMIT 1 LIMIT 2", "LIMIT"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error')
        for sql in ["SELECT 1 LIMIT", "SELECT 1 LIMIT 1 OFFSET", "SELECT 1 LIMIT 1,"]:
            self.assert_error(sql, "incomplete input")

    def test_alias(self):
        for text, alias in [
            ("AS b", "b"), ("b", "b"), ('"b c"', "b c"), ("AS 'b'", "b"), ("'b'", "b"), ("key", "key"), ("AS left", "left"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_stmt(f"SELECT a {text} FROM t"), Select((ResultColumn(Column(("a",)), alias),), table_t))

    def test_syntax_errors(self):
        for sql, near in [
            ("SELECT FROM t", "FROM"), ("SELECT a, FROM t", "FROM"), ("SELECT * a FROM t", "a"), ("SELECT * AS a", "AS"),
            ("SELECT a AS FROM t", "FROM"), ("SELECT a left FROM t", "left"), ("SELECT a b c FROM t", "c"),
            ("SELECT * FROM select", "select"), ("SELECT * FROM t WHERE ;", ";"), ("SELECT * WHERE 1 FROM t", "FROM"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error')

    def test_incomplete(self):
        for sql in ["SELECT", "SELECT a,", "SELECT a AS", "SELECT * FROM", "SELECT * FROM t WHERE"]:
            self.assert_error(sql, "incomplete input")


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
            ("ALTER TABLE t", "ALTER"), ("CREATE TABLE select(a)", "select"),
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


class JoinTest(ParserTestCase):
    def test_join(self):
        a, b, on = TableRef("a"), TableRef("b", "x"), Binary(T.EQ, Column(("a", "id")), Column(("x", "id")))
        star = (Star(),)
        for sql, expected in [
            ("SELECT * FROM a, b x", Select(star, a, joins=(Join(b),))),
            ("SELECT * FROM a JOIN b AS x", Select(star, a, joins=(Join(b),))),
            ("SELECT * FROM a INNER JOIN b x ON a.id = x.id", Select(star, a, joins=(Join(b, on),))),
            ("SELECT * FROM a CROSS JOIN b x", Select(star, a, joins=(Join(b),))),
            ("SELECT * FROM a LEFT JOIN b x ON a.id = x.id", Select(star, a, joins=(Join(b, on, True),))),
            ("SELECT * FROM a LEFT OUTER JOIN b x ON a.id = x.id", Select(star, a, joins=(Join(b, on, True),))),
            ("SELECT * FROM a, b x JOIN a WHERE 1", Select(star, a, Literal(1), joins=(Join(b), Join(a)))),
            ("SELECT a.*, x.* FROM a", Select((Star("a"), Star("x")), a)),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_join_errors(self):
        for sql, message in [
            ("SELECT * FROM a LEFT b", 'near "b": syntax error'), ("SELECT * FROM a INNER", "incomplete input"),
            ("SELECT * FROM a JOIN", "incomplete input"),
        ]:
            self.assert_error(sql, message)


class IndexTest(ParserTestCase):
    def test_create_index(self):
        a, b = IndexColumn("a"), IndexColumn("b", "nocase", True)
        for sql, expected in [
            ("CREATE INDEX i ON t(a)", CreateIndex("i", "t", (a,))),
            ("create unique index i on t (a);", CreateIndex("i", "t", (a,), True)),
            ("CREATE INDEX IF NOT EXISTS i ON t(a, b COLLATE nocase DESC)", CreateIndex("i", "t", (a, b), False, True)),
            ("CREATE INDEX i ON t(a ASC)", CreateIndex("i", "t", (a,))),
        ]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_drop_index(self):
        for sql, expected in [("DROP INDEX i", DropIndex("i")), ("drop index if exists i;", DropIndex("i", True))]:
            with self.subTest(sql=sql):
                self.assertEqual(parse_stmt(sql), expected)

    def test_errors(self):
        for sql, near in [
            ("CREATE INDEX i ON t()", ")"), ("CREATE INDEX i t(a)", "t"), ("CREATE INDEX i ON t(a b)", "b"),
            ("CREATE INDEX i ON t(a) WHERE a", "WHERE"), ("DROP INDEX i j", "j"), ("CREATE UNIQUE TABLE t(a)", "TABLE"),
        ]:
            self.assert_error(sql, f'near "{near}": syntax error')
        for sql in ["CREATE INDEX", "CREATE INDEX i ON", "CREATE INDEX i ON t(", "DROP INDEX", "DROP INDEX IF"]:
            self.assert_error(sql, "incomplete input")
