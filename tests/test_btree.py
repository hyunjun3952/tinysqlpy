import os
import random
import sqlite3
import tempfile
import unittest
from typing import override
from unittest import mock

from tinysqlpy.btree import PARSED_BYTES, BTree, Node, used
from tinysqlpy.errors import SQLError
from tinysqlpy.pager import FREE_COUNT, Pager
from tinysqlpy.record import decode_record, encode_record
from tinysqlpy.values import MAX_INT, MIN_INT

ROOT = 2

type Blobs = dict[int, bytes]


class BTreeTestCase(unittest.TestCase):
    @override
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "test.db")

    def sqlite(self, *statements):
        connection = sqlite3.connect(self.path, isolation_level=None)
        try: return [connection.execute(sql).fetchall() for sql in statements]
        finally: connection.close()

    def create(self, page_size=512):
        if os.path.exists(self.path): os.remove(self.path)
        self.sqlite(f"PRAGMA page_size={page_size}", "CREATE TABLE t(a BLOB)")

    def pager(self):
        pager = Pager(self.path)
        self.addCleanup(pager.close)
        pager.open()
        return pager

    def rows(self, tree): return {rowid: decode_record(payload)[0] for rowid, payload in tree.scan()}

    def assert_file(self, expected):
        check, rows = self.sqlite("PRAGMA integrity_check", "SELECT rowid, a FROM t ORDER BY rowid")
        self.assertEqual(check, [("ok",)])
        self.assertEqual(rows, sorted(expected.items()))

    def assert_lookups(self, tree, expected, rowids):
        self.assertEqual(tree.last(), max(expected, default=None))
        for rowid in [*rowids, *list(expected)[::11]]:
            payload = tree.find(rowid)
            self.assertEqual(None if payload is None else decode_record(payload)[0], expected.get(rowid), rowid)

    def change(self, tree, expected, rowid, value):
        if value is None:
            tree.delete(rowid); expected.pop(rowid, None); return
        tree.put(rowid, encode_record((value,))); expected[rowid] = value

    def change_many(self, tree, expected, batch):
        tree.change_many({rowid: None if value is None else encode_record((value,)) for rowid, value in batch.items()})
        for rowid, value in batch.items():
            if value is None: expected.pop(rowid, None)
            else: expected[rowid] = value


class RandomChangeTest(BTreeTestCase):
    def test_random_changes(self):
        for page_size, steps, largest in [(512, 3000, 40), (512, 1500, 2000), (1024, 1500, 600), (65536, 600, 150_000)]:
            with self.subTest(page_size=page_size, largest=largest):
                self.create(page_size)
                source = random.Random(page_size + largest)
                expected: Blobs = {}
                pager = self.pager()
                tree = BTree(pager, ROOT)
                for step in range(steps):
                    deleting = expected and source.random() < (0.3 if step < steps // 2 else 0.7)
                    rowid = source.choice(list(expected)) if deleting else source.randint(-steps, steps)
                    value = None if deleting else source.randbytes(source.randint(0, largest))
                    self.change(tree, expected, rowid, value)
                    if step % (steps // 6): continue
                    pager.commit()
                    self.assert_file(expected)
                    self.assertEqual(self.rows(tree), expected)
                    self.assert_lookups(tree, expected, range(-steps, steps + 1, 7))
                for rowid in list(expected): self.change(tree, expected, rowid, None)
                self.assert_lookups(tree, expected, range(-steps, steps + 1, 97))
                pager.commit(); pager.close()
                self.assert_file({})

    def test_random_batches(self):
        for page_size, rounds, largest in [(512, 40, 40), (512, 25, 2000), (1024, 25, 600), (65536, 8, 150_000)]:
            with self.subTest(page_size=page_size, largest=largest):
                self.create(page_size)
                source = random.Random(page_size + largest)
                expected: Blobs = {}
                pager = self.pager()
                tree = BTree(pager, ROOT)
                for step in range(rounds):
                    count = source.choice((1, 2, 30, 300 if largest < 100_000 else 40))
                    deleting = 0.2 if step < rounds // 2 else 0.8
                    chosen = [*source.sample(range(-2000, 2000), count), *source.sample(list(expected), len(expected) // 3)]
                    batch = {
                        rowid: None if source.random() < deleting else source.randbytes(source.randint(0, largest))
                        for rowid in chosen
                    }
                    self.change_many(tree, expected, batch)
                    pager.commit()
                    self.assert_file(expected)
                    self.assert_lookups(tree, expected, range(-2000, 2000, 97))
                self.change_many(tree, expected, dict.fromkeys(expected))
                pager.commit(); pager.close()
                self.assert_file({})

    def test_large_batches(self):
        for name, rowids in [("dense", range(5000)), ("extremes", [MAX_INT, 0, MIN_INT, -1, 1])]:
            with self.subTest(name=name):
                pager = Pager()
                BTree.create(pager)
                for tree in (BTree.create(pager), BTree(pager, 1)):
                    expected: Blobs = {}
                    self.change_many(tree, expected, dict.fromkeys(rowids, b"x" * 300))
                    self.assertEqual(self.rows(tree), expected)
                    self.change_many(tree, expected, dict.fromkeys([*rowids][::2]))
                    self.assertEqual(self.rows(tree), expected)
                    self.change_many(tree, expected, dict.fromkeys(rowids))
                    self.assertEqual(self.rows(tree), {})
                self.assertEqual(pager.header(FREE_COUNT), pager.size - 2)

    def test_batch_stays_inside_a_damaged_key_range(self):
        pager = Pager()
        BTree.create(pager)
        tree, first, second = (BTree.create(pager) for _ in range(3))
        tree.store(tree.root, Node(False, [(50, first.root.to_bytes(4)), (MAX_INT, second.root.to_bytes(4))]))
        items: list[tuple[int, bytes | None]] = [(rowid, bytes(1500)) for rowid in (5, 20)]
        self.assertEqual(tree.change(tree.load(tree.root, 10, 1), items, 0, 10, 1), (False, 1))

    def test_ordered_changes(self):
        for name, rowids in [("ascending", range(3000)), ("descending", range(3000, 0, -1))]:
            with self.subTest(name=name):
                self.create()
                pager = self.pager()
                expected: Blobs = {}
                tree = BTree(pager, ROOT)
                for rowid in rowids: self.change(tree, expected, rowid, b"x" * 20)
                pager.commit()
                self.assert_file(expected)
                for rowid in list(rowids)[:2500]: self.change(tree, expected, rowid, None)
                pager.commit(); pager.close()
                self.assert_file(expected)

    def test_extreme_rowids(self):
        self.create()
        pager = self.pager()
        expected: Blobs = {}
        tree = BTree(pager, ROOT)
        for rowid in (MAX_INT, 0, MIN_INT, -1, 1): self.change(tree, expected, rowid, b"x" * 300)
        tree.delete(12345)
        pager.commit()
        self.assert_file(expected)
        self.assertEqual(list(self.rows(tree)), [MIN_INT, -1, 0, 1, MAX_INT])

    def test_destroy_frees_every_page(self):
        self.create()
        pager = self.pager()
        tree = BTree(pager, ROOT)
        for rowid in range(500): tree.put(rowid, encode_record((bytes(rowid * 7 % 900),)))
        tree.destroy()
        BTree(pager, 1).delete(1)
        pager.commit()
        self.assertEqual(pager.header(FREE_COUNT), pager.size - 1)
        self.assertEqual(self.sqlite("PRAGMA integrity_check"), [[("ok",)]])


class AppendTest(BTreeTestCase):
    def leaves(self, tree, number=None):
        number = tree.root if number is None else number
        node = tree.load(number, MAX_INT, 0)
        if node.leaf: yield number, node; return
        for _, child in node.entries: yield from self.leaves(tree, int.from_bytes(child))

    def test_appended_pages_match_rewritten_pages(self):
        for page_size, size in [(512, 20), (4096, 60), (65536, 300)]:
            with self.subTest(page_size=page_size):
                self.create(page_size)
                pager = self.pager()
                expected: Blobs = {}
                tree = BTree(pager, ROOT)
                for rowid in range(1, 2500): self.change(tree, expected, rowid, b"x" * (rowid % size))
                for number, node in self.leaves(tree):
                    page = pager.read(number)
                    tree.rewrite(number, node)
                    self.assertEqual(pager.read(number), page, number)
                pager.commit(); pager.close()
                self.assert_file(expected)

    def test_append_patches_the_cached_page(self):
        self.create()
        pager = self.pager()
        tree = BTree(pager, ROOT)
        tree.put(1, encode_record((b"a",)))
        with mock.patch.object(tree, "rewrite", wraps=tree.rewrite) as rewrite:
            tree.put(2, encode_record((b"b",)))
            tree.put(3, encode_record((b"c",)))
            rewrite.assert_not_called()
            tree.put(2, encode_record((b"d",)))
            rewrite.assert_called_once()
        self.assertEqual(self.rows(tree), {1: b"a", 2: b"d", 3: b"c"})

    def test_ascending_appends_fill_every_leaf(self):
        for page_size in (512, 4096, 65536):
            with self.subTest(page_size=page_size):
                self.create(page_size)
                pager = self.pager()
                expected: Blobs = {}
                tree = BTree(pager, ROOT)
                for rowid in range(1, 4000): self.change(tree, expected, rowid, b"x" * 20)
                leaves = [node for _, node in self.leaves(tree)]
                cell = len(leaves[0].entries[0][1]) + 2
                for node in leaves[:-1]: self.assertLess(pager.usable - used(node), cell)
                pager.commit(); pager.close()
                self.assert_file(expected)

    def test_rightmost_leaf_may_stay_small(self):
        self.create()
        pager = self.pager()
        expected: Blobs = {}
        tree = BTree(pager, ROOT)
        for rowid in range(1, 400): self.change(tree, expected, rowid, b"x" * 20)
        for rowid in range(399, 380, -1): self.change(tree, expected, rowid, None)
        self.assertEqual(self.rows(tree), expected)
        pager.commit(); pager.close()
        self.assert_file(expected)

    def test_append_to_a_page_with_free_blocks(self):
        for page_size in (512, 4096):
            with self.subTest(page_size=page_size):
                self.create(page_size)
                self.sqlite(
                    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 400) "
                    "INSERT INTO t SELECT zeroblob(i % 23) FROM n",
                    "DELETE FROM t WHERE rowid % 3 = 0 OR rowid % 7 = 0",
                )
                expected = {rowid: bytes(value) for rowid, value in self.sqlite("SELECT rowid, zeroblob(length(a)) FROM t")[0]}
                pager = self.pager()
                tree = BTree(pager, ROOT)
                self.assertEqual(self.rows(tree), expected)
                for rowid in range(401, 700): self.change(tree, expected, rowid, bytes(rowid % 19))
                self.assertEqual(self.rows(tree), expected)
                pager.commit(); pager.close()
                self.assert_file(expected)


class NewTreeTest(BTreeTestCase):
    def test_root_on_the_first_page(self):
        for pager in (Pager(), self.pager()):
            with self.subTest(path=pager.path):
                tree = BTree.create(pager)
                expected: Blobs = {}
                self.assertEqual(tree.root, 1)
                for rowid in range(1000): self.change(tree, expected, rowid, bytes(rowid % 50 * 100))
                pager.commit()
                self.assertEqual(self.rows(tree), expected)
                for rowid in range(0, 1000, 2): self.change(tree, expected, rowid, None)
                self.assertEqual(self.rows(tree), expected)
                for rowid in list(expected): self.change(tree, expected, rowid, None)
                pager.commit()
                self.assertEqual((self.rows(tree), pager.header(FREE_COUNT)), ({}, pager.size - 1))

    def test_cell_that_does_not_fit_the_first_page(self):
        pager = Pager()
        tree = BTree.create(pager)
        expected: Blobs = {}
        self.change(tree, expected, 1, bytes(pager.usable - 60))
        self.assertEqual(self.rows(tree), expected)
        self.change(tree, expected, 1, None)
        self.assertEqual((self.rows(tree), pager.header(FREE_COUNT)), ({}, 1))

    def test_single_child_moves_back_to_the_first_page(self):
        pager = Pager()
        tree = BTree.create(pager)
        expected: Blobs = {}
        for rowid in range(10): self.change(tree, expected, rowid, bytes(398))
        self.assertEqual((self.rows(tree), pager.header(FREE_COUNT)), (expected, 0))
        self.change(tree, expected, 9, None)
        self.assertEqual((self.rows(tree), pager.header(FREE_COUNT)), (expected, 2))


class SharedPageTest(unittest.TestCase):
    def test_child_reached_twice(self):
        pager = Pager()
        BTree.create(pager)
        tree, leaf = BTree.create(pager), BTree.create(pager)
        child = leaf.root.to_bytes(4)
        tree.store(tree.root, Node(False, [(1, child), (MAX_INT, child)]))
        for name, action in [("scan", lambda: list(tree.scan())), ("destroy", tree.destroy)]:
            with self.subTest(name=name), self.assertRaisesRegex(SQLError, "malformed"): action()

    def test_child_merged_with_itself(self):
        pager = Pager()
        BTree.create(pager)
        tree, leaf, other = BTree.create(pager), BTree.create(pager), BTree.create(pager)
        child = leaf.root.to_bytes(4)
        tree.store(tree.root, Node(False, [(10, child), (20, child), (MAX_INT, other.root.to_bytes(4))]))
        for name, action in [("put", lambda: tree.put(1, b"x")), ("delete", lambda: tree.delete(15))]:
            with self.subTest(name=name), self.assertRaisesRegex(SQLError, "malformed"): action()

    def test_overflow_page_reached_twice(self):
        pager = Pager()
        BTree.create(pager)
        tree = BTree.create(pager)
        first = tree.make_cell(1, bytes(10_000))
        second = first[:2] + b"\x02" + first[3:]
        tree.store(tree.root, Node(True, [(1, first), (2, second)]))
        with self.assertRaisesRegex(SQLError, "malformed"): tree.destroy()


class ParsedCacheTest(BTreeTestCase):
    def test_cached_pages_are_limited_by_their_bytes(self):
        for page_size in (512, 4096, 65536):
            with self.subTest(page_size=page_size):
                self.create(page_size)
                self.sqlite(
                    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 9000) "
                    "INSERT INTO t SELECT zeroblob(300) FROM n",
                )
                pager = self.pager()
                self.assertEqual(len(list(BTree(pager, ROOT).scan())), 9000)
                self.assertLessEqual(sum(len(page) for page, _, _ in pager.parsed), PARSED_BYTES)
                self.assertTrue(pager.parsed)
                pager.close()

    def test_overlapping_cells_are_not_cached(self):
        pager = Pager()
        BTree.create(pager)
        tree = BTree.create(pager)
        cell = tree.make_cell(1, bytes(3000))
        tree.store(tree.root, Node(True, [(1, cell)]))
        page = bytearray(pager.read(tree.root))
        page[3:5], page[10:12] = (2).to_bytes(2), page[8:10]
        pager.write(tree.root, bytes(page)); pager.parsed.clear()
        self.assertEqual([rowid for rowid, _ in tree.scan()], [1, 1])
        self.assertFalse(pager.parsed)


class SqliteFileTest(BTreeTestCase):
    def test_reads_and_changes_sqlite_trees(self):
        self.create()
        source = random.Random(1)
        expected = {rowid: source.randbytes(source.choice((0, 30, 400, 5000))) for rowid in range(1, 800)}
        connection = sqlite3.connect(self.path)
        connection.executemany("INSERT INTO t(rowid, a) VALUES (?, ?)", expected.items())
        connection.execute("DELETE FROM t WHERE rowid % 3 = 0")
        connection.commit(); connection.close()
        expected = {rowid: value for rowid, value in expected.items() if rowid % 3}
        pager = self.pager()
        tree = BTree(pager, ROOT)
        self.assertEqual(self.rows(tree), expected)
        for rowid in range(1, 800, 4): self.change(tree, expected, rowid, None)
        for rowid in range(800, 1000): self.change(tree, expected, rowid, source.randbytes(200))
        pager.commit(); pager.close()
        self.assert_file(expected)

    def test_corrupted_files_raise_sql_errors(self):
        self.create()
        pager = self.pager()
        tree = BTree(pager, ROOT)
        for rowid in range(200): tree.put(rowid, encode_record((bytes(rowid * 11 % 700),)))
        for rowid in range(0, 200, 5): tree.delete(rowid)
        pager.commit(); pager.close()
        with open(self.path, "rb") as file: original = file.read()
        source = random.Random(2)
        for trial in range(600):
            damaged = bytearray(original)
            for _ in range(source.randint(1, 8)):
                page = source.randrange(len(damaged) // 512)
                offset = source.randrange(source.choice((16, 512))) if page else source.randrange(28, 40)
                damaged[page * 512 + offset] = source.randrange(256)
            with open(self.path, "wb") as file: file.write(damaged)
            with self.subTest(trial=trial):
                pager = Pager(self.path)
                try:
                    pager.open()
                    tree = BTree(pager, ROOT)
                    self.rows(tree)
                    for rowid in range(0, 200, 7): tree.delete(rowid)
                    for rowid in range(200, 230): tree.put(rowid, encode_record((bytes(300),)))
                    tree.destroy()
                except SQLError: pass
                finally: pager.close()


if __name__ == "__main__":
    unittest.main()
