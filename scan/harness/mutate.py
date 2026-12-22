#!/usr/bin/env python3
"""Build block_lin mutants, each with one plausible bug in the L_v30 / L_v31 model, so that
run_diff.py can show the test cases catch it. Usage: BITCOIN_SRC=/path/to/bitcoin mutate.py --out mutants/ [--jobs 4]"""

from __future__ import annotations

import argparse
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CXX = os.environ.get("CXX", "clang++")
FLAGS = ["-O2", "-std=c++20", "-w", "-DBOOST_MULTI_INDEX_DISABLE_SERIALIZATION", "-DBOOST_NO_CXX98_FUNCTION_BASE",
         "-DENABLE_EMBEDDED_ASMAP=1", "-Ibuild/src", "-Isrc", "-Isrc/leveldb/include", "-Isrc/minisketch/include",
         "-Isrc/univalue/include"]
LIBS = ["build/lib/libbitcoin_node.a", "build/lib/libbitcoin_common.a", "build/lib/libbitcoin_consensus.a",
        "build/lib/libbitcoin_util.a", "build/lib/libbitcoin_clientversion.a", "build/lib/libbitcoin_crypto.a",
        "build/src/secp256k1/lib/libsecp256k1.a", "build/src/univalue/libunivalue.a", "build/src/libleveldb.a",
        "build/src/libcrc32c.a", "build/src/libminisketch.a", "-lpthread"]

# name -> list of (old, new); every old must occur exactly once in block_lin.cpp.
MUTANTS: dict[str, list[tuple[str, str]]] = {
    # The bug fixed earlier: descendant walk stops at txs mined in the same package.
    "desc_walk_stops_at_package": [
        ("""            for (size_t c : local_children[a]) {
                if (seen_epoch[c] != cur_epoch) {""", """            for (size_t c : local_children[a]) {
                if (!mined[c] && seen_epoch[c] != cur_epoch) {"""),
        ("""                if (!mined[d]) descs.push_back(d);
                for (size_t c : local_children[d]) {
                    if (seen_epoch[c] != cur_epoch) {""", """                descs.push_back(d);
                for (size_t c : local_children[d]) {
                    if (!mined[c] && seen_epoch[c] != cur_epoch) {"""),
    ],
    # Score is the ancestor feerate only, without min(anc, own).
    "no_min_anc_own": [
        ("        return (ByRatio{anc} < ByRatio{own}) ? anc : own;", "        return anc;"),
        ("            FeeFrac sa = (ByRatio{anc_a} < ByRatio{own_a}) ? anc_a : own_a;", "            FeeFrac sa = anc_a;"),
        ("            FeeFrac sb = (ByRatio{anc_b} < ByRatio{own_b}) ? anc_b : own_b;", "            FeeFrac sb = anc_b;"),
    ],
    # max(anc, own) instead of min.
    "max_anc_own": [
        ("        return (ByRatio{anc} < ByRatio{own}) ? anc : own;", "        return (ByRatio{anc} > ByRatio{own}) ? anc : own;"),
        ("            FeeFrac sa = (ByRatio{anc_a} < ByRatio{own_a}) ? anc_a : own_a;", "            FeeFrac sa = (ByRatio{anc_a} > ByRatio{own_a}) ? anc_a : own_a;"),
        ("            FeeFrac sb = (ByRatio{anc_b} < ByRatio{own_b}) ? anc_b : own_b;", "            FeeFrac sb = (ByRatio{anc_b} > ByRatio{own_b}) ? anc_b : own_b;"),
    ],
    # Package selection tie-break by descending txid.
    "score_tiebreak_txid_desc": [
        ("            return (*txs)[a].txid < (*txs)[b].txid;", "            return (*txs)[b].txid < (*txs)[a].txid;"),
    ],
    # SortForBlock tie-break by descending txid.
    "sortforblock_txid_desc": [
        ("            return txs[a].txid < txs[b].txid;\n        });", "            return txs[b].txid < txs[a].txid;\n        });"),
    ],
    # SortForBlock keyed on txid only (no ancestor count).
    "sortforblock_txid_only": [
        ("            if (full_anc_count[a] != full_anc_count[b]) return full_anc_count[a] < full_anc_count[b];\n", ""),
    ],
    # SortForBlock keyed on direct parent count instead of full ancestor count.
    "sortforblock_parent_count": [
        ("                all_txs[u].full_anc_count = ac;", "                all_txs[u].full_anc_count = 1 + static_cast<int64_t>(all_txs[u].parents.size());"),
    ],
    # Package update subtracts the fee but forgets the size.
    "update_forgets_vsize": [
        ("                mod_anc_vsize[d] -= txs[a].vsize;\n", ""),
    ],
    # Ancestor size rounds each tx's adjusted weight down instead of using its vsize.
    "anc_vsize_floor": [
        ("            vs += txs[u].vsize;", "            vs += txs[u].adj_weight / WITNESS_SCALE_FACTOR;"),
    ],
    # vsize ignores sigops (unadjusted weight).
    "vsize_ignores_sigops": [
        ("    td.vsize = GetVirtualTransactionSize(td.weight, td.sigops_cost, DEFAULT_BYTES_PER_SIGOP);",
         "    td.vsize = GetVirtualTransactionSize(td.weight, 0, DEFAULT_BYTES_PER_SIGOP);"),
    ],
    # L_v31 fed unadjusted weight (only a v31 reference can catch this one).
    "v31_unadjusted_weight": [
        ("            .feerate = FeePerWeight{kept[local].fee, static_cast<int32_t>(kept[local].adj_weight)},",
         "            .feerate = FeePerWeight{kept[local].fee, static_cast<int32_t>(kept[local].weight)},"),
    ],
    # L_v31 fed rounded vsize instead of sigops-adjusted weight.
    "v31_feerate_in_vbytes": [
        ("            .feerate = FeePerWeight{kept[local].fee, static_cast<int32_t>(kept[local].adj_weight)},",
         "            .feerate = FeePerWeight{kept[local].fee, static_cast<int32_t>(kept[local].vsize)},"),
    ],
    # L_v31 reads each chunk's txs in reverse.
    "v31_chunk_txs_reversed": [
        ("        for (const Txid& txid : chunk.txids) {\n            size_t local = txid_to_local.at(txid);",
         "        for (const Txid& txid : std::views::reverse(chunk.txids)) {\n            size_t local = txid_to_local.at(txid);"),
    ],
}


def build(name: str, edits: list[tuple[str, str]], out: Path) -> str:
    src = (ROOT / "block_lin.cpp").read_text()
    for old, new in edits:
        if src.count(old) != 1:
            return f"{name}: mutation site not unique ({src.count(old)} matches)"
        src = src.replace(old, new)
    cpp = out / f"block_lin_{name}.cpp"
    cpp.write_text(src)
    p = subprocess.run([CXX, *FLAGS, str(cpp), "-o", str(out / f"block_lin_{name}"), *LIBS], cwd=os.environ["BITCOIN_SRC"], capture_output=True, text=True)
    return f"{name}: {'built' if p.returncode == 0 else 'BUILD FAILED ' + p.stderr[-500:]}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--only", default="", help="comma-separated mutant names")
    args = ap.parse_args()
    if "BITCOIN_SRC" not in os.environ:
        ap.error("set BITCOIN_SRC to a built Bitcoin Core tree that has node::GetChunks")
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    selected = {k: v for k, v in MUTANTS.items() if not args.only or k in args.only.split(",")}
    with ThreadPoolExecutor(args.jobs) as ex:
        for line in ex.map(lambda kv: build(kv[0], kv[1], out), selected.items()):
            print(line, flush=True)


if __name__ == "__main__":
    main()
