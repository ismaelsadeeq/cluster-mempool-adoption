#!/usr/bin/env python3
"""Real-block regression checks for block_lin's bucket votes and labels (needs the node's RPC).

  regress_blocks.py [--bin ./block_lin] [--db results.sqlite]

1. Ancestor-set blocks with an accelerated #36989-shaped cluster (found by an independent review)
   must cast no bucket-1 votes for v31, and keep their ancestor-set label.
2. Control: a sample of strict-exact v31 / v30 blocks must keep their label and have no votes
   against their model in buckets 1-3.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import analyze  # noqa: E402

ACCELERATED_V30 = [944621, 958107, 966135, 944762, 947513, 948305, 956497, 962467, 969748]


def analyze_block(binary: str, src: analyze.RpcSource, height: int, tmp: Path) -> dict:
    block, spent = src.block_and_spent(src.block_hash(height))
    (tmp / "b.bin").write_bytes(block)
    (tmp / "s.bin").write_bytes(spent)
    r = analyze.flatten_buckets(json.loads(subprocess.check_output([binary, "--block-bin", str(tmp / "b.bin"), "--spent-bin", str(tmp / "s.bin")], text=True)))
    r["label"] = analyze.classify_block(r, False)
    return r


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default=str(ROOT / "block_lin"))
    ap.add_argument("--db", default=str(ROOT / "results.sqlite"))
    ap.add_argument("--controls", type=int, default=15)
    ap.add_argument("--rpc-url", default="http://127.0.0.1:8332")
    ap.add_argument("--rpc-cookie", default="/data/bitcoin/.cookie")
    args = ap.parse_args()
    src = analyze.RpcSource(args.rpc_url, args.rpc_cookie)
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    v31 = [h for (h,) in conn.execute("SELECT height FROM blocks WHERE strict_exact_v31 = 1 AND n_disagreeing_pairs_raw >= 100 ORDER BY (height * 2654435761) % 4294967296 LIMIT ?", (args.controls,))]
    v30 = [h for (h,) in conn.execute("SELECT height FROM blocks WHERE strict_exact_v30 = 1 AND n_disagreeing_pairs_raw >= 100 ORDER BY (height * 2654435761) % 4294967296 LIMIT ?", (args.controls,))]
    conn.close()

    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        for h in ACCELERATED_V30:
            r = analyze_block(args.bin, src, h, Path(tmp))
            ok = r["b1_v31"] == 0 and r["label"].startswith("ancestor_set")
            print(f"accelerated-v30 {h}: b1 {r['b1_v31']}/{r['b1_v30']} displaced {r.get('n_displaced')} label {r['label']} {'ok' if ok else 'FAIL'}")
            if not ok:
                failures.append(h)
        for model, heights in (("v31", v31), ("v30", v30)):
            other = "v30" if model == "v31" else "v31"
            want = "cluster_v31" if model == "v31" else "ancestor_set"
            for h in heights:
                r = analyze_block(args.bin, src, h, Path(tmp))
                against = r[f"b1_{other}"] + r[f"b2_{other}"] + r[f"b3_{other}"]
                support = r[f"b1_{model}"] + r[f"b2_{model}"] + r[f"b3_{model}"] + r[f"b4_{model}"]
                ok = r["label"] == want and against == 0 and support > 0
                print(f"control-{model} {h}: label {r['label']} support {support} against {against} {'ok' if ok else 'FAIL'}")
                if not ok:
                    failures.append(h)
    print(f"\n{len(failures)} failure(s)" + (f": {failures}" if failures else ""))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
