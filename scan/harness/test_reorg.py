#!/usr/bin/env python3
"""analyze.drop_reorged_blocks on a fake chain source: empty DB, chain shorter than the DB,
a 2-deep and a 20-deep reorg, a gap in stored heights, an orphaned coinbase cache row, a
source on a different chain (refused without deleting anything, whatever the DB size), and the
coinbase cache: migration of the old hash-less schema and dropping entries for a replaced block."""

import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import analyze  # noqa: E402


class FakeSource:
    def __init__(self, hashes: dict[int, str]):
        self.hashes = hashes

    def tip_height(self) -> int:
        return max(self.hashes)

    def block_hash(self, height: int) -> str:
        if height not in self.hashes:
            raise RuntimeError(f"Block height {height} out of range")
        return self.hashes[height]


def make_db(path: Path, heights, cache: bool = True) -> sqlite3.Connection:
    conn = analyze.init_db(path)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(blocks)")]
    for h in heights:
        vals = {c: 0 for c in cols} | {"height": h, "block_hash": f"a{h}", "pool": "p", "coinbase_scriptsig_hex": "", "label": "x"}
        conn.execute(f"INSERT INTO blocks ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [vals[c] for c in cols])
    if cache:
        conn.execute("CREATE TABLE coinbase_addresses (height INTEGER PRIMARY KEY, addresses TEXT NOT NULL)")
        conn.executemany("INSERT INTO coinbase_addresses VALUES (?, '[]')", [(h,) for h in heights])
    conn.commit()
    return conn


def heights(conn: sqlite3.Connection, table: str) -> list[int]:
    return [h for (h,) in conn.execute(f"SELECT height FROM {table} ORDER BY height")]


def main() -> None:
    failures = []

    def check(name: str, got, want) -> None:
        ok = got == want
        print(f"{name}: {'ok' if ok else f'FAIL (got {got}, want {want})'}")
        if not ok:
            failures.append(name)

    with tempfile.TemporaryDirectory() as tmp:
        conn = make_db(Path(tmp) / "empty.sqlite", range(0))
        analyze.drop_reorged_blocks(conn, FakeSource({h: f"a{h}" for h in range(100, 110)}))
        check("empty DB", heights(conn, "blocks"), [])

        conn = make_db(Path(tmp) / "short.sqlite", range(100, 108))
        analyze.drop_reorged_blocks(conn, FakeSource({h: f"a{h}" for h in range(100, 104)}))
        check("chain shorter than DB: blocks", heights(conn, "blocks"), list(range(100, 104)))
        check("chain shorter than DB: cache", heights(conn, "coinbase_addresses"), list(range(100, 104)))

        conn = make_db(Path(tmp) / "reorg2.sqlite", range(100, 118))
        chain = {h: f"a{h}" for h in range(100, 119)} | {116: "b116", 117: "b117"}
        analyze.drop_reorged_blocks(conn, FakeSource(chain))
        check("2-deep reorg: blocks", heights(conn, "blocks"), list(range(100, 116)))
        check("2-deep reorg: cache", heights(conn, "coinbase_addresses"), list(range(100, 116)))

        conn = make_db(Path(tmp) / "orphan.sqlite", range(100, 118))
        conn.execute("INSERT INTO coinbase_addresses VALUES (118, '[\"stale_addr\"]')")
        conn.commit()
        analyze.drop_reorged_blocks(conn, FakeSource({h: f"a{h}" for h in range(100, 119)}))
        check("orphan cache row dropped", heights(conn, "coinbase_addresses"), list(range(100, 118)))

        conn = make_db(Path(tmp) / "deep.sqlite", range(100, 130))
        chain = {h: (f"a{h}" if h < 110 else f"b{h}") for h in range(100, 131)}
        analyze.drop_reorged_blocks(conn, FakeSource(chain))
        check("20-deep reorg: everything above the fork point is dropped", heights(conn, "blocks"), list(range(100, 110)))
        check("20-deep reorg: cache", heights(conn, "coinbase_addresses"), list(range(100, 110)))

        conn = make_db(Path(tmp) / "gap.sqlite", [*range(100, 110), *range(120, 125)])
        chain = {h: (f"a{h}" if h < 122 else f"b{h}") for h in range(100, 126)}
        analyze.drop_reorged_blocks(conn, FakeSource(chain))
        check("reorg above a gap in stored heights", heights(conn, "blocks"), [*range(100, 110), 120, 121])

        conn = make_db(Path(tmp) / "wrongchain.sqlite", range(100, 110))
        try:
            analyze.drop_reorged_blocks(conn, FakeSource({h: f"z{h}" for h in range(100, 110)}), max_depth=5)
            check("wrong chain refused", "no error", "RuntimeError")
        except RuntimeError:
            check("wrong chain refused", "RuntimeError", "RuntimeError")
        check("wrong chain: nothing deleted", heights(conn, "blocks"), list(range(100, 110)))

        conn = make_db(Path(tmp) / "smallwrong.sqlite", range(100, 103))
        try:
            analyze.drop_reorged_blocks(conn, FakeSource({h: f"z{h}" for h in range(100, 110)}))
            check("small DB on a wrong chain refused", "no error", "RuntimeError")
        except RuntimeError:
            check("small DB on a wrong chain refused", "RuntimeError", "RuntimeError")
        check("small DB on a wrong chain: nothing deleted", heights(conn, "blocks"), list(range(100, 103)))

        conn = make_db(Path(tmp) / "replaced.sqlite", range(100, 105))
        analyze.ensure_coinbase_cache(conn)
        check("old cache schema migrated with hashes", conn.execute("SELECT count(*) FROM coinbase_addresses WHERE block_hash = 'a' || height").fetchone()[0], 5)
        conn.execute("UPDATE blocks SET block_hash = 'c104' WHERE height = 104")
        conn.commit()
        analyze.ensure_coinbase_cache(conn)
        check("cache entry for a replaced block dropped", heights(conn, "coinbase_addresses"), list(range(100, 104)))

        conn = make_db(Path(tmp) / "same.sqlite", range(100, 118))
        analyze.drop_reorged_blocks(conn, FakeSource({h: f"a{h}" for h in range(100, 125)}))
        check("no reorg: nothing dropped", heights(conn, "blocks"), list(range(100, 118)))
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
