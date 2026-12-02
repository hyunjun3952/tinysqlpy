import io
import os
import tempfile
import unittest
from unittest.mock import patch

from tinysqlpy.main import main


class MainTestCase(unittest.TestCase):
    def output(self, lines, encoding="utf-8", arguments=()):
        output = io.TextIOWrapper(io.BytesIO(), encoding=encoding, newline="\n")
        argv = ["tinysqlpy", *arguments]
        with patch("builtins.input", side_effect=lines), patch("sys.stdout", output), patch("sys.argv", argv): main()
        output.flush()
        return output.buffer.getvalue().decode(encoding)

    def assert_output(self, lines, expected, encoding="utf-8", arguments=()):
        self.assertEqual(self.output(lines, encoding, arguments), expected)


class ReplTest(MainTestCase):
    def test_session_survives(self):
        for line in ["", "   ", KeyboardInterrupt, "SELECT x FROM t", "nonsense"]:
            with self.subTest(line=line):
                output = self.output(["CREATE TABLE t(a)", "INSERT INTO t VALUES (1)", line, "SELECT a FROM t", EOFError])
                self.assertIn("(1,)\n", output)

    def test_end_of_input_exits(self):
        self.assert_output([EOFError], "\n")

    def test_unencodable_output_is_escaped(self):
        for sql, expected in [("SELECT 'é'", "('\\xe9',)\n\n"), ('SELECT * FROM "é"', "no such table: \\xe9\n\n")]:
            with self.subTest(sql=sql):
                self.assert_output([sql, EOFError], expected, "ascii")

    def test_undecodable_input_keeps_its_bytes(self):
        source = io.TextIOWrapper(io.BytesIO(b"SELECT '\xff' = (x'ff' || '')\n"), encoding="utf-8")
        output = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n")
        with patch("sys.stdin", source), patch("sys.stdout", output), patch("sys.argv", ["tinysqlpy"]): main()
        output.flush()
        self.assertIn("(1,)\n", output.buffer.getvalue().decode())

    def test_database_file(self):
        with tempfile.TemporaryDirectory() as directory:
            arguments = [os.path.join(directory, "test.db")]
            self.output(["CREATE TABLE t(a)", "INSERT INTO t VALUES (1)", EOFError], arguments=arguments)
            self.assert_output(["SELECT a FROM t", EOFError], "(1,)\n\n", arguments=arguments)

    def test_startup_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            for arguments, message in [
                ([directory], "unable to open database file"), (["a", "b"], "usage: tinysqlpy [database]"),
            ]:
                with self.subTest(message=message), self.assertRaises(SystemExit) as caught:
                    self.output([EOFError], arguments=arguments)
                self.assertEqual(caught.exception.code, message)


if __name__ == "__main__":
    unittest.main()
