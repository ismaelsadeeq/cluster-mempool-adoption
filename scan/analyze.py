#!/usr/bin/env python3
"""Read-only REST fetcher, SQLite store, classifier, and reporter for measuring
miner adoption of Bitcoin Core cluster mempool block building (v31.0+).

Usage:
  # Fetch + analyze blocks from 2026-04-01 to tip (resumable SQLite DB)
  python3 analyze.py scan --rest-url http://127.0.0.1:8332 --db results.sqlite

  # Fetch a specific height range
  python3 analyze.py scan --rest-url http://127.0.0.1:8332 --db results.sqlite \
      --start-height 940000 --end-height 941000

  # Validate L_v31 against one read-only getblocktemplate JSON file
  python3 analyze.py validate-gbt --gbt-json gbt.json

  # Print summary tables from SQLite
  python3 analyze.py report --db results.sqlite
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import multiprocessing
import os
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_BIN = HERE / "block_lin"

# 2026-04-01 00:00:00 UTC (2-week pre-v31.0 control window; v31.0 tagged 2026-04-15)
DEFAULT_START_TS = int(dt.datetime(2026, 4, 1, 0, 0, 0, tzinfo=dt.timezone.utc).timestamp())
V31_RELEASE_TS = int(dt.datetime(2026, 4, 15, 0, 0, 0, tzinfo=dt.timezone.utc).timestamp())

# Coinbase ASCII substring tags -> (pool_name, is_mixed_template_pool)
# Pools using DATUM or Stratum v2 allow miners to build their own templates, so the
# coinbase tag does not identify who constructed the block template.
POOL_TAGS: list[tuple[str, str, bool]] = [
    ("Foundry USA", "Foundry USA", False),
    ("AntPool", "AntPool", False),
    ("ViaBTC", "ViaBTC", False),
    ("F2Pool", "F2Pool", False),
    ("SpiderPool", "SpiderPool", False),
    ("MARA Pool", "MARA Pool", False),
    ("Mara Pool", "MARA Pool", False),
    ("SecPool", "SecPool", False),
    ("Luxor", "Luxor", False),
    ("SBI Crypto", "SBI Crypto", False),
    ("Binance", "Binance Pool", False),
    ("Braiins", "Braiins Pool", True),   # Stratum v2 job declaration support
    ("SlushPool", "Braiins Pool", True),
    ("OCEAN", "OCEAN", True),           # DATUM / miner-built templates
    ("DATUM", "DATUM (Unknown)", True),
    ("DEMAND", "DEMAND", True),         # Stratum v2
    ("BTC.com", "BTC.com", False),
    ("Poolin", "Poolin", False),
    ("ULTIMUS", "ULTIMUSPOOL", False),
    ("WhitePool", "WhitePool", False),
    ("Carbon Negative", "Carbon Negative", False),
    ("MiningSquared", "Mining Squared", False),
    ("Solo CK", "CKPool (solo)", False),
    ("ckpool", "CKPool (solo)", False),
    ("NiceHash", "NiceHash", False),
    ("EMCD", "EMCDPool", False),
    ("KanoPool", "KanoPool", False),
    ("TerraPool", "TerraPool", False),
    ("PEGA Pool", "PEGA Pool", False),
    ("Public Pool", "Public Pool", False),
    ("parasite", "Parasite", False),
]


def attribute_pool(scriptsig_hex: str, pool_map_json: dict | None = None) -> tuple[str, bool]:
    """Identify pool name and whether it accepts miner-built templates (DATUM/SV2)."""
    try:
        raw = bytes.fromhex(scriptsig_hex)
    except ValueError:
        return ("Unknown", False)
    text = "".join(chr(b) if 32 <= b < 127 else " " for b in raw)

    # Optional external mapping (e.g., mempool/mining-pools pools-v2.json)
    if pool_map_json:
        for entry in pool_map_json.get("pools", pool_map_json if isinstance(pool_map_json, list) else []):
            name = entry.get("name", "")
            for tag in entry.get("tags", []):
                if tag and tag in text:
                    mixed = any(m in name.lower() for m in ("ocean", "braiins", "demand", "datum"))
                    return (name, mixed)

    for needle, pool, mixed in POOL_TAGS:
        if needle.lower() in text.lower():
            return (pool, mixed)
    return ("Unknown", False)


def rest_get(rest_url: str, path: str, timeout: float = 30.0) -> bytes:
    url = rest_url.rstrip("/") + path
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def rest_get_json(rest_url: str, path: str, timeout: float = 30.0) -> dict:
    return json.loads(rest_get(rest_url, path, timeout=timeout).decode("utf-8"))


def find_start_height(source: "Source", target_ts: int, tip_height: int) -> int:
    """Binary search for the first block height with timestamp >= target_ts."""
    lo, hi = 1, tip_height
    while lo < hi:
        mid = (lo + hi) // 2
        if source.block_time(source.block_hash(mid)) < target_ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


def write_compact_size(out: bytearray, n: int) -> None:
    if n < 253:
        out.append(n)
    elif n <= 0xFFFF:
        out.append(253)
        out += n.to_bytes(2, "little")
    elif n <= 0xFFFFFFFF:
        out.append(254)
        out += n.to_bytes(4, "little")
    else:
        out.append(255)
        out += n.to_bytes(8, "little")


def spent_outputs_from_verbose_block(block: dict) -> bytes:
    """Serialize getblock verbosity 3 prevouts exactly like /rest/spenttxouts/<hash>.bin."""
    out = bytearray()
    write_compact_size(out, len(block["tx"]))
    for i, tx in enumerate(block["tx"]):
        if i == 0:
            write_compact_size(out, 0)
            continue
        write_compact_size(out, len(tx["vin"]))
        for vin in tx["vin"]:
            prevout = vin["prevout"]
            out += int(prevout["value"] * 100_000_000).to_bytes(8, "little", signed=True)
            script = bytes.fromhex(prevout["scriptPubKey"]["hex"])
            write_compact_size(out, len(script))
            out += script
    return bytes(out)


class Source:
    def tip_height(self) -> int:
        raise NotImplementedError

    def block_hash(self, height: int) -> str:
        raise NotImplementedError

    def block_time(self, block_hash: str) -> int:
        raise NotImplementedError

    def block_and_spent(self, block_hash: str) -> tuple[bytes, bytes]:
        raise NotImplementedError


class RestSource(Source):
    def __init__(self, url: str) -> None:
        self.url = url

    def tip_height(self) -> int:
        return int(rest_get_json(self.url, "/rest/chaininfo.json")["blocks"])

    def block_hash(self, height: int) -> str:
        return rest_get(self.url, f"/rest/blockhashbyheight/{height}.hex").decode("ascii").strip()

    def block_time(self, block_hash: str) -> int:
        return rest_get_json(self.url, f"/rest/headers/{block_hash}.json?count=1")[0]["time"]

    def block_and_spent(self, block_hash: str) -> tuple[bytes, bytes]:
        return (rest_get(self.url, f"/rest/block/{block_hash}.bin"),
                rest_get(self.url, f"/rest/spenttxouts/{block_hash}.bin"))


class RpcSource(Source):
    """Read-only JSON-RPC source (getblockchaininfo, getblockhash, getblockheader, getblock)."""

    def __init__(self, url: str, cookie_path: str) -> None:
        self.url = url
        self.cookie_path = cookie_path

    def call(self, method: str, params: list, timeout: float = 120.0):
        auth = base64.b64encode(Path(self.cookie_path).read_bytes().strip()).decode("ascii")
        body = json.dumps({"jsonrpc": "1.0", "id": "cluster-adoption", "method": method, "params": params}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                reply = json.loads(resp.read().decode("utf-8"), parse_float=Decimal)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"RPC {method}{params} failed: HTTP {e.code} {e.read().decode('utf-8', 'replace')}") from None
        if reply.get("error"):
            raise RuntimeError(f"RPC {method} failed: {reply['error']}")
        return reply["result"]

    def tip_height(self) -> int:
        return int(self.call("getblockchaininfo", [])["blocks"])

    def block_hash(self, height: int) -> str:
        return self.call("getblockhash", [height])

    def block_time(self, block_hash: str) -> int:
        return int(self.call("getblockheader", [block_hash])["time"])

    def block_and_spent(self, block_hash: str) -> tuple[bytes, bytes]:
        raw = bytes.fromhex(self.call("getblock", [block_hash, 0]))
        verbose = self.call("getblock", [block_hash, 3])
        return raw, spent_outputs_from_verbose_block(verbose)


def make_source(args: argparse.Namespace) -> Source:
    if args.rest_url:
        return RestSource(args.rest_url)
    return RpcSource(args.rpc_url, args.rpc_cookie)


_WORKER_SOURCE: Source | None = None


def _worker_init(source: Source) -> None:
    global _WORKER_SOURCE
    _WORKER_SOURCE = source


def _worker_fetch(height: int) -> tuple[int, bytes, bytes]:
    assert _WORKER_SOURCE is not None
    block_hash = _WORKER_SOURCE.block_hash(height)
    block_bytes, spent_bytes = _WORKER_SOURCE.block_and_spent(block_hash)
    return height, block_bytes, spent_bytes


def init_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=120)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS blocks (
            height INTEGER PRIMARY KEY,
            block_hash TEXT NOT NULL,
            block_time INTEGER NOT NULL,
            block_weight INTEGER NOT NULL,
            pool TEXT NOT NULL,
            pool_is_mixed INTEGER NOT NULL,
            coinbase_scriptsig_hex TEXT NOT NULL,
            n_txs_total INTEGER NOT NULL,
            n_txs_used INTEGER NOT NULL,
            n_singletons INTEGER NOT NULL,
            n_non_singleton_clusters INTEGER NOT NULL,
            n_branching_clusters INTEGER NOT NULL,
            n_oversized_clusters INTEGER NOT NULL,
            n_oversized_txs INTEGER NOT NULL,
            max_cluster_tx_count INTEGER NOT NULL,
            max_cluster_adj_weight INTEGER NOT NULL,
            n_large_clusters_ge_16 INTEGER NOT NULL,
            n_large_clusters_ge_32 INTEGER NOT NULL,
            n_clusters_gt_25_txs INTEGER NOT NULL,
            n_txs_gt_25_anc_or_desc INTEGER NOT NULL,
            n_1p1c_sub_tenth_sat_vb INTEGER NOT NULL,
            n_diverging_clusters INTEGER NOT NULL,
            n_diverging_clusters_with_x INTEGER NOT NULL,
            max_diverging_gap_sat_vb REAL NOT NULL,
            sum_diverging_gap_sat_vb REAL NOT NULL,
            strict_exact_v31 INTEGER NOT NULL,
            strict_exact_v30 INTEGER NOT NULL,
            trimmed_exact_v31 INTEGER NOT NULL,
            trimmed_exact_v30 INTEGER NOT NULL,
            n_outliers_removed INTEGER NOT NULL,
            lis_v31_len INTEGER NOT NULL,
            lis_v30_len INTEGER NOT NULL,
            n_disagreeing_pairs_raw INTEGER NOT NULL,
            wrong_pairs_v31_raw INTEGER NOT NULL,
            wrong_pairs_v30_raw INTEGER NOT NULL,
            n_disagreeing_pairs_trimmed INTEGER NOT NULL,
            wrong_pairs_v31_trimmed INTEGER NOT NULL,
            wrong_pairs_v30_trimmed INTEGER NOT NULL,
            mono_v31_chunk_raw REAL NOT NULL,
            mono_v30_score_raw REAL NOT NULL,
            mono_v31_chunk_trimmed REAL NOT NULL,
            mono_v30_score_trimmed REAL NOT NULL,
            b1_v31 INTEGER NOT NULL,
            b1_v30 INTEGER NOT NULL,
            b2_v31 INTEGER NOT NULL,
            b2_v30 INTEGER NOT NULL,
            b3_v31 INTEGER NOT NULL,
            b3_v30 INTEGER NOT NULL,
            b4_v31 INTEGER NOT NULL,
            b4_v30 INTEGER NOT NULL,
            label TEXT NOT NULL,
            n_displaced INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    return conn


MIN_DISAGREEING_PAIRS = 100
BUCKETS = (("b1", "b1_cluster_chunk_feerate"), ("b2", "b2_intra_chunk_order"), ("b3", "b3_wu_vs_vb"), ("b4", "b4_equal_feerate_tiebreak"))


def flatten_buckets(res: dict) -> dict:
    """block_lin output with its nested bucket counts also under the column names (b1_v31, ...)."""
    flat = dict(res)
    for short, name in BUCKETS:
        flat[f"{short}_v31"], flat[f"{short}_v30"] = res[name]["v31"], res[name]["v30"]
    return flat


def classify_block(r: dict, pool_is_mixed: bool, min_pairs: int = MIN_DISAGREEING_PAIRS) -> str:
    """Classify a block by positive evidence only: it must match one model on pairs where the
    two models disagree. Too few such pairs means inconclusive, never a default label."""
    if r["n_disagreeing_pairs_raw"] < min_pairs:
        return "inconclusive"
    if r["strict_exact_v31"] and not r["strict_exact_v30"]:
        return "cluster_v31"
    if r["strict_exact_v30"] and not r["strict_exact_v31"]:
        return "ancestor_set"

    # Per-model outliers: txs outside that model's longest consistent subsequence of the mined
    # order (accelerated / prioritised txs). Accept a small count for one model only when the
    # other model needs far more removals.
    n_used = r["n_txs_used"]
    out31 = n_used - r["lis_v31_len"]
    out30 = n_used - r["lis_v30_len"]
    allowed = max(5, n_used // 100)
    if out31 <= allowed and out30 >= 10 * max(out31, 1):
        return "cluster_v31_trimmed"
    if out30 <= allowed and out31 >= 10 * max(out30, 1):
        return "ancestor_set_trimmed"

    # "Near": one model gets almost every disagreeing pair right. It must also order the block at
    # least as monotonically as the other model, and when buckets 1-3 have votes their majority must
    # agree, so equal-feerate tie-breaks (bucket 4) alone cannot decide a block.
    dt_trim = r["n_disagreeing_pairs_trimmed"]
    if dt_trim > 0:
        w31 = r["wrong_pairs_v31_trimmed"] / dt_trim
        w30 = r["wrong_pairs_v30_trimmed"] / dt_trim
        m31, m30 = r["mono_v31_chunk_trimmed"], r["mono_v30_score_trimmed"]
        v31_votes = r["b1_v31"] + r["b2_v31"] + r["b3_v31"]
        v30_votes = r["b1_v30"] + r["b2_v30"] + r["b3_v30"]
        enough = v31_votes + v30_votes >= 10
        if m31 >= 0.98 and m31 >= m30 and w31 <= 0.05 and w30 >= 0.50 and (not enough or v31_votes > v30_votes):
            return "cluster_v31_near"
        if m30 >= 0.98 and m30 >= m31 and w30 <= 0.05 and w31 >= 0.50 and (not enough or v30_votes > v31_votes):
            return "ancestor_set_near"

    if r["mono_v31_chunk_trimmed"] < 0.90 and r["mono_v30_score_trimmed"] < 0.90:
        return "custom_resorted"
    if pool_is_mixed:
        return "mixed_ambiguous"
    return "custom_or_ambiguous"


def reclassified_rows(conn: sqlite3.Connection, min_pairs: int) -> list[dict]:
    """All blocks with labels recomputed from stored columns (classifier changes need no rescan).
    Read-only: the database is not modified."""
    conn.row_factory = sqlite3.Row
    rows = []
    for r in conn.execute("SELECT * FROM blocks ORDER BY height").fetchall():
        row = dict(r)
        row["label"] = classify_block(row, bool(row["pool_is_mixed"]), min_pairs)
        rows.append(row)
    conn.row_factory = None
    return rows


def insert_row(conn: sqlite3.Connection, height: int, r: dict, pool: str, mixed: bool, label: str) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO blocks VALUES (
            ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
        )
        """,
        (
            height,
            r["block_hash"],
            r["block_time"],
            r["block_weight"],
            pool,
            1 if mixed else 0,
            r["coinbase_scriptsig_hex"],
            r["n_txs_total"],
            r["n_txs_used"],
            r["n_singletons"],
            r["n_non_singleton_clusters"],
            r["n_branching_clusters"],
            r["n_oversized_clusters"],
            r["n_oversized_txs"],
            r["max_cluster_tx_count"],
            r["max_cluster_adj_weight"],
            r["n_large_clusters_ge_16"],
            r["n_large_clusters_ge_32"],
            r["n_clusters_gt_25_txs"],
            r["n_txs_gt_25_anc_or_desc"],
            r["n_1p1c_sub_tenth_sat_vb"],
            r["n_diverging_clusters"],
            r["n_diverging_clusters_with_intervening_x"],
            r["max_diverging_gap_sat_vb"],
            r["sum_diverging_gap_sat_vb"],
            1 if r["strict_exact_v31"] else 0,
            1 if r["strict_exact_v30"] else 0,
            1 if r["trimmed_exact_v31"] else 0,
            1 if r["trimmed_exact_v30"] else 0,
            r["n_outliers_removed"],
            r["lis_v31_len"],
            r["lis_v30_len"],
            r["n_disagreeing_pairs_raw"],
            r["wrong_pairs_v31_raw"],
            r["wrong_pairs_v30_raw"],
            r["n_disagreeing_pairs_trimmed"],
            r["wrong_pairs_v31_trimmed"],
            r["wrong_pairs_v30_trimmed"],
            r["mono_v31_chunk_raw"],
            r["mono_v30_score_raw"],
            r["mono_v31_chunk_trimmed"],
            r["mono_v30_score_trimmed"],
            r["b1_cluster_chunk_feerate"]["v31"],
            r["b1_cluster_chunk_feerate"]["v30"],
            r["b2_intra_chunk_order"]["v31"],
            r["b2_intra_chunk_order"]["v30"],
            r["b3_wu_vs_vb"]["v31"],
            r["b3_wu_vs_vb"]["v30"],
            r["b4_equal_feerate_tiebreak"]["v31"],
            r["b4_equal_feerate_tiebreak"]["v30"],
            label,
            r["n_displaced"],
        ),
    )


def drop_reorged_blocks(conn: sqlite3.Connection, source, max_depth: int = 2016) -> None:
    """Find the fork point between the stored blocks and the source's active chain (the highest
    stored block still in it) and delete every stored block above it, so the scan fetches the
    replacements. Cached coinbases are deleted with their block, and any cached coinbase without a
    matching stored block is dropped too. Refuses (deleting nothing) when more than `max_depth`
    blocks would go or when no stored block is in the source's chain: a different chain."""
    tip = source.tip_height()
    stale = []
    fork_found = False
    for h, block_hash in conn.execute("SELECT height, block_hash FROM blocks ORDER BY height DESC").fetchall():
        if h <= tip and source.block_hash(h) == block_hash:
            fork_found = True
            break
        stale.append(h)
        if len(stale) > max_depth:
            raise RuntimeError(f"More than {max_depth} stored blocks are not in the source's chain: wrong node or network?")
    if stale and not fork_found:
        raise RuntimeError("No stored block is in the source's chain: wrong node or network? Nothing was deleted.")
    if stale:
        print(f"Reorged since last scan, rescanning heights {sorted(stale)}", flush=True)
    has_cache = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'coinbase_addresses'").fetchone()
    with conn:
        conn.executemany("DELETE FROM blocks WHERE height = ?", [(h,) for h in stale])
    if has_cache:
        ensure_coinbase_cache(conn)


def cmd_scan(args: argparse.Namespace) -> None:
    # Same mapping as retag (coinbase tags only here; retag adds payout addresses), so names agree.
    by_address, tags = load_pool_map(args.pools_json)
    source = make_source(args)
    tip_height = source.tip_height()
    start_height = args.start_height if args.start_height is not None else find_start_height(source, args.start_ts, tip_height)
    end_height = args.end_height if args.end_height is not None else tip_height

    conn = init_db(Path(args.db))
    drop_reorged_blocks(conn, source)
    done = {row[0] for row in conn.execute("SELECT height FROM blocks WHERE height BETWEEN ? AND ?", (start_height, end_height))}
    todo = [h for h in range(start_height, end_height + 1) if h not in done]
    print(f"Scanning heights {start_height}..{end_height} ({len(todo)} remaining, {len(done)} cached)", flush=True)
    if not todo:
        conn.close()
        if isinstance(source, RpcSource):
            cmd_retag(args)
        return

    proc = subprocess.Popen(
        [str(args.bin), "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin and proc.stdout

    try:
        with tempfile.TemporaryDirectory() as tmpdir, \
                multiprocessing.Pool(args.workers, initializer=_worker_init, initargs=(source,)) as pool:
            bpath = Path(tmpdir) / "block.bin"
            spath = Path(tmpdir) / "spent.bin"
            for idx, (h, bdata, sdata) in enumerate(pool.imap(_worker_fetch, todo), 1):
                bpath.write_bytes(bdata)
                spath.write_bytes(sdata)
                proc.stdin.write(f"{bpath}\t{spath}\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError(f"block_lin exited unexpectedly at height {h}")
                res = flatten_buckets(json.loads(line))
                pool_name, mixed = attribute_pool_mempool(res["coinbase_scriptsig_hex"], [], by_address, tags)
                label = classify_block(res, mixed, args.min_pairs)
                insert_row(conn, h, res, pool_name, mixed, label)
                if idx % 100 == 0 or idx == len(todo):
                    conn.commit()
                    print(f"  [{idx}/{len(todo)}] height={h} pool={pool_name} label={label}", flush=True)
    finally:
        proc.stdin.close()
        rc = proc.wait()
        conn.commit()
        conn.close()
        if rc != 0:
            raise RuntimeError(f"block_lin exited with status {rc}")
    if isinstance(source, RpcSource):
        # Attribute new blocks by payout address too, and store labels for the final pools.
        cmd_retag(args)


def cmd_validate_gbt(args: argparse.Namespace) -> None:
    out = subprocess.check_output([str(args.bin), "--gbt-json", str(args.gbt_json)], text=True)
    print(out.strip())


def bucket_group(label: str) -> str:
    if label.startswith("cluster_v31"):
        return "cluster_v31"
    if label.startswith("ancestor_set"):
        return "ancestor_set"
    if label == "inconclusive":
        return "inconclusive"
    return "custom_or_mixed"


def short_count(n: int) -> str:
    """Compact count for tables: 950, 12.3k, 4.5M, 10.0G."""
    for div, suffix in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if n >= div:
            return f"{n / div:.1f}{suffix}"
    return str(n)


def cmd_report(args: argparse.Namespace) -> None:
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=120)
    all_rows = reclassified_rows(conn, args.min_pairs)
    conn.close()
    rows = [r for r in all_rows if r["n_non_singleton_clusters"] >= args.min_clusters]
    print(f"Filter: >= {args.min_clusters} non-singleton cluster(s) in the block: kept {len(rows)}/{len(all_rows)}")
    if args.cluster_evidence:
        before = len(rows)
        rows = [r for r in rows if r["b1_v31"] + r["b1_v30"] + r["b2_v31"] + r["b2_v30"] > 0]
        print(f"Filter: cluster evidence (bucket 1 or 2 votes > 0): kept {len(rows)}/{before}")
    if not rows:
        print("No rows in database.")
        return

    print(f"Total blocks: {len(rows)} (height {rows[0]['height']}..{rows[-1]['height']})")
    pre = [r for r in rows if r["block_time"] < V31_RELEASE_TS]
    post = [r for r in rows if r["block_time"] >= V31_RELEASE_TS]

    def summarize(title: str, subset: list[sqlite3.Row]) -> None:
        if not subset:
            return
        counts: dict[str, int] = defaultdict(int)
        for r in subset:
            counts[bucket_group(r["label"])] += 1
        div_blocks = sum(1 for r in subset if r["n_diverging_clusters"] > 0)
        div_total = sum(r["n_diverging_clusters"] for r in subset)
        div_x = sum(r["n_diverging_clusters_with_x"] for r in subset)
        strict31 = sum(r["strict_exact_v31"] for r in subset if r["n_disagreeing_pairs_raw"] > 0)
        strict30 = sum(r["strict_exact_v30"] for r in subset if r["n_disagreeing_pairs_raw"] > 0)
        print(f"\n=== {title} ({len(subset)} blocks) ===")
        for k in ("cluster_v31", "ancestor_set", "custom_or_mixed", "inconclusive"):
            pct = 100.0 * counts[k] / len(subset)
            print(f"  {k:16s}: {counts[k]:6d} ({pct:5.2f}%)")
        print(f"  strict exact v31: {strict31} | strict exact v30: {strict30}")
        x_pct = f" ({100.0*div_x/div_total:.1f}%)" if div_total else ""
        print(f"  diverging clusters: {div_total} across {div_blocks} blocks ({100.0*div_blocks/len(subset):.2f}%), {div_x}{x_pct} with intervening X")

    summarize("Before the v31.0 release (< 2026-04-15)", pre)
    summarize("After the v31.0 release (>= 2026-04-15)", post)

    # Per-pool table on post-v31.0 blocks (or all if no post)
    target = post if post else rows
    by_pool: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in target:
        by_pool[r["pool"]].append(r)

    print(f"\n=== Per-pool breakdown ({'blocks after the v31.0 release' if post else 'all blocks'}; B1-B4 = pair votes v31/v30) ===")
    print(f"{'Pool':20s} {'Blks':>5s} {'Mix':>3s} {'v31%':>6s} {'Anc%':>6s} {'Cst%':>6s} {'Inc%':>6s} {'Ex31':>5s} {'Ex30':>5s} {'B1(31/30)':>13s} {'B2(31/30)':>13s} {'B3(31/30)':>13s} {'B4(31/30)':>13s}")
    for pool, pr in sorted(by_pool.items(), key=lambda kv: -len(kv[1])):
        n = len(pr)
        grp = defaultdict(int)
        for r in pr:
            grp[bucket_group(r["label"])] += 1
        mix = "Y" if any(r["pool_is_mixed"] for r in pr) else "N"
        ex31 = sum(r["strict_exact_v31"] for r in pr if r["n_disagreeing_pairs_raw"] > 0)
        ex30 = sum(r["strict_exact_v30"] for r in pr if r["n_disagreeing_pairs_raw"] > 0)
        b1, b2, b3, b4 = (f"{short_count(sum(r[f'b{i}_v31'] for r in pr))}/{short_count(sum(r[f'b{i}_v30'] for r in pr))}" for i in range(1, 5))
        print(
            f"{pool:20s} {n:5d} {mix:>3s} "
            f"{100.0*grp['cluster_v31']/n:6.1f} {100.0*grp['ancestor_set']/n:6.1f} "
            f"{100.0*grp['custom_or_mixed']/n:6.1f} {100.0*grp['inconclusive']/n:6.1f} "
            f"{ex31:5d} {ex30:5d} {b1:>13s} {b2:>13s} {b3:>13s} {b4:>13s}"
        )

    report_rolling(rows, args.window, args.step)
    report_flip_dates(post if post else rows)
    report_monthly_by_pool(post if post else rows)
    report_census(rows)


MIXED_TEMPLATE_POOLS = ("ocean", "braiins", "demand", "dmnd", "datum")


def load_pool_map(path: str) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """mempool/mining-pools pools-v2.json -> (address -> pool, [(tag, pool)] in file order)."""
    by_address: dict[str, str] = {}
    tags: list[tuple[str, str]] = []
    if not Path(path).exists():
        print(f"warning: {path} not found, pools are attributed from built-in coinbase tags only", file=sys.stderr)
        return by_address, tags
    for entry in json.loads(Path(path).read_text()):
        for address in entry.get("addresses", []):
            by_address.setdefault(address, entry["name"])
        for tag in entry.get("tags", []):
            if tag:
                tags.append((tag, entry["name"]))
    return by_address, tags


def attribute_pool_mempool(scriptsig_hex: str, addresses: list[str], by_address: dict[str, str],
                           tags: list[tuple[str, str]]) -> tuple[str, bool]:
    """Same order as mempool.space: coinbase payout addresses first, then coinbase scriptSig tags."""
    name = next((by_address[a] for a in addresses if a in by_address), None)
    if name is None:
        text = bytes.fromhex(scriptsig_hex).decode("utf-8", "replace")
        name = next((pool for tag, pool in tags if tag in text), "Unknown")
    return name, any(m in name.lower() for m in MIXED_TEMPLATE_POOLS)


def ensure_coinbase_cache(conn: sqlite3.Connection) -> None:
    """Create or migrate the coinbase cache (keyed by height, valid only for its block_hash) and drop
    entries whose block is no longer stored or was replaced by a different block at that height."""
    conn.execute("CREATE TABLE IF NOT EXISTS coinbase_addresses (height INTEGER PRIMARY KEY, addresses TEXT NOT NULL, block_hash TEXT)")
    with conn:
        if "block_hash" not in {r[1] for r in conn.execute("PRAGMA table_info(coinbase_addresses)")}:
            # Older caches had no hash. Their entries were fetched for the block stored at that
            # height (reorged heights are deleted together with their cache entry), so adopt it.
            conn.execute("ALTER TABLE coinbase_addresses ADD COLUMN block_hash TEXT")
            conn.execute("UPDATE coinbase_addresses SET block_hash = (SELECT block_hash FROM blocks b WHERE b.height = coinbase_addresses.height)")
        conn.execute("DELETE FROM coinbase_addresses WHERE block_hash IS NULL OR block_hash IS NOT "
                     "(SELECT block_hash FROM blocks b WHERE b.height = coinbase_addresses.height)")


def _fetch_coinbase(args_tuple: tuple[Source, int, str]) -> tuple[int, list[str]]:
    source, height, block_hash = args_tuple
    assert isinstance(source, RpcSource)
    coinbase_txid = source.call("getblock", [block_hash, 1])["tx"][0]
    tx = source.call("getrawtransaction", [coinbase_txid, 1, block_hash])
    addresses = [o["scriptPubKey"]["address"] for o in tx["vout"] if "address" in o["scriptPubKey"]]
    return height, addresses


def cmd_relabel(args: argparse.Namespace) -> None:
    """Write the current classifier's labels into the label column, so direct SQL sees what report sees."""
    conn = sqlite3.connect(str(args.db), timeout=120)
    rows = reclassified_rows(conn, args.min_pairs)
    with conn:
        conn.executemany("UPDATE blocks SET label = ? WHERE height = ?", [(r["label"], r["height"]) for r in rows])
    conn.close()
    print(f"Relabelled {len(rows)} blocks")


def cmd_retag(args: argparse.Namespace) -> None:
    by_address, tags = load_pool_map(args.pools_json)
    source = RpcSource(args.rpc_url, args.rpc_cookie)
    conn = sqlite3.connect(str(args.db), timeout=120)
    ensure_coinbase_cache(conn)
    todo = conn.execute(
        "SELECT height, block_hash FROM blocks WHERE height NOT IN (SELECT height FROM coinbase_addresses) ORDER BY height"
    ).fetchall()
    print(f"Fetching coinbase payout addresses for {len(todo)} blocks", flush=True)
    from concurrent.futures import ThreadPoolExecutor
    # Buffer fetched rows and write them in short transactions, so no write lock is held while
    # waiting on RPC (a concurrent scan must be able to insert).
    pending: list[tuple[int, str, str]] = []
    hashes = dict(todo)
    with ThreadPoolExecutor(args.workers) as ex:
        for i, (height, addresses) in enumerate(ex.map(_fetch_coinbase, [(source, h, bh) for h, bh in todo]), 1):
            pending.append((height, json.dumps(addresses), hashes[height]))
            if len(pending) >= 500 or i == len(todo):
                with conn:
                    conn.executemany("INSERT OR REPLACE INTO coinbase_addresses (height, addresses, block_hash) VALUES (?, ?, ?)", pending)
                pending.clear()
                print(f"  {i}/{len(todo)}", flush=True)

    rows = conn.execute(
        "SELECT b.height, b.pool, b.coinbase_scriptsig_hex, c.addresses FROM blocks b JOIN coinbase_addresses c "
        "ON c.height = b.height AND c.block_hash = b.block_hash"
    ).fetchall()
    changes: dict[tuple[str, str], int] = defaultdict(int)
    updates = []
    for height, old_pool, scriptsig_hex, addresses in rows:
        pool, mixed = attribute_pool_mempool(scriptsig_hex, json.loads(addresses), by_address, tags)
        if pool != old_pool:
            changes[(old_pool, pool)] += 1
        updates.append((pool, 1 if mixed else 0, height))
    with conn:
        conn.executemany("UPDATE blocks SET pool = ?, pool_is_mixed = ? WHERE height = ?", updates)
    unknown = conn.execute("SELECT count(*) FROM blocks WHERE pool = 'Unknown'").fetchone()[0]
    # Labels depend on pool_is_mixed, so store them again for the new attribution.
    relabelled = reclassified_rows(conn, args.min_pairs)
    with conn:
        conn.executemany("UPDATE blocks SET label = ? WHERE height = ?", [(r["label"], r["height"]) for r in relabelled])
    conn.close()
    print(f"Retagged {len(rows)} blocks; {sum(changes.values())} changed pool; {unknown} still Unknown")
    for (old, new), n in sorted(changes.items(), key=lambda kv: -kv[1]):
        print(f"  {n:6d}  {old} -> {new}")


def day_of(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def report_rolling(rows: list[sqlite3.Row], window: int, step: int) -> None:
    print(f"\n=== Rolling {window}-block share of blocks (≈ hashrate), sampled every {step} blocks ===")
    print(f"{'end height':>10s} {'end date':>10s} {'v31':>6s} {'anc':>6s} {'cust/mix':>8s} {'inconc':>6s} {'v31 of conclusive':>17s}")
    ends = list(range(window, len(rows) + 1, step))
    if len(rows) >= window and ends[-1] != len(rows):
        ends.append(len(rows))  # always end with the window at the tip
    for end in ends:
        win = rows[end - window:end]
        grp: dict[str, int] = defaultdict(int)
        for r in win:
            grp[bucket_group(r["label"])] += 1
        conclusive = grp["cluster_v31"] + grp["ancestor_set"]
        share = 100.0 * grp["cluster_v31"] / conclusive if conclusive else 0.0
        last = win[-1]
        tip = "  (tip)" if end == len(rows) else ""
        print(f"{last['height']:10d} {day_of(last['block_time']):>10s} "
              f"{100.0*grp['cluster_v31']/window:6.1f} {100.0*grp['ancestor_set']/window:6.1f} "
              f"{100.0*grp['custom_or_mixed']/window:8.1f} {100.0*grp['inconclusive']/window:6.1f} {share:17.1f}{tip}")


def report_flip_dates(rows: list[sqlite3.Row]) -> None:
    """Per pool: first cluster_v31 block, and first day from which >= 90% of the pool's
    conclusive blocks for the rest of the window are cluster_v31."""
    print("\n=== Per-pool flip dates (among the blocks this report keeps; conclusive = cluster_v31 or ancestor_set) ===")
    print("    flip date: first v31 block from which >= 90% of the pool's later conclusive blocks are v31 (>= 20 of them)")
    print(f"{'Pool':20s} {'Blks':>5s} {'first v31 block':>15s} {'flip date':>10s} {'v31/concl after':>15s} {'anc before':>10s}")
    by_pool: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        by_pool[r["pool"]].append(r)
    for pool, pr in sorted(by_pool.items(), key=lambda kv: -len(kv[1])):
        conc = [(r, bucket_group(r["label"])) for r in pr if bucket_group(r["label"]) in ("cluster_v31", "ancestor_set")]
        first_v31 = next((r for r, g in conc if g == "cluster_v31"), None)
        flip = None
        n_v31_suffix = 0
        for i in range(len(conc) - 1, -1, -1):
            if conc[i][1] == "cluster_v31":
                n_v31_suffix += 1
            suffix_len = len(conc) - i
            if suffix_len >= 20 and n_v31_suffix >= 0.9 * suffix_len and conc[i][1] == "cluster_v31":
                flip = (i, n_v31_suffix, suffix_len)
        first = f"{first_v31['height']}" if first_v31 else "-"
        if flip:
            i, nv, nl = flip
            anc_before = sum(1 for _, g in conc[:i] if g == "ancestor_set")
            print(f"{pool:20s} {len(pr):5d} {first:>15s} {day_of(conc[i][0]['block_time']):>10s} {f'{nv}/{nl}':>15s} {anc_before:10d}")
        else:
            print(f"{pool:20s} {len(pr):5d} {first:>15s} {'-':>10s} {'-':>15s} {'-':>10s}")


def report_monthly_by_pool(rows: list[sqlite3.Row], min_blocks: int = 100) -> None:
    """v31 share of each pool's conclusive blocks per calendar month: shows staged rollouts and
    pools that keep mining some ancestor-set blocks, which a single flip date hides."""
    months = sorted({day_of(r["block_time"])[:7] for r in rows})
    first_day, last_day = day_of(rows[0]["block_time"]), day_of(rows[-1]["block_time"])
    partial = {first_day[:7]} if not first_day.endswith("-01") else set()
    if (dt.date.fromisoformat(last_day) + dt.timedelta(days=1)).day != 1:
        partial.add(last_day[:7])
    by_pool: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        by_pool[r["pool"]].append(r)
    print(f"\n=== Monthly v31 share of conclusive blocks, pools with >= {min_blocks} blocks (. = no conclusive blocks) ===")
    print(f"{'Pool':20s} " + " ".join(f"{m[2:] + ('*' if m in partial else ''):>6s}" for m in months))
    if partial:
        print(f"    * partial month (data {first_day} to {last_day})")
    for pool, pr in sorted(by_pool.items(), key=lambda kv: -len(kv[1])):
        if len(pr) < min_blocks:
            continue
        cells = []
        for m in months:
            groups = [bucket_group(r["label"]) for r in pr if day_of(r["block_time"])[:7] == m]
            conc = [g for g in groups if g in ("cluster_v31", "ancestor_set")]
            cells.append(f"{100.0 * conc.count('cluster_v31') / len(conc):6.0f}" if conc else f"{'.':>6s}")
        print(f"{pool:20s} " + " ".join(cells))


def report_census(rows: list[sqlite3.Row]) -> None:
    print("\n=== #36989 diverging-cluster census and large-cluster confidence ===")
    n = len(rows)
    div_rows = [r for r in rows if r["n_diverging_clusters"] > 0]
    div_total = sum(r["n_diverging_clusters"] for r in rows)
    div_x = sum(r["n_diverging_clusters_with_x"] for r in rows)
    gap_sum = sum(r["sum_diverging_gap_sat_vb"] for r in rows)
    gap_max = max((r["max_diverging_gap_sat_vb"] for r in rows), default=0.0)
    print(f"  diverging clusters: {div_total} in {len(div_rows)}/{n} blocks ({100.0*len(div_rows)/n:.2f}%)")
    if div_total:
        print(f"  with an intervening X: {div_x} ({100.0*div_x/div_total:.1f}%)")
        print(f"  mean max-gap per diverging cluster: {gap_sum/div_total:.3f} sat/vB, largest: {gap_max:.3f} sat/vB")
    b1_31 = sum(r["b1_v31"] for r in rows)
    b1_30 = sum(r["b1_v30"] for r in rows)
    print(f"  bucket-1 pair votes: v31 {b1_31} / v30 {b1_30}")
    for col, label in (("n_large_clusters_ge_16", ">=16 txs"), ("n_large_clusters_ge_32", ">=32 txs")):
        blk = [r for r in rows if r[col] > 0]
        tot = sum(r[col] for r in rows)
        ex = sum(1 for r in blk if r["n_disagreeing_pairs_raw"] > 0 and (r["strict_exact_v31"] or r["strict_exact_v30"]))
        print(f"  clusters {label}: {tot} in {len(blk)} blocks; {ex} of those blocks still matched a model exactly")
    over = [r for r in rows if r["n_oversized_clusters"] > 0]
    print(f"  oversized clusters (>64 txs or >101 kvB, excluded): {sum(r['n_oversized_clusters'] for r in rows)} in {len(over)} blocks")
    gt25 = [r for r in rows if r["n_txs_gt_25_anc_or_desc"] > 0]
    print(f"  blocks with a tx having >25 in-block ancestors or descendants (metadata only): {len(gt25)}")


def main() -> None:
    p = argparse.ArgumentParser(description="Cluster mempool block-building adoption analyzer")
    p.add_argument("--bin", default=str(DEFAULT_BIN), help="Path to block_lin executable")
    p.add_argument("--min-pairs", type=int, default=MIN_DISAGREEING_PAIRS,
                   help="Disagreeing v30/v31 pairs a block needs before it gets a label")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("scan")
    ps.add_argument("--rest-url", default=None, help="Bitcoin Core REST base URL, e.g. http://127.0.0.1:8332 (default: use RPC)")
    ps.add_argument("--rpc-url", default="http://127.0.0.1:8332", help="JSON-RPC URL, used when --rest-url is not given")
    ps.add_argument("--rpc-cookie", default="/data/bitcoin/.cookie", help="RPC cookie file")
    ps.add_argument("--workers", type=int, default=3, help="Parallel block fetchers")
    ps.add_argument("--db", required=True, help="SQLite output path")
    ps.add_argument("--start-height", type=int, default=None)
    ps.add_argument("--end-height", type=int, default=None)
    ps.add_argument("--start-ts", type=int, default=DEFAULT_START_TS)
    ps.add_argument("--pools-json", default=str(HERE / "pools-data" / "pools-v2.json"), help="mempool/mining-pools JSON file")
    ps.set_defaults(func=cmd_scan)

    pg = sub.add_parser("validate-gbt")
    pg.add_argument("--gbt-json", required=True)
    pg.set_defaults(func=cmd_validate_gbt)

    pt = sub.add_parser("retag", help="Attribute pools with mempool/mining-pools (payout addresses, then tags)")
    pt.add_argument("--db", required=True)
    pt.add_argument("--pools-json", default=str(HERE / "pools-data" / "pools-v2.json"))
    pt.add_argument("--rpc-url", default="http://127.0.0.1:8332")
    pt.add_argument("--rpc-cookie", default="/data/bitcoin/.cookie")
    pt.add_argument("--workers", type=int, default=4)
    pt.set_defaults(func=cmd_retag)

    pl = sub.add_parser("relabel", help="Store the current classifier's labels in the database")
    pl.add_argument("--db", required=True)
    pl.set_defaults(func=cmd_relabel)

    pr = sub.add_parser("report")
    pr.add_argument("--db", required=True)
    pr.add_argument("--min-clusters", type=int, default=1, help="Keep blocks with at least this many non-singleton clusters")
    pr.add_argument("--cluster-evidence", action="store_true", help="Keep only blocks with bucket 1 or 2 (cluster) votes")
    pr.add_argument("--window", type=int, default=1008)
    pr.add_argument("--step", type=int, default=1008)
    pr.set_defaults(func=cmd_report)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
