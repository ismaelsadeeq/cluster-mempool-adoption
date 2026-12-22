#!/usr/bin/env python3
"""Differential test: compare block_lin's L_v30 / L_v31 with the real v30.0 / v31.0
BlockAssembler (v30_order / v31_order), and optionally run the same cases through block_lin
mutants to check the cases catch bugs.

  run_diff.py --model v30 --cases cases.json                       # block_lin vs reference
  run_diff.py --model v30 --cases cases.json --mutants mutants/    # also every mutant
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def run_jsonl(cmd: list[str]) -> tuple[dict[str, dict], str]:
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = {}
    for line in p.stdout.splitlines():
        r = json.loads(line)
        out[r["name"]] = r
    err = "" if p.returncode == 0 else (p.stderr.strip().splitlines() or ["exit %d" % p.returncode])[-1]
    return out, err


MAX_CLUSTER_TXS = 64
MAX_CLUSTER_WEIGHT = 101_000 * 4
BYTES_PER_SIGOP = 20


def parse_tx(data: bytes) -> tuple[str, int, list[str]]:
    """(txid hex, weight, prevout txid hexes) of a serialized transaction."""
    pos = 0

    def take(n: int) -> bytes:
        nonlocal pos
        pos += n
        return data[pos - n:pos]

    def compact() -> int:
        n = take(1)[0]
        return n if n < 0xfd else int.from_bytes(take({0xfd: 2, 0xfe: 4, 0xff: 8}[n]), "little")

    take(4)
    segwit = data[pos] == 0 and data[pos + 1] == 1
    if segwit:
        take(2)
    body_start = pos
    prevouts = []
    for _ in range(compact()):
        prevouts.append(take(32)[::-1].hex())
        take(4)
        take(compact())
        take(4)
    for _ in range(compact()):
        take(8)
        take(compact())
    body_end = pos
    if segwit:
        for _ in prevouts:
            for _ in range(compact()):
                take(compact())
    take(4)
    assert pos == len(data), "trailing bytes in tx"
    stripped = data[:4] + data[body_start:body_end] + data[-4:]
    txid = hashlib.sha256(hashlib.sha256(stripped).digest()).digest()[::-1].hex()
    return txid, len(stripped) * 3 + len(data), prevouts


def oversized_txids(case: dict) -> set[str]:
    """Txids in in-case clusters over 64 txs or 101 kvB (sigops-adjusted), computed independently
    of block_lin: the set block_lin must drop."""
    txs = {}
    for t in case["transactions"]:
        txid, weight, prevouts = parse_tx(bytes.fromhex(t["data"]))
        txs[txid] = (max(weight, int(t["sigops"]) * BYTES_PER_SIGOP), prevouts)
    parent = {t: t for t in txs}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for txid, (_, prevouts) in txs.items():
        for p in prevouts:
            if p in txs:
                parent[find(txid)] = find(p)
    comps = defaultdict(list)
    for t in txs:
        comps[find(t)].append(t)
    out = set()
    for members in comps.values():
        if len(members) > MAX_CLUSTER_TXS or sum(txs[m][0] for m in members) > MAX_CLUSTER_WEIGHT:
            out.update(members)
    return out


def compare(cases: list[dict], ref: dict[str, dict], cand: dict[str, dict], model: str) -> dict[str, str]:
    """Per case: 'ok', or why the candidate's order for `model` differs from the reference order.
    block_lin drops clusters over 64 txs / 101 kvB, and the v31 reference mempool rejects them,
    so orders are compared on the txs block_lin kept, which the reference must all contain."""
    status = {}
    for c in cases:
        name = c["name"]
        if name not in ref or (model == "v30" and len(ref[name]["order"]) != len(c["transactions"])):
            status[name] = "reference incomplete"
            continue
        if name not in cand:
            status[name] = "candidate missing"
            continue
        cand_order = cand[name][model]
        keep = set(cand_order)
        ref_order = [t for t in ref[name]["order"] if t in keep]
        all_txids = {parse_tx(bytes.fromhex(t["data"]))[0] for t in c["transactions"]}
        if keep != all_txids - oversized_txids(c) or len(cand_order) != len(keep):
            status[name] = "candidate tx set is not exactly the non-oversized txs"
        elif cand[name].get("n_dropped") != len(all_txids) - len(keep):
            status[name] = "candidate n_dropped is wrong"
        elif len(ref_order) != len(cand_order):
            status[name] = "tx set differs"
        elif ref_order != cand_order:
            first = next(i for i, (a, b) in enumerate(zip(ref_order, cand_order)) if a != b)
            status[name] = f"order differs at {first}/{len(ref_order)}"
        else:
            status[name] = "ok"
    return status


def group_of(name: str) -> str:
    parts = name.split("/")
    return "/".join(parts[:2]) if parts[0] == "edge" else parts[0]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True)
    ap.add_argument("--model", choices=("v30", "v31"), required=True)
    ap.add_argument("--reference", default=None, help="default: harness/<model>_order")
    ap.add_argument("--candidate", default=str(ROOT / "block_lin"))
    ap.add_argument("--mutants", default=None)
    args = ap.parse_args()

    cases = json.loads(Path(args.cases).read_text())["cases"]
    reference = args.reference or str(HERE / f"{args.model}_order")
    ref, ref_err = run_jsonl([reference, args.cases])
    if ref_err:
        raise SystemExit(f"reference failed: {ref_err}")

    cand, err = run_jsonl([args.candidate, "--order-json", args.cases])
    status = compare(cases, ref, cand, args.model)
    by_group: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for name, st in status.items():
        by_group[group_of(name)][0 if st == "ok" else 1] += 1
    n_bad = sum(1 for st in status.values() if st != "ok")
    print(f"== block_lin L_{args.model} vs {Path(reference).name} (real BlockAssembler): {len(cases) - n_bad}/{len(cases)} cases identical" + (f" (candidate error: {err})" if err else ""))
    for g, (ok, bad) in sorted(by_group.items()):
        print(f"   {g:34s} ok {ok:4d}  differ {bad:4d}")
    for name, st in status.items():
        if st != "ok":
            print(f"   DIFF {name}: {st}")

    if not args.mutants:
        sys.exit(1 if n_bad else 0)
    print(f"\n== L_{args.model} mutants (each must differ from the reference on at least one case)")
    survived = []
    binaries = [b for b in sorted(Path(args.mutants).glob("block_lin_*"))
                if not b.suffix and b.name.startswith("block_lin_v31_") == (args.model == "v31")]
    if not binaries:
        sys.exit(f"no mutant binaries in {args.mutants}; build them with harness/mutate.py first")
    for binary in binaries:
        mcand, merr = run_jsonl([str(binary), "--order-json", args.cases])
        mstatus = compare(cases, ref, mcand, args.model)
        killers: dict[str, int] = defaultdict(int)
        for name, st in mstatus.items():
            if st != "ok":
                killers[group_of(name)] += 1
        caught = bool(killers) or bool(merr)
        if not caught:
            survived.append(binary.name)
        detail = ", ".join(f"{g}={n}" for g, n in sorted(killers.items())) or "-"
        print(f"   {'CAUGHT ' if caught else 'SURVIVED'} {binary.name[len('block_lin_'):]:28s} {detail}" + (f"  (error: {merr})" if merr else ""))
    print(f"\n   {len(survived)} of {len(binaries)} mutant(s) survived" + (": " + ", ".join(survived) if survived else ""))
    sys.exit(1 if n_bad or survived else 0)


if __name__ == "__main__":
    main()
