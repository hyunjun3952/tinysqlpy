import unittest

from tinysqlpy.evaluator import evaluate, sort_key
from tinysqlpy.lexer import SQLError
from tinysqlpy.parser import parse_expr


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

    def test_types_order_numbers_text_blobs(self):
        self.assert_values([("1 = '1'", 0), ("999 < '1'", 1), ("'z' < x'00'", 1), ("'a' = x'61'", 0)])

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
        self.assert_values([("'a' || 'b'", "ab"), ("1 || 2", "12"), ("x'6162' || 'c'", "abc")])

    def test_real_to_text(self):
        self.assert_values([
            ("'' || 100.0", "100.0"), ("'' || 0.1", "0.1"), ("'' || (0.1 + 0.2)", "0.30000000000000004"),
            ("'' || 1e15", "1000000000000000.0"), ("'' || 1e17", "1.0e+17"), ("'' || 0.00001", "1.0e-05"),
            ("'' || -0.0", "0.0"), ("'' || 1e999", "Inf"), ("'' || -1e999", "-Inf"),
        ])


class UnsupportedTest(EvaluatorTestCase):
    def test_unsupported(self):
        for sql in ["a", "?", "CURRENT_DATE", "1 IN (1)", "1 BETWEEN 0 AND 2", "'a' LIKE 'a'", "'a' COLLATE nocase"]:
            self.assert_error(sql, "unsupported expression")
        self.assert_error("'{}' -> 'a'", "unsupported operator")

    def test_too_deep(self):
        self.assert_error("1" + "+1" * 100_000, "expression tree is too large")


if __name__ == "__main__":
    unittest.main()
