import os
import random
import sqlite3
import tempfile
import unittest

from tinysqlpy.btree import BTree
from tinysqlpy.index import IndexTree, Node, Order, used
from tinysqlpy.pager import Pager
from tinysqlpy.record import decode_record, encode_record

PLAIN = Order(["binary", "binary"], [False, False])
MIXED = Order(["nocase", "binary"], [True, False])


def memory_pager():
    pager = Pager()
    pager.open()
    BTree.create(pager)
    pager.commit()
    return pager


def make_payloads(rng, count, width, start=1):
    words = ["a", "B", "c", "D", "e", "ff", "Gg"]
    return {
        encode_record((rng.randint(0, 40) if rng.random() < 0.9 else None, rng.choice(words) * rng.randint(1, width), rowid))
        for rowid in range(start, start + count)
    }


def ordered(order, payloads): return sorted(payloads, key=lambda payload: order.key(decode_record(payload)))


class IndexTestCase(unittest.TestCase):
    def assert_scan(self, tree, order, payloads):
        self.assertEqual(list(tree.scan()), ordered(order, payloads))


class NodeSizeTest(IndexTestCase):
    def test_incremental_size_matches_sum(self):
        for count, measured in [(0, True), (6, True), (0, False), (6, False)]:
            with self.subTest(children=count, measured=measured):
                node = Node([b"aa", b"bbbb", b"c", b"dddddd", b"e"], list(range(count)))
                if measured: used(node)
                node.add(2, b"xyz"); node.pop(0); node.replace(1, b"q"); node.pop()
                self.assertEqual(used(node), used(Node(list(node.cells), list(node.children))))


class ModelTest(IndexTestCase):
    def test_random_changes(self):
        for seed, count, width, order in [
            (1, 300, 3, PLAIN), (2, 3000, 4, PLAIN), (3, 400, 400, PLAIN), (4, 60, 2500, PLAIN),
            (5, 1500, 6, MIXED), (6, 0, 1, PLAIN),
        ]:
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                tree = IndexTree.create(memory_pager(), order)
                model = make_payloads(rng, count, width)
                tree.apply([], rng.sample(sorted(model), len(model)))
                self.assert_scan(tree, order, model)
                next_rowid = count + 1
                for _ in range(12):
                    removed = set(rng.sample(sorted(model), len(model) * rng.randint(0, 3) // 4))
                    added = make_payloads(rng, rng.randint(0, count // 2), width, next_rowid)
                    next_rowid += count
                    tree.apply(removed, added)
                    model = (model - removed) | added
                    self.assert_scan(tree, order, model)
                tree.apply(model, [])
                self.assertEqual(list(tree.scan()), [])

    def test_seek(self):
        for order in (PLAIN, MIXED):
            with self.subTest(order=order.collations):
                rng = random.Random(9)
                tree = IndexTree.create(memory_pager(), order)
                model = make_payloads(rng, 2000, 3)
                tree.apply([], model)
                for prefix in [(0,), (7,), (40,), (99,), (None,), (3, "a"), (3, "A"), (12, "bbb"), ()]:
                    expected = [
                        payload for payload in ordered(order, model)
                        if order.key(decode_record(payload))[:len(prefix)] == order.key(prefix)
                    ]
                    self.assertEqual(list(tree.seek(prefix)), expected, prefix)

    def test_pages_are_reused(self):
        rng = random.Random(3)
        pager = memory_pager()
        tree = IndexTree.create(pager, PLAIN)
        model = make_payloads(rng, 2000, 30)
        tree.apply([], model)
        size = pager.size
        for _ in range(4):
            tree.apply(model, [])
            tree.apply([], model)
        self.assertLessEqual(pager.size, size + 8)
        tree.destroy()
        other = IndexTree.create(pager, PLAIN)
        other.apply([], model)
        self.assertLessEqual(pager.size, size + 8)

    def test_few_pages_written(self):
        for count, width, changed, limit in [(3000, 4, 1, 4), (3000, 4, 10, 25), (400, 400, 1, 6), (2000, 30, 5, 20)]:
            with self.subTest(count=count, width=width, changed=changed):
                rng = random.Random(count + changed)
                pager = memory_pager()
                tree = IndexTree.create(pager, PLAIN)
                model = make_payloads(rng, count, width)
                tree.apply([], model)
                pager.commit()
                removed = rng.sample(sorted(model), changed)
                tree.apply(removed, make_payloads(rng, changed, width, count + 1))
                self.assertLessEqual(len(pager.dirty), limit)


class SqliteTest(IndexTestCase):
    def check(self, index_sql, order):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "x.db")
            rng = random.Random(11)
            connection = sqlite3.connect(path, isolation_level=None)
            connection.execute("CREATE TABLE t(a, b)")
            sizes = [1, 1, 1, 7, 700, 1500]
            rows = [(rng.randint(0, 200), rng.choice(["k", "K", "m"]) * rng.choice(sizes) + str(n)) for n in range(2500)]
            connection.execute("BEGIN")
            connection.executemany("INSERT INTO t VALUES (?, ?)", rows)
            connection.execute("COMMIT")
            connection.execute(index_sql)
            root = connection.execute("SELECT rootpage FROM sqlite_master WHERE name = 'i'").fetchone()[0]
            everything = [encode_record((a, b, rowid)) for rowid, a, b in connection.execute("SELECT rowid, a, b FROM t")]
            connection.close()
            pager = Pager(path)
            pager.open()
            tree = IndexTree(pager, root, order)
            self.assert_scan(tree, order, everything)
            tree.apply(everything, [])
            self.assertEqual(list(tree.scan()), [])
            shuffled = rng.sample(everything, len(everything))
            for start in range(0, len(shuffled), 500): tree.apply([], shuffled[start:start + 500])
            self.assert_scan(tree, order, everything)
            half = everything[::2]
            tree.apply(half, [])
            tree.apply([], half)
            pager.commit()
            pager.close()
            connection = sqlite3.connect(path)
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            connection.close()

    def test_integrity(self):
        for sql, order in [
            ("CREATE INDEX i ON t(a, b)", PLAIN), ("CREATE INDEX i ON t(a DESC, b)", Order(["binary", "binary"], [True, False])),
            ("CREATE INDEX i ON t(a, b COLLATE nocase DESC)", Order(["binary", "nocase"], [False, True])),
        ]:
            with self.subTest(sql=sql):
                self.check(sql, order)


if __name__ == "__main__":
    unittest.main()
