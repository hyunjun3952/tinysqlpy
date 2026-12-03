import contextlib
import itertools
import os
import random
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import unittest
from typing import Any, override
from unittest.mock import patch

from tinysqlpy.binder import children
from tinysqlpy.database import Database
from tinysqlpy.errors import SQLError
from tinysqlpy.nodes import Literal, Star
from tinysqlpy.pager import JOURNAL_MAGIC
from tinysqlpy.table import Table

SETUP = ["CREATE TABLE t(a, b DEFAULT 10)", "INSERT INTO t VALUES (1, 'x'), (2, NULL)", "INSERT INTO t(a) VALUES (3)"]


def typed(rows):
    """1, 1.0 and '1' are different SQL values, so types are compared too."""
    return [[(type(value), value) for value in row] for row in rows]


class DatabaseTestCase(unittest.TestCase):
    setup = SETUP

    def database(self, statements=None):
        database = Database()
        for sql in self.setup if statements is None else statements: database.execute(sql)
        return database

    def assert_rows(self, cases):
        database = self.database()
        for sql, expected in cases:
            with self.subTest(sql=sql):
                self.assertEqual(database.execute(sql), expected)

    def assert_error(self, sql, message):
        with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, re.escape(message)):
            self.database().execute(sql)

    def assert_like_sqlite(self, sql):
        """The same rows, or the same error message, as SQLite after the same setup."""
        database, reference = self.database(), sqlite3.connect(":memory:")
        self.addCleanup(reference.close)
        for statement in self.setup: reference.execute(statement)
        with self.subTest(sql=sql):
            try: expected = reference.execute(sql).fetchall()
            except sqlite3.Error as error:
                with self.assertRaisesRegex(SQLError, f"^{re.escape(str(error))}$"): database.execute(sql)
                return
            self.assertEqual(typed(database.execute(sql) or []), typed(expected))
            everything = "SELECT rowid, * FROM t"
            self.assertEqual(typed(database.execute(everything)), typed(reference.execute(everything).fetchall()))

    def count_scans(self):
        scans: list[tuple[str, object]] = []
        original = Table.scan

        def counting(table, key=None):
            scans.append((table.name, key))
            return original(table, key)
        return scans, patch.object(Table, "scan", counting)


class SelectTest(DatabaseTestCase):
    def test_rows(self):
        self.assert_rows([
            ("SELECT * FROM t", [(1, "x"), (2, None), (3, 10)]), ("SELECT a + 1 FROM t WHERE a > 1", [(3,), (4,)]),
            ("SELECT a FROM t WHERE b", [(3,)]), ("SELECT a FROM t WHERE b IS NULL", [(2,)]),
            ("SELECT * FROM t WHERE 0", []), ("SELECT 1 + 2", [(3,)]), ("SELECT 1 WHERE NULL", []),
        ])

    def test_names(self):
        for sql in [
            "SELECT A, T.b, main.t.a, rowid, _ROWID_, oid FROM T", 'SELECT "a", [b], `a` FROM t',
            'SELECT "zz", true, FALSE FROM t', "SELECT a + 1 AS n FROM t WHERE n > 2",
            'SELECT a AS n FROM t WHERE "n" = 2', "SELECT b AS a FROM t WHERE a = 2",
            "SELECT *, a, * FROM t", "SELECT a FROM t WHERE a IS TRUE", "SELECT a FROM t WHERE b IS NOT FALSE",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in [
            "SELECT * FROM nope", "SELECT x FROM nope", "SELECT x FROM t", "SELECT t.x FROM t", "SELECT u.a FROM t",
            "SELECT [zz] FROM t", "SELECT * FROM t WHERE x", "SELECT *", "SELECT a", 'SELECT t."zz" FROM t', "SELECT x, *",
        ]:
            self.assert_like_sqlite(sql)

    def test_columns_are_checked_on_an_empty_table(self):
        with self.assertRaisesRegex(SQLError, "no such column: x"):
            self.database(["CREATE TABLE t(a)"]).execute("SELECT x FROM t")


class OrderByTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a, b TEXT COLLATE nocase, c)",
        "INSERT INTO t VALUES (2, 'b', 'x'), (1, 'C', x'00'), (NULL, 'a', 5), (3, 'B', NULL), (2.5, 'd', 1.5)",
    ]

    def test_order(self):
        for sql in [
            "SELECT a FROM t ORDER BY a", "SELECT a FROM t ORDER BY a ASC", "SELECT a FROM t ORDER BY a DESC",
            "SELECT a FROM t ORDER BY a NULLS FIRST", "SELECT a FROM t ORDER BY a NULLS LAST",
            "SELECT a FROM t ORDER BY a DESC NULLS FIRST", "SELECT a FROM t ORDER BY a DESC NULLS LAST",
            "SELECT c FROM t ORDER BY c", "SELECT a FROM t ORDER BY b, a", "SELECT a FROM t ORDER BY b, a DESC",
            "SELECT a FROM t ORDER BY b DESC, a", "SELECT b FROM t ORDER BY b", "SELECT b FROM t ORDER BY +b",
            "SELECT b FROM t ORDER BY b || ''", "SELECT b FROM t ORDER BY b COLLATE binary",
            "SELECT a FROM t ORDER BY rowid DESC", "SELECT a FROM t WHERE a > 1 ORDER BY t.a", "SELECT 1 ORDER BY 1",
        ]:
            self.assert_like_sqlite(sql)

    def test_result_columns(self):
        for sql in [
            "SELECT a AS b, b AS a FROM t ORDER BY a", "SELECT a AS b, b AS a FROM t ORDER BY +a",
            'SELECT a AS n FROM t ORDER BY "N" DESC', "SELECT a AS n FROM t ORDER BY n + 0 DESC",
            "SELECT a AS x, b AS x FROM t ORDER BY x", "SELECT b AS n FROM t ORDER BY n COLLATE binary",
            "SELECT b, a FROM t ORDER BY 2", "SELECT *, a FROM t ORDER BY 4 DESC", "SELECT b FROM t ORDER BY +1 DESC",
            "SELECT b FROM t ORDER BY - -1", "SELECT b FROM t ORDER BY (1) COLLATE binary", "SELECT b FROM t ORDER BY 1 + 0",
            "SELECT b FROM t ORDER BY true", "SELECT b COLLATE binary FROM t ORDER BY 1 COLLATE nocase",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in [
            "SELECT a FROM t ORDER BY x", "SELECT a FROM t ORDER BY 0", "SELECT a FROM t ORDER BY -1",
            "SELECT a, b FROM t ORDER BY 1, 3", "SELECT a FROM t ORDER BY a, a, 2", "SELECT a FROM t ORDER BY a, a, a, 2",
            f"SELECT a FROM t ORDER BY {'a, ' * 10}2", f"SELECT a FROM t ORDER BY {'a, ' * 20}2",
            "SELECT a FROM t ORDER BY a COLLATE nope", "SELECT 1 ORDER BY a",
        ]:
            self.assert_like_sqlite(sql)


class AggregateTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(g, a, b TEXT COLLATE nocase)",
        "INSERT INTO t VALUES (1, 10, 'x'), (1, 20, 'X'), (2, NULL, 'y'), (2.0, 5, NULL), (NULL, 7, 'z'), (NULL, 1.5, 'z')",
    ]

    def test_aggregates(self):
        for sql in [
            "SELECT count(*) FROM t", "SELECT count() FROM t", "SELECT count(a), count(b) FROM t", "SELECT COUNT(*) FROM t",
            "SELECT sum(a), total(a), avg(a), min(a), max(a) FROM t", "SELECT sum(g), total(g), avg(g) FROM t",
            "SELECT min(b), max(b) FROM t", "SELECT sum(b), total(b), avg(b) FROM t", "SELECT count(*) + 1, -sum(a) FROM t",
            "SELECT count(*) FROM t WHERE a > 100", "SELECT sum(a), total(a), avg(a), min(a), max(a) FROM t WHERE a > 100",
            "SELECT count(*), 1", "SELECT sum(1), max('a')", "SELECT a, count(*) FROM t WHERE a = 10",
            "SELECT count(*) AS n FROM t ORDER BY n", "SELECT count(*) FROM t LIMIT 0", "SELECT sum(a) COLLATE nocase FROM t",
        ]:
            self.assert_like_sqlite(sql)

    def test_group_by(self):
        for sql in [
            "SELECT g, count(*) FROM t GROUP BY g", "SELECT g, sum(a) FROM t GROUP BY g", "SELECT count(*) FROM t GROUP BY g",
            "SELECT g, count(*) FROM t GROUP BY g ORDER BY count(*) DESC, g", "SELECT b, count(*) FROM t GROUP BY b",
            "SELECT g + 1, max(a) FROM t GROUP BY g + 1",
            "SELECT g, b, count(*) FROM t GROUP BY g, b", "SELECT g AS k, count(*) FROM t GROUP BY k",
            "SELECT g, count(*) FROM t GROUP BY 1", "SELECT g, count(*) FROM t GROUP BY 1 ORDER BY 2 DESC, 1",
            "SELECT g, a FROM t GROUP BY g", "SELECT g FROM t GROUP BY g", "SELECT g, count(*) FROM t WHERE a > 1 GROUP BY g",
            "SELECT g, count(*) FROM t WHERE a > 100 GROUP BY g", "SELECT g, sum(a) FROM t GROUP BY g LIMIT 1 OFFSET 1",
            "SELECT g, count(*) FROM t GROUP BY g ORDER BY sum(a)", "SELECT min(a) + max(a) FROM t GROUP BY g",
            "SELECT b, count(*) FROM t GROUP BY b COLLATE binary", "SELECT g FROM t GROUP BY g, g",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in [
            "SELECT sum(*) FROM t", "SELECT sum() FROM t", "SELECT sum(a, g) FROM t", "SELECT count(a, g) FROM t",
            "SELECT nope(*) FROM t", "SELECT nope(a) FROM t", "SELECT sum(x) FROM t", "SELECT sum(count(*)) FROM t",
            "SELECT a FROM t WHERE count(*) > 1", "SELECT a FROM t GROUP BY count(*)",
            "SELECT a FROM t GROUP BY 0", "SELECT a FROM t GROUP BY 2", "SELECT count(*) AS n FROM t GROUP BY n",
            "SELECT count(*) FROM t GROUP BY 1", "SELECT g FROM t GROUP BY x", "SELECT a FROM t LIMIT count(*)",
            "INSERT INTO t(a) VALUES (count(*))", "UPDATE t SET a = sum(a)", "DELETE FROM t WHERE count(*)",
            "SELECT count(*) FROM t WHERE count(*) > 1", "SELECT sum(a) FROM t WHERE sum(a) > 1",
            "SELECT 1 FROM t WHERE max(a) > 1", "SELECT count(*) AS n FROM t WHERE n > 1",
            "SELECT count(*) FROM t JOIN t AS u ON count(*)",
            "SELECT a FROM t JOIN t AS u ON count(*) ORDER BY max(a)", "SELECT a FROM t WHERE count(*) ORDER BY 1",
        ]:
            self.assert_like_sqlite(sql)

    def test_misuse_in_create_table(self):
        for body in ["CHECK (count(*) > 1)", "DEFAULT (sum(1))", "AS (max(1))"]:
            with self.subTest(body=body), self.assertRaisesRegex(SQLError, r"misuse of aggregate function \w+\(\)"):
                self.database().execute(f"CREATE TABLE u(x, a {body})")
        with self.assertRaisesRegex(SQLError, r"misuse of aggregate: count\(\)"):
            self.database().execute("SELECT count(*) AS n FROM t WHERE n > 1")

    def test_integer_overflow(self):
        database = self.database(["CREATE TABLE u(a)", "INSERT INTO u VALUES (9223372036854775807), (1)"])
        with self.assertRaisesRegex(SQLError, "integer overflow"): database.execute("SELECT sum(a) FROM u")
        self.assertEqual(database.execute("SELECT total(a) FROM u"), [(9.223372036854776e18,)])


class BareColumnTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(g, a, b TEXT COLLATE nocase)",
        "INSERT INTO t VALUES (1, 5, 'first'), (1, 5, 'second'), (1, 2, 'low1'), (1, 2, 'low2'), (1, NULL, 'nul'), "
        "(2, NULL, 'n1'), (3, 7, 'x'), (3, 9, 'Y'), (4, 1, 'p'), (4.0, 8, 'q')",
    ]

    def test_bare_columns_follow_min_and_max(self):
        for sql in [
            "SELECT max(a), b FROM t", "SELECT min(a), b FROM t", "SELECT max(a), max(a), b, a FROM t",
            "SELECT max(a), count(*), sum(a), b FROM t", "SELECT max(a) + 1, b FROM t", "SELECT max(a * -1), b FROM t",
            "SELECT max(b), a FROM t", "SELECT min(b COLLATE binary), a FROM t",
            "SELECT g, max(a), b FROM t GROUP BY g", "SELECT g, min(a), b FROM t GROUP BY g",
            "SELECT g, max(a) FROM t GROUP BY g ORDER BY b", "SELECT max(a), b FROM t WHERE a IS NULL",
            "SELECT max(a), b FROM t WHERE 0", "SELECT max(a, 3), b FROM t", "SELECT b, count(*) FROM t GROUP BY g",
            "SELECT g + 1, g, max(a) FROM t GROUP BY g + 1", "SELECT g + 1, min(a) FROM t GROUP BY g + 1 ORDER BY g + 1 DESC",
            "SELECT max(a), b FROM t GROUP BY g ORDER BY max(a) DESC",
        ]:
            self.assert_like_sqlite(sql)


class RowValueTest(DatabaseTestCase):
    def test_misused(self):
        for sql in [
            "SELECT (1, 2)", "SELECT (1, 2) + 1", "SELECT abs((1, 2))", "SELECT (1, 2) = 1", "SELECT 1 = (1, 2)",
            "SELECT (1, 2) BETWEEN 1 AND 2", "SELECT 1 IN ((1, 2))", "SELECT (1, 2) = (1, 2, 3)", "SELECT -(1, 2)",
            "SELECT (1, 2) COLLATE nocase", "SELECT CAST((1, 2) AS INT)", "SELECT (1, 2) AND 1", "SELECT (1, 2) LIKE 'a'",
            "SELECT CASE WHEN (1, 2) THEN 1 END", "SELECT 1 FROM t WHERE (1, 2)", "SELECT 1 FROM t ORDER BY (1, 2)",
        ]:
            self.assert_like_sqlite(sql)

    def test_unsupported(self):
        for sql in ["SELECT (1, 2) = (1, 2)", "SELECT (1, 2) < (2, 3)", "SELECT (1, 2) IS (1, 2)", "SELECT (1, 2) IN ((1, 2))"]:
            self.assert_error(sql, "unsupported expression: Row")


class FunctionTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a, b TEXT, c REAL)",
        "INSERT INTO t VALUES (1, 'Hello', 2.5), (-7, '  pad  ', -0.5), (NULL, 'ÄbC', NULL), ('12', 'xyzxyz', 3),"
        "(x'4142', '', 1e30)",
    ]

    def test_scalar_functions(self):
        for sql in [
            "SELECT abs(a), abs(c), abs('-3'), abs('x'), abs(NULL) FROM t",
            "SELECT length(a), length(b), length(c), length(x'0041') FROM t",
            "SELECT lower(b), upper(b), lower(a), upper(NULL) FROM t",
            "SELECT typeof(a), typeof(b), typeof(c), typeof(NULL) FROM t",
            "SELECT substr(b, 2), substr(b, 2, 3), substr(b, -3), substr(b, -3, 2), substr(b, 0), substr(b, 0, 2) FROM t",
            "SELECT substr(b, 2, -1), substr(b, -1, -2), substr(b, 100), substr(b, -100, 101), substr(a, 1, 1),"
            "substring(b, 3) FROM t",
            "SELECT substr(x'414243', 2), substr(b, NULL), substr(b, 1, NULL), substr(12345, 2, 3) FROM t",
            "SELECT trim(b), ltrim(b), rtrim(b), trim(b, 'xy'), trim(b, ''), ltrim(b, 'H'), rtrim(b, 'lo'), trim(b, NULL) FROM t",
            "SELECT replace(b, 'l', 'L'), replace(b, '', 'q'), replace(b, 'xyz', ''), replace(a, 1, 2) FROM t",
            "SELECT instr(b, 'l'), instr(b, ''), instr(b, 'zz'), instr(x'414243', x'42'), instr(a, 2), instr(NULL, 'a') FROM t",
            "SELECT round(c), round(c, 1), round(c, 3), round(a), round(b), round(2.5), round(-2.5), round(0.5),"
            "round(-0.4) FROM t",
            "SELECT round(2.675, 2), round(1.005, 2), round(123.456, -1), round(1e15 + 0.5), round(5, 40), round(NULL, 1) FROM t",
            "SELECT coalesce(a, b, c), coalesce(NULL, NULL, 3), ifnull(a, 'n'), nullif(a, 1), nullif(1, 1.0),"
            "nullif(1, '1') FROM t",
            "SELECT iif(a > 0, 'pos', 'other'), iif(NULL, 1, 2), iif(a, b, c) FROM t",
            "SELECT min(a, 3), max(a, 3), min(b, c), max(1, 'a', x'00'), min(1, NULL), max(2, 2.0) FROM t",
            "SELECT ABS(a), Upper(b), COALESCE(a, 0) FROM t", "SELECT a FROM t WHERE length(b) > 3",
            "SELECT a FROM t ORDER BY abs(a), b",
            "SELECT 1 FROM t WHERE upper(b) = 'HELLO'", "SELECT length('a' || 'b'), abs(abs(-1)), lower(upper('x'))",
        ]:
            self.assert_like_sqlite(sql)

    def test_functions_inside_aggregates(self):
        for sql in [
            "SELECT sum(abs(a)), max(length(b)), count(upper(b)) FROM t", "SELECT round(avg(c), 1), abs(sum(a)) FROM t",
            "SELECT length(b), count(*) FROM t GROUP BY length(b)", "SELECT coalesce(max(a), 0) FROM t WHERE a > 100",
            "SELECT upper(b), sum(a) FROM t GROUP BY upper(b) ORDER BY abs(sum(a))", "SELECT max(a, 2), min(a) FROM t GROUP BY a",
        ]:
            self.assert_like_sqlite(sql)

    def test_cast(self):
        for target in ["INTEGER", "INT", "REAL", "TEXT", "BLOB", "NUMERIC", "VARCHAR(10)", "DOUBLE", "'int'"]:
            for sql in [f"SELECT cast(a AS {target}), cast(b AS {target}), cast(c AS {target}), cast(NULL AS {target}) FROM t"]:
                self.assert_like_sqlite(sql)
        for sql in [
            "SELECT cast('1e3' AS INTEGER), cast('1.9' AS INTEGER), cast(' 12abc' AS INTEGER), cast(-1.9 AS INTEGER)",
            "SELECT cast('9223372036854775808' AS INTEGER), cast(1e30 AS INTEGER), cast('0x10' AS INTEGER),"
            "cast('1.0' AS NUMERIC)",
            "SELECT cast('abc' AS REAL), cast(x'31' AS INTEGER), cast(5 AS TEXT), cast(1.0 AS TEXT),"
            "cast(1e100 AS TEXT), cast('a' AS BLOB)",
            "SELECT cast(cast(a AS TEXT) AS INTEGER) + 1 FROM t", "SELECT a FROM t WHERE cast(b AS INTEGER) = 0",
        ]:
            self.assert_like_sqlite(sql)

    def test_case(self):
        for sql in [
            "SELECT CASE WHEN a > 0 THEN 'pos' WHEN a < 0 THEN 'neg' ELSE 'zero' END FROM t",
            "SELECT CASE WHEN a > 0 THEN 'pos' END FROM t",
            "SELECT CASE a WHEN 1 THEN 'one' WHEN -7 THEN 'm' ELSE 'other' END FROM t",
            "SELECT CASE a WHEN NULL THEN 'null' ELSE 'else' END FROM t", "SELECT CASE b WHEN 'hello' THEN 1 ELSE 0 END FROM t",
            "SELECT CASE 1 WHEN 1.0 THEN 'x' END", "SELECT CASE '1' WHEN 1 THEN 'x' ELSE 'y' END",
            "SELECT CASE WHEN NULL THEN 1 ELSE 2 END",
            "SELECT CASE WHEN 'a' THEN 1 ELSE 2 END", "SELECT CASE WHEN 1 THEN 1 / 0 ELSE 5 END",
            "SELECT sum(CASE WHEN a > 0 THEN 1 ELSE 0 END), count(CASE WHEN a < 0 THEN 1 END) FROM t",
            "SELECT CASE WHEN count(*) > 3 THEN 'many' ELSE 'few' END FROM t",
            "SELECT a FROM t ORDER BY CASE WHEN a IS NULL THEN 0 ELSE 1 END, a",
            "SELECT CASE WHEN 1 THEN CASE WHEN 0 THEN 'a' ELSE 'b' END END",
            "SELECT a FROM t WHERE CASE WHEN a > 0 THEN 1 ELSE 0 END",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in [
            "SELECT abs() FROM t", "SELECT abs(a, b) FROM t", "SELECT abs(*) FROM t", "SELECT coalesce(a) FROM t",
            "SELECT substr(a) FROM t", "SELECT round(a, 1, 2) FROM t", "SELECT min() FROM t", "SELECT nope(a, b) FROM t",
            "SELECT abs(-9223372036854775807 - 1)", "SELECT cast(a) FROM t", "SELECT cast(a AS INT",
            "SELECT CASE END", "SELECT CASE WHEN 1 END", "SELECT CASE WHEN 1 THEN 2", "SELECT CASE a WHEN THEN 2 END FROM t",
            "SELECT cast(x AS INT) FROM t", "SELECT CASE WHEN x THEN 1 END FROM t",
        ]:
            self.assert_like_sqlite(sql)

class JoinTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a, b)", "INSERT INTO t VALUES (1, 'x'), (2, 'y'), (2, 'z'), (NULL, 'n'), (4, 'w')",
        "CREATE TABLE u(a, c)", "INSERT INTO u VALUES (1, 10), (2, 20), (2, 21), (3, 30), (NULL, 40)",
        "CREATE TABLE e(a)",
    ]

    def test_joins(self):
        for sql in [
            "SELECT t.a, b, c FROM t JOIN u ON t.a = u.a", "SELECT t.a, b, c FROM t INNER JOIN u ON t.a = u.a ORDER BY b, c",
            "SELECT t.b, u.c FROM t, u WHERE t.a = u.a ORDER BY 1, 2", "SELECT count(*) FROM t CROSS JOIN u",
            "SELECT t.b, u.c FROM t LEFT JOIN u ON t.a = u.a ORDER BY 1, 2",
            "SELECT t.b, u.c FROM t LEFT OUTER JOIN u ON t.a = u.a",
            "SELECT t.b, u.c FROM t LEFT JOIN u ON t.a = u.a WHERE u.c IS NULL",
            "SELECT t.b, u.c FROM t LEFT JOIN u ON t.a = u.a AND u.c > 20",
            "SELECT x.b, y.b FROM t x JOIN t AS y ON x.a = y.a AND x.b < y.b", "SELECT * FROM t JOIN u ON t.a = u.a",
            "SELECT t.*, c FROM t JOIN u ON t.a = u.a", "SELECT u.*, b FROM t JOIN u ON t.a = u.a", "SELECT * FROM t JOIN e",
            "SELECT * FROM t LEFT JOIN e ON 1", "SELECT t.a, count(*), sum(c) FROM t JOIN u ON t.a = u.a GROUP BY t.a",
            "SELECT count(*), max(c) FROM t LEFT JOIN u ON t.a = u.a", "SELECT t.rowid, u.rowid FROM t JOIN u ON t.a = u.a",
            "SELECT main.t.a, x.c FROM t JOIN u x ON t.a = x.a", "SELECT b FROM t JOIN u ON t.a = u.a ORDER BY c DESC LIMIT 2",
            "SELECT t.a + u.a AS s FROM t JOIN u ON t.a = u.a ORDER BY s, t.b",
            "SELECT t.b FROM t JOIN u ON t.rowid = u.rowid", "SELECT t.b, u.c FROM t, u, e",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in [
            "SELECT a FROM t JOIN u ON t.a = u.a", "SELECT rowid FROM t JOIN u", "SELECT z.a FROM t JOIN u",
            "SELECT t.a FROM t x JOIN u",
            "SELECT * FROM t JOIN nope", "SELECT nope.* FROM t JOIN u", "SELECT t.a FROM t JOIN u ON q = 1",
        ]:
            self.assert_like_sqlite(sql)

class IndexTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a, b TEXT COLLATE nocase, c)",
        "INSERT INTO t VALUES (1, 'x', 10), (2, 'Y', 20), (2, 'z', 30), (NULL, 'n', 40), (NULL, 'n', 50), (4, 'w', 60)",
        "CREATE INDEX ia ON t(a)", "CREATE UNIQUE INDEX ub ON t(c)", "CREATE UNIQUE INDEX uab ON t(a, b)",
    ]

    def test_writes(self):
        for sql in [
            "INSERT INTO t VALUES (1, 'X', 99)", "INSERT INTO t VALUES (9, 'q', 10)", "INSERT INTO t VALUES (NULL, 'n', 70)",
            "INSERT INTO t VALUES (5, 'a', 80), (5, 'A', 81)", "INSERT INTO t VALUES (5, 'a', 80), (6, 'A', 80)",
            "UPDATE t SET c = 20 WHERE c = 10", "UPDATE t SET c = c + 1", "UPDATE t SET c = c + 10",
            "UPDATE t SET a = 7 WHERE b = 'n'",
            "UPDATE t SET b = 'Z' WHERE c = 20", "UPDATE t SET b = 'X' WHERE c = 30", "UPDATE t SET rowid = rowid + 10",
            "DELETE FROM t WHERE a = 2", "DELETE FROM t", "DELETE FROM t WHERE c > 100",
        ]:
            self.assert_like_sqlite(sql)

    def test_statements(self):
        for sql in [
            "CREATE UNIQUE INDEX x ON t(a)", "CREATE INDEX ia ON t(b)", "CREATE INDEX IF NOT EXISTS ia ON t(b)",
            "CREATE INDEX t ON t(b)",
            "CREATE INDEX x ON nope(a)", "CREATE INDEX x ON t(zz)", "CREATE INDEX x ON t(b DESC, c COLLATE nocase)",
            "CREATE INDEX x ON t(b COLLATE nope)", "CREATE INDEX sqlite_x ON t(a)", "CREATE UNIQUE INDEX x ON t(b, c)",
            "DROP INDEX ia", "DROP INDEX nope", "DROP INDEX IF EXISTS nope", "DROP INDEX IA",
        ]:
            self.assert_like_sqlite(sql)


class IndexLookupTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(i INTEGER, s TEXT, n NUMERIC, b, c TEXT COLLATE nocase, r REAL)",
        "INSERT INTO t VALUES (1, 'a', 1, 'x', 'Ab', 1.0), (2, '2', '2', 2, 'ab', 2), (2, 'B', 2.5, '2', 'AB', 2.5)",
        "INSERT INTO t VALUES (NULL, NULL, NULL, NULL, NULL, NULL)",
        "INSERT INTO t VALUES (3, '3', 'z', x'01', 'c', 3), (3, 3, 3, 3.0, 'C', 3.0), (-1, '', '', '', '', -1)",
        "CREATE INDEX ii ON t(i)", "CREATE INDEX isn ON t(s, n)", "CREATE INDEX ib ON t(b)", "CREATE INDEX ic ON t(c)",
        "CREATE INDEX ir ON t(r DESC)", "CREATE INDEX inn ON t(n)",
        "CREATE TABLE u(i INTEGER, s TEXT, b)",
        "INSERT INTO u VALUES (1, 'a', 1), (2, '2', '2'), (3, 3, x'01'), (9, 'q', NULL), (2, 'B', 2)",
        "CREATE INDEX ui ON u(i)", "CREATE INDEX us ON u(s)", "CREATE INDEX ub ON u(b)",
    ]

    def test_lookups(self):
        for sql in [
            "SELECT rowid FROM t WHERE i = 2", "SELECT rowid FROM t WHERE i = '2'", "SELECT rowid FROM t WHERE i = 2.0",
            "SELECT rowid FROM t WHERE 3 = i", "SELECT rowid FROM t WHERE i = NULL", "SELECT rowid FROM t WHERE i = 'x'",
            "SELECT rowid FROM t WHERE s = '2'", "SELECT rowid FROM t WHERE s = 2", "SELECT rowid FROM t WHERE s = 3 AND n = 3",
            "SELECT rowid FROM t WHERE s = '3' AND n = '3'", "SELECT rowid FROM t WHERE n = 2",
            "SELECT rowid FROM t WHERE n = '2.0'",
            "SELECT rowid FROM t WHERE n = 'z'", "SELECT rowid FROM t WHERE b = 2", "SELECT rowid FROM t WHERE b = '2'",
            "SELECT rowid FROM t WHERE b = 3", "SELECT rowid FROM t WHERE b = x'01'", "SELECT rowid FROM t WHERE c = 'ab'",
            "SELECT rowid FROM t WHERE c = 'AB' COLLATE binary", "SELECT rowid FROM t WHERE c COLLATE binary = 'ab'",
            "SELECT rowid FROM t WHERE r = 2", "SELECT rowid FROM t WHERE r = '3'", "SELECT rowid FROM t WHERE r = -1 AND i = -1",
            "SELECT rowid FROM t WHERE i = 2 AND s = 'B'", "SELECT rowid FROM t WHERE i = 2 OR i = 3",
            "SELECT rowid FROM t WHERE i = s",
            "SELECT rowid FROM t WHERE i = 1 + 1", "SELECT rowid FROM t WHERE i IS 2",
            "SELECT rowid FROM t WHERE i = 2 AND rowid > 3",
        ]:
            self.assert_like_sqlite(f"{sql} ORDER BY rowid")

    def test_join_lookups(self):
        for sql in [
            "SELECT t.rowid, u.rowid FROM t JOIN u ON u.i = t.i",
            "SELECT t.rowid, u.rowid FROM t JOIN u ON t.i = u.i AND u.s = t.s",
            "SELECT t.rowid, u.rowid FROM t LEFT JOIN u ON u.i = t.i + 1", "SELECT t.rowid, u.rowid FROM t JOIN u ON u.s = t.s",
            "SELECT t.rowid, u.rowid FROM t JOIN u ON u.b = t.b", "SELECT t.rowid, u.rowid FROM t JOIN u ON u.i = t.n",
            "SELECT t.rowid, u.rowid FROM t, u WHERE u.i = t.i", "SELECT t.rowid, u.rowid FROM t JOIN u ON u.i = 2",
            "SELECT t.rowid, u.rowid FROM t LEFT JOIN u ON u.i = t.i AND u.s = 'B'",
            "SELECT t.rowid, u.rowid FROM t JOIN u ON u.i = u.b", "SELECT t.rowid, u.rowid FROM t JOIN u ON u.s = t.b",
            "SELECT t.rowid, u.rowid FROM t JOIN u ON u.s = t.c", "SELECT t.rowid, u.rowid FROM t JOIN u ON u.b = t.s",
            "SELECT t.rowid, u.rowid FROM t JOIN u ON u.s > t.s", "SELECT t.rowid, u.rowid FROM t JOIN u ON u.b <= t.b",
        ]:
            self.assert_like_sqlite(f"{sql} ORDER BY 1, 2")

    def test_lookups_avoid_full_scans(self):
        database = self.database()
        scans, counting = self.count_scans()
        with counting:
            database.execute("SELECT * FROM t WHERE i = 3")
            self.assertLessEqual(len(scans), 2)
            self.assertTrue(all(key is not None for _, key in scans))
            scans.clear()
            database.execute("SELECT * FROM t JOIN u ON u.i = t.i")
            self.assertEqual(sum(name == "u" and key is None for name, key in scans), 0)
            for sql in [
                "SELECT * FROM t JOIN u ON u.s = t.s", "SELECT * FROM t JOIN u ON u.b = t.b",
                "SELECT * FROM t JOIN u ON u.s > t.s",
            ]:
                scans.clear()
                database.execute(sql)
                with self.subTest(sql=sql): self.assertEqual(sum(name == "u" and key is None for name, key in scans), 0)
            scans.clear()
            database.execute("SELECT * FROM t WHERE i + 0 = 3")
            self.assertEqual(scans, [("t", None)])


class RangeLookupTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(i INTEGER, s TEXT, n NUMERIC, b, c TEXT COLLATE nocase, r REAL, k INTEGER)",
        "INSERT INTO t VALUES (-3, 'a', -3, 'x', 'Ab', -3, 1), (0, 'b', 0, 0, 'ab', 0, 1), (1, '1', 1, 1, 'AB', 1.5, 1)",
        "INSERT INTO t VALUES (2, '2', '2', '2', 'b', 2, 2), (2, 'B', 2.5, x'01', 'B', 2.5, 2), (3, '3', 3, 3.5, 'c', 3, 2)",
        "INSERT INTO t VALUES (5, 'z', 'z', NULL, 'C', 5, 3), (10, '10', 10, 'a', 'd', 10, 3)",
        "INSERT INTO t VALUES (NULL, NULL, NULL, NULL, NULL, NULL, 3)",
        "INSERT INTO t VALUES ('x', 'x', 'x', x'ff', 'x', 7, NULL), (2.5, 'y', 2.5, '', '', 2.5, 1)",
        "CREATE INDEX ii ON t(i)", "CREATE INDEX isn ON t(s, n)", "CREATE INDEX ib ON t(b)", "CREATE INDEX ic ON t(c)",
        "CREATE INDEX ir ON t(r DESC)", "CREATE INDEX ik ON t(k, i)",
        "CREATE TABLE u(i INTEGER, s TEXT)", "INSERT INTO u VALUES (0, 'a'), (2, 'b'), (3, '3'), (NULL, 'c'), (9, 'z')",
        "CREATE INDEX ui ON u(i)", "CREATE INDEX us ON u(s)",
    ]

    def test_ranges(self):
        for sql in [
            "i > 2", "i >= 2", "i < 2", "i <= 2", "2 < i", "2 >= i", "i > 1 AND i < 5", "i >= 1 AND i <= 3", "i > 3 AND i < 3",
            "i >= 2 AND i <= 2", "i > 2.5", "i >= 2.5", "i < 2.5", "i > '2'", "i > 'x'", "i < 'x'", "i > 'a'", "i < 'a'",
            "i > NULL", "i < NULL", "i > -100", "i < 100", "i > 100", "i < -100", "i > 1 + 1", "i > i", "i <= 2 AND i >= -3",
            "s >= 'b'", "s > 5", "s < 5", "s > '2'", "s <= '2' AND s > '1'", "s = 'a' AND n > 1", "s = '2' AND n <= 2.5",
            "s = '2' AND n >= 2 AND n < 3", "s = 'B' AND n > 'a'", "n > 2", "n > '2'", "n < 2.5", "n >= 'x'",
            "b > 1", "b > 'a'", "b >= x'01'", "b < x'01'", "b > NULL", "b <= 2", "b > ''", "c > 'ab'", "c >= 'AB'", "c < 'b'",
            "c > 'AB' COLLATE binary", "c COLLATE binary > 'AB'", "c COLLATE nocase <= 'ab'", "c > 'b' COLLATE rtrim",
            "r > 1", "r <= 2.5", "r > '1'", "r >= 10", "r < 0", "k = 1 AND i > 0", "k = 2 AND i >= 2 AND i < 3",
            "k > 1 AND i > 0",
            "k = 3 AND i < 6", "k = 1 AND i > 'a'", "i < 3 OR i > 5", "NOT i > 2", "i > 2 AND s > 'a'", "rowid > 3", "i > rowid",
            "i BETWEEN 1 AND 3",
        ]:
            self.assert_like_sqlite(f"SELECT rowid FROM t WHERE {sql} ORDER BY rowid")

    def test_join_ranges(self):
        for sql in [
            "SELECT t.rowid, u.rowid FROM t JOIN u ON u.i > t.i", "SELECT t.rowid, u.rowid FROM t JOIN u ON u.i <= t.i + 1",
            "SELECT t.rowid, u.rowid FROM t JOIN u ON t.i < u.i AND u.i < 5",
            "SELECT t.rowid, u.rowid FROM t LEFT JOIN u ON u.i >= t.k AND u.s > 'a'",
            "SELECT t.rowid, u.rowid FROM t JOIN u ON u.s > t.s", "SELECT t.rowid, u.rowid FROM t, u WHERE u.i > t.n",
            "SELECT t.rowid, u.rowid FROM t JOIN u ON u.i > t.b",
        ]:
            self.assert_like_sqlite(f"{sql} ORDER BY 1, 2")

    def test_ranges_avoid_full_scans(self):
        database = self.database()
        scans, counting = self.count_scans()
        with counting:
            for sql in [
                "SELECT * FROM t WHERE i > 3", "SELECT * FROM t WHERE 3 >= i AND i > 0", "SELECT * FROM t WHERE k = 2 AND i < 3",
                "SELECT * FROM t WHERE s > 'a' AND s <= 'z'",
            ]:
                with self.subTest(sql=sql):
                    scans.clear()
                    database.execute(sql)
                    self.assertTrue(scans and all(key is not None for _, key in scans))
            for sql in [
                "SELECT * FROM t WHERE r > 1", "SELECT * FROM t WHERE i > i + 1 OR i < 0",
                "SELECT * FROM t WHERE c > 'a' COLLATE binary",
            ]:
                with self.subTest(sql=sql):
                    scans.clear()
                    database.execute(sql)
                    self.assertEqual(scans, [("t", None)])


class RowidLookupJoinTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a, r REAL, s TEXT COLLATE rtrim)",
        "INSERT INTO t VALUES (1, 1.0, '1'), (2, 2.5, '2 '), ('2', 3, '3'), (1.0, NULL, 'x'), (1.5, 4, NULL), (NULL, 9, '4')",
        "INSERT INTO t VALUES ('x', 1, '1  '), (x'01', 2, '5'), ('3 ', 3, ' 3'), (9223372036854775808, 4, '0'), (-1, 0, '')",
        "CREATE TABLE g(gid INTEGER PRIMARY KEY, label TEXT)", "INSERT INTO g VALUES (1, 'a'), (2, 'b'), (3, 'c'), (4, 'd')",
        "CREATE TABLE h(x, y)", "INSERT INTO h VALUES ('p', 1), ('q', 2), ('r', 3)",
    ]

    def test_join_lookups(self):
        for sql in [
            "SELECT t.rowid, g.label FROM t JOIN g ON t.a = g.gid", "SELECT t.rowid, g.label FROM t JOIN g ON g.gid = t.a",
            "SELECT t.rowid, g.label FROM t JOIN g ON g.rowid = t.a", "SELECT t.rowid, g.label FROM t LEFT JOIN g ON g.gid = t.a",
            "SELECT t.rowid, g.label FROM t JOIN g ON g.gid = t.r", "SELECT t.rowid, g.label FROM t JOIN g ON g.gid = t.s",
            "SELECT t.rowid, g.label FROM t JOIN g ON t.s = g.gid",
            "SELECT t.rowid, g.label FROM t LEFT JOIN g ON g.gid = t.s",
            "SELECT t.rowid, g.label FROM t JOIN g ON g.gid = t.a + 1",
            "SELECT t.rowid, g.label FROM t JOIN g ON g.gid = 2", "SELECT t.rowid, g.label FROM t LEFT JOIN g ON g.gid = NULL",
            "SELECT t.rowid, g.label FROM t JOIN g ON g.gid = t.a AND g.label = 'b'",
            "SELECT t.rowid, g.label FROM t LEFT JOIN g ON g.gid = t.a AND g.label = 'b'",
            "SELECT t.rowid, g.label FROM t, g WHERE g.gid = t.a", "SELECT t.rowid, h.x FROM t JOIN h ON h.rowid = t.a",
            "SELECT t.rowid, h.x FROM t LEFT JOIN h ON h.rowid = t.r", "SELECT t.rowid, h.x FROM t JOIN h ON h.y = t.a",
            "SELECT t.rowid, g.label FROM t JOIN g ON g.gid = t.a COLLATE nocase",
            "SELECT t.rowid, g.label FROM t JOIN g ON g.gid = t.a COLLATE rtrim",
        ]:
            self.assert_like_sqlite(f"{sql} ORDER BY 1, 2")

    def test_lookups_avoid_full_scans(self):
        database = self.database()
        scans, counting = self.count_scans()
        with counting:
            for sql in [
                "SELECT * FROM t JOIN g ON g.gid = t.a", "SELECT * FROM t LEFT JOIN g ON t.r = g.rowid",
                "SELECT * FROM t JOIN g ON t.s = g.gid",
            ]:
                with self.subTest(sql=sql):
                    scans.clear()
                    database.execute(sql)
                    self.assertEqual(sum(name == "g" and key is None for name, key in scans), 0)
            scans.clear()
            database.execute("SELECT * FROM t JOIN g ON g.gid + 0 = t.a")
            self.assertEqual(sum(name == "g" and key is None for name, key in scans), 1)


class HashJoinTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a, r REAL, s TEXT COLLATE nocase, b BLOB)",
        "INSERT INTO t VALUES (1, 1.0, 'A', x'01'), (2, 2.5, 'b', NULL), ('2', 3, 'B ', x'02')",
        "INSERT INTO t VALUES (1.0, NULL, 'x', x'01'), (NULL, 9, NULL, NULL)",
        "INSERT INTO t VALUES ('x', 1, 'a', x'03'), (3, 3, 'c', x'02'), (1, 2.5, 'A', x'01')",
        "CREATE TABLE u(i INTEGER, n NUMERIC, s TEXT, b BLOB)",
        "INSERT INTO u VALUES (1, 1, 'a', x'01'), (2, '2', 'B', x'02'), ('2', 2.5, 'c', NULL)",
        "INSERT INTO u VALUES (NULL, NULL, NULL, NULL), (1, 3, 'A', x'01')",
        "INSERT INTO u VALUES (3, 3.0, 'b', x'03'), (1, 1, 'a', x'01')",
    ]

    def test_hash_joins(self):
        for sql in [
            "JOIN u ON u.i = t.a", "JOIN u ON t.a = u.i",
            "JOIN u ON u.n = t.a", "JOIN u ON u.n = t.r",
            "JOIN u ON u.s = t.s", "JOIN u ON t.s = u.s",
            "JOIN u ON u.s = t.s COLLATE binary", "JOIN u ON u.b = t.b",
            "JOIN u ON u.i = t.s", "JOIN u ON u.s = t.a",
            "JOIN u ON u.i = t.a + 1", "JOIN u ON u.i = u.n",
            "LEFT JOIN u ON u.i = t.a", "LEFT JOIN u ON u.s = t.s AND u.i > 1",
            "JOIN u ON u.i = t.a AND u.s = t.s", "SELECT t.rowid, u.rowid FROM t, u WHERE u.i = t.a",
            "JOIN u ON u.i = t.a OR u.s = t.s", "JOIN u ON u.i IS t.a",
            "JOIN u ON u.rowid = t.r", "JOIN u ON u.i = NULL",
        ]:
            with self.subTest(sql=sql): self.assert_like_sqlite(f"SELECT t.rowid, u.rowid FROM t {sql} ORDER BY 1, 2")

    def test_inner_table_is_scanned_once(self):
        database = self.database()
        scans, counting = self.count_scans()
        with counting:
            for sql in ["SELECT * FROM t JOIN u ON u.i = t.a", "SELECT * FROM t LEFT JOIN u ON u.s = t.s"]:
                with self.subTest(sql=sql):
                    scans.clear()
                    database.execute(sql)
                    self.assertEqual(sum(name == "u" and key is None for name, key in scans), 1)


class LimitTest(DatabaseTestCase):
    def test_limit(self):
        for clause in [
            "LIMIT 2", "LIMIT 0", "LIMIT -1", "LIMIT 100", "LIMIT 2 OFFSET 1", "LIMIT 1, 2", "LIMIT -1 OFFSET 2",
            "LIMIT 2 OFFSET -5", "LIMIT 2 OFFSET 100", "LIMIT 9223372036854775807 OFFSET 1", "LIMIT 1 + 1", "LIMIT '2'",
            "LIMIT 2.0", "LIMIT true", "ORDER BY a DESC LIMIT 2", "WHERE a > 1 ORDER BY a DESC LIMIT 1 OFFSET 1",
        ]:
            self.assert_like_sqlite(f"SELECT a FROM t {clause}")
        for sql in ["SELECT 1 LIMIT 1", "SELECT 1 LIMIT 0", "SELECT 1 LIMIT 1 OFFSET 1"]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for clause in [
            "LIMIT 2.5", "LIMIT NULL", "LIMIT 'x'", "LIMIT x'32'", "LIMIT 1 OFFSET NULL", "LIMIT 1 OFFSET 1.5", "LIMIT a",
            "LIMIT 1 OFFSET a", "LIMIT x", "LIMIT 9223372036854775808",
        ]:
            self.assert_like_sqlite(f"SELECT a FROM t {clause}")
        self.assert_like_sqlite("SELECT a AS n FROM t LIMIT n")

    def test_skipped_rows_are_not_evaluated(self):
        self.assert_rows([("SELECT 'q' LIKE 'q' ESCAPE b FROM t LIMIT 1", [(1,)])])


class InsertTest(DatabaseTestCase):
    def test_insert(self):
        for sql in [
            "INSERT INTO T(B, A) VALUES (1, 2), (3, 4)", "INSERT INTO t(a, a) VALUES (7, 8)", "INSERT INTO t(b) VALUES (1)",
            'INSERT INTO t VALUES ("text", true)', "INSERT INTO t VALUES (1 + 1, 'a' || 'b')",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in [
            "INSERT INTO nope VALUES (1)", "INSERT INTO t(x) VALUES (1, 2)", "INSERT INTO T VALUES (1)",
            "INSERT INTO t(a) VALUES (1, 2)", "INSERT INTO t VALUES (a, 1)", "INSERT INTO t VALUES (1, 2), (3, x)",
            "INSERT INTO t VALUES (x)", "INSERT INTO t(a) VALUES (x, 1)", "INSERT INTO t(zz) VALUES (x)",
        ]:
            self.assert_like_sqlite(sql)

    def test_not_null_keeps_no_row(self):
        database = self.database(["CREATE TABLE T(A NOT NULL, b NOT NULL DEFAULT (1 / 0))"])
        for sql, column in [("INSERT INTO t VALUES (1, 2), (NULL, 3)", "A"), ("INSERT INTO t(a) VALUES (1)", "b")]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, f"NOT NULL constraint failed: T.{column}"):
                database.execute(sql)
        self.assertEqual(database.execute("SELECT * FROM t"), [])

    def test_rowid(self):
        for sql in [
            "INSERT INTO t(rowid) VALUES (9), (NULL), (-1), (NULL)", "INSERT INTO t(oid, a) VALUES ('7', 1)",
            "INSERT INTO t(_rowid_) VALUES (8.0)", "INSERT INTO t(rowid, rowid) VALUES (5, 6)",
            "INSERT INTO t(rowid) VALUES (1)", "INSERT INTO t(rowid) VALUES (9), (9)", "INSERT INTO t(rowid) VALUES (1.5)",
            "INSERT INTO t(rowid) VALUES ('a')", "INSERT INTO t(rowid) VALUES (x'31')",
            "INSERT INTO t(rowid) VALUES (-9223372036854775808.0)",
        ]:
            self.assert_like_sqlite(sql)

    def test_largest_rowid(self):
        largest = 9223372036854775807
        database = self.database(["CREATE TABLE t(a)", f"INSERT INTO t(rowid) VALUES ({largest}), (5)"])
        with patch("random.randint", side_effect=[largest, 5, 7, 7, 3]): database.execute("INSERT INTO t VALUES (1), (2)")
        self.assertEqual(database.execute("SELECT rowid, a FROM t"), [(3, 2), (5, None), (7, 1), (largest, None)])
        with patch("random.randint", return_value=5), self.assertRaisesRegex(SQLError, "database or disk is full"):
            database.execute("INSERT INTO t VALUES (3)")

    def test_defaults_take_the_column_affinity(self):
        database = self.database(["CREATE TABLE u(a TEXT DEFAULT 1, b INT DEFAULT '2', c)"])
        database.execute("INSERT INTO u(c) VALUES (0), (1)")
        self.assertEqual(typed(database.execute("SELECT * FROM u")), typed([("1", 2, 0), ("1", 2, 1)]))

    def test_unsupported(self):
        self.assert_error("INSERT INTO t VALUES (?, 1)", "unsupported expression: Param")


class AffinityTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(i INTEGER, s TEXT, r REAL, n NUMERIC, b)",
        "INSERT INTO t VALUES (1, 1, 1, 1, 1), ('2', 2.5, '2', '2.0', '2')",
    ]

    def test_stored_values(self):
        for value in [
            "NULL", "3", "3.0", "3.5", "' 3 '", "'3.0'", "'1e3'", "'3abc'", "''", "'0x10'", "x'31'", "-0.0", "1e999",
            "'9223372036854775807'", "'9223372036854775808'",
        ]:
            self.assert_like_sqlite(f"INSERT INTO t VALUES ({', '.join([value] * 5)})")

    def test_comparisons(self):
        for condition in [
            "i = '1'", "'2' = i", "s = 1", "r = '1'", "n = '2'", "b = '1'", "b = 1", "rowid = '1'", "i = s", "s = b", "i IS '1'",
            "i < '2'", "+i = '1'", "i + 0 = '1'", "'1' = 1",
        ]:
            self.assert_like_sqlite(f"SELECT rowid FROM t WHERE {condition}")
        self.assert_like_sqlite("SELECT i AS x FROM t WHERE x = '1'")

    def test_predicates(self):
        for condition in [
            "i IN ('1')", "'1' IN (i)", "s IN (1)", "b IN ('1')", "rowid IN ('2', 3)", "+i IN ('1')", "i NOT IN ('1', NULL)",
            "i BETWEEN '1' AND '1'", "s BETWEEN 1 AND 2", "'2' BETWEEN i AND r", "i LIKE '1'", "r LIKE '2.%'", "s GLOB '2*'",
        ]:
            self.assert_like_sqlite(f"SELECT rowid FROM t WHERE {condition}")

    def test_type_names(self):
        for type_name in [
            "BIGINT", "VARCHAR(10)", "CLOB", "BLOB", "DOUBLE PRECISION", "FLOATING POINT", "DECIMAL(10, 5)", "DATE",
        ]:
            database = self.database([f"CREATE TABLE u(a {type_name})", "INSERT INTO u VALUES ('7'), (7)"])
            reference = sqlite3.connect(":memory:")
            self.addCleanup(reference.close)
            reference.execute(f"CREATE TABLE u(a {type_name})"); reference.execute("INSERT INTO u VALUES ('7'), (7)")
            with self.subTest(type_name=type_name):
                select = "SELECT a FROM u"
                self.assertEqual(typed(database.execute(select)), typed(reference.execute(select).fetchall()))


class CollationTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(n TEXT COLLATE NOCASE, r COLLATE rtrim, b)",
        "INSERT INTO t VALUES ('abc', 'abc  ', 'ABC'), ('ABD', 'abd', 'abd')",
    ]

    def test_comparisons(self):
        for condition in [
            "n = 'ABC'", "'ABC' = n", "+n = 'ABC'", "n || '' = 'ABC'", "r = 'abc'", "b = 'abc'", "n = b", "b = n", "r = b",
            "n = r", "b = 'abc' COLLATE nocase", "n = 'ABC' COLLATE binary", "n IN ('ABC')", "'ABC' IN (n)", "n < 'ABD'",
            "n BETWEEN 'ABC' AND 'ABC'", "'abc' BETWEEN n AND b", "n IS 'ABC'", "n LIKE 'abc'", "n GLOB 'abc'",
        ]:
            self.assert_like_sqlite(f"SELECT rowid FROM t WHERE {condition}")
        self.assert_like_sqlite("SELECT n AS x FROM t WHERE x = 'ABC'")

    def test_errors(self):
        for sql in ["CREATE TABLE u(a COLLATE nope)", "SELECT rowid FROM t WHERE n = 'a' COLLATE nope"]:
            self.assert_like_sqlite(sql)


class ConstraintTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(id INTEGER PRIMARY KEY NOT NULL DEFAULT 7, name TEXT UNIQUE COLLATE nocase, "
        "n INT CONSTRAINT positive CHECK (n > 0), m CHECK ( m < id + 100 ), u UNIQUE)",
        "INSERT INTO t VALUES (5, 'a', 1, 1, 1), (2, 'b', 2, 2, NULL)",
    ]

    def test_insert(self):
        for sql in [
            "INSERT INTO t(name) VALUES ('c'), ('d')", "INSERT INTO t VALUES (NULL, NULL, NULL, NULL, NULL)",
            "INSERT INTO t(id, u) VALUES (1, NULL), (9, NULL), (NULL, '1')", "INSERT INTO t(rowid, id) VALUES (20, 30)",
            "INSERT INTO t(id, rowid) VALUES (20, 30)", "INSERT INTO t(id) VALUES ('11')",
        ]:
            self.assert_like_sqlite(sql)

    def test_violations(self):
        for sql in [
            "INSERT INTO t(id) VALUES (5)", "INSERT INTO t(rowid) VALUES (2)", "INSERT INTO t(id) VALUES (8), (8)",
            "INSERT INTO t(id) VALUES ('x')", "INSERT INTO t(name) VALUES ('A')", "INSERT INTO t(name) VALUES ('c'), ('C')",
            "INSERT INTO t(u) VALUES (1.0)", "INSERT INTO t(n) VALUES (1), (0)", "INSERT INTO t(n) VALUES ('-1')",
            "INSERT INTO t(m) VALUES (1000)",
        ]:
            self.assert_like_sqlite(sql)

    def test_rows_are_returned_in_rowid_order(self):
        self.assert_rows([("SELECT id, rowid FROM t", [(2, 2), (5, 5)])])

    def test_primary_key_rejects_null(self):
        for type_name in ["", "TEXT", "INT"]:
            database = self.database([f"CREATE TABLE u(a {type_name} PRIMARY KEY)"])
            with self.subTest(type_name=type_name), self.assertRaisesRegex(SQLError, "NOT NULL constraint failed: u.a"):
                database.execute("INSERT INTO u VALUES (NULL)")

    def test_create_errors(self):
        for sql in ["CREATE TABLE u(a PRIMARY KEY, b PRIMARY KEY)", "CREATE TABLE u(a CHECK (x > 0))"]:
            self.assert_like_sqlite(sql)
        self.assert_error("CREATE TABLE u(a CHECK (?))", "unsupported expression: Param")


class GeneratedColumnTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(total INT AS (twice + a) STORED NOT NULL CHECK (total < 100), a, "
        "twice TEXT AS (a * 2) UNIQUE, id INTEGER PRIMARY KEY, next AS (id + 1))",
        "INSERT INTO t VALUES (1, NULL), ('2', 7)",
    ]

    def test_insert(self):
        for sql in [
            "INSERT INTO t VALUES (3, NULL)", "INSERT INTO t(a) VALUES (4), (5)", "INSERT INTO t(id, a) VALUES (20, 6)",
            "SELECT total FROM t WHERE twice = 2",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in [
            "INSERT INTO t(TOTAL) VALUES (1)", "INSERT INTO t VALUES (1, 2, 3)", "INSERT INTO t(a) VALUES (1)",
            "INSERT INTO t(a) VALUES (NULL)", "INSERT INTO t(a) VALUES (50)", "CREATE TABLE u(a AS (1) DEFAULT 2, b)",
            "CREATE TABLE u(a AS (1) PRIMARY KEY, b)", "CREATE TABLE u(a AS (1))", "CREATE TABLE u(a AS (a), b)",
            "CREATE TABLE u(a AS (x), b)", "CREATE TABLE u(a AS (rowid), b)",
        ]:
            self.assert_like_sqlite(sql)

    def test_loop(self):
        self.assert_error("CREATE TABLE u(a AS (b), b AS (c IN (a)), c)", "generated column loop on ")


class FileTestCase(DatabaseTestCase):
    @override
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "test.db")

    def file_database(self, statements=()):
        database = Database(self.path)
        self.addCleanup(database.close)
        for sql in statements: database.execute(sql)
        return database

    def sqlite(self, *statements):
        connection = sqlite3.connect(self.path, isolation_level=None)
        try: return [connection.execute(sql).fetchall() for sql in statements]
        finally: connection.close()

    def assert_file(self, database, queries):
        self.assertEqual(self.sqlite("PRAGMA integrity_check"), [[("ok",)]])
        for sql, expected in zip(queries, self.sqlite(*queries), strict=True):
            with self.subTest(sql=sql):
                self.assertEqual(typed(database.execute(sql)), typed(expected))

    def assert_script_like_sqlite(self, path, script):
        if path and os.path.exists(path): os.remove(path)
        database, reference = Database(path), sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(database.close); self.addCleanup(reference.close)
        for sql in self.setup: database.execute(sql); reference.execute(sql)
        for step, sql in enumerate(script):
            with self.subTest(path=path, step=step, sql=sql):
                try: expected = reference.execute(sql).fetchall()
                except sqlite3.Error as error:
                    with self.assertRaisesRegex(SQLError, f"^{re.escape(str(error))}$"): database.execute(sql)
                else: self.assertEqual(database.execute(sql) or [], expected)
                self.assertEqual(database.in_transaction, reference.in_transaction)
        database.close()


class FileTest(FileTestCase):
    statements = [
        "CREATE TABLE t(id INTEGER PRIMARY KEY, r REAL, s TEXT COLLATE nocase DEFAULT 'd', v AS (r * 2), "
        "w TEXT AS (v || s) STORED, b CHECK (b IS NULL OR b <> 0))",
        "create table if not exists [other table](a, b NOT NULL DEFAULT 3);",
        "INSERT INTO t(r, s, b) VALUES (1, 'x', x'00ff'), (2.5, NULL, -1), (NULL, 'é', 9223372036854775807)",
        "INSERT INTO t(id, r) VALUES (-5, -0.0), (1000, 1e999)",
        'INSERT INTO "other table"(a) VALUES (NULL), (-9223372036854775808), (\'\')',
        "UPDATE t SET r = 7, id = 50 WHERE id = 2", 'DELETE FROM "other table" WHERE a = \'\'',
        "CREATE TABLE gone(a)", "INSERT INTO gone VALUES (1)", "DROP TABLE gone", "CREATE TABLE last(a) -- end",
    ]
    queries = ["SELECT rowid, * FROM t", 'SELECT rowid, * FROM "other table"', "SELECT * FROM last"]

    def test_sqlite_reads_our_file(self):
        database = self.file_database(self.statements)
        self.assert_file(database, self.queries)
        reference = sqlite3.connect(":memory:")
        self.addCleanup(reference.close)
        for sql in self.statements: reference.execute(sql)
        schema = "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY name"
        self.assertEqual(self.sqlite(schema)[0], reference.execute(schema).fetchall())

    def test_reopen(self):
        first = self.file_database(self.statements)
        expected = [first.execute(sql) for sql in self.queries]
        first.close()
        database = self.file_database()
        self.assertEqual([typed(database.execute(sql)) for sql in self.queries], [typed(rows) for rows in expected])
        database.execute("INSERT INTO t(r) VALUES (4)")
        self.assert_file(database, self.queries)

    def test_constraints_survive_reopen(self):
        self.file_database(["CREATE TABLE u(a TEXT PRIMARY KEY, b UNIQUE)", "INSERT INTO u VALUES ('x', 1)"]).close()
        database = self.file_database()
        for sql, column in [("INSERT INTO u VALUES ('x', 2)", "a"), ("INSERT INTO u VALUES ('y', 1)", "b")]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, f"UNIQUE constraint failed: u.{column}"):
                database.execute(sql)

    def test_random_changes(self):
        self.sqlite("PRAGMA page_size=512", "VACUUM")
        database, reference = self.file_database(["CREATE TABLE t(a, b TEXT)"]), sqlite3.connect(":memory:")
        self.addCleanup(reference.close)
        reference.execute("CREATE TABLE t(a, b TEXT)")
        source = random.Random(3)
        for step in range(600):
            number, text = source.randrange(100), "x" * source.choice((0, 10, 200, 2000))
            sql = source.choice((
                f"INSERT INTO t VALUES ({number}, '{text}'), ({number + 1}, NULL)",
                f"INSERT INTO t VALUES ({number}, '{text}')", f"UPDATE t SET b = '{text}' WHERE a = {number}",
                f"DELETE FROM t WHERE a BETWEEN {number} AND {number + 5}",
            ))
            database.execute(sql); reference.execute(sql)
            if step % 100: continue
            database.close(); database = self.file_database()
            everything = "SELECT rowid, * FROM t"
            self.assertEqual(database.execute(everything), reference.execute(everything).fetchall())
            self.assert_file(database, [everything])

    def test_quoted_integer_primary_key(self):
        database = self.file_database()
        for number, type_name in enumerate(('"INTEGER"', "'integer'", "[Integer]", "`INTEGER`")):
            database.execute(f"CREATE TABLE t{number}(id {type_name} PRIMARY KEY)")
            database.execute(f"INSERT INTO t{number} VALUES (NULL), (7)")
            self.assert_file(database, [f"SELECT rowid, id FROM t{number}"])

    def test_many_tables(self):
        database = self.file_database([f"CREATE TABLE t{number}(a DEFAULT '{'x' * 300}')" for number in range(60)])
        for number in range(0, 60, 2): database.execute(f"DROP TABLE t{number}")
        database.execute("INSERT INTO t59 VALUES (1)")
        database.close()
        self.assert_file(self.file_database(), ["SELECT * FROM t59", "SELECT * FROM t1"])

    def test_invalid_text_survives_an_update(self):
        database = self.file_database(["CREATE TABLE t(a TEXT, b)"])
        for text in ("EDB280", "EDA080FF", "80"): database.execute(f"INSERT INTO t VALUES (x'{text}' || '', 0)")
        database.execute("UPDATE t SET b = 1")
        self.assertEqual(self.sqlite("SELECT hex(a) FROM t"), [[("EDB280",), ("EDA080FF",), ("80",)]])

    def test_closed_database(self):
        for path in (None, self.path):
            database = Database(path)
            database.execute("CREATE TABLE t(a)"); database.close(); database.close()
            for sql in ["SELECT * FROM t", "INSERT INTO t VALUES (1)"]:
                with self.subTest(path=path, sql=sql), self.assertRaisesRegex(SQLError, "cannot operate on a closed database"):
                    database.execute(sql)
        self.assertEqual(self.sqlite("SELECT * FROM t"), [[]])

    def test_reload_after_a_directory_change(self):
        directory = os.path.dirname(self.path)
        other = os.path.join(directory, "other")
        os.mkdir(other)
        with contextlib.chdir(directory): database = Database(os.path.basename(self.path))
        self.addCleanup(database.close)
        database.execute("CREATE TABLE t(a)")
        with contextlib.chdir(other):
            database.stale = True
            self.assertEqual(database.execute("SELECT * FROM t"), [])
        self.assertEqual(os.listdir(other), [])

    def test_reload_does_not_create_a_missing_file(self):
        database = self.file_database(["CREATE TABLE t(a)"])
        database.pager.close(); os.remove(self.path)
        database.stale = True
        with self.assertRaisesRegex(SQLError, "unable to open database file"): database.execute("SELECT * FROM t")
        self.assertFalse(os.path.exists(self.path))

    def test_changes_between_statements_are_seen(self):
        database = self.file_database(["CREATE TABLE t(a)", "INSERT INTO t VALUES (1)"])
        self.sqlite("INSERT INTO t VALUES (2)", "CREATE TABLE u(b)")
        self.assertEqual(database.execute("SELECT * FROM t"), [(1,), (2,)])
        self.sqlite("INSERT INTO u VALUES (3)")
        database.execute("INSERT INTO t VALUES (4)")
        self.assert_file(database, ["SELECT * FROM t", "SELECT * FROM u"])

    @unittest.skipIf(os.name == "nt", "an open file cannot be replaced on Windows")
    def test_replaced_file_is_seen(self):
        database = self.file_database(["CREATE TABLE t(a)"])
        replacement = f"{self.path}.new"
        shutil.copy(self.path, replacement)
        connection = sqlite3.connect(replacement, isolation_level=None)
        connection.execute("INSERT INTO t VALUES (1)"); connection.close()
        with open(self.path, "rb") as old, open(replacement, "r+b") as new:
            old.seek(24); new.seek(24); new.write(old.read(4))
        os.replace(replacement, self.path)
        self.assertEqual(database.execute("SELECT * FROM t"), [(1,)])

    def test_changed_file_with_a_journal_is_locked(self):
        database = self.file_database(["CREATE TABLE t(a)"])
        self.sqlite("INSERT INTO t VALUES (1)")
        journal = f"{self.path}-journal"
        with open(journal, "wb") as file: file.write(JOURNAL_MAGIC)
        for sql in ["SELECT * FROM t", "INSERT INTO t VALUES (2)"]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, "database is locked"): database.execute(sql)
        self.assertTrue(os.path.exists(journal))
        os.remove(journal)
        self.assertEqual(database.execute("SELECT * FROM t"), [(1,)])

    def test_journals_kept_by_sqlite_do_not_lock(self):
        for mode in ["TRUNCATE", "PERSIST"]:
            with self.subTest(mode=mode):
                if os.path.exists(self.path): os.remove(self.path)
                database = self.file_database(["CREATE TABLE t(a)"])
                other = sqlite3.connect(self.path, isolation_level=None)
                try:
                    other.execute(f"PRAGMA journal_mode={mode}")
                    other.execute("INSERT INTO t VALUES (1)")
                    self.assertEqual(database.execute("SELECT * FROM t"), [(1,)])
                    database.execute("INSERT INTO t VALUES (2)")
                    other.execute("INSERT INTO t VALUES (3)")
                    self.assert_file(database, ["SELECT * FROM t"])
                finally: other.close(); database.close()

    def test_failed_reload_is_retried(self):
        database = self.file_database(["CREATE TABLE t(a)"])
        self.sqlite("CREATE TABLE u(a)")
        with patch("tinysqlpy.database.schema_row", side_effect=SQLError("broken")):
            for attempt in range(2):
                with self.subTest(attempt=attempt), self.assertRaisesRegex(SQLError, "broken"): database.execute("SELECT 1")
        self.assertEqual(database.execute("SELECT * FROM u"), [])

    def test_deepest_schema_loads_from_a_deep_stack(self):
        def nested(depth, action): return action() if not depth else nested(depth - 1, action)
        check = f"a{'+1' * 249}"
        parentheses = f"{'(' * 98}a{')' * 98}"
        self.file_database([f"CREATE TABLE t(a CHECK ({check}), b CHECK ({parentheses}))"]).close()
        limit = sys.getrecursionlimit()
        database = nested(850, self.file_database)
        nested(850, lambda: database.execute("INSERT INTO t VALUES (1, 1)"))
        self.assertEqual(database.execute("SELECT * FROM t"), [(1, 1)])
        with self.assertRaisesRegex(SQLError, "no such column: nope"): database.execute("SELECT nope")
        for depth in range(limit - 60, limit):
            with contextlib.suppress(RecursionError): nested(depth, lambda: database.execute("SELECT 1"))
        self.assertEqual(sys.getrecursionlimit(), limit)

    @unittest.skipIf(os.name != "nt" and os.geteuid() == 0, "root ignores file permissions")
    def test_read_only_file(self):
        self.file_database(["CREATE TABLE t(a)", "INSERT INTO t VALUES (1)"]).close()
        os.chmod(self.path, stat.S_IREAD)
        self.addCleanup(os.chmod, self.path, stat.S_IREAD | stat.S_IWRITE)
        database, journal = self.file_database(), f"{self.path}-journal"
        for sql in ["INSERT INTO t VALUES (2)", "DROP TABLE t", "CREATE TABLE u(a)"]:
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(SQLError, "attempt to write a readonly database"): database.execute(sql)
                self.assertEqual(database.execute("SELECT * FROM t"), [(1,)])
                self.assertFalse(os.path.exists(journal))
        database.execute("BEGIN")
        with self.assertRaisesRegex(SQLError, "attempt to write a readonly database"):
            database.execute("INSERT INTO t VALUES (2)")
        self.assertEqual(database.execute("SELECT * FROM t"), [(1,)])
        database.execute("COMMIT"); database.close()
        with open(journal, "wb") as file: file.write(bytes(512))
        reopened = self.file_database()
        self.assertEqual(reopened.execute("SELECT * FROM t"), [(1,)])
        reopened.close()
        with open(journal, "wb") as file: file.write(JOURNAL_MAGIC)
        with self.assertRaisesRegex(SQLError, "attempt to write a readonly database"): Database(self.path)
        self.assertTrue(os.path.exists(journal))

    def test_failed_statement_changes_nothing(self):
        database = self.file_database(["CREATE TABLE t(a UNIQUE)", "INSERT INTO t VALUES (1)"])
        with open(self.path, "rb") as file: before = file.read()
        for sql, message in [
            ("INSERT INTO t VALUES (2), (1)", "UNIQUE constraint failed: t.a"),
            ("CREATE TABLE u(a CHECK (x))", "no such column: x"), ("DROP TABLE nope", "no such table: nope"),
        ]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, message): database.execute(sql)
        with open(self.path, "rb") as file: self.assertEqual(file.read(), before)


class Crash(BaseException): pass


class CrashingFile:
    def __init__(self, file, writes): self.file, self.writes = file, writes

    def write(self, data):
        if not self.writes: raise Crash
        self.writes -= 1
        return self.file.write(data)

    def __getattr__(self, name): return getattr(self.file, name)


class UnclosableFile(CrashingFile):
    def close(self):
        self.file.close()
        raise OSError


class InterruptedPages(dict[int, bytes]):
    interrupted = False

    @override
    def clear(self):
        super().clear()
        if self.interrupted: return
        self.interrupted = True
        raise KeyboardInterrupt


def failing_removal(_): return patch("os.remove", side_effect=OSError)


class JournalTest(FileTestCase):
    change = "UPDATE t SET b = b || 'changed'"
    everything = "SELECT rowid, * FROM t"

    def crashed_database(self, crash, transaction=False):
        if os.path.exists(self.path): os.remove(self.path)
        database = self.file_database(["CREATE TABLE t(a, b)"])
        for number in range(20): database.execute(f"INSERT INTO t VALUES ({number}, '{'x' * 900}')")
        before = database.execute(self.everything)
        if transaction: database.execute("BEGIN"); database.execute(self.change)
        with crash(database), self.assertRaises((Crash, SQLError)):
            database.execute("COMMIT" if transaction else self.change)
        return database, before

    def crashes(self):
        for writes in range(6):
            def crash_write(database, writes=writes):
                return patch.object(database.pager, "file", CrashingFile(database.pager.file, writes))
            yield f"database write {writes}", crash_write
        for calls in range(3):
            def crash_sync(_, calls=calls): return patch("os.fsync", side_effect=[None] * calls + [Crash])
            yield f"fsync {calls}", crash_sync
        yield "journal removal", failing_removal

    def test_same_database_recovers(self):
        for transaction in (False, True):
            for name, crash in self.crashes():
                with self.subTest(name=name, transaction=transaction):
                    database, before = self.crashed_database(crash, transaction)
                    self.assertFalse(database.in_transaction)
                    self.assertEqual(database.execute(self.everything), before)
                    database.execute(self.change)
                    self.assertFalse(os.path.exists(f"{self.path}-journal"))
                    self.assert_file(database, [self.everything])
                    database.close()

    def test_reopened_database_recovers(self):
        for name, crash in self.crashes():
            with self.subTest(name=name):
                database, before = self.crashed_database(crash)
                database.close()
                reopened = self.file_database()
                self.assertEqual(reopened.execute(self.everything), before)
                self.assert_file(reopened, [self.everything])
                reopened.close()

    def test_sqlite_recovers_our_journal(self):
        for name, crash in self.crashes():
            with self.subTest(name=name):
                database, before = self.crashed_database(crash)
                database.close()
                self.assertEqual(self.sqlite("PRAGMA integrity_check", self.everything), [[("ok",)], before])

    def test_failing_close_is_ignored(self):
        database = self.file_database(["CREATE TABLE t(a)"])
        with patch.object(database.pager, "file", UnclosableFile(database.pager.file, 0)):
            database.stale = True
            self.assertEqual(database.execute("SELECT * FROM t"), [])
            database.close()
        with patch.object(database.pager, "file", UnclosableFile(database.pager.file, 0)): database.pager.close()

    def test_interrupt_at_the_end_of_a_commit(self):
        for database in (Database(), self.file_database()):
            with self.subTest(path=database.pager.path):
                database.execute("CREATE TABLE t(a)")
                with patch.object(database.pager, "dirty", InterruptedPages()), self.assertRaises(KeyboardInterrupt):
                    database.execute("CREATE TABLE u(a)")
                for sql in ["CREATE TABLE v(a)", "INSERT INTO v VALUES (1)"]: database.execute(sql)
                self.assertEqual([database.execute(f"SELECT * FROM {name}") for name in "uv"], [[], [(1,)]])
        queries = "PRAGMA integrity_check", "SELECT * FROM u", "SELECT * FROM v"
        self.assertEqual(self.sqlite(*queries), [[("ok",)], [], [(1,)]])

    def test_io_errors_name_their_cause(self):
        database = self.file_database(["CREATE TABLE t(a)"])
        for error, message in [(OSError(28, "No space left on device"), "No space left on device"), (OSError(), "OSError")]:
            expected = self.assertRaisesRegex(SQLError, f"^disk I/O error: {message}$")
            with self.subTest(message=message), patch("os.fsync", side_effect=error), expected:
                database.execute("INSERT INTO t VALUES (1)")

    def test_engine_recursion_errors_are_not_hidden(self):
        database = self.file_database(["CREATE TABLE t(a)"])
        with patch.object(database, "run", side_effect=RecursionError), self.assertRaises(RecursionError):
            database.execute("SELECT * FROM t")

    def test_crash_while_creating_the_file(self):
        for calls in range(3):
            with self.subTest(calls=calls):
                if os.path.exists(self.path): os.remove(self.path)
                with patch("os.fsync", side_effect=[None] * calls + [Crash]), self.assertRaises(Crash): Database(self.path)
                database = self.file_database(["CREATE TABLE IF NOT EXISTS t(a)"])
                self.assert_file(database, ["SELECT * FROM t"])
                database.close()

    def test_recovers_a_sqlite_journal(self):
        self.sqlite("PRAGMA page_size=512", "CREATE TABLE t(a, b)")
        connection = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(connection.close)
        connection.executemany("INSERT INTO t VALUES (?, ?)", [(number, "x" * 300) for number in range(300)])
        before = connection.execute(self.everything).fetchall()
        with open(self.path, "rb") as file: committed = file.read()
        for sql in ["PRAGMA cache_size=5", "BEGIN", "UPDATE t SET b = b || b", "DELETE FROM t WHERE a % 2"]:
            connection.execute(sql)
        copy = f"{self.path}.copy"
        shutil.copy(self.path, copy); shutil.copy(f"{self.path}-journal", f"{copy}-journal")
        with open(copy, "rb") as file: self.assertNotEqual(file.read(), committed)
        database = Database(copy)
        self.addCleanup(database.close)
        self.assertEqual(database.execute(self.everything), before)
        with open(copy, "rb") as file: self.assertEqual(file.read(), committed)
        self.assertFalse(os.path.exists(f"{copy}-journal"))

    def journal_header(self):
        sizes = (2).to_bytes(4) + (512).to_bytes(4) + (4096).to_bytes(4)
        return (JOURNAL_MAGIC + (1).to_bytes(4) + bytes(4) + sizes).ljust(512, b"\x00")

    def test_incomplete_journals_are_removed(self):
        self.file_database(["CREATE TABLE t(a)", "INSERT INTO t VALUES (1)"]).close()
        header = self.journal_header()
        with open(self.path, "rb") as file: content = file.read()
        for journal in [JOURNAL_MAGIC, header[:28] + bytes(484), header + bytes(100)]:
            with self.subTest(journal=journal[:30], length=len(journal)):
                with open(f"{self.path}-journal", "wb") as file: file.write(journal)
                with open(self.path, "wb") as file: file.write(content)
                database = self.file_database()
                self.assertFalse(os.path.exists(f"{self.path}-journal"))
                database.close()

    def test_journals_without_a_header_are_left_alone(self):
        self.file_database(["CREATE TABLE t(a)"]).close()
        for journal in [b"", b"x", bytes(512)]:
            with self.subTest(length=len(journal)):
                with open(f"{self.path}-journal", "wb") as file: file.write(journal)
                database = self.file_database()
                self.assertEqual(database.execute("SELECT * FROM t"), [])
                with open(f"{self.path}-journal", "rb") as file: self.assertEqual(file.read(), journal)
                database.execute("DELETE FROM t"); database.execute("INSERT INTO t VALUES (1)")
                self.assertFalse(os.path.exists(f"{self.path}-journal"))
                database.execute("DELETE FROM t"); database.close()

    def test_bad_checksum_is_not_replayed(self):
        self.file_database(["CREATE TABLE t(a)", "INSERT INTO t VALUES (1)"]).close()
        header = self.journal_header()
        with open(f"{self.path}-journal", "wb") as file: file.write(header + (2).to_bytes(4) + bytes(4096) + b"\xff" * 4)
        self.assertEqual(self.file_database().execute("SELECT a FROM t"), [(1,)])

    def test_rejected_journals_are_kept(self):
        self.file_database(["CREATE TABLE t(a)"]).close()
        for journal, message in [
            (JOURNAL_MAGIC + bytes(504) + JOURNAL_MAGIC, "super-journals are not supported"),
            (JOURNAL_MAGIC + bytes(504), "database disk image is malformed"),
        ]:
            with self.subTest(message=message):
                with open(f"{self.path}-journal", "wb") as file: file.write(journal)
                with self.assertRaisesRegex(SQLError, message): Database(self.path)
                self.assertTrue(os.path.exists(f"{self.path}-journal"))

    def test_journal_of_a_missing_file_is_ignored(self):
        database, _ = self.crashed_database(failing_removal)
        database.close(); os.remove(self.path)
        self.assertEqual(self.file_database().tables, {})
        self.assertFalse(os.path.exists(f"{self.path}-journal"))


class SqliteFileTest(FileTestCase):
    def test_reads_and_changes_a_sqlite_file(self):
        self.sqlite(
            "PRAGMA page_size=1024", "CREATE TABLE t(id integer primary key, r REAL, s TEXT, v AS (id + r))",
            "INSERT INTO t(r, s) VALUES (1, 'a'), (2.5, 'b'), (NULL, NULL)", "ALTER TABLE t ADD COLUMN d REAL DEFAULT 4",
            "ALTER TABLE t ADD COLUMN e", "INSERT INTO t VALUES (9, 3, 'c', 5, x'01')",
            f"INSERT INTO t(s) VALUES ('{'long' * 5000}')",
        )
        database = self.file_database()
        queries = ["SELECT rowid, * FROM t"]
        self.assert_file(database, queries)
        for sql in ["UPDATE t SET r = 8 WHERE id < 3", "DELETE FROM t WHERE id = 3", "INSERT INTO t(s) VALUES ('new')"]:
            database.execute(sql)
        self.assert_file(database, queries)

    def test_tables_with_triggers_are_read_only(self):
        self.sqlite(
            "CREATE TABLE watched(a)", "CREATE TRIGGER g AFTER INSERT ON watched BEGIN SELECT 1; END", "CREATE TABLE free(a)",
        )
        database = self.file_database(["INSERT INTO free VALUES (1)"])
        for table in ("watched",):
            self.assert_file(database, [f"SELECT * FROM {table}"])
            for sql in [
                f"INSERT INTO {table} VALUES (3)", f"UPDATE {table} SET a = 3", f"DELETE FROM {table}", f"DROP TABLE {table}",
            ]:
                with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, f"cannot modify {table}"): database.execute(sql)
        self.assert_file(database, ["SELECT * FROM free"])

    def test_unsupported_tables(self):
        self.sqlite(
            "CREATE TABLE bare(a PRIMARY KEY) WITHOUT ROWID",
            "CREATE TABLE clock(a DEFAULT CURRENT_TIME)", "CREATE TABLE free(a)",
        )
        database = self.file_database(["INSERT INTO free VALUES (1)", "CREATE TABLE IF NOT EXISTS bare(a)"])
        for table in ("bare", "clock"):
            for sql in [f"SELECT * FROM {table}", f"INSERT INTO {table} VALUES (1)", f"DROP TABLE {table}"]:
                with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, f"unsupported table {table}: "):
                    database.execute(sql)
        with self.assertRaisesRegex(SQLError, "table bare already exists"): database.execute("CREATE TABLE bare(a)")
        self.assertEqual(database.execute("SELECT * FROM free"), [(1,)])

    def test_unrunnable_expressions_stay_readable(self):
        self.sqlite("CREATE TABLE t(a CHECK (a < CURRENT_TIMESTAMP))", "INSERT INTO t VALUES (1)")
        self.assertEqual(self.file_database().execute("SELECT * FROM t"), [(1,)])

    def test_shared_root_pages(self):
        self.sqlite("CREATE TABLE t(a)", "CREATE TABLE u(a)", "CREATE VIEW v AS SELECT a FROM t", "CREATE VIEW w AS SELECT 1")
        self.file_database().close()
        self.sqlite("PRAGMA writable_schema=ON", "UPDATE sqlite_schema SET rootpage = 2 WHERE name = 'u'")
        with self.assertRaisesRegex(SQLError, "database disk image is malformed"): Database(self.path)

    def test_name_conflicts(self):
        setup = ["CREATE TABLE t(a)", "CREATE VIEW v AS SELECT a FROM t", "CREATE INDEX i ON t(a)"]
        self.sqlite(*setup)
        database = self.file_database()
        for sql in ["CREATE TABLE V(a)", "CREATE TABLE i(a)", "CREATE TABLE IF NOT EXISTS i(a)"]:
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.Error) as expected: self.sqlite(sql)
                with self.assertRaisesRegex(SQLError, f"^{re.escape(str(expected.exception))}$"): database.execute(sql)
        self.assertIsNone(database.execute("CREATE TABLE IF NOT EXISTS v(a)"))

    def test_internal_tables(self):
        self.sqlite("CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT)")
        database = self.file_database()
        with self.assertRaisesRegex(SQLError, "table sqlite_sequence may not be dropped"):
            database.execute("DROP TABLE sqlite_sequence")


class CreateTableTest(DatabaseTestCase):
    def test_create(self):
        for sql in [
            "CREATE TABLE u(a)", "CREATE TABLE IF NOT EXISTS t(x, x)", "CREATE TABLE u(a REFERENCES t)",
            "CREATE TABLE T(x)", "CREATE TABLE u(a, A)", "CREATE TABLE u(a DEFAULT (b), b)", "CREATE TABLE u(a DEFAULT (?))",
            'CREATE TABLE u(a DEFAULT ("zz"))', "CREATE TABLE u(a DEFAULT (-(x)))", "CREATE TABLE u(a DEFAULT (1 IS TRUE))",
            "CREATE TABLE sqlite_x(a)", "CREATE TABLE u(a REFERENCES t(a, b))",
        ]:
            self.assert_like_sqlite(sql)

    def test_default(self):
        database = self.database(["CREATE TABLE u(a, b DEFAULT abc, c DEFAULT (true), d DEFAULT -1)"])
        database.execute("INSERT INTO u(a) VALUES (0)")
        self.assertEqual(database.execute("SELECT * FROM u"), [(0, "abc", 1, -1)])

    def test_unsupported_default(self):
        for default, message in [
            ("CURRENT_DATE", "unsupported expression: CURRENT_DATE"),
            ("CURRENT_TIMESTAMP", "unsupported expression: CURRENT_TIMESTAMP"),
            ("(1 -> 2)", "unsupported operator: ARROW"), ("(1 REGEXP 2)", "unsupported operator: REGEXP"),
        ]:
            database = self.database([])
            with self.subTest(default=default):
                with self.assertRaisesRegex(SQLError, message): database.execute(f"CREATE TABLE u(a, b DEFAULT {default})")
                self.assertEqual(database.tables, {})

    def test_too_deep(self):
        for sql in ["SELECT " + "1+" * 100_000 + "1", f"CREATE TABLE u(a DEFAULT (1{'+1' * 100_000}))"]:
            self.assert_error(sql, "expression tree is too large")

    def test_unknown_nodes_have_no_silent_children(self):
        self.assertEqual(children(Literal(1)), ())
        unknown: Any = Star()
        with self.assertRaisesRegex(SQLError, "unsupported expression: Star"): children(unknown)

    def test_depth_limit(self):
        chain, collations = "+1" * 250, " COLLATE nocase" * 250
        for sql, message in [
            (f"SELECT 1{chain}", "expression tree is too large"),
            (f"SELECT a FROM t WHERE a{chain}", "expression tree is too large"),
            (f"CREATE TABLE u(a DEFAULT (1{chain}))", "expression tree is too large"),
            (f"SELECT a FROM t ORDER BY a{collations}", "expression tree is too large"),
            (f"SELECT {'(' * 100}1{')' * 100}", "parser stack overflow"), (f"SELECT {'- ' * 100}1", "parser stack overflow"),
        ]:
            self.assert_error(sql, message)
        for sql in [f"SELECT 1{'+1' * 249}", f"SELECT {'(' * 99}250{')' * 99}"]:
            self.assert_rows([(sql, [(250,)])])

    def test_unrunnable_expressions(self):
        dot = 'the "." operator prohibited in generated columns'
        for columns, message in [
            ("a CHECK (a REGEXP 'x')", "unsupported operator: REGEXP"),
            ("a CHECK (a NOT MATCH 'x')", "unsupported operator: MATCH"),
            ("a CHECK (a GLOB 'x' ESCAPE a)", "wrong number of arguments to function glob()"),
            ("a CHECK (a ->> '$' > 0)", "unsupported operator: ARROW2"),
            ("a CHECK (a < CURRENT_TIMESTAMP)", "unsupported expression: CURRENT_TIMESTAMP"),
            ("a CHECK (a LIKE 'x' ESCAPE 'a' || 'b')", "ESCAPE expression must be a single character"),
            ("a, b AS (a IN (CURRENT_DATE))", "unsupported expression: CURRENT_DATE"),
            ("a, b AS (u.a)", dot), ("a, b AS (1 + main.u.a)", dot),
        ]:
            database = self.database([])
            with self.subTest(columns=columns):
                with self.assertRaisesRegex(SQLError, re.escape(message)): database.execute(f"CREATE TABLE u({columns})")
                self.assertEqual(database.tables, {})

    def test_runnable_expressions(self):
        database = self.database([
            "CREATE TABLE u(a CHECK (a LIKE 'x!%' ESCAPE '!'), e CHECK (u.a LIKE a ESCAPE e), n CHECK (a LIKE a ESCAPE NULL), "
            "g AS (a IS TRUE))", "INSERT INTO u VALUES ('x%', '!', 1)",
        ])
        self.assertEqual(database.execute("SELECT * FROM u"), [("x%", "!", 1, 0)])


class TableConstraintTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a, b, c, PRIMARY KEY (a, b), UNIQUE (c), CONSTRAINT pos CHECK (c > 0), CHECK (a < 100))",
        "CREATE TABLE k(id INTEGER, v, PRIMARY KEY (id), UNIQUE (id), UNIQUE (v))",
        "CREATE TABLE m(x UNIQUE, y, z, UNIQUE (y, z), UNIQUE (x), PRIMARY KEY (z, y))",
        "CREATE TABLE f(a, b, FOREIGN KEY (a, b) REFERENCES p(x, y), CONSTRAINT fk FOREIGN KEY (b) REFERENCES p)",
        "INSERT INTO t VALUES (1, 1, 1), (1, 2, 2), (2, 1, 3)",
        "INSERT INTO k VALUES (1, 'a'), (2, 'b')",
        "INSERT INTO m VALUES (1, 1, 1), (2, 1, 2)",
        "CREATE TABLE r(a INTEGER, b, UNIQUE (a), PRIMARY KEY (a), UNIQUE (b))", "INSERT INTO r VALUES (1, 1)",
    ]

    def test_insert(self):
        for sql in [
            "INSERT INTO t VALUES (2, 2, 4)", "INSERT INTO t VALUES ('1', 3, 5)", "INSERT INTO t VALUES (3, 3, NULL)",
            "INSERT INTO k VALUES (NULL, 'c')", "INSERT INTO k(v) VALUES ('c'), ('d')", "INSERT INTO m VALUES (3, 2, 1)",
            "INSERT INTO m VALUES (NULL, 3, 3), (NULL, 4, 4)", "INSERT INTO r VALUES (7, 7)",
            "INSERT INTO f VALUES (1, 2), (NULL, NULL)",
        ]:
            self.assert_like_sqlite(sql)

    def test_violations(self):
        for sql in [
            "INSERT INTO t VALUES (1, 1, 9)", "INSERT INTO t VALUES (1, 3, 1)", "INSERT INTO t VALUES (3, 3, 4), (3, 3, 5)",
            "INSERT INTO t VALUES (3, 3, 0)",
            "INSERT INTO t VALUES (100, 3, 4)", "INSERT INTO t VALUES (1.0, 1, 7)", "INSERT INTO k VALUES (1, 'c')",
            "INSERT INTO k VALUES (3, 'a')", "INSERT INTO m VALUES (1, 5, 5)", "UPDATE t SET b = 1 WHERE b = 2",
            "UPDATE t SET c = 3 WHERE c = 1", "UPDATE t SET a = 2, b = 1 WHERE a = 1 AND b = 1", "UPDATE m SET x = 2 WHERE x = 1",
        ]:
            self.assert_like_sqlite(sql)

    def test_create_errors(self):
        for sql in [
            "CREATE TABLE u(a, PRIMARY KEY (b))", "CREATE TABLE u(a, UNIQUE (a, b))",
            "CREATE TABLE u(a, FOREIGN KEY (b) REFERENCES p)",
            "CREATE TABLE u(a PRIMARY KEY, b, PRIMARY KEY (b))", "CREATE TABLE u(a, b, PRIMARY KEY (a), PRIMARY KEY (b))",
            "CREATE TABLE u(a, b, FOREIGN KEY (a, b) REFERENCES p)", "CREATE TABLE u(a, b, FOREIGN KEY (a) REFERENCES p(x, y))",
            "CREATE TABLE u(a, b, FOREIGN KEY (a) REFERENCES p)",
            "CREATE TABLE u(a, b, FOREIGN KEY (a, c) REFERENCES p(x, y))", "CREATE TABLE u(a, CHECK (z > 0))",
            "CREATE TABLE u(a, b AS (a + 1), PRIMARY KEY (b))", "CREATE TABLE u(a, b AS (a + 1), PRIMARY KEY (a, b))",
            "CREATE TABLE u(a, b AS (a + 1), UNIQUE (b))",
        ]:
            self.assert_like_sqlite(sql)

    def test_primary_key_columns_reject_null(self):
        database = self.database()
        for sql in ["INSERT INTO t VALUES (NULL, 5, 5)", "INSERT INTO t VALUES (5, NULL, 5)"]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, "NOT NULL constraint failed: t.[ab]"):
                database.execute(sql)

    def test_single_integer_key_is_the_rowid(self):
        self.assert_rows([
            ("SELECT id, rowid FROM k", [(1, 1), (2, 2)]), ("SELECT rowid, v FROM k WHERE id = 2", [(2, "b")]),
        ])
        database = self.database()
        self.assertEqual([index.name for index in database.table("k").indexes], ["sqlite_autoindex_k_1", "sqlite_autoindex_k_2"])
        self.assertEqual(database.table("m").unique_keys, ((0,), (1, 2), (2, 1)))
        self.assertEqual(database.table("r").unique_keys, ((0,), (1,)))
        self.assertEqual([index.name for index in database.table("t").indexes], ["sqlite_autoindex_t_1", "sqlite_autoindex_t_2"])

    def test_composite_lookup_uses_the_key(self):
        database = self.database()
        scans, patched = self.count_scans()
        with patched:
            self.assertEqual(database.execute("SELECT c FROM t WHERE a = 1 AND b = 2"), [(2,)])
            self.assertEqual(database.execute("SELECT c FROM t WHERE a = 1 AND b >= 2"), [(2,)])
            self.assertEqual(database.execute("SELECT c FROM t WHERE c = 3"), [(3,)])
        self.assertEqual(scans, [("t", 2), ("t", 2), ("t", 3)])

    def test_failed_statements_change_nothing(self):
        database = self.database()
        for sql in ["INSERT INTO t VALUES (5, 5, 5), (1, 1, 7)", "UPDATE t SET c = 3", "UPDATE m SET y = 1, z = 1"]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, "constraint failed"): database.execute(sql)
        self.assertEqual(database.execute("SELECT * FROM t ORDER BY c"), [(1, 1, 1), (1, 2, 2), (2, 1, 3)])
        self.assertEqual(database.execute("SELECT * FROM m ORDER BY x"), [(1, 1, 1), (2, 1, 2)])


class UpdateTest(DatabaseTestCase):
    def test_update(self):
        for sql in [
            "UPDATE t SET a = 0", "update T set A = a + 1, B = a WHERE a > 1", "UPDATE t SET a = b, b = a",
            "UPDATE t SET a = 7, a = 8", "UPDATE t SET b = NULL WHERE b", "UPDATE t SET a = 1 WHERE 0",
            "UPDATE t SET rowid = rowid + 10", "UPDATE t SET oid = '9' WHERE a = 1",
            "UPDATE t SET rowid = 8, _rowid_ = 9 WHERE a = 1",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in [
            "UPDATE nope SET a = 1", "UPDATE t SET x = 1", "UPDATE t SET a = x", "UPDATE t SET a = 1 WHERE x",
            "UPDATE t SET rowid = NULL", "UPDATE t SET rowid = 1.5", "UPDATE t SET rowid = 'a'", "UPDATE t SET rowid = 1",
            "UPDATE t SET rowid = rowid + 1",
        ]:
            self.assert_like_sqlite(sql)


class UpdateConstraintTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(id INTEGER PRIMARY KEY, u INT UNIQUE, name TEXT UNIQUE COLLATE nocase, "
        "n INT NOT NULL CHECK (n > 0), g AS (u * 10) CHECK (g < 100))",
        "INSERT INTO t VALUES (1, 4, 'a', 1), (2, 3, 'b', 2), (3, 8, NULL, 3)",
    ]

    def test_update(self):
        for sql in [
            "UPDATE t SET u = u", "UPDATE t SET name = 'A' WHERE id = 1", "UPDATE t SET name = NULL", "UPDATE t SET n = '5'",
            "UPDATE t SET u = u + 1", "UPDATE t SET u = u + 1 WHERE u > 0", "UPDATE t SET id = id - 1",
            "UPDATE t SET id = id + 10 WHERE id > 1", "UPDATE t SET id = 9, u = 1 WHERE id = 1",
        ]:
            self.assert_like_sqlite(sql)

    def test_violations(self):
        for sql in [
            "UPDATE t SET u = u - 1", "UPDATE t SET u = u - 1 WHERE u > 0", "UPDATE t SET u = 7 - u", "UPDATE t SET u = 5",
            "UPDATE t SET name = 'B' WHERE id = 1", "UPDATE t SET id = id + 1", "UPDATE t SET id = 2 WHERE id = 1",
            "UPDATE t SET id = NULL", "UPDATE t SET n = NULL", "UPDATE t SET n = n - 1", "UPDATE t SET u = 10 WHERE id = 3",
            "UPDATE t SET g = 1",
        ]:
            self.assert_like_sqlite(sql)

    def test_error_changes_no_row(self):
        database = self.database()
        before = database.execute("SELECT * FROM t")
        with self.assertRaisesRegex(SQLError, "CHECK constraint failed"): database.execute("UPDATE t SET n = 3 - n")
        self.assertEqual(database.execute("SELECT * FROM t"), before)


class DeleteTest(DatabaseTestCase):
    def test_delete(self):
        for sql in [
            "DELETE FROM t", "DELETE FROM T WHERE a > 1", "DELETE FROM t WHERE b", "DELETE FROM t WHERE b IS NULL",
            "DELETE FROM t WHERE 0", "DELETE FROM t WHERE NULL", "DELETE FROM t WHERE rowid IN (1, 3)",
            "DELETE FROM t WHERE t.a = '2'",
        ]:
            self.assert_like_sqlite(sql)

    def test_errors(self):
        for sql in ["DELETE FROM nope", "DELETE FROM t WHERE x"]:
            self.assert_like_sqlite(sql)

    def test_error_keeps_every_row(self):
        database = self.database()
        with self.assertRaisesRegex(SQLError, "ESCAPE expression must be a single character"):
            database.execute("DELETE FROM t WHERE a = 1 OR 'q' LIKE 'q' ESCAPE b")
        self.assertEqual(database.execute("SELECT a FROM t"), [(1,), (2,), (3,)])

    def test_largest_rowid_is_reused(self):
        self.assert_rows([
            ("DELETE FROM t WHERE a = 3", None), ("INSERT INTO t(a) VALUES (4)", None),
            ("SELECT rowid, a FROM t", [(1, 1), (2, 2), (3, 4)]),
        ])


class RowidLookupTest(DatabaseTestCase):
    setup = ["CREATE TABLE t(id INTEGER PRIMARY KEY, a)", "INSERT INTO t VALUES (-1, 5), (2, 6), (3, NULL), (9, 8)"]

    def test_select(self):
        for where in [
            "id = 2", "2 = id", "t.rowid = 2", "_rowid_ = +9", "oid = -1", "id = 4", "id = 2 AND a > 0", "id = 2 AND a < 0",
            "a > 0 AND oid = 2", "id = 2 AND id = 3", "id = 2 OR id = 3", "id = '2'", "id = 2.0", "id = 2.5", "id = NULL",
            "id = a", "id = 9223372036854775807", "NOT id = 2", "id = 1 + 1", "id = 'x'", "id = 9223372036854775808", "id = 1e30",
            "id = x'01'", "id = ' 3 '", "id = '3x'", "id = -9223372036854775808", "rowid = 1 + 8 AND a = 8",
        ]:
            self.assert_like_sqlite(f"SELECT * FROM t WHERE {where}")

    def test_changes(self):
        for sql in [
            "UPDATE t SET a = 0 WHERE id = 2", "UPDATE t SET a = 0 WHERE id = 4", "UPDATE t SET id = 7 WHERE id = 2",
            "UPDATE t SET id = 3 WHERE id = 2", "DELETE FROM t WHERE id = 2", "DELETE FROM t WHERE id = 2 AND a = 0",
            "INSERT INTO t VALUES (3, 0)", "INSERT INTO t VALUES (4, 0), (4, 1)", "INSERT INTO t(a) VALUES (0), (1)",
        ]:
            self.assert_like_sqlite(sql)

    def test_unique_column(self):
        setup = ["CREATE TABLE t(id INTEGER PRIMARY KEY, u UNIQUE)", "INSERT INTO t VALUES (1, 'a'), (2, 'b')"]
        database = self.database(setup)
        for sql in ["UPDATE t SET u = 'a' WHERE id = 2", "INSERT INTO t VALUES (3, 'b')"]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.u"): database.execute(sql)
        self.assertEqual(database.execute("SELECT * FROM t"), [(1, "a"), (2, "b")])


class TransactionTest(FileTestCase):
    setup = ["CREATE TABLE t(a INTEGER PRIMARY KEY, b CHECK (b > 0))", "INSERT INTO t VALUES (1, 1)"]
    everything = "SELECT rowid, * FROM t"

    def test_scripts(self):
        insert, everything = "INSERT INTO t VALUES (2, 2)", self.everything
        for script in [
            ["BEGIN", insert, everything, "COMMIT", everything], ["BEGIN", insert, "ROLLBACK", everything, insert, everything],
            ["begin deferred transaction;", insert, "end transaction", everything],
            ["BEGIN IMMEDIATE TRANSACTION name", insert, "COMMIT TRANSACTION other", everything],
            ["BEGIN EXCLUSIVE", insert, "ROLLBACK TRANSACTION name", everything],
            ["COMMIT", "END", "ROLLBACK", everything], ["BEGIN", insert, "BEGIN", everything, "COMMIT", "COMMIT", everything],
            ["BEGIN", "COMMIT", "BEGIN", "ROLLBACK", "ROLLBACK"],
            [
                "BEGIN", insert, "INSERT INTO t VALUES (3, 3), (1, 1)", "UPDATE t SET b = 2 - a", "INSERT INTO t VALUES (4, 0)",
                "DELETE FROM nope", "CREATE TABLE t(x)", everything, "COMMIT", everything,
            ],
            [
                "BEGIN", "CREATE TABLE u(c)", "INSERT INTO u VALUES (1)", "DROP TABLE t", everything, "SELECT * FROM u",
                "ROLLBACK", everything, "SELECT * FROM u", "CREATE TABLE u(d)", "SELECT d FROM u",
            ],
            [
                "BEGIN", "DROP TABLE t", "CREATE TABLE t(c)", "INSERT INTO t VALUES (7)", "COMMIT", everything,
                "BEGIN", "DELETE FROM t", "ROLLBACK", everything,
            ],
        ]:
            for path in (None, self.path):
                self.assert_script_like_sqlite(path, script)

    def test_changes_reach_the_file_on_commit(self):
        database = self.file_database(self.setup)
        for sql in ["BEGIN", "INSERT INTO t VALUES (2, 2)", "CREATE TABLE u(c)"]: database.execute(sql)
        names = "SELECT name FROM sqlite_schema WHERE type = 'table'"
        self.assertEqual(self.sqlite("SELECT * FROM t", names), [[(1, 1)], [("t",)]])
        self.assertFalse(os.path.exists(f"{self.path}-journal"))
        database.execute("COMMIT")
        self.assertEqual(self.sqlite(names), [[("t",), ("u",)]])
        self.assert_file(database, [self.everything, "SELECT * FROM u"])

    def test_close_discards_the_transaction(self):
        database = self.file_database(self.setup)
        database.execute("BEGIN"); database.execute("DELETE FROM t"); database.close()
        self.assertEqual(self.sqlite("SELECT * FROM t"), [[(1, 1)]])

    def test_interrupted_statement_is_undone(self):
        text = "y" * 5000
        for sql in [
            f"INSERT INTO t VALUES (100, '{text}'), (101, '{text}')", f"UPDATE t SET b = '{text}' WHERE a < 6",
            "DELETE FROM t WHERE a > 3", "CREATE TABLE u(a)", "DROP TABLE t",
        ]:
            for writes in itertools.count():
                if os.path.exists(self.path): os.remove(self.path)
                rows = ", ".join(f"({number}, '{'x' * 900}')" for number in range(12))
                database = self.file_database(["CREATE TABLE t(a, b)", "BEGIN", f"INSERT INTO t VALUES {rows}"])
                before = database.execute(self.everything), database.pager.size, dict(database.pager.dirty)
                put, allowed = database.pager.put, iter(range(writes))

                def interrupted(number, page, put=put, allowed=allowed):
                    if next(allowed, None) is None: raise KeyboardInterrupt
                    put(number, page)

                with patch.object(database.pager, "put", interrupted):
                    try: database.execute(sql)
                    except KeyboardInterrupt: pass
                    else: database.close(); break
                with self.subTest(sql=sql, writes=writes):
                    self.assertTrue(database.in_transaction)
                    after = database.execute(self.everything), database.pager.size, database.pager.dirty
                    self.assertEqual(after, before)
                    database.execute("COMMIT")
                    self.assert_file(database, [self.everything])
                database.close()
            self.assertGreater(writes, 0)

    def test_interrupted_undo_ends_the_transaction(self):
        database = self.file_database(self.setup)
        database.execute("BEGIN"); database.execute("INSERT INTO t VALUES (2, 2)")
        with patch.object(database.pager, "undo_statement", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            database.execute("INSERT INTO t VALUES (1, 1)")
        self.assertFalse(database.in_transaction)
        self.assert_file(database, [self.everything])
        self.assertEqual(database.execute("SELECT * FROM t"), [(1, 1)])

    def test_outside_change_ends_the_transaction(self):
        for changes, sql in [
            ((), "SELECT * FROM t"), ((), "INSERT INTO t VALUES (3, 3)"), (("INSERT INTO t VALUES (2, 2)",), "SELECT * FROM t"),
            (("INSERT INTO t VALUES (2, 2)",), "COMMIT"), (("CREATE TABLE u(a)",), "BEGIN"),
        ]:
            if os.path.exists(self.path): os.remove(self.path)
            database = self.file_database(self.setup)
            for statement in ["BEGIN", *changes]: database.execute(statement)
            self.sqlite("INSERT INTO t VALUES (9, 9)")
            with self.subTest(changes=changes, sql=sql):
                with self.assertRaisesRegex(SQLError, "database is locked"): database.execute(sql)
                self.assertFalse(database.in_transaction)
                self.assertEqual(database.execute("SELECT * FROM t"), [(1, 1), (9, 9)])
                self.assert_file(database, [self.everything])
            database.close()

    def test_outside_change_allows_ending_without_writes(self):
        for changes, sql in [((), "COMMIT"), ((), "ROLLBACK"), (("DELETE FROM t",), "ROLLBACK")]:
            if os.path.exists(self.path): os.remove(self.path)
            database = self.file_database(self.setup)
            for statement in ["BEGIN", *changes]: database.execute(statement)
            self.sqlite("INSERT INTO t VALUES (9, 9)")
            with self.subTest(changes=changes, sql=sql):
                database.execute(sql)
                self.assertEqual(database.execute("SELECT * FROM t"), [(1, 1), (9, 9)])
            database.close()

    def test_hot_journal_ends_the_transaction(self):
        database = self.file_database(self.setup)
        database.execute("BEGIN")
        self.sqlite("INSERT INTO t VALUES (9, 9)")
        with open(f"{self.path}-journal", "wb") as file: file.write(JOURNAL_MAGIC)
        with self.assertRaisesRegex(SQLError, "database is locked"): database.execute("SELECT * FROM t")
        self.assertFalse(database.in_transaction)


class UniqueKeyTest(FileTestCase):
    setup = [
        "CREATE TABLE t(id INTEGER PRIMARY KEY, u UNIQUE, n TEXT COLLATE nocase UNIQUE)",
        "INSERT INTO t VALUES (1, 1, 'a'), (2, 2, 'b')",
    ]

    def test_keys_follow_every_change(self):
        insert, everything = "INSERT INTO t VALUES", "SELECT * FROM t"
        for script in [
            [f"{insert} (3, 3, 'c'), (4, 1, 'd')", f"{insert} (3, 3, 'c')", f"{insert} (4, 3, 'd')", everything],
            [
                "UPDATE t SET u = 9 WHERE id = 1", f"{insert} (3, 1, 'c')", f"{insert} (4, 9, 'd')",
                "UPDATE t SET u = 2 WHERE id = 3", everything,
            ],
            ["UPDATE t SET u = 5", f"{insert} (3, 5, 'c')", f"{insert} (4, 1, 'd')", everything],
            [
                f"{insert} (3, 3, 'c')", "DELETE FROM t WHERE id = 1", f"{insert} (1, 1, 'A')", f"{insert} (4, 2, 'd')",
                "DELETE FROM t", f"{insert} (1, 2, 'b')", everything,
            ],
            [f"{insert} (3, 3, 'A')", "UPDATE t SET n = 'B' WHERE id = 1", "UPDATE t SET n = 'A' WHERE id = 1", everything],
            [f"{insert} (3, NULL, NULL), (4, NULL, NULL)", "DELETE FROM t WHERE id = 3", f"{insert} (3, NULL, NULL)", everything],
            ["BEGIN", f"{insert} (3, 3, 'c')", "ROLLBACK", f"{insert} (3, 3, 'c')", everything],
            [
                "BEGIN", f"{insert} (3, 3, 'c')", f"{insert} (4, 4, 'd'), (5, 3, 'e')", f"{insert} (4, 4, 'd')",
                f"{insert} (5, 3, 'e')", "COMMIT", everything,
            ],
            [
                f"{insert} (3, 3, 'c')", "UPDATE t SET id = id + 1", "UPDATE t SET id = id + 10",
                f"{insert} (1, 1, 'd')", everything,
            ],
        ]:
            for path in (None, self.path):
                self.assert_script_like_sqlite(path, script)

    def test_outside_changes_are_seen(self):
        first = self.file_database([*self.setup, "INSERT INTO t VALUES (3, 3, 'c')"])
        self.sqlite("INSERT INTO t VALUES (4, 4, 'd')", "DELETE FROM t WHERE id = 1")
        with self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.u"): first.execute("INSERT INTO t VALUES (5, 4, 'e')")
        first.execute("INSERT INTO t VALUES (5, 1, 'a')")
        self.assertEqual([row[0] for row in first.execute("SELECT * FROM t") or []], [2, 3, 4, 5])


class DropTableTest(DatabaseTestCase):
    def test_drop(self):
        for sql in ["DROP TABLE t", "drop table if exists T;"]:
            database = self.database()
            with self.subTest(sql=sql):
                self.assertIsNone(database.execute(sql))
                self.assertEqual(database.tables, {})
                database.execute("CREATE TABLE t(c)")
                self.assertEqual(database.execute("SELECT * FROM t"), [])

    def test_missing_table(self):
        for sql in ["DROP TABLE nope", "DROP TABLE IF EXISTS nope"]:
            self.assert_like_sqlite(sql)


if __name__ == "__main__":
    unittest.main()


class FileIndexTest(FileTestCase):
    def test_indexes_in_files(self):
        sizes = [3, 40, 700, 2500]
        database = self.file_database([
            "CREATE TABLE t(a INTEGER, b TEXT COLLATE nocase, c)", "CREATE INDEX ia ON t(a, b DESC)",
            *(f"INSERT INTO t VALUES ({n % 17}, '{'xYz'[n % 3] * sizes[n % 4]}{n}', {n})" for n in range(300)),
            "CREATE UNIQUE INDEX uc ON t(c)", "CREATE INDEX ib ON t(b COLLATE rtrim)",
            "UPDATE t SET a = a + 1 WHERE c % 3 = 0", "DELETE FROM t WHERE c % 5 = 0", "UPDATE t SET c = c + 1000 WHERE a = 4",
        ])
        self.assert_file(database, ["SELECT count(*), sum(a), sum(c) FROM t"])
        self.assertEqual(self.sqlite("SELECT name, tbl_name, sql FROM sqlite_schema ORDER BY name"), [[
            ("ia", "t", "CREATE INDEX ia ON t(a, b DESC)"), ("ib", "t", "CREATE INDEX ib ON t(b COLLATE rtrim)"),
            ("t", "t", "CREATE TABLE t(a INTEGER, b TEXT COLLATE nocase, c)"), ("uc", "t", "CREATE UNIQUE INDEX uc ON t(c)"),
        ]])
        database.execute("DROP INDEX ia")
        self.assert_file(database, ["SELECT count(*) FROM t"])
        self.assertEqual(self.sqlite("SELECT name FROM sqlite_schema ORDER BY name"), [[("ib",), ("t",), ("uc",)]])
        database.execute("DROP TABLE t")
        self.assert_file(database, ["SELECT 1"])
        self.assertEqual(self.sqlite("SELECT name FROM sqlite_schema"), [[]])

    def test_indexes_from_sqlite_files(self):
        self.sqlite(
            "PRAGMA page_size=1024", "CREATE TABLE t(a, b)", "CREATE INDEX i ON t(a, b)", "CREATE UNIQUE INDEX u ON t(b)",
            *(f"INSERT INTO t VALUES ({n % 9}, '{'k' * (n % 400)}{n}')" for n in range(400)),
        )
        database = self.file_database(["INSERT INTO t VALUES (1, 'new')", "UPDATE t SET a = 3 WHERE a = 4"])
        database.execute("DELETE FROM t WHERE a = 5")
        self.assert_file(database, ["SELECT count(*), sum(a) FROM t"])
        with self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.b"):
            database.execute("INSERT INTO t VALUES (0, 'new')")
        self.assert_file(database, ["SELECT count(*) FROM t"])

    def test_failed_statements_leave_indexes_intact(self):
        setup = ["CREATE TABLE t(a, b)", "CREATE UNIQUE INDEX u ON t(b)", "INSERT INTO t VALUES (1, 1), (2, 2)"]
        database = self.file_database(setup)
        for sql in [
            "INSERT INTO t VALUES (3, 3), (4, 1)", "INSERT INTO t VALUES (3, 5), (4, 5)",
            "UPDATE t SET b = 1", "UPDATE t SET b = b + 1",
        ]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.b"): database.execute(sql)
        self.assert_file(database, ["SELECT * FROM t"])


class MissingIndexTest(FileTestCase):
    def test_tables_without_their_automatic_indexes_are_read_only(self):
        self.sqlite(
            "CREATE TABLE keyed(a UNIQUE)", "INSERT INTO keyed VALUES (1)", "PRAGMA writable_schema=ON",
            "DELETE FROM sqlite_schema WHERE name LIKE 'sqlite_autoindex_keyed%'",
        )
        database = self.file_database()
        self.assertEqual(database.execute("SELECT * FROM keyed"), [(1,)])
        for sql in ["INSERT INTO keyed VALUES (3)", "UPDATE keyed SET a = 3", "DELETE FROM keyed", "DROP TABLE keyed"]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, "cannot modify keyed"): database.execute(sql)

class UniqueIndexTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a UNIQUE, b TEXT UNIQUE COLLATE nocase, c INTEGER PRIMARY KEY, d)",
        "INSERT INTO t VALUES (1, 'x', 1, 1), (2, 'Y', 2, NULL), (NULL, 'z', 3, 3), (NULL, 'w', 4, 3)",
    ]

    def test_constraints(self):
        for sql in [
            "INSERT INTO t VALUES (1, 'q', 5, 1)", "INSERT INTO t VALUES (7, 'X', 5, 1)",
            "INSERT INTO t VALUES (NULL, 'q', 5, 1)",
            "INSERT INTO t VALUES (7, 'q', 3, 1)", "INSERT INTO t VALUES (7, 'q', 5, 1), (7, 'r', 6, 1)",
            "UPDATE t SET a = 1 WHERE c = 2",
            "UPDATE t SET a = a + 1", "UPDATE t SET b = 'x' WHERE c = 2", "UPDATE t SET b = 'W' WHERE c = 4",
            "UPDATE t SET a = NULL",
            "DELETE FROM t WHERE a = 1", "DROP INDEX sqlite_autoindex_t_1", "DROP INDEX IF EXISTS sqlite_autoindex_t_2",
            "CREATE INDEX sqlite_autoindex_t_3 ON t(d)", "SELECT rowid FROM t WHERE a = 2", "SELECT rowid FROM t WHERE b = 'z'",
            "SELECT rowid FROM t WHERE b = 'Z' COLLATE nocase",
        ]:
            self.assert_like_sqlite(sql)


class UniqueBatchTest(DatabaseTestCase):
    setup = [
        "CREATE TABLE t(a, b TEXT COLLATE nocase, c INTEGER PRIMARY KEY)", "CREATE UNIQUE INDEX ua ON t(a DESC)",
        "CREATE UNIQUE INDEX ub ON t(b)",
        "INSERT INTO t VALUES (1, 'x', 1), (2, 'y', 2), (3, 'z', 3), (NULL, 'w', 4), (NULL, 'v', 5)",
    ]

    def test_statements(self):
        for sql in [
            "INSERT INTO t VALUES (9, 'q', 6), (9, 'r', 7)", "INSERT INTO t VALUES (8, 'q', 6), (7, 'Q', 7)",
            "INSERT INTO t VALUES (8, 'q', 6), (7, 'p', 7), (8.0, 'o', 8)", "INSERT INTO t VALUES (NULL, 'p', 6), (NULL, 'o', 7)",
            "INSERT INTO t VALUES (1, 'q', 6), (7, 'r', 7)", "UPDATE t SET a = a + 1 WHERE a IS NOT NULL",
            "UPDATE t SET a = a - 1 WHERE a IS NOT NULL", "UPDATE t SET c = c + 100", "UPDATE t SET c = c + 100, a = a + 10",
            "UPDATE t SET b = 'x' WHERE c = 2", "UPDATE t SET b = 'X' WHERE c > 1", "UPDATE t SET a = NULL", "UPDATE t SET a = 5",
            "DELETE FROM t", "DELETE FROM t WHERE c % 2 = 1", "DELETE FROM t WHERE a = 2", "SELECT c FROM t WHERE a = 2",
            "SELECT c FROM t WHERE b = 'X'",
        ]:
            self.assert_like_sqlite(sql)

    def test_failed_statements_leave_lookups_intact(self):
        database = self.database()
        for sql in ["INSERT INTO t VALUES (9, 'q', 6), (9, 'r', 7)", "UPDATE t SET a = a + 1 WHERE a IS NOT NULL"]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.a"): database.execute(sql)
        self.assertEqual(database.execute("SELECT c FROM t WHERE a = 2"), [(2,)])
        self.assertEqual(database.execute("SELECT c FROM t WHERE a = 9"), [])
        database.execute("INSERT INTO t VALUES (9, 'q', 6)")
        self.assertEqual(database.execute("SELECT c FROM t WHERE a = 9"), [(6,)])

    def test_unique_index_on_existing_rows(self):
        database = self.database(["CREATE TABLE t(a, b)", "INSERT INTO t VALUES (1, 1), (1, 2), (NULL, 3), (NULL, 4)"])
        with self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.a"): database.execute("CREATE UNIQUE INDEX ua ON t(a)")
        database.execute("DELETE FROM t WHERE b = 2")
        database.execute("CREATE UNIQUE INDEX ua ON t(a)")
        with self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.a"): database.execute("INSERT INTO t VALUES (1, 5)")


class FileUniqueTest(FileTestCase):
    def test_automatic_indexes_in_files(self):
        database = self.file_database([
            "CREATE TABLE t(a UNIQUE, b TEXT UNIQUE COLLATE nocase, c INTEGER PRIMARY KEY, d)",
            *(f"INSERT INTO t VALUES ({n}, 'k{n}', {n}, 'v{n % 5}')" for n in range(1, 400)),
            "UPDATE t SET a = a + 1000 WHERE c % 2 = 0", "DELETE FROM t WHERE c % 7 = 0", "CREATE TABLE u(x UNIQUE)",
            "DROP TABLE u",
        ])
        self.assert_file(database, ["SELECT count(*), sum(a) FROM t"])
        self.assertEqual(
            self.sqlite("SELECT name, tbl_name, sql FROM sqlite_schema WHERE type = 'index' ORDER BY name"),
            [[("sqlite_autoindex_t_1", "t", None), ("sqlite_autoindex_t_2", "t", None)]],
        )
        with self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.b"):
            database.execute("INSERT INTO t VALUES (-1, 'K1', 9999, 0)")
        self.assert_file(database, ["SELECT count(*) FROM t"])

    def test_table_constraints_in_files(self):
        statements = [
            "CREATE TABLE t(a, b, c UNIQUE, d, PRIMARY KEY (a, b), UNIQUE (d, c), UNIQUE (c))",
            "CREATE TABLE u(x INTEGER, y TEXT COLLATE nocase, z, UNIQUE (z), PRIMARY KEY (y, x), UNIQUE (x))",
            "CREATE TABLE w(b UNIQUE, a, UNIQUE (a), UNIQUE (b), PRIMARY KEY (a))",
            "CREATE TABLE r(a INTEGER, b, PRIMARY KEY (a), UNIQUE (a), UNIQUE (b))",
        ]
        database = self.file_database(statements)
        for n in range(1, 120):
            database.execute(f"INSERT INTO t VALUES ({n % 7}, {n}, {n}, 'v{n % 3}')")
            database.execute(f"INSERT INTO u VALUES ({n}, 'k{n % 5}', {n * 2})")
        database.execute("INSERT INTO w VALUES (1, 2)"); database.execute("INSERT INTO r VALUES (NULL, 1)")
        database.execute("DELETE FROM t WHERE c % 5 = 0"); database.execute("UPDATE u SET y = 'K' || x WHERE x % 2 = 0")
        for sql, message in [
            ("INSERT INTO t VALUES (1, 1, 1000, 'q')", "UNIQUE constraint failed: t.a, t.b"),
            ("INSERT INTO t VALUES (9, 9, 1, 'q')", "UNIQUE constraint failed: t.c"),
            ("INSERT INTO u VALUES (2, 'K2', 1)", "UNIQUE constraint failed: u.y, u.x"),
            ("INSERT INTO u VALUES (500, 'k1', 2)", "UNIQUE constraint failed: u.z"),
            ("INSERT INTO w VALUES (5, 2)", "UNIQUE constraint failed: w.a"),
        ]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, message): database.execute(sql)
        database.close()
        queries = ["SELECT count(*), sum(c) FROM t", "SELECT count(*), sum(z) FROM u", "SELECT * FROM w", "SELECT * FROM r"]
        self.assert_file(self.file_database(), queries)
        names = "SELECT name, tbl_name FROM sqlite_schema WHERE type = 'index' ORDER BY name"
        reference = sqlite3.connect(":memory:")
        self.addCleanup(reference.close)
        for sql in statements: reference.execute(sql)
        self.assertEqual(self.sqlite(names), [reference.execute(names).fetchall()])

    def test_sqlite_table_constraints(self):
        self.sqlite(
            "CREATE TABLE t(a, b, c UNIQUE, PRIMARY KEY (b, a), UNIQUE (c, a), CHECK (c > 0))",
            *(f"INSERT INTO t VALUES ({n % 4}, {n}, {n})" for n in range(1, 60)),
        )
        database = self.file_database([
            "INSERT INTO t VALUES (9, 9, 100)", "DELETE FROM t WHERE c = 4", "UPDATE t SET a = 7 WHERE c = 5",
        ])
        for sql, message in [
            ("INSERT INTO t VALUES (1, 1, 200)", "UNIQUE constraint failed: t.b, t.a"),
            ("INSERT INTO t VALUES (1, 200, 100)", "UNIQUE constraint failed: t.c"),
            ("INSERT INTO t VALUES (1, 200, 0)", "CHECK constraint failed: c > 0"),
        ]:
            with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, message): database.execute(sql)
        database.execute("INSERT INTO t VALUES (0, 4, 4)")
        self.assert_file(database, ["SELECT count(*), sum(c), sum(a) FROM t", "SELECT a, b, c FROM t WHERE b = 4 AND a = 0"])
        self.assertFalse(database.table("t").read_only)

    def test_sqlite_automatic_indexes(self):
        self.sqlite("CREATE TABLE t(a UNIQUE, b)", "INSERT INTO t VALUES (1, 'x'), (2, 'y')")
        database = self.file_database(["INSERT INTO t VALUES (3, 'z')", "UPDATE t SET a = 9 WHERE a = 1"])
        with self.assertRaisesRegex(SQLError, "UNIQUE constraint failed: t.a"): database.execute("INSERT INTO t VALUES (2, 'q')")
        self.assert_file(database, ["SELECT a, b FROM t ORDER BY a"])
