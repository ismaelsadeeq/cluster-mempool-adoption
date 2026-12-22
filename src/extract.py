#!/usr/bin/env python3
"""Extract everything the figures need into data/*.json, so rendering needs no node or database.

Inputs: the cluster-adoption scan (results.sqlite, analyze.py, block_lin) and a mainnet node over
RPC. Run with the system python:  python3 -I src/extract.py [--adoption-dir DIR]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "results" / "data"

# Two blocks mined three apart, each with a fan-shaped cluster (one low-feerate parent, several
# high-feerate children) whose chunk feerate is well above its best ancestor-set score.
EXAMPLES = [
    {"height": 980003, "parent_pos": 2751},
    {"height": 980000, "parent_pos": 1563},
]
SNAPSHOT_TIP = 981151


def block_txs(src, block_lin: Path, height: int) -> tuple[dict, list[dict]]:
    """Per-tx data for a block (coinbase excluded), with block_lin's sigops-adjusted sizes and
    both model orders computed by block_lin itself."""
    bh = src.block_hash(height)
    blk = src.call("getblock", [bh, 2])
    raw = blk["tx"][1:]
    block, spent = src.block_and_spent(bh)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "b.bin").write_bytes(block)
        (tmp / "s.bin").write_bytes(spent)
        dump = json.loads(subprocess.check_output([str(block_lin), "--block-bin", str(tmp / "b.bin"), "--spent-bin", str(tmp / "s.bin"), "--dump-txs"], text=True))
        by_txid = {t["txid"]: t for t in dump["txs"]}
        case = {"cases": [{"name": str(height), "transactions": [
            {"data": t["hex"], "fee": by_txid[t["txid"]]["fee"], "sigops": by_txid[t["txid"]]["sigops"]} for t in raw]}]}
        (tmp / "case.json").write_text(json.dumps(case))
        orders = json.loads(subprocess.check_output([str(block_lin), "--order-json", str(tmp / "case.json")], text=True))
    idx = {t["txid"]: i for i, t in enumerate(raw)}
    rank30 = {t: i for i, t in enumerate(orders["v30"])}
    rank31 = {t: i for i, t in enumerate(orders["v31"])}
    txs = []
    for i, t in enumerate(raw):
        d = by_txid[t["txid"]]
        txs.append({
            "pos": i + 1,
            "txid": t["txid"],
            "fee": d["fee"],
            "weight": d["weight"],
            "adj_weight": d["adj_weight"],
            "vsize": d["vsize"],
            "parents": sorted(idx[v["txid"]] + 1 for v in t["vin"] if v.get("txid") in idx),
            "rank_v30": rank30.get(t["txid"]),
            "rank_v31": rank31.get(t["txid"]),
        })
    meta = {"height": height, "hash": bh, "time": blk["time"], "n_txs": len(txs), "n_dropped": orders["n_dropped"]}
    return meta, txs


def adoption(analyze, db: Path) -> dict:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    all_rows = [r for r in analyze.reclassified_rows(conn, analyze.MIN_DISAGREEING_PAIRS) if r["height"] <= SNAPSHOT_TIP]
    rows = [r for r in all_rows if r["n_non_singleton_clusters"] >= 1]
    conn.close()
    group = lambda r: analyze.bucket_group(r["label"])
    periods = defaultdict(Counter)
    for r in rows:
        periods[r["height"] // 2016][group(r)] += 1
    scanned = [r["height"] for r in all_rows]
    period_rows = []
    for p in sorted(periods):
        start = p * 2016
        sel = [r for r in rows if r["height"] // 2016 == p]
        period_rows.append({
            "start_height": max(start, min(scanned)), "end_height": min(start + 2015, max(scanned)),
            "complete": min(scanned) <= start and max(scanned) >= start + 2015,
            "first_day": analyze.day_of(sel[0]["block_time"]), "last_day": analyze.day_of(sel[-1]["block_time"]),
            "n": len(sel), **{k: periods[p][k] for k in ("cluster_v31", "ancestor_set", "custom_or_mixed", "inconclusive")},
        })
    last = rows[-2016:]
    pools = defaultdict(Counter)
    for r in last:
        pools[r["pool"]][group(r)] += 1
    monthly = defaultdict(lambda: defaultdict(Counter))
    for r in rows:
        if r["block_time"] >= analyze.V31_RELEASE_TS:
            monthly[r["pool"]][analyze.day_of(r["block_time"])[:7]][group(r)] += 1
    return {
        "snapshot_tip": rows[-1]["height"], "snapshot_day": analyze.day_of(rows[-1]["block_time"]),
        "scope": "blocks with at least one non-singleton cluster",
        "n_scanned": len(all_rows), "n_in_scope": len(rows),
        "difficulty_periods": period_rows,
        "last_2016": {"first_height": last[0]["height"], "last_height": last[-1]["height"],
                      "first_day": analyze.day_of(last[0]["block_time"]), "last_day": analyze.day_of(last[-1]["block_time"]),
                      "pools": {p: dict(c) for p, c in pools.items()}},
        "monthly": {p: {m: dict(c) for m, c in ms.items()} for p, ms in monthly.items()},
        "timeline": timeline(analyze, rows),
    }


def timeline(analyze, rows: list, window: int = 7, min_blocks: int = 5) -> list[dict]:
    """Per pool, from its conclusive blocks since the v31.0 release:
    - first_v31: the day of its first block labelled cluster mempool;
    - majority_from / full_from: the first day from which the share of cluster mempool blocks in
      every trailing `window`-day window stays >= 50% / >= 90% through the snapshot (windows with
      fewer than `min_blocks` conclusive blocks are skipped). None if never sustained."""
    import datetime as dt
    post = [r for r in rows if r["block_time"] >= analyze.V31_RELEASE_TS]
    end = dt.date.fromisoformat(analyze.day_of(post[-1]["block_time"]))
    per_day = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for r in post:
        g = analyze.bucket_group(r["label"])
        if g in ("cluster_v31", "ancestor_set"):
            per_day[r["pool"]][dt.date.fromisoformat(analyze.day_of(r["block_time"]))][g == "cluster_v31"] += 1
    out = []
    for pool, days in per_day.items():
        if not any(v[1] for v in days.values()):
            continue
        shares = {}
        d = min(days)
        while d <= end:
            v31 = n = 0
            for k in range(window):
                x = days.get(d - dt.timedelta(days=k))
                if x:
                    v31 += x[1]
                    n += x[0] + x[1]
            if n >= min_blocks:
                shares[d] = v31 / n
            d += dt.timedelta(days=1)

        def sustained(threshold: float):
            since = None
            for day in sorted(shares, reverse=True):
                if shares[day] < threshold:
                    break
                since = day
            return since.isoformat() if since else None
        out.append({"pool": pool, "first_v31": min(d for d, v in days.items() if v[1]).isoformat(),
                    "majority_from": sustained(0.5), "full_from": sustained(0.9),
                    "conclusive_blocks": sum(v[0] + v[1] for v in days.values())})
    return sorted(out, key=lambda x: x["first_v31"])





def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--adoption-dir", default=str(Path.home() / "bitcoin-dev" / "cluster-adoption"))
    ap.add_argument("--rpc-url", default="http://127.0.0.1:8332")
    ap.add_argument("--rpc-cookie", default="/data/bitcoin/.cookie")
    args = ap.parse_args()
    adir = Path(args.adoption_dir)
    sys.path.insert(0, str(adir))
    import analyze  # noqa: E402
    src = analyze.RpcSource(args.rpc_url, args.rpc_cookie)
    DATA.mkdir(parents=True, exist_ok=True)
    examples = []
    for ex in EXAMPLES:
        meta, txs = block_txs(src, adir / "block_lin", ex["height"])
        conn = sqlite3.connect(f"file:{adir / 'results.sqlite'}?mode=ro", uri=True)
        meta["pool"], meta["label"] = conn.execute("SELECT pool, label FROM blocks WHERE height = ?", (ex["height"],)).fetchone()
        conn.close()
        parent = ex["parent_pos"]
        meta["cluster"] = [parent] + [t["pos"] for t in txs if t["parents"] == [parent]]
        examples.append({"meta": meta, "txs": txs})
        print(f"{ex['height']}: {len(txs)} txs, cluster {meta['cluster']}, {meta['pool']} {meta['label']}")
    (DATA / "examples.json").write_text(json.dumps(examples, separators=(",", ":")))
    (DATA / "adoption.json").write_text(json.dumps(adoption(analyze, adir / "results.sqlite"), indent=1))
    print("wrote", DATA / "examples.json", DATA / "adoption.json")


if __name__ == "__main__":
    main()
