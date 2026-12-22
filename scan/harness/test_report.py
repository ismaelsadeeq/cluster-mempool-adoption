#!/usr/bin/env python3
"""Report aggregations on synthetic rows with known answers: rolling share (including the window
at the tip), per-pool flip dates (a flip must start at a v31 block and the suffix needs >= 20
conclusive blocks at >= 90% v31), and the monthly per-pool table."""

import contextlib
import datetime as dt
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import analyze  # noqa: E402

T0 = int(dt.datetime(2026, 5, 1, tzinfo=dt.timezone.utc).timestamp())


def make_rows(spec: list[tuple[str, str]], start_height: int = 1000, spacing: int = 600) -> list[dict]:
    return [{"height": start_height + i, "block_time": T0 + i * spacing, "pool": pool, "label": label}
            for i, (pool, label) in enumerate(spec)]


def capture(fn, *args) -> list[str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*args)
    return buf.getvalue().splitlines()


def main() -> None:
    failures = []

    def check(name: str, got, want) -> None:
        ok = got == want
        print(f"{name}: {'ok' if ok else f'FAIL (got {got!r}, want {want!r})'}")
        if not ok:
            failures.append(name)

    # Flip dates. A: 30 anc, a lone v31, 5 anc, then 40 v31 (+ interleaved inconclusive and custom
    # blocks, which must be ignored). From the lone v31 the suffix is 41/46 = 89% < 90%, so the
    # flip is the first block of the 40-run. B: only anc. C: 19 v31 (suffix too short). D: anc,
    # then 21 conclusive with one anc inside (20/21 = 95%): flip at its first v31.
    spec = [("A", "ancestor_set")] * 30 + [("A", "cluster_v31")] + [("A", "ancestor_set_trimmed")] * 5
    spec += [("A", "inconclusive"), ("A", "custom_or_ambiguous")]
    spec += [("A", "cluster_v31_trimmed")] * 40
    spec += [("B", "ancestor_set")] * 25 + [("C", "cluster_v31")] * 19
    spec += [("D", "ancestor_set")] * 5 + [("D", "cluster_v31")] * 10 + [("D", "ancestor_set")] + [("D", "cluster_v31")] * 10
    rows = make_rows(spec)
    a_flip_row = rows[30 + 1 + 5 + 2]
    d_flip_row = rows[len(spec) - 21]
    lines = {l.split()[0]: l.split() for l in capture(analyze.report_flip_dates, rows)[2:]}
    check("A flip date", lines["A"][3], analyze.day_of(a_flip_row["block_time"]))
    check("A v31 after flip / anc before", (lines["A"][4], lines["A"][5]), ("40/40", "35"))
    check("A first v31 block", lines["A"][2], str(rows[30]["height"]))
    check("B no flip", lines["B"][2:], ["-", "-", "-", "-"])
    check("C first v31 but suffix too short", (lines["C"][2] != "-", lines["C"][3]), (True, "-"))
    check("D flip with one anc inside", (lines["D"][3], lines["D"][4]), (analyze.day_of(d_flip_row["block_time"]), "20/21"))

    # Rolling share: 25 rows, window 10, step 10 -> ends at 10, 20, and the tip (25).
    spec = [("P", "cluster_v31")] * 3 + [("P", "ancestor_set")] * 7 + [("P", "cluster_v31")] * 10 + [("P", "inconclusive")] * 5
    rows = make_rows(spec)
    out = [l.split() for l in capture(analyze.report_rolling, rows, 10, 10)[3:]]
    check("rolling window ends", [int(r[0]) for r in out], [rows[9]["height"], rows[19]["height"], rows[24]["height"]])
    check("rolling first window v31/anc", (out[0][2], out[0][3]), ("30.0", "70.0"))
    check("rolling tip window v31/inconc/v31-of-conclusive", (out[2][2], out[2][5], out[2][6]), ("50.0", "50.0", "100.0"))

    # Monthly table: pool M, 120 blocks in May (30 v31 of 100 conclusive + 20 inconclusive) and
    # 110 in June (all v31); pool S has 50 blocks, below the 100-block threshold.
    may = [("M", "cluster_v31")] * 30 + [("M", "ancestor_set")] * 70 + [("M", "inconclusive")] * 20
    rows = make_rows(may, spacing=60)
    june_t0 = int(dt.datetime(2026, 6, 2, tzinfo=dt.timezone.utc).timestamp())
    rows += [{"height": 5000 + i, "block_time": june_t0 + 60 * i, "pool": "M", "label": "cluster_v31"} for i in range(110)]
    rows += [{"height": 9000 + i, "block_time": june_t0 + 60 * i, "pool": "S", "label": "cluster_v31"} for i in range(50)]
    lines = capture(analyze.report_monthly_by_pool, rows)
    m = next(l.split() for l in lines if l.startswith("M "))
    check("monthly header (June is partial)", lines[2].split()[1:], ["26-05", "26-06*"])
    check("monthly partial-month note", lines[3].strip().startswith("* partial month"), True)
    check("monthly M", m[1:], ["30", "100"])
    check("monthly S hidden (<100 blocks)", any(l.startswith("S ") for l in lines), False)

    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
