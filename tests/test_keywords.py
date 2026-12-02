import unittest

from tinysqlpy.keywords import JOIN_KEYWORDS, RESERVED_KEYWORDS, Keyword, lookup


class KeywordTestCase(unittest.TestCase):
    def assert_reserved(self, keywords, reserved):
        for keyword in keywords:
            with self.subTest(keyword=keyword):
                (self.assertIn if reserved else self.assertNotIn)(keyword, RESERVED_KEYWORDS)


class LookupTest(KeywordTestCase):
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


class KeywordPropertyTest(KeywordTestCase):
    def test_reserved(self):
        self.assert_reserved([Keyword.ADD, Keyword.SELECT, Keyword.FROM, Keyword.WHERE, Keyword.NOTHING], True)

    def test_not_reserved(self):
        self.assert_reserved([Keyword.ABORT, Keyword.KEY, Keyword.LEFT, Keyword.ROW, Keyword.WITH, Keyword.WITHOUT], False)

    def test_reserved_count(self):
        self.assertEqual(len(RESERVED_KEYWORDS), 58)

    def test_join_keywords(self):
        self.assertEqual(
            {keyword.name for keyword in JOIN_KEYWORDS},
            {"NATURAL", "LEFT", "RIGHT", "FULL", "INNER", "OUTER", "CROSS"},
        )


if __name__ == "__main__":
    unittest.main()
