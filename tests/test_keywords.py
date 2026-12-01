import unittest

from tinysqlpy.keywords import Keyword, as_str, can_be_identifier, is_join_keyword, is_reserved, lookup


class LookupTest(unittest.TestCase):
    def test_every_keyword_in_any_case(self):
        for keyword in Keyword:
            for text in [keyword.name, keyword.name.lower(), keyword.name.title()]:
                with self.subTest(text=text):
                    self.assertIs(lookup(text), keyword)

    def test_not_a_keyword(self):
        for text in ["", "a", "selec", "selects", " select", "current timestamp", "__class__", "a" * 100]:
            with self.subTest(text=text):
                self.assertIsNone(lookup(text))

    def test_non_ascii_is_not_folded_into_a_keyword(self):
        text = "\N{LATIN SMALL LETTER LONG S}elect"
        self.assertEqual(text.upper(), "SELECT")
        self.assertIsNone(lookup(text))


class KeywordPropertyTest(unittest.TestCase):
    def test_as_str(self):
        self.assertEqual(as_str(Keyword.CURRENT_DATE), "CURRENT_DATE")

    def test_reserved(self):
        for keyword in [Keyword.ADD, Keyword.SELECT, Keyword.FROM, Keyword.WHERE, Keyword.NOTHING]:
            with self.subTest(keyword=keyword):
                self.assertTrue(is_reserved(keyword))
                self.assertFalse(can_be_identifier(keyword))

    def test_not_reserved(self):
        for keyword in [Keyword.ABORT, Keyword.KEY, Keyword.LEFT, Keyword.ROW, Keyword.WITH, Keyword.WITHOUT]:
            with self.subTest(keyword=keyword):
                self.assertFalse(is_reserved(keyword))
                self.assertTrue(can_be_identifier(keyword))

    def test_reserved_count(self):
        self.assertEqual(sum(map(is_reserved, Keyword)), 58)

    def test_join_keywords(self):
        self.assertEqual(
            {keyword.name for keyword in Keyword if is_join_keyword(keyword)},
            {"NATURAL", "LEFT", "RIGHT", "FULL", "INNER", "OUTER", "CROSS"},
        )


if __name__ == "__main__":
    unittest.main()
