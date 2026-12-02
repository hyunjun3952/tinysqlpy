import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from typing import override
from unittest.mock import patch

from tinysqlpy.errors import SQLError
from tinysqlpy.pager import FREE_COUNT, PENDING_BYTE, Pager


class PagerTestCase(unittest.TestCase):
    @override
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "test.db")

    def pager(self, path=None):
        pager = Pager(path)
        self.addCleanup(pager.close)
        pager.open()
        return pager

    def sqlite(self, *statements):
        connection = sqlite3.connect(self.path, isolation_level=None)
        try: return [connection.execute(sql).fetchall() for sql in statements]
        finally: connection.close()


class PageTest(PagerTestCase):
    def test_commit_persists_pages(self):
        pager = self.pager(self.path)
        self.assertEqual([pager.allocate() for _ in range(3)], [1, 2, 3])
        pager.write(2, b"x" * 4096)
        pager.commit(); pager.close()
        reopened = self.pager(self.path)
        self.assertEqual((reopened.size, reopened.page_size, reopened.read(2)), (3, 4096, b"x" * 4096))
        self.assertEqual(os.path.getsize(self.path), 3 * 4096)
    def test_rollback(self):
        for path in (None, self.path):
            with self.subTest(path=path):
                pager = self.pager(path)
                pager.allocate(); pager.allocate(); pager.commit()
                pager.write(2, b"x" * 4096); pager.allocate()
                self.assertTrue(pager.rollback())
                self.assertEqual((pager.size, pager.read(2)), (2, bytes(4096)))
                self.assertFalse(pager.rollback())

    def test_unchanged_write_is_not_dirty(self):
        pager = self.pager()
        pager.allocate(); pager.allocate(); pager.commit()
        pager.write(2, bytes(4096))
        self.assertEqual(pager.dirty, {})

    def test_cache_limit(self):
        for path, cached in [(self.path, 4), (None, 10)]:
            with self.subTest(path=path), patch("tinysqlpy.pager.CACHE_PAGES", 4):
                pager = self.pager(path)
                pages = {number: bytes((number,)) * 4096 for number in [pager.allocate() for _ in range(10)][1:]}
                for number, page in pages.items(): pager.write(number, page)
                pager.commit()
                self.assertEqual(len(pager.cache), cached)
                self.assertEqual({number: pager.read(number) for number in pages}, pages)
                self.assertEqual(len(pager.cache), cached)

    def test_missing_page(self):
        pager = self.pager()
        pager.allocate()
        for number in (0, 2, -1):
            with self.subTest(number=number), self.assertRaisesRegex(SQLError, "malformed"): pager.read(number)

    def test_lock_page_is_skipped(self):
        pager = self.pager()
        pager.allocate()
        lock = PENDING_BYTE // 4096 + 1
        pager.size = lock - 1
        self.assertEqual(pager.allocate(), lock + 1)


class FreelistTest(PagerTestCase):
    def test_freed_pages_are_reused(self):
        self.sqlite("PRAGMA page_size=512", "CREATE TABLE t(a)")
        pager = self.pager(self.path)
        pages = [pager.allocate() for _ in range(400)]
        for number in pages: pager.free(number)
        pager.commit(); pager.close()
        reopened = self.pager(self.path)
        size = reopened.size
        self.assertEqual(reopened.header(FREE_COUNT), 400)
        self.assertEqual(sorted(reopened.allocate() for _ in range(400)), pages)
        self.assertEqual((reopened.size, reopened.header(FREE_COUNT)), (size, 0))
        self.assertEqual(reopened.allocate(), size + 1)

    def test_sqlite_freelist(self):
        self.sqlite(
            "PRAGMA page_size=512", "CREATE TABLE t(a)", "INSERT INTO t VALUES (zeroblob(200000))", "DROP TABLE t",
        )
        count = self.sqlite("PRAGMA freelist_count")[0][0][0]
        pager = self.pager(self.path)
        size = pager.size
        self.assertEqual(len({pager.allocate() for _ in range(count)}), count)
        self.assertEqual((pager.size, pager.header(FREE_COUNT)), (size, 0))


class HeaderTest(PagerTestCase):
    def test_sqlite_page_sizes(self):
        for page_size in (512, 1024, 65536):
            with self.subTest(page_size=page_size):
                if os.path.exists(self.path): os.remove(self.path)
                self.sqlite(f"PRAGMA page_size={page_size}", "CREATE TABLE t(a)")
                pager = self.pager(self.path)
                self.assertEqual((pager.page_size, pager.size), (page_size, 2))
                pager.close()

    def test_unsupported_files(self):
        for pragma, message in [
            ("journal_mode=WAL", "WAL"), ("auto_vacuum=FULL", "auto-vacuum"), ("encoding='UTF-16le'", "UTF-8"),
        ]:
            with self.subTest(pragma=pragma):
                if os.path.exists(self.path): os.remove(self.path)
                self.sqlite(f"PRAGMA {pragma}", "CREATE TABLE t(a)")
                with self.assertRaisesRegex(SQLError, message): self.pager(self.path)

    def test_not_a_database(self):
        for content in [b"x", b"x" * 4096, b"SQLite format 3\x00" + bytes(84)]:
            with self.subTest(content=content[:20]):
                with open(self.path, "wb") as file: file.write(content)
                with self.assertRaisesRegex(SQLError, "file is not a database"): self.pager(self.path)

    def test_page_count_larger_than_the_file(self):
        self.sqlite("CREATE TABLE t(a)")
        for count in (3, 100_000, 0xffffffff):
            with self.subTest(count=count):
                with open(self.path, "r+b") as file: file.seek(28); file.write(count.to_bytes(4))
                with self.assertRaisesRegex(SQLError, "malformed"): self.pager(self.path)

    def test_unopenable_path(self):
        with self.assertRaisesRegex(SQLError, "unable to open database file"):
            self.pager(os.path.join(self.path, "missing", "test.db"))


if __name__ == "__main__":
    unittest.main()


class LockTest(PagerTestCase):
    def test_second_open_is_refused_until_the_first_closes(self):
        first = self.pager(self.path)
        first.allocate(); first.commit()
        with self.assertRaisesRegex(SQLError, "^database is locked$"): Pager(self.path).open()
        first.close()
        self.assertEqual(self.pager(self.path).size, 1)

    def test_other_process_is_refused(self):
        self.pager(self.path)
        code = "import sys; from tinysqlpy.pager import Pager; Pager(sys.argv[1]).open()"
        result = subprocess.run([sys.executable, "-c", code, self.path], capture_output=True, text=True)
        self.assertIn("SQLError: database is locked", result.stderr)

    def test_sqlite_can_still_read(self):
        pager = self.pager(self.path)
        pager.allocate(); pager.commit()
        self.assertEqual(self.sqlite("PRAGMA schema_version"), [[(0,)]])

    def test_failed_open_leaves_no_lock(self):
        with open(self.path, "wb") as file: file.write(b"not a database" * 10)
        for _ in range(2):
            with self.assertRaisesRegex(SQLError, "file is not a database"): Pager(self.path).open()
