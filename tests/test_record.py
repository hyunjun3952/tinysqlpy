import unittest

from tinysqlpy.errors import SQLError
from tinysqlpy.record import decode_record, encode_record, encode_varint, read_varint, signed, varint_size
from tinysqlpy.values import MAX_INT, MIN_INT


class RecordTestCase(unittest.TestCase):
    def assert_malformed(self, cases, read, *arguments):
        for data in cases:
            with self.subTest(data=data), self.assertRaisesRegex(SQLError, "malformed"):
                read(data, *arguments)


class VarintTest(RecordTestCase):
    def test_encoding(self):
        for number, expected in [
            (0, "00"), (127, "7f"), (128, "8100"), (16383, "ff7f"), (16384, "818000"), ((1 << 56) - 1, "ff" * 7 + "7f"),
            (1 << 56, "80c0" + "80" * 6 + "00"), (-1, "ff" * 9),
        ]:
            with self.subTest(number=number):
                self.assertEqual(encode_varint(number).hex(), expected)

    def test_round_trip(self):
        for bits in range(64):
            for number in (1 << bits, (1 << bits) - 1, -(1 << bits)):
                with self.subTest(number=number):
                    data = encode_varint(number)
                    value, end = read_varint(b"x" + data + b"y", 1)
                    self.assertEqual((signed(value), end), (signed(number & (1 << 64) - 1), len(data) + 1))
                    self.assertEqual(varint_size(number), len(data))

    def test_truncated(self):
        self.assert_malformed([b"", b"\x80", b"\xff" * 8], read_varint, 0)


class RecordTest(RecordTestCase):
    def test_encoding(self):
        for values, expected in [
            ((), "01"), ((None,), "0200"), ((0, 1), "030809"), ((2, -1), "03010102ff"), ((128,), "02020080"),
            (("a", b"b"), "030f0e6162"), ((1.5,), "02073ff8000000000000"),
        ]:
            with self.subTest(values=values):
                self.assertEqual(encode_record(values).hex(), expected)

    def test_round_trip(self):
        integers = [edge for bits in (7, 15, 23, 31, 47) for edge in (-(1 << bits) - 1, -(1 << bits), (1 << bits) - 1, 1 << bits)]
        for values in [
            (*integers, MIN_INT, MAX_INT, 0, 1, 2), (None, -0.0, 1.0, float("inf")), ("", "é\x00", b"", bytes(range(256))),
            ("\udcff", "\ud800", "𐃿", "x" * 100_000), tuple(range(200)),
        ]:
            with self.subTest(values=values[:5]):
                decoded = decode_record(encode_record(values))
                self.assertEqual([(type(value), value) for value in decoded], [(type(value), value) for value in values])

    def test_invalid_text_keeps_its_bytes(self):
        for text in ["ff", "edb280", "eda080", "eda080ff", "edb280eda080", "c3a9edb3bf80", "eda0"]:
            data = encode_record((bytes.fromhex(text),))
            data = data[:1] + bytes((data[1] + 1,)) + data[2:]
            with self.subTest(text=text): self.assertEqual(encode_record(decode_record(data)), data)

    def test_text_with_both_kinds_of_surrogates(self):
        self.assertEqual(encode_record(("\udcff\ud800",)), bytes.fromhex("0215ffeda080"))

    def test_nan_is_null(self):
        self.assertEqual(decode_record(bytes.fromhex("02077ff8000000000000")), (None,))

    def test_malformed(self):
        self.assert_malformed(
            [bytes.fromhex(data) for data in ["", "05", "020a", "020b", "0201", "030f", "0200ff", "028101"]], decode_record,
        )


if __name__ == "__main__":
    unittest.main()
