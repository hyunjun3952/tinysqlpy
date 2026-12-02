import unittest
from unittest.mock import patch

from tinysqlpy.errors import SQLError
from tinysqlpy.evaluator import compile_expr, evaluate, explicit_collation, sort_key
from tinysqlpy.keywords import Keyword as K
from tinysqlpy.nodes import Affinity, Binary, BoundColumn, Collate, Literal
from tinysqlpy.parser import parse_expr
from tinysqlpy.tokens import TokenKind as T


class EvaluatorTestCase(unittest.TestCase):
    def assert_values(self, cases):
        """The type is compared too, because 1, 1.0 and '1' are different SQL values."""
        for sql, expected in cases:
            with self.subTest(sql=sql):
                value = evaluate(parse_expr(sql))
                self.assertEqual((type(value), value), (type(expected), expected))

    def assert_error(self, sql, message):
        with self.subTest(sql=sql), self.assertRaisesRegex(SQLError, message):
            evaluate(parse_expr(sql))


class LiteralTest(EvaluatorTestCase):
    def test_literals(self):
        self.assert_values([("1", 1), ("1.5", 1.5), ("'a'", "a"), ("x'00ff'", b"\x00\xff"), ("NULL", None)])


class ArithmeticTest(EvaluatorTestCase):
    def test_operators(self):
        self.assert_values([("1 + 2 * 3", 7), ("(1 + 2) * 3", 9), ("5 - 7", -2), ("1 + 2.0", 3.0), ("7 / 2.0", 3.5)])

    def test_division_truncates_toward_zero(self):
        self.assert_values([("7 / 2", 3), ("-7 / 2", -3), ("7 / -2", -3), ("-7 % 2", -1), ("7 % -2", 1), ("7.5 % 2", 1.0)])

    def test_division_by_zero(self):
        self.assert_values([("1 / 0", None), ("1.0 / 0.0", None), ("1 % 0", None), ("1 % 0.5", None), ("1 / 'a'", None)])

    def test_overflow_becomes_real(self):
        self.assert_values([
            ("9223372036854775807 + 1", 9223372036854775808.0), ("-9223372036854775808 - 1", -9223372036854775808.0),
            ("-9223372036854775808 / -1", 9223372036854775808.0), ("-(-9223372036854775808)", 9223372036854775808.0),
            ("-9223372036854775808 % -1", 0), ("1e999 - 1e999", None),
        ])

    def test_text_and_blob_operands(self):
        self.assert_values([
            ("'12abc' + 0", 12), ("' +3' + 0", 3), ("'.5x' + 0", 0.5), ("'1e2' + 0", 100.0), ("'abc' + 1", 1),
            ("x'3132' + 1", 13), ("'1e1' % 3", 1.0), ("-'abc'", 0), ("+'a'", "a"),
        ])
        self.assert_values([("'" + "9" * 5000 + "' + 0", float("inf")), ("'" + "0" * 5000 + "7' + 0", 7)])


class BitwiseTest(EvaluatorTestCase):
    def test_operators(self):
        self.assert_values([
            ("6 & 3", 2), ("6 | 3", 7), ("~5", -6), ("'1e2' | 0", 1), ("2.9 & 3", 2), ("1e999 | 0", (1 << 63) - 1),
        ])

    def test_shifts(self):
        self.assert_values([
            ("1 << 4", 16), ("16 >> 4", 1), ("1 << 63", -(1 << 63)), ("1 << 64", 0), ("-1 >> 64", -1),
            ("16 << -4", 1), ("1 >> -4", 16), ("-1 << -100", -1),
        ])


class ComparisonTest(EvaluatorTestCase):
    def test_operators(self):
        self.assert_values([("1 < 2", 1), ("2 <= 1", 0), ("1 = 1.0", 1), ("1 != 2", 1), ("'a' > 'B'", 1), ("2 >= 2", 1)])

    def test_integers_and_reals_compare_exactly(self):
        self.assert_values([
            ("9007199254740993 = 9007199254740992.0", 0), ("9007199254740993 > 9007199254740992.0", 1),
            ("9007199254740992.0 < 9007199254740993", 1), ("9223372036854775807 < 9.3e18", 1), ("-1 < -0.5", 1),
            ("1 = NULL", None), ("NULL < 1.5", None), ("1.5 != 1.5", 0), ("2 >= 2.0", 1), ("1 IS 1.0", 1),
        ])

    def test_types_order_numbers_text_blobs(self):
        self.assert_values([("1 = '1'", 0), ("999 < '1'", 1), ("'z' < x'00'", 1), ("'a' = x'61'", 0)])

    def test_text_compares_as_bytes(self):
        self.assert_values([
            ("(x'ff' || '') > (x'ee8080' || '')", 1), ("(x'80' || '') < 'é'", 1), ("(x'c280' || '') > (x'bf' || '')", 1),
        ])

    def test_is(self):
        self.assert_values([
            ("NULL IS NULL", 1), ("1 IS NULL", 0), ("1 IS NOT NULL", 1), ("NULL ISNULL", 1), ("1 IS 1.0", 1),
            ("1 IS '1'", 0), ("1 IS DISTINCT FROM NULL", 1),
        ])


class SortKeyTest(unittest.TestCase):
    def test_null_sorts_first(self):
        values = [b"", "a", 2, None, 1.5, None]
        self.assertEqual(sorted(values, key=sort_key), [None, None, 1.5, 2, "a", b""])


class LogicTest(EvaluatorTestCase):
    def test_three_valued_logic(self):
        self.assert_values([
            ("1 AND 1", 1), ("1 AND 0", 0), ("NULL AND 0", 0), ("NULL AND 1", None), ("0 OR 0", 0), ("0 OR 1", 1),
            ("NULL OR 1", 1), ("NULL OR 0", None), ("NOT 0", 1), ("NOT NULL", None),
        ])

    def test_truth_of_text_and_real(self):
        self.assert_values([("NOT 'abc'", 1), ("NOT '0.5'", 0), ("NOT 0.0", 1), ("'1' AND 2.5", 1)])


class NullTest(EvaluatorTestCase):
    def test_null_propagates(self):
        for op in ["+", "-", "*", "/", "%", "&", "|", "<<", ">>", "||", "=", "!=", "<", "<=", ">", ">="]:
            self.assert_values([(f"NULL {op} 1", None), (f"1 {op} NULL", None)])
        self.assert_values([("-NULL", None), ("+NULL", None), ("~NULL", None)])


class ConcatTest(EvaluatorTestCase):
    def test_concat(self):
        self.assert_values([("'a' || 'b'", "ab"), ("1 || 2", "12"), ("x'6162' || 'c'", "abc"), ("x'c3' || x'a9'", "é")])

    def test_real_to_text(self):
        self.assert_values([
            ("'' || 100.0", "100.0"), ("'' || 0.1", "0.1"), ("'' || (0.1 + 0.2)", "0.30000000000000004"),
            ("'' || 1e15", "1000000000000000.0"), ("'' || 1e17", "1.0e+17"), ("'' || 0.00001", "1.0e-05"),
            ("'' || -0.0", "0.0"), ("'' || 1e999", "Inf"), ("'' || -1e999", "-Inf"),
        ])


class PredicateTest(EvaluatorTestCase):
    def test_between(self):
        self.assert_values([
            ("1 BETWEEN 0 AND 2", 1), ("3 BETWEEN 0 AND 2", 0), ("1 NOT BETWEEN 0 AND 2", 0), ("NULL BETWEEN 0 AND 2", None),
            ("1 BETWEEN NULL AND 0", 0), ("1 BETWEEN NULL AND 2", None),
        ])

    def test_chained_between_finishes(self):
        self.assert_values([("1" + " BETWEEN 0 AND 1" * 60, 1)])

    def test_in(self):
        self.assert_values([
            ("1 IN (2, 1)", 1), ("1 IN (2, 3)", 0), ("1 NOT IN (2, 3)", 1), ("1 IN (NULL, 1)", 1), ("1 IN (NULL, 2)", None),
            ("NULL IN (1)", None), ("NULL IN ()", 0), ("NULL NOT IN ()", 1), ("1 IN ('1')", 0),
        ])

    def test_like(self):
        self.assert_values([
            ("'abc' LIKE 'ABC'", 1), ("'abc' LIKE 'a%'", 1), ("'abc' LIKE 'a_c'", 1), ("'abc' LIKE 'a_'", 0),
            ("'abc' NOT LIKE '%b%'", 0), ("'a' || x'0a' || 'b' LIKE 'a_b'", 1), ("'ä' LIKE 'Ä'", 0), ("'a.c' LIKE 'a.c'", 1),
            ("'abc' LIKE 'a.c'", 0), ("123 LIKE '1%'", 1), ("x'61' LIKE 'a'", 1), ("'' LIKE '%'", 1), ("'ab' LIKE '%ab%ab'", 0),
            ("'a%' LIKE 'a!%' ESCAPE '!'", 1), ("'ab' LIKE 'a!%' ESCAPE '!'", 0), ("'a' LIKE 'a!' ESCAPE '!'", 0),
            ("'%' LIKE '%%' ESCAPE '%'", 1), ("NULL LIKE 'a'", None), ("'a' LIKE NULL", None), ("'a' LIKE 'a' ESCAPE NULL", None),
        ])

    def test_glob(self):
        self.assert_values([
            ("'abc' GLOB 'a*'", 1), ("'abc' GLOB 'A*'", 0), ("'abc' GLOB 'a?c'", 1), ("'abc' NOT GLOB '*b*'", 0),
            ("'b' GLOB '[a-c]'", 1), ("'b' GLOB '[^a-c]'", 0), ("']' GLOB '[]]'", 1), ("'-' GLOB '[]-a]'", 1),
            ("'-' GLOB '[a-]'", 1), ("'z' GLOB '[z-a]'", 1), ("'a' GLOB '[z-a]'", 0), ("'a' GLOB '[^]'", 0),
            ("'[' GLOB '['", 0), ("'^' GLOB '[a^]'", 1), ("'&' GLOB '[&&]'", 1), ("'*' GLOB '[*]'", 1), ("NULL GLOB '*'", None),
        ])

    def test_many_wildcards_finish(self):
        self.assert_values([("'" + "a" * 5000 + "' LIKE '" + "%a" * 30 + "%b'", 0)])

    def test_errors(self):
        self.assert_error("'a' LIKE 'a' ESCAPE 'ab'", "ESCAPE expression must be a single character")
        self.assert_error("'a' GLOB 'a' ESCAPE 'b'", "wrong number of arguments to function glob")
        self.assert_error("'a' REGEXP 'a'", "unsupported operator: REGEXP")


class CollationTest(EvaluatorTestCase):
    def test_collate(self):
        self.assert_values([
            ("'a' = 'A'", 0), ("'a' = 'A' COLLATE nocase", 1), ("'a' COLLATE NOCASE = 'A'", 1), ("'ä' = 'Ä' COLLATE nocase", 0),
            ("'a' = 'a  ' COLLATE rtrim", 1), ("'a' = ' a' COLLATE rtrim", 0), ("'a' COLLATE binary = 'A' COLLATE nocase", 0),
            ("('a' COLLATE nocase) || 'b' = 'AB'", 1), ("'a' COLLATE nocase IS 'A'", 1), ("'a' COLLATE nocase IN ('A')", 1),
            ("'a' IN ('A' COLLATE nocase)", 0), ("'B' COLLATE nocase BETWEEN 'a' AND 'c'", 1), ("'A' COLLATE nocase", "A"),
        ])

    def test_long_chain_looks_at_each_operand_once(self):
        node = parse_expr("1" + " = 1" * 100)
        with patch("tinysqlpy.evaluator.explicit_collation", wraps=explicit_collation) as spy: evaluate(node)
        self.assertLessEqual(spy.call_count, 200)

    def test_unknown_collation(self):
        self.assert_error("'a' = 'a' COLLATE nope", "no such collation sequence: nope")


class CompileTest(EvaluatorTestCase):
    def test_same_as_evaluate(self):
        for sql in [
            "1 + 2 * 3", "7 / 2.0", "'a' = 'A' COLLATE nocase", "NULL IS NULL", "1 AND NULL", "0 OR NULL", "-'3' + 1", "~5",
            "'a' || 'b'", "2 IN (1, 2)", "1 BETWEEN 0 AND 2", "'abc' LIKE 'a%'", "'a' COLLATE nocase", "5 % 3", "1 IS NOT 2",
        ]:
            with self.subTest(sql=sql):
                node = parse_expr(sql)
                value, expected = compile_expr(node)(()), evaluate(node)
                self.assertEqual((type(value), value), (type(expected), expected))

    def test_columns(self):
        for node, row, expected in [
            (Binary(T.PLUS, BoundColumn(1, Affinity.INTEGER), Literal(1)), (0, 4), 5),
            (Binary(T.EQ, BoundColumn(1, Affinity.TEXT), Literal(5)), (0, "5"), 1),
            (Binary(T.LT, BoundColumn(2, Affinity.BLOB, "nocase"), BoundColumn(1, Affinity.BLOB, "nocase")), (0, "B", "a"), 1),
            (Collate(BoundColumn(1, Affinity.BLOB), "nocase"), (0, None), None),
        ]:
            with self.subTest(node=node): self.assertEqual(compile_expr(node)(row), expected)

    def test_errors_wait_for_a_row(self):
        for node, message in [
            (Literal(K.CURRENT_DATE), "unsupported expression"),
            (parse_expr("'a' = 'a' COLLATE nope"), "no such collation sequence: nope"),
            (parse_expr("'{}' -> 'a'"), "unsupported operator"),
        ]:
            with self.subTest(node=node):
                run = compile_expr(node)
                with self.assertRaisesRegex(SQLError, message): run(())

    def test_too_deep(self):
        with self.assertRaisesRegex(SQLError, "expression tree is too large"): compile_expr(parse_expr("1" + "+1" * 100_000))


class UnsupportedTest(EvaluatorTestCase):
    def test_unsupported(self):
        for sql in ["a", "?", "CURRENT_DATE"]:
            self.assert_error(sql, "unsupported expression")
        self.assert_error("'{}' -> 'a'", "unsupported operator")

    def test_too_deep(self):
        self.assert_error("1" + "+1" * 100_000, "expression tree is too large")


if __name__ == "__main__":
    unittest.main()
