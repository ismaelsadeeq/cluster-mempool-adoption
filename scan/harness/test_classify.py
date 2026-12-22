#!/usr/bin/env python3
"""Classifier checks on real stored rows (harness/classify_fixtures.json), one per label branch.

Each fixture is classified both as a stored row (report path) and as nested block_lin output
(scan path). 975859 is the MARA block an independent review found mislabelled cluster_v31_near on
equal-feerate tie-breaks alone; it must stay custom_or_ambiguous.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import analyze  # noqa: E402


def as_block_lin_output(row: dict) -> dict:
    res = {k: v for k, v in row.items() if not k.startswith(("b1_", "b2_", "b3_", "b4_"))}
    for short, name in analyze.BUCKETS:
        res[name] = {"v31": row[f"{short}_v31"], "v30": row[f"{short}_v30"]}
    return res


def main() -> None:
    failures = []
    fixtures = json.loads((ROOT / "harness" / "classify_fixtures.json").read_text())
    for fx in fixtures:
        row = fx["row"]
        mixed = bool(row["pool_is_mixed"])
        got_report = analyze.classify_block(row, mixed)
        got_scan = analyze.classify_block(analyze.flatten_buckets(as_block_lin_output(row)), mixed)
        ok = got_report == got_scan == fx["expected"]
        print(f"{row['height']}: expected {fx['expected']}, report {got_report}, scan {got_scan} {'ok' if ok else 'FAIL'}")
        if not ok:
            failures.append(row["height"])

    by_height = {fx["row"]["height"]: fx["row"] for fx in fixtures}
    synthetic = [
        ("975809 from a mixed-template pool", dict(by_height[975809], pool_is_mixed=1), "mixed_ambiguous"),
        ("975809 with both monotonicities < 0.90", dict(by_height[975809], mono_v31_chunk_trimmed=0.8, mono_v30_score_trimmed=0.85), "custom_resorted"),
        ("946413 below --min-pairs", dict(by_height[946413], n_disagreeing_pairs_raw=99), "inconclusive"),
        ("978906 with bucket 1-3 majority for v30", dict(by_height[978906], b3_v31=0, b3_v30=10), "custom_or_ambiguous"),
        ("978906 with 9 bucket 1-3 votes, all v30 (too few to count)", dict(by_height[978906], b2_v31=0, b3_v31=0, b3_v30=9), "cluster_v31_near"),
        ("978906 with a 5/5 bucket 1-3 vote tie", dict(by_height[978906], b2_v31=0, b3_v31=5, b3_v30=5), "custom_or_ambiguous"),
        ("978906 with m31 0.99 < m30 1.0", dict(by_height[978906], mono_v31_chunk_trimmed=0.99, mono_v30_score_trimmed=1.0), "custom_or_ambiguous"),
        ("978906 with m31 == m30 == 0.99", dict(by_height[978906], mono_v31_chunk_trimmed=0.99, mono_v30_score_trimmed=0.99), "cluster_v31_near"),
        ("943238 (OCEAN, mixed) with bucket 1-3 majority for v31", dict(by_height[943238], b3_v31=200000), "mixed_ambiguous"),
        ("943238 (OCEAN, mixed) with m30 0.99 < m31 1.0", dict(by_height[943238], mono_v31_chunk_trimmed=1.0, mono_v30_score_trimmed=0.99), "mixed_ambiguous"),
    ]
    for name, row, want in synthetic:
        got = analyze.classify_block(row, bool(row["pool_is_mixed"]))
        print(f"{name}: expected {want}, got {got} {'ok' if got == want else 'FAIL'}")
        if got != want:
            failures.append(name)
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
