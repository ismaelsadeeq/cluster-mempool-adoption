#!/usr/bin/env python3
"""Print every number FINDINGS.md cites that report_all.txt doesn't show directly, from one
database snapshot, so the document can be re-synced: findings_numbers.py [--db results.sqlite]
[--control control_2025.sqlite]. Like the report, it uses blocks with >= 1 non-singleton cluster."""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import analyze  # noqa: E402

NOT_SWITCHED = ("AntPool", "SECPOOL", "Binance Pool", "WhitePool", "ULTIMUSPOOL", "Poolin", "CloverPool", "Luxor", "Braiins Pool")


def load(db: str) -> list[dict]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = [r for r in analyze.reclassified_rows(conn, analyze.MIN_DISAGREEING_PAIRS) if r["n_non_singleton_clusters"] >= 1]
    conn.close()
    return rows


def group(r: dict) -> str:
    return analyze.bucket_group(r["label"])


def pct(a: int, b: int) -> str:
    return f"{100.0 * a / b:.1f}%" if b else "-"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "results.sqlite"))
    ap.add_argument("--control", default=str(ROOT / "control_2025.sqlite"))
    args = ap.parse_args()
    rows = load(args.db)
    post = [r for r in rows if r["block_time"] >= analyze.V31_RELEASE_TS]
    day = lambda r: analyze.day_of(r["block_time"])
    print(f"snapshot: heights {rows[0]['height']}..{rows[-1]['height']} ({day(rows[0])} to {day(rows[-1])}), {len(rows)} blocks with >= 1 cluster")

    print("\n[headline]")
    for w in (1008, 2016):
        win = rows[-w:]
        p = sum(group(r) == "cluster_v31" for r in win) / w
        print(f"  last {w} (from {day(win[0])}): v31 {100*p:.1f}% +- {196*math.sqrt(p*(1-p)/w):.1f} pp (95%, binomial)")
    n31 = sum(group(r) == "cluster_v31" for r in post)
    print(f"  after release: v31 {n31}/{len(post)} = {pct(n31, len(post))}; custom {sum(group(r) == 'custom_or_mixed' for r in post)}; inconclusive {sum(group(r) == 'inconclusive' for r in post)}")
    control = load(args.control)
    c = Counter(group(r) for r in control)
    print(f"  June 2025 control: {len(control)} blocks, v31 {c['cluster_v31']}, ancestor_set {c['ancestor_set']}, inconclusive {c['inconclusive']}, custom {c['custom_or_mixed']}; "
          f"v31 votes {sum(r['b1_v31'] + r['b2_v31'] + r['b3_v31'] + r['b4_v31'] for r in control)}")

    print("\n[pools, last 2016 blocks]")
    last = rows[-2016:]
    tot = Counter(r["pool"] for r in last)
    v31 = Counter(r["pool"] for r in last if group(r) == "cluster_v31")
    top = tot.most_common(10)
    print(f"  top 10 cover {pct(sum(n for _, n in top), len(last))} of blocks")
    for p, n in top:
        print(f"  {p:14s} {pct(n, len(last)):>6s} of blocks, v31 {pct(v31[p], n)}")
    ns_share = sum(tot[p] for p in NOT_SWITCHED)
    print(f"  not-switched pools {NOT_SWITCHED}: {pct(ns_share, len(last))} of the last 2016 blocks")
    ns_post = [r for r in post if r["pool"] in NOT_SWITCHED]
    print(f"  not-switched pools since release: {len(ns_post)} blocks, v31 labels {sum(group(r) == 'cluster_v31' for r in ns_post)}, "
          f"v31 votes {sum(r['b1_v31'] + r['b2_v31'] + r['b3_v31'] + r['b4_v31'] for r in ns_post)}")
    for p in NOT_SWITCHED:
        pr = [r for r in post if r["pool"] == p]
        print(f"    {p:13s} {len(pr):5d} blocks, not full (<3.9M WU) {pct(sum(r['block_weight'] < 3_900_000 for r in pr), len(pr))}")
    sbi = [r for r in rows if r["pool"] == "SBI Crypto"]
    print(f"  SBI Crypto: {len(sbi)} blocks, last on {day(sbi[-1]) if sbi else '-'}")

    print("\n[MARA]")
    mara = [r for r in post if r["pool"] == "MARA Pool" and group(r) in ("cluster_v31", "ancestor_set")]
    for lo, hi in (("2026-11-11", "2026-12-11"), ("2026-12-12", "2026-12-18"), ("2026-12-18", "2027-01-01")):
        sel = [r for r in mara if lo <= day(r) < hi]
        print(f"  {lo}..{hi} (excl.): v31 {sum(group(r) == 'cluster_v31' for r in sel)}/{len(sel)} = {pct(sum(group(r) == 'cluster_v31' for r in sel), len(sel))}")
    custom = [r for r in post if group(r) == "custom_or_mixed"]
    print(f"  custom/mixed blocks after release: {[(r['height'], r['pool'], day(r)) for r in custom]}")

    print("\n[ViaBTC]")
    via = [r for r in post if r["pool"] == "ViaBTC"]
    anc = [r for r in via if group(r) == "ancestor_set"]
    v = [r for r in via if group(r) == "cluster_v31"]
    nf = lambda rs: pct(sum(r["block_weight"] < 3_900_000 for r in rs), len(rs))
    print(f"  ancestor-set blocks not full: {nf(anc)} of {len(anc)}; v31 blocks not full: {nf(v)} of {len(v)}")
    for m in ("2026-04", "2026-05"):
        sel = [r for r in anc if day(r).startswith(m)]
        print(f"  ancestor-set blocks in {m} not full: {nf(sel)} of {len(sel)}")
    nd = [r for r in via if day(r) >= "2026-11-01" and group(r) in ("cluster_v31", "ancestor_set")]
    print(f"  Nov-Dec v31 share: {pct(sum(group(r) == 'cluster_v31' for r in nd), len(nd))} of {len(nd)}")

    print("\n[other]")
    ocean = [r for r in rows if r["pool"] == "OCEAN" and r["label"] == "ancestor_set_near"]
    print(f"  OCEAN ancestor_set_near: {len(ocean)} ({sum(r['block_time'] >= analyze.V31_RELEASE_TS for r in ocean)} after release)")
    unk = [r for r in rows if r["pool"] == "Unknown"]
    print(f"  Unknown pool: {len(unk)} blocks ({sum(r['block_time'] >= analyze.V31_RELEASE_TS for r in unk)} after release)")
    v31_rows = [r for r in rows if group(r) == "cluster_v31"]
    no_b12 = [r for r in v31_rows if r["b1_v31"] + r["b1_v30"] + r["b2_v31"] + r["b2_v30"] == 0]
    print(f"  v31 blocks with no bucket-1/2 votes: {len(no_b12)} of {len(v31_rows)}")
    print(f"  labelled blocks with a bucket-1/2 vote against their label: "
          f"{sum(1 for r in rows if (group(r) == 'cluster_v31' and r['b1_v30'] + r['b2_v30'] > 0) or (group(r) == 'ancestor_set' and r['b1_v31'] + r['b2_v31'] > 0))} "
          f"of {sum(group(r) in ('cluster_v31', 'ancestor_set') for r in rows)}")
    big = [r for r in rows if r["n_large_clusters_ge_16"] >= 100]
    print(f"  blocks with >= 100 clusters of >= 16 txs: {len(big)}, mean {sum(r['n_large_clusters_ge_16'] for r in big)/len(big):.0f}, "
          f"max {max(r['n_large_clusters_ge_16'] for r in big)}, exact match {pct(sum(1 for r in big if r['strict_exact_v31'] or r['strict_exact_v30']), len(big))}, "
          f"no diverging cluster {pct(sum(r['n_diverging_clusters'] == 0 for r in big), len(big))}")


if __name__ == "__main__":
    main()
