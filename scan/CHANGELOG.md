# Verification and Fix Log

Chronological log of bugs found, fixes made, and verification rounds for the cluster-mempool adoption study. Current conclusions live in `FINDINGS.md`.

## Round 1 (First Review Fixes)

1. **False "near v31" label (block 975859, MARA).** It rested only on equal-feerate tie-breaks: a batch of identical 2 sat/vB transactions happened to line up with v31's tie-break.
   - A `*_near` label now requires the matching model's trimmed monotonicity to be at least as high as the other model's, and when buckets 1 to 3 have at least 10 votes in total, their majority must agree.
   - 1 block changed label (`975859`: `cluster_v31_near` to `custom_or_ambiguous`).
2. **False bucket-1 v31 votes in v30 blocks** from partly accelerated clusters (AntPool 944621 and 8 others).
   - Accelerated transactions were already trimmed, but the rest of their cluster still voted using unmodified fees the miner did not use.
   - Now no transaction in a cluster containing an outlier casts bucket votes. `n_displaced` records how many transactions are excluded.
   - Self-test 10 reproduces the pattern; it fails without the exclusion line and passes with it.
   - Full rescan: all 39 non-vote columns stayed identical across 37,967 blocks (`harness/compare_scans.py`), votes only decreased, and buckets 1 and 2 now have zero contradicting votes across all labelled blocks.
3. **Nested-bucket scan crash:** `classify_block` expected flat bucket keys while `block_lin` outputs nested objects. Fixed with `flatten_buckets`. `harness/test_classify.py` now exercises both report and scan paths.
4. **Read-only `report`:** `report` no longer writes to the database (`mode=ro`); `relabel` writes labels explicitly.
5. **Initial reorg safety:** checked the last 12 stored hashes before scanning (replaced in Round 3 by a full fork-point walk).
6. **Smaller fixes:** `block_lin --order-json` reports `n_dropped`; census exact-match counts require `n_disagreeing_pairs_raw > 0`; deleted the stale `block_lin_diag` binary (use `block_lin --diag`).
7. **New report section:** monthly per-pool v31 share.

## Round 2 (Second Review Fixes)

1. **Reorg check crashed when node tip was shorter than the DB.** Heights above the tip now count as stale.
2. **Orphan coinbase cache rows survived deletion.** `scan` and `retag` now remove them. Added `harness/test_reorg.py`.
3. **`run_diff` trusted candidate `n_dropped`.** It now parses raw transactions independently, computes oversized clusters (> 64 txs or > 101 kvB sigops-adjusted), and requires the candidate tx set to equal the complement exactly. Added `edge/oversized` (65-tx fan and 2-tx cluster over 101 kvB).
4. **Classifier fixtures refreshed and expanded:** updated 2 stale pre-rescan rows (`943238`, `975809`) and added 6 boundary cases (`m31 < m30`, `m31 == m30`, 9 vs 10 votes, 5/5 tie, and both ancestor-set guards).
5. **Wording fixes in `FINDINGS.md`:** corrected MARA's early share (`9.0%`), the 25-tx cluster count description (mean 196, max 456), and `978906` outlier placement (318 late, 17 early, 1 in place).

## Round 3 (v32.1 Reference and Deepening)

1. **Added v32.1 reference (`v32-src/`, `harness/v32_order`).** Confirmed `v32.1` and `v31.0` produce identical orders across the full corpus (`555 / 555`). `v31.1` to `v31.3` only refactored a typedef in `src/txmempool.h`.
2. **Added 60 `large/` cases** (clusters of 30 to 64 txs, dense parent links, 1 to 3 distinct feerates, 4 distinct sizes). All 60 disagree between v30 and v31, and `check.sh` passes 555 / 555 against all three references with all 13 mutants caught.
3. **Full fork-point reorg walk:** replaced the fixed 12-block window with a walk back to the highest stored block still on chain, refusing (without deleting) above `max_depth = 2016`.
4. **Fresh template check:** `getblocktemplate` (3,543 txs) matched `L_v31` exactly.
5. **OCEAN `ancestor_set_near` coin-age check:** confirmed out-of-place transactions have ~10,000x older median youngest input age (`1,174` to `3,907` blocks vs `2` to `5` blocks) on `943542`, `971555`, and `975414`, consistent with Knots `-blockprioritysize`.
6. **Added 95% mining-luck uncertainty** (±3.0 pp on 1,008 blocks).

## Round 4

1. Added `harness/test_report.py` covering flip dates, rolling windows, and the monthly table. Catches the old flip-date bug, a `0.89` threshold, a 19-block minimum suffix, and a missing tip window.
2. Rolling table now always ends with a window at the tip.
3. `cmd_retag` re-stores labels after updating `pool_is_mixed`.

## Round 5 (Third Review Fixes)

1. **ViaBTC non-full diagnosis corrected:** live feerate checks showed a `1.0 sat/vB` fee floor (`p1 = p5 = 1.000`) rather than a smaller mempool or block-size cap, and showed the same pattern on SBI Crypto, OCEAN, CloverPool, and Binance Pool.
2. **`cmd_retag` fixed to pass `args.min_pairs`** instead of hardcoded `MIN_DISAGREEING_PAIRS`.
3. **Small wrong-chain DB guard:** `drop_reorged_blocks` now refuses whenever no stored block is on the source's chain, even if the DB has `<= 2,016` rows.
4. **Added `block_hash` to `coinbase_addresses`** (migrating existing rows in place with no refetch); `test_reorg.py` expanded to 15 cases.
5. **Wording/comment fixes:** OCEAN out-of-place tx ranges, `large/` docstring (4 distinct sizes), and `v32_order.cpp` header comment.

## Round 6 (Fourth Review)

1. Removed the unsupported claim that Binance, WhitePool, ULTIMUS, and CloverPool share AntPool's templates, after fullness checks showed differing fee floors.
2. Synced block range to `981149` and re-confirmed `cmd_retag` passes `args.min_pairs`.

## Round 7

1. **Confirmed intervening-X census is mined-order independent:** removed the erroneous Round 6 caveat and added self-test 11 (moving an accelerated cluster from top to bottom leaves diverging clusters, intervening X, and max gap unchanged).
2. **`cmd_scan` and `cmd_retag` share `pools-v2.json`:** `cmd_scan` uses `attribute_pool_mempool` with tag matching and runs `cmd_retag` at the end when scanning over RPC.

## Round 8 (Report Readability Pass)

1. Formatted `B1` to `B4` vote counts in `analyze.py` with compact `k`/`M`/`G` suffixes and widened columns so the per-pool breakdown aligns cleanly.
2. Clarified report labels (`Per-pool breakdown (blocks after the v31.0 release; ...)`, `v31/concl after`, a `(tip)` marker on the last rolling row, `*` on partial months, and the intervening-X percentage in summary lines).
3. Retagged `control_2025.sqlite` with `pools-v2.json` and payout addresses (249 of 2,000 blocks changed pool, e.g. `SecPool` to `SECPOOL`, `CKPool (solo)` to `Solo CK`), so its report uses the same pool names as the main scan.
4. Added `harness/findings_numbers.py`, which prints the `FINDINGS.md` figures the reports don't show.
5. Synced `FINDINGS.md` to `943130` to `981151` (`38,022` blocks), led with the direct #36989 takeaway, split this changelog out of `FINDINGS.md`, and removed all em-dashes.
