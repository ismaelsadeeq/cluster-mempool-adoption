#!/usr/bin/env python3
"""End-to-end test for analyze.py + block_lin using a mock Bitcoin Core REST server."""

from __future__ import annotations

import hashlib
import http.server
import json
import sqlite3
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
BLOCK_LIN = HERE / "block_lin"
ANALYZE = HERE / "analyze.py"


def ser_compact_size(n: int) -> bytes:
    if n < 253:
        return struct.pack("<B", n)
    if n < 0x10000:
        return struct.pack("<BH", 253, n)
    if n < 0x100000000:
        return struct.pack("<BI", 254, n)
    return struct.pack("<BQ", 255, n)


def dsha256(data: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def ser_tx(vin: list[tuple[bytes, int, bytes, int]], vout: list[tuple[int, bytes]], version: int = 2, locktime: int = 0) -> bytes:
    parts = [struct.pack("<i", version), ser_compact_size(len(vin))]
    for prev_hash, prev_idx, script_sig, seq in vin:
        parts.append(prev_hash + struct.pack("<I", prev_idx) + ser_compact_size(len(script_sig)) + script_sig + struct.pack("<I", seq))
    parts.append(ser_compact_size(len(vout)))
    for val, spk in vout:
        parts.append(struct.pack("<q", val) + ser_compact_size(len(spk)) + spk)
    parts.append(struct.pack("<I", locktime))
    return b"".join(parts)


def ser_txout(val: int, spk: bytes) -> bytes:
    return struct.pack("<q", val) + ser_compact_size(len(spk)) + spk


def make_p2wpkh_spk(tag: int) -> bytes:
    return b"\x00\x14" + bytes([tag]) * 20


def build_block(prev_block: bytes, ts: int, coinbase_tag: bytes, txs: list[tuple[bytes, list[tuple[int, bytes]]]]):
    cb_scriptsig = b"\x03\x01\x02\x03" + coinbase_tag
    cb = ser_tx([(b"\x00" * 32, 0xFFFFFFFF, cb_scriptsig, 0xFFFFFFFF)], [(312500000, make_p2wpkh_spk(1))])
    all_txs = [cb] + [t for t, _ in txs]
    # Dummy merkle root (block_lin does not validate PoW/merkle)
    merkle = dsha256(b"".join(dsha256(t) for t in all_txs))
    header = struct.pack("<i", 0x20000000) + prev_block + merkle + struct.pack("<III", ts, 0x1D00FFFF, 0)
    block_bin = header + ser_compact_size(len(all_txs)) + b"".join(all_txs)
    block_hash = dsha256(header)[::-1].hex()

    # /rest/spenttxouts/<hash>.bin format (SerializeBlockUndo in src/rest.cpp)
    spent_parts = [ser_compact_size(len(all_txs)), ser_compact_size(0)]  # coinbase has 0 inputs
    for _, prevouts in txs:
        spent_parts.append(ser_compact_size(len(prevouts)))
        for val, spk in prevouts:
            spent_parts.append(ser_txout(val, spk))
    spent_bin = b"".join(spent_parts)
    return block_hash, block_bin, spent_bin


def make_test_chain():
    # Build identical P->C1,C2 + X=14 sat/vB diverging cluster for two blocks:
    # Block 100 (pre-v31, 2026-04-10, Foundry USA): v30 order [X, P, C1, C2]
    # Block 101 (post-v31, 2026-04-20, Foundry USA): v31 order [P, C1, C2, X]
    # Block 102 (post-v31, 2026-04-21, OCEAN): v31 order [P, C1, C2, X] (mixed flag)
    spk = make_p2wpkh_spk(9)
    # P: fee 1000, weight ~4000 (make it big via OP_RETURN padding so fee/vsize ~1 sat/vB)
    p_out = [(50000, spk), (50000, spk), (0, b"\x6a\x4c\xfe" + b"\x00" * 254 + b"\x6a\x4c\xfe" + b"\x00" * 254)]
    p_tx = ser_tx([(bytes([1]) * 32, 0, b"", 0xFFFFFFFF)], p_out)
    p_txid = dsha256(p_tx)
    p_in = [(101000, spk)]  # fee = 1000

    c1_tx = ser_tx([(p_txid, 0, b"", 0xFFFFFFFF)], [(30000, spk)])
    c1_in = [(50000, spk)]  # fee = 20000 (very high!)

    c2_tx = ser_tx([(p_txid, 1, b"", 0xFFFFFFFF)], [(30000, spk)])
    c2_in = [(50000, spk)]  # fee = 20000 (very high!)

    # Order equal-feerate/equal-weight siblings by raw internal txid ascending
    # so both v30 and v31 agree on [c_first, c_second].
    if dsha256(c2_tx) < dsha256(c1_tx):
        c1_tx, c2_tx = c2_tx, c1_tx
        c1_in, c2_in = c2_in, c1_in

    # X: pays ~75 sat/vB, sitting squarely between v30 anc score and v31 chunk feerate!
    # Check approximate sizes: P ~ 640 vB -> P+C1 ~ 750 vB, fee = 21000 -> ~28 sat/vB;
    # P+C1+C2 ~ 860 vB, fee = 41000 -> ~48 sat/vB!
    # Pick X fee = 4000 on ~110 vB -> ~36 sat/vB (right inside 28..48!).
    x_tx = ser_tx([(bytes([2]) * 32, 0, b"", 0xFFFFFFFF)], [(10000, spk)])
    x_in = [(14000, spk)]

    t_pre = 1775779200   # 2026-04-10 00:00:00 UTC
    t_post1 = 1776643200 # 2026-04-20 00:00:00 UTC
    t_post2 = 1776729600 # 2026-04-21 00:00:00 UTC

    h100, b100, s100 = build_block(b"\x00" * 32, t_pre, b"Foundry USA Pool", [(x_tx, x_in), (p_tx, p_in), (c1_tx, c1_in), (c2_tx, c2_in)])
    h101, b101, s101 = build_block(bytes.fromhex(h100)[::-1], t_post1, b"Foundry USA Pool", [(p_tx, p_in), (c1_tx, c1_in), (c2_tx, c2_in), (x_tx, x_in)])
    h102, b102, s102 = build_block(bytes.fromhex(h101)[::-1], t_post2, b"OCEAN.XYZ", [(p_tx, p_in), (c1_tx, c1_in), (c2_tx, c2_in), (x_tx, x_in)])

    blocks = {
        100: (h100, t_pre, b100, s100),
        101: (h101, t_post1, b101, s101),
        102: (h102, t_post2, b102, s102),
    }
    by_hash = {v[0]: v for v in blocks.values()}

    # Also build a matching GBT JSON for validate-gbt (with real weight = len*4 since non-witness).
    gbt_txs = []
    for raw, prevouts in [(p_tx, p_in), (c1_tx, c1_in), (c2_tx, c2_in), (x_tx, x_in)]:
        in_val = sum(v for v, _ in prevouts)
        # Recompute out_val for exact fee
        if raw is p_tx:
            out_val = 100000
        elif raw is x_tx:
            out_val = 10000
        else:
            out_val = 30000
        gbt_txs.append({
            "data": raw.hex(),
            "fee": in_val - out_val,
            "sigops": 1,
            "weight": len(raw) * 4,
        })
    return blocks, by_hash, {"transactions": gbt_txs}


def main() -> None:
    blocks, by_hash, gbt_json = make_test_chain()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            p = self.path.split("?")[0]
            if p == "/rest/chaininfo.json":
                body = json.dumps({"blocks": 102}).encode()
                self._send(200, "application/json", body)
            elif p.startswith("/rest/blockhashbyheight/") and p.endswith(".hex"):
                h = int(p.split("/")[-1][:-4])
                self._send(200, "text/plain", (blocks[h][0] + "\n").encode())
            elif p.startswith("/rest/headers/") and p.endswith(".json"):
                hhex = p.split("/")[-1][:-5]
                body = json.dumps([{"hash": hhex, "time": by_hash[hhex][1]}]).encode()
                self._send(200, "application/json", body)
            elif p.startswith("/rest/block/") and p.endswith(".bin"):
                hhex = p.split("/")[-1][:-4]
                self._send(200, "application/octet-stream", by_hash[hhex][2])
            elif p.startswith("/rest/spenttxouts/") and p.endswith(".bin"):
                hhex = p.split("/")[-1][:-4]
                self._send(200, "application/octet-stream", by_hash[hhex][3])
            else:
                self._send(404, "text/plain", b"not found")

        def _send(self, code: int, ctype: str, body: bytes):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            db = Path(tmpdir) / "test.sqlite"
            gbt_path = Path(tmpdir) / "gbt.json"
            gbt_path.write_text(json.dumps(gbt_json))

            subprocess.check_call([
                "python3", str(ANALYZE), "--bin", str(BLOCK_LIN), "--min-pairs", "1",
                "scan", "--rest-url", f"http://127.0.0.1:{port}",
                "--db", str(db), "--start-height", "100", "--end-height", "102",
            ])
            report_out = subprocess.check_output([
                "python3", str(ANALYZE), "--bin", str(BLOCK_LIN), "--min-pairs", "1",
                "report", "--db", str(db),
            ], text=True)
            print(report_out)

            conn = sqlite3.connect(str(db))
            rows = conn.execute("SELECT height, pool, pool_is_mixed, label, strict_exact_v30, strict_exact_v31, b1_v31, b1_v30 FROM blocks ORDER BY height").fetchall()
            conn.close()
            assert rows[0] == (100, "Foundry USA", 0, "ancestor_set", 1, 0, 0, 3), f"Unexpected row 100: {rows[0]}"
            assert rows[1] == (101, "Foundry USA", 0, "cluster_v31", 0, 1, 3, 0), f"Unexpected row 101: {rows[1]}"
            assert rows[2] == (102, "OCEAN", 1, "cluster_v31", 0, 1, 3, 0), f"Unexpected row 102: {rows[2]}"

            gbt_out = json.loads(subprocess.check_output([
                "python3", str(ANALYZE), "--bin", str(BLOCK_LIN),
                "validate-gbt", "--gbt-json", str(gbt_path),
            ], text=True))
            print("validate-gbt:", gbt_out)
            assert gbt_out == {"n_txs": 4, "exact_match_v31": True, "wrong_pairs_v31": 0}, gbt_out
            print("END-TO-END PIPELINE TEST: PASS")
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
