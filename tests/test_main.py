import io
import unittest
from unittest.mock import patch

from tinysqlpy.main import main


def run(lines, encoding="utf-8"):
    output = io.TextIOWrapper(io.BytesIO(), encoding=encoding, newline="\n")
    with patch("builtins.input", side_effect=lines), patch("sys.stdout", output): main()
    output.flush()
    return output.buffer.getvalue().decode(encoding)


class ReplTest(unittest.TestCase):
    def test_session_survives(self):
        for line in ["", "   ", KeyboardInterrupt, "SELECT x FROM t", "nonsense"]:
            with self.subTest(line=line):
                output = run(["CREATE TABLE t(a)", "INSERT INTO t VALUES (1)", line, "SELECT a FROM t", EOFError])
                self.assertIn("(1,)\n", output)

    def test_end_of_input_exits(self):
        self.assertEqual(run([EOFError]), "\n")

    def test_unencodable_output_is_escaped(self):
        for sql, expected in [("SELECT 'é'", "('\\xe9',)\n\n"), ('SELECT * FROM "é"', "no such table: \\xe9\n\n")]:
            with self.subTest(sql=sql):
                self.assertEqual(run([sql, EOFError], "ascii"), expected)


if __name__ == "__main__":
    unittest.main()
