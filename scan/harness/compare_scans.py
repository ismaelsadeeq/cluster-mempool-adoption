#!/usr/bin/env python3
"""Compare two scan databases block by block: compare_scans.py OLD NEW.
Every column except the bucket votes, n_displaced and the derived/retagged ones must be identical."""

import sqlite3
import sys

IGNORED = {"label", "pool", "pool_is_mixed", "n_displaced"} | {f"b{i}_{m}" for i in range(1, 5) for m in ("v31", "v30")}

old_db, new_db = sys.argv[1], sys.argv[2]
conn = sqlite3.connect(f"file:{new_db}?mode=ro", uri=True)
conn.execute(f"ATTACH 'file:{old_db}?mode=ro' AS o")
cols = [r[1] for r in conn.execute("PRAGMA table_info(blocks)") if r[1] not in IGNORED and r[1] != "height"]
old_cols = {r[1] for r in conn.execute("PRAGMA o.table_info(blocks)")}
cols = [c for c in cols if c in old_cols]
n = conn.execute("SELECT count(*) FROM blocks JOIN o.blocks ob USING(height)").fetchone()[0]
print(f"{n} blocks in both; comparing {len(cols)} columns")
bad = 0
for c in cols:
    k = conn.execute(f"SELECT count(*) FROM blocks b JOIN o.blocks ob USING(height) WHERE b.{c} IS NOT ob.{c}").fetchone()[0]
    if k:
        bad += 1
        print(f"  DIFF {c}: {k} blocks")
for i in range(1, 5):
    for m in ("v31", "v30"):
        c = f"b{i}_{m}"
        row = conn.execute(f"SELECT sum(ob.{c}), sum(b.{c}), sum(b.{c} > ob.{c}), sum(b.{c} < ob.{c}) FROM blocks b JOIN o.blocks ob USING(height)").fetchone()
        print(f"  {c}: old {row[0]} new {row[1]} (blocks up {row[2]}, down {row[3]})")
print("IDENTICAL outside votes" if bad == 0 else f"{bad} column(s) differ")
