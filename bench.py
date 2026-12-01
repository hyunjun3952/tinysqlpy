import argparse
import statistics
import tempfile
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from tinysqlpy.database import Database, Rows

CREATE = "CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT, score INTEGER)"
LOOKUPS = 100


def values(number: int) -> str: return f"({number}, 'name{number * 7919 % 100003:06d}', {number % 100})"


def run(db: Database, statements: Iterable[str]) -> None:
    for statement in statements: db.execute(statement)


def query(db: Database, sql: str, expected: int) -> Rows:
    rows = db.execute(sql)
    assert rows is not None and len(rows) == expected, (sql, None if rows is None else len(rows))
    return rows


def require_count(db: Database, expected: int, where: str = "") -> None: query(db, f"SELECT id FROM t {where}", expected)


def timed(action: Callable[[], object]) -> float:
    start = time.perf_counter()
    action()
    return time.perf_counter() - start


def suite(path: str | None, rows: int) -> dict[str, float]:
    db, times = Database(path), dict[str, float]()
    keys = [number * rows // LOOKUPS + 1 for number in range(LOOKUPS)]
    inserts = [f"INSERT INTO t VALUES {values(number)}" for number in range(1, rows + 1)]
    bulk = f"INSERT INTO t VALUES {', '.join(map(values, range(1, rows + 1)))}"
    selects = [f"SELECT * FROM t WHERE id = {key}" for key in keys]
    updates = [f"UPDATE t SET score = -1 WHERE id = {key}" for key in keys]
    deletes = [f"DELETE FROM t WHERE id = {key}" for key in keys]
    low_scores = sum(number % 100 < 50 for number in range(1, rows + 1))
    db.execute(CREATE)
    times["insert one by one"] = timed(lambda: run(db, inserts))
    require_count(db, rows)
    db.execute("DELETE FROM t")
    times["insert in one statement"] = timed(lambda: db.execute(bulk))
    require_count(db, rows)
    times["select all"] = timed(lambda: query(db, "SELECT * FROM t", rows))
    times[f"select by id x{LOOKUPS}"] = timed(lambda: [query(db, sql, 1) for sql in selects])
    times["select where"] = timed(lambda: query(db, "SELECT * FROM t WHERE score < 50 AND name > 'name'", low_scores))
    times["select order by"] = timed(lambda: query(db, "SELECT * FROM t ORDER BY name", rows))
    times["update all"] = timed(lambda: db.execute("UPDATE t SET score = score + 1000"))
    require_count(db, rows, "WHERE score >= 1000")
    times[f"update by id x{LOOKUPS}"] = timed(lambda: run(db, updates))
    require_count(db, LOOKUPS, "WHERE score = -1")
    times[f"delete by id x{LOOKUPS}"] = timed(lambda: run(db, deletes))
    require_count(db, rows - LOOKUPS)
    times["delete all"] = timed(lambda: db.execute("DELETE FROM t"))
    require_count(db, 0)
    db.close()
    return times


def measure(rows: int, on_disk: bool) -> dict[str, float]:
    if not on_disk: return suite(None, rows)
    with tempfile.TemporaryDirectory() as directory: return suite(str(Path(directory) / "bench.db"), rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--repeat", type=int, default=5)
    options = parser.parse_args()
    if options.rows <= LOOKUPS or options.repeat < 1: parser.error(f"--rows must be more than {LOOKUPS} and --repeat at least 1")
    results = [(measure(options.rows, False), measure(options.rows, True)) for _ in range(options.repeat)]
    print(f"{options.rows} rows, median (min-max) of {options.repeat} runs, ms")
    print(f"{'':<26}{'memory':>26}{'file':>26}")
    for name in results[0][0]:
        columns: list[str] = []
        for side in (0, 1):
            samples = [result[side][name] * 1000 for result in results]
            columns.append(f"{statistics.median(samples):.1f} ({min(samples):.1f}-{max(samples):.1f})")
        print(f"{name:<26}{columns[0]:>26}{columns[1]:>26}")


if __name__ == "__main__": main()
