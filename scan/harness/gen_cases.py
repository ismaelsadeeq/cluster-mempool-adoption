#!/usr/bin/env python3
"""Generate differential-test cases for L_v30 / L_v31 (format read by block_lin --order-json and
harness/v30_order):

  {"cases": [{"name": str, "transactions": [{"data": hex, "fee": int, "sigops": int}]}]}

Transactions are listed parents first. Three sources:
  edge    hand-written cases, one per v30 rule (ties, min(anc, own), SortForBlock, descendant
          updates through same-package txs, sigops-adjusted size, vsize rounding, CPFP shapes)
  random  seeded random clusters with a small fee/size palette so that ties and rounding are common
  blocks  real mainnet blocks over read-only RPC; fee and sigops come from block_lin --dump-txs
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def compact_size(n: int) -> bytes:
    if n < 253:
        return bytes([n])
    if n <= 0xFFFF:
        return b"\xfd" + n.to_bytes(2, "little")
    if n <= 0xFFFFFFFF:
        return b"\xfe" + n.to_bytes(4, "little")
    return b"\xff" + n.to_bytes(8, "little")


class Tx:
    """A minimal transaction whose weight is controlled by output script length and witness padding."""

    def __init__(self, inputs: list[tuple[str, int]], n_outputs: int, script_len: int, witness_len: int, nonce: int):
        self.inputs = inputs
        self.n_outputs = max(1, n_outputs)
        self.script_len = script_len
        self.witness_len = witness_len
        self.nonce = nonce

    def _base(self) -> bytes:
        out = (2).to_bytes(4, "little")
        out += compact_size(len(self.inputs))
        for txid, vout in self.inputs:
            out += bytes.fromhex(txid)[::-1] + vout.to_bytes(4, "little") + b"\x00" + (0xFFFFFFFD).to_bytes(4, "little")
        out += compact_size(self.n_outputs)
        for i in range(self.n_outputs):
            out += (1000 + i).to_bytes(8, "little") + compact_size(self.script_len) + b"\x51" * self.script_len
        return out

    def serialize(self) -> bytes:
        base = self._base()
        locktime = self.nonce.to_bytes(4, "little")
        if self.witness_len == 0:
            return base + locktime
        witness = b""
        for _ in self.inputs:
            witness += compact_size(1) + compact_size(self.witness_len) + b"\x01" * self.witness_len
        return base[:4] + b"\x00\x01" + base[4:] + witness + locktime

    def txid(self) -> str:
        return hashlib.sha256(hashlib.sha256(self._base() + self.nonce.to_bytes(4, "little")).digest()).digest()[::-1].hex()

    def weight(self) -> int:
        base = len(self._base()) + 4
        return 3 * base + len(self.serialize())


class CaseBuilder:
    def __init__(self, name: str, seed: int = 0):
        self.name = name
        self.txs: list[dict] = []
        self.rng = random.Random(seed)

    def add(self, parents: list[tuple[str, int]], fee: int, *, n_outputs: int = 2, script_len: int = 22,
            witness_len: int = 0, sigops: int = 0) -> str:
        inputs = list(parents) if parents else [(self.rng.getrandbits(256).to_bytes(32, "big").hex(), 0)]
        tx = Tx(inputs, n_outputs, script_len, witness_len, self.rng.getrandbits(31))
        self.txs.append({"data": tx.serialize().hex(), "fee": fee, "sigops": sigops, "_txid": tx.txid(), "_weight": tx.weight()})
        return tx.txid()

    def case(self) -> dict:
        return {"name": self.name, "transactions": [{k: v for k, v in t.items() if not k.startswith("_")} for t in self.txs]}


def edge_cases() -> list[dict]:
    cases = []
    for seed in range(8):
        # Chain through a package (mainnet 943131 shape): A(100) -> B(1000) -> C(500) -> D(500), all
        # the same size, and X(400). {A, B} is mined first; C and D must then drop A from their
        # ancestor totals, or their stale scores (A+C, A+C+D) fall below X.
        b = CaseBuilder(f"edge/chain_through_package/{seed}", seed)
        a = b.add([], 100)
        bb = b.add([(a, 0)], 1000)
        c = b.add([(bb, 0)], 500)
        b.add([(c, 0)], 500)
        b.add([], 400)
        cases.append(b.case())

        # Multi-child CPFP (#36989 shape) with an unrelated tx in the gap.
        b = CaseBuilder(f"edge/multi_child_cpfp/{seed}", seed)
        p = b.add([], 100, n_outputs=2)
        b.add([(p, 0)], 2000)
        b.add([(p, 1)], 2000)
        b.add([], 700)
        cases.append(b.case())

        # Multi-parent child: SortForBlock order of ready parents (ancestor count, then txid).
        b = CaseBuilder(f"edge/multi_parent/{seed}", seed)
        p1 = b.add([], 50)
        p2 = b.add([], 120)
        g = b.add([], 900)
        p3 = b.add([(g, 0)], 60)
        b.add([(p1, 0), (p2, 0), (p3, 0)], 4000)
        cases.append(b.case())

        # Diamond: G -> P1, P2 -> C.
        b = CaseBuilder(f"edge/diamond/{seed}", seed)
        g = b.add([], 80, n_outputs=2)
        p1 = b.add([(g, 0)], 300)
        p2 = b.add([(g, 1)], 90)
        b.add([(p1, 0), (p2, 0)], 1500)
        b.add([], 400)
        cases.append(b.case())

        # Equal feerates everywhere: pure tie-break behaviour (txid, sizes, prefix sizes).
        b = CaseBuilder(f"edge/all_ties/{seed}", seed)
        for _ in range(6):
            b.add([], 1000, script_len=22)
        q = b.add([], 1000, n_outputs=2)
        b.add([(q, 0)], 1000)
        b.add([(q, 1)], 1000)
        cases.append(b.case())

        # Low child of a high parent, with an unrelated tx between their feerates.
        b = CaseBuilder(f"edge/low_child_high_parent/{seed}", seed)
        p = b.add([], 3000)
        b.add([(p, 0)], 100)
        b.add([], 1500)
        p2 = b.add([], 50, n_outputs=2)
        b.add([(p2, 0)], 2500)
        b.add([(p2, 1)], 60)
        cases.append(b.case())

        # Sigops-adjusted size dominates weight for some txs.
        b = CaseBuilder(f"edge/sigops_adjusted/{seed}", seed)
        b.add([], 2000, sigops=80)
        b.add([], 2000)
        hp = b.add([], 500, sigops=50)
        b.add([(hp, 0)], 2500)
        b.add([], 1200, sigops=20)
        cases.append(b.case())

        # vsize rounding: witness padding makes weights not divisible by 4.
        b = CaseBuilder(f"edge/vsize_rounding/{seed}", seed)
        for w in range(1, 8):
            b.add([], 141 + w, witness_len=w)
        rp = b.add([], 150, witness_len=3)
        b.add([(rp, 0)], 160, witness_len=5)
        cases.append(b.case())

        # Long chain (25, the v30 ancestor limit) with mixed feerates.
        b = CaseBuilder(f"edge/long_chain/{seed}", seed)
        prev = b.add([], 200)
        for i in range(24):
            prev = b.add([(prev, 0)], [50, 400, 150, 900][i % 4])
        for _ in range(4):
            b.add([], b.rng.choice([100, 300, 500, 700]))
        cases.append(b.case())
    for seed in range(2):
        # Oversized clusters that block_lin must drop (the v31 reference mempool rejects them): a
        # 65-tx fan (over the 64-tx limit) and a 2-tx cluster over 101 kvB by weight, among normal
        # txs and a small branching cluster whose order must be unaffected.
        b = CaseBuilder(f"edge/oversized/{seed}", seed)
        fan = b.add([], 3000, n_outputs=64)
        for i in range(64):
            b.add([(fan, i)], [200, 900, 400][i % 3])
        big = b.add([], 500_000, witness_len=220_000)
        b.add([(big, 0)], 400_000, witness_len=200_000)
        p = b.add([], 300)
        b.add([(p, 0)], 2000)
        b.add([(p, 1)], 1500)
        for _ in range(6):
            b.add([], b.rng.choice([150, 450, 800, 1200]))
        cases.append(b.case())
    # Fixed regression cases (e.g. minimized random cases that catch a mutant no hand-written case did).
    cases += json.loads((HERE / "fixed_cases.json").read_text())["cases"]
    return cases


def random_cases(n: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    cases = []
    for k in range(n):
        b = CaseBuilder(f"random/{seed}/{k}", rng.getrandbits(32))
        for _ in range(rng.randint(1, 8)):
            size = rng.choice([1, 1, 1, 2, 2, 3, 4, 5, 8, 12, 20])
            ids: list[str] = []
            used_outputs: dict[str, int] = {}
            for i in range(size):
                parents: list[tuple[str, int]] = []
                spendable = [p for p in ids if used_outputs[p] < 4]
                if spendable:
                    for p in rng.sample(spendable, min(len(spendable), rng.choice([1, 1, 1, 2, 3]))):
                        parents.append((p, used_outputs[p]))
                        used_outputs[p] += 1
                rate = rng.choice([1, 2, 2, 3, 5, 8, 13])
                witness = rng.choice([0, 0, 1, 2, 3, 5, 7])
                script_len = rng.choice([22, 22, 34, 25])
                sigops = rng.choice([0, 0, 0, 0, 4, 40, 120])
                fee = rate * 150 + rng.choice([0, 0, 0, 1, -1, 7])
                txid = b.add(parents, max(fee, 0), n_outputs=4, script_len=script_len, witness_len=witness, sigops=sigops)
                ids.append(txid)
                used_outputs[txid] = 0
        cases.append(b.case())
    return cases


def large_cases(n: int, seed: int) -> list[dict]:
    """Clusters of 30-64 txs with dense parent links, only four distinct sizes (one per input
    count) and one to three distinct fees, plus singletons at the same fees: many ties for the
    linearization and the cross-cluster tie-breaks."""
    rng = random.Random(seed)
    cases = []
    for k in range(n):
        b = CaseBuilder(f"large/{seed}/{k}", rng.getrandbits(32))
        rates = rng.sample([1, 2, 3, 5, 8], rng.choice([1, 2, 3]))
        for _ in range(rng.randint(1, 3)):
            ids: list[str] = []
            used_outputs: dict[str, int] = {}
            for _ in range(rng.randint(30, 64)):
                parents: list[tuple[str, int]] = []
                spendable = [p for p in ids if used_outputs[p] < 8]
                if spendable:
                    for p in rng.sample(spendable, min(len(spendable), rng.choice([1, 1, 2, 3, 4]))):
                        parents.append((p, used_outputs[p]))
                        used_outputs[p] += 1
                txid = b.add(parents, rng.choice(rates) * 150, n_outputs=8)
                ids.append(txid)
                used_outputs[txid] = 0
        for _ in range(rng.randint(0, 20)):
            b.add([], rng.choice(rates) * 150, n_outputs=8)
        cases.append(b.case())
    return cases


def block_cases(heights: list[int], rpc_url: str, cookie: str) -> list[dict]:
    sys.path.insert(0, str(ROOT))
    import analyze  # noqa: E402

    src = analyze.RpcSource(rpc_url, cookie)
    cases = []
    with tempfile.TemporaryDirectory() as tmp:
        for h in heights:
            block_hash = src.block_hash(h)
            raw, spent = src.block_and_spent(block_hash)
            bpath, spath = Path(tmp) / "b.bin", Path(tmp) / "s.bin"
            bpath.write_bytes(raw)
            spath.write_bytes(spent)
            dump = json.loads(subprocess.check_output([str(ROOT / "block_lin"), "--block-bin", str(bpath), "--spent-bin", str(spath), "--dump-txs"], text=True))
            by_txid = {t["txid"]: t for t in dump["txs"]}
            verbose = src.call("getblock", [block_hash, 2])
            txs = []
            for tx in verbose["tx"][1:]:
                t = by_txid[tx["txid"]]
                txs.append({"data": tx["hex"], "fee": t["fee"], "sigops": t["sigops"]})
            cases.append({"name": f"block/{h}", "transactions": txs})
    return cases


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--random", type=int, default=400)
    ap.add_argument("--large", type=int, default=60, help="large tie-heavy cluster cases")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--blocks", default="", help="comma-separated heights")
    ap.add_argument("--rpc-url", default="http://127.0.0.1:8332")
    ap.add_argument("--rpc-cookie", default="/data/bitcoin/.cookie")
    args = ap.parse_args()
    cases = edge_cases() + random_cases(args.random, args.seed) + large_cases(args.large, args.seed)
    if args.blocks:
        cases += block_cases([int(h) for h in args.blocks.split(",")], args.rpc_url, args.rpc_cookie)
    Path(args.out).write_text(json.dumps({"cases": cases}))
    print(f"wrote {len(cases)} cases to {args.out}")


if __name__ == "__main__":
    main()
