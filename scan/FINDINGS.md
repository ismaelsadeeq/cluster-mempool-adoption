# Miner Adoption of Cluster Mempool Block Building

Updated: 2026-12-22
Block range: mainnet 943130 to 981151 (2026-04-01 to 2026-12-22, 38,022 blocks total; 37,895 have at least one non-singleton cluster), plus a 2,000-block June 2025 negative control (heights 899297 to 901296).

## Short Answer (for Issue #36989)

Around **61.5%** of recent blocks (62.2% by block weight) are built with cluster mempool linearization (Bitcoin Core v31.0 or newer). Foundry USA, F2Pool, SpiderPool, TrustPool, and NiceHash have switched, ViaBTC is around 80%, and MARA Pool is ramping up (90.6% since Dec 18). However, **33.0%** of recent blocks still come from pools running ancestor-set builders (AntPool, Luxor, SECPOOL, Braiins Pool, and smaller pools). Because miners are split roughly 62/38, wallet fee bumping still operates against a mixed population.

## How This Works

Each block's transaction order is compared against two models:

- **L_v31 (cluster mempool):** `node::GetChunks` order (validated against real Bitcoin Core v31.0 and v32.1 `BlockAssembler` plus live `getblocktemplate` output).
- **L_v30 (ancestor-set):** v30.0 `addPackageTxs` plus `SortForBlock`.

A block gets a label only if the two models disagree on at least 100 transaction pairs. Otherwise it is labelled `inconclusive`. Clusters over 64 transactions or 101 kvB (sigops-adjusted) are dropped from all three orders.

Unless noted, percentages below use blocks with **at least one non-singleton cluster** (`37,895` of `38,022` blocks in the main scan; `1,983` of `2,000` in the June 2025 control).

## Headline Numbers

| Metric | Value | Notes |
|---|---|---|
| Cluster mempool share, last 1,008 blocks (980143 to 981151) | **61.5%** (620 / 1,008) | ±3.0 pp 95% CI from mining luck alone; 62.2% by block weight |
| Cluster mempool share, last 2,016 blocks (979128 to 981151) | **60.7%** (1,223 / 2,016) | ±2.1 pp 95% CI; 61.3% by block weight |
| Cluster mempool share, all post-release blocks (>= 2026-04-15) | **31.40%** (11,277 / 35,911) | Includes early months before major pools switched |
| April 1 to 14, 2026 control (before v31.0 tag) | 0 v31 / 1,984 | 1,979 ancestor-set (1,623 exact v30, 81.8%), 5 inconclusive; v31.0rc1 existed since 03-11 |
| June 2025 negative control (all 2,000 blocks) | 0 v31 / 2,000 | 1,965 ancestor-set, 35 inconclusive. Filtered to >=1 cluster: 1,962 / 1,983 ancestor-set (1,131 exact v30) |
| Fits neither model | 7 blocks | All MARA Pool, 2026-11-14 and 2026-11-15 |

## Top 10 Pools (Last 2,016 Blocks, >=1 Cluster)

These 10 pools mined 1,986 of the last 2,016 blocks (98.5%).

| Pool | Share of Blocks | Blocks | v31 Share (of conclusive) |
|---|---:|---:|---:|
| Foundry USA | 24.9% | 501 | 100.0% (501 / 501) |
| AntPool | 21.0% | 424 | 0.0% (0 / 424) |
| F2Pool | 13.8% | 279 | 100.0% (279 / 279) |
| SpiderPool | 9.9% | 199 | 100.0% (199 / 199) |
| ViaBTC | 9.2% | 186 | 80.1% (149 / 186) |
| MARA Pool | 5.6% | 112 | 48.2% (54 / 112) |
| Luxor | 5.4% | 108 | 0.0% (0 / 108) |
| SECPOOL | 4.2% | 84 | 0.0% (0 / 84) |
| OCEAN (DATUM, mixed) | 2.8% | 57 | 50.9% (29 / 57) |
| Braiins Pool (mixed) | 1.8% | 36 | 0.0% (0 / 36) |

## Monthly v31 Share (of Conclusive Blocks)

Pools with at least 100 post-release blocks. April 2026 (`26-04`, from the Apr 15 release) and December 2026 (`26-12`, Dec 1 to 22) are partial months. A dot (`.`) means no conclusive blocks that month.

```
Pool         26-04* 26-05 26-06 26-07 26-08 26-09 26-10 26-11 26-12*
Foundry USA       0     0     0     0     0     0     0    82   100
F2Pool            2    73   100   100   100   100   100   100   100
ViaBTC            0    29   100   100    98    98    97    80    81
SpiderPool        0     0     0    25    99   100   100   100   100
MARA Pool         0     0     0     0     0     0     0     6    36
OCEAN             0     0     0    12    24    29    21    31    52
TrustPool         .    55   100   100   100   100   100   100   100
NiceHash          0     0     0     0    36   100   100     .     .
```

Flip dates (first v31 block from which at least 90% of the pool's remaining conclusive blocks are v31, requiring at least 20 blocks):

| Pool | First v31 Block | Flip Date | v31 / Conclusive Since Flip |
|---|---:|---|---:|
| F2Pool | 946413 | 2026-04-24 | 4,863 / 5,097 |
| ViaBTC | 949094 | 2026-05-12 | 2,529 / 2,805 |
| TrustPool | 951231 | 2026-05-27 | 224 / 224 |
| SpiderPool | 956696 | 2026-07-06 | 1,696 / 1,878 |
| NiceHash | 964128 | 2026-08-26 | 93 / 93 |
| Foundry USA | 974421 | 2026-11-03 | 1,539 / 1,635 |
| MARA Pool | 975369 | 2026-12-18 | 29 / 32 |

Note: the MARA flip rests on only 32 blocks since 2026-12-18 (starting at block 980609).

## Notable Pool Behaviors

- **Pools that have not switched:** AntPool, SECPOOL, Binance Pool, WhitePool, ULTIMUSPOOL, Poolin, CloverPool, Luxor, and Braiins Pool account for **33.0%** of the last 2,016 blocks. Across those 9 pools plus SBI Crypto (which has no blocks after July 2026), there are **12,306 blocks** in the full database and **zero** v31 votes in any bucket (1 to 4).
  - Even though several of these pools are often grouped with AntPool, their fee floors differ. Post-release, AntPool (0 / 6,936), SECPOOL (0 / 1,497), and Poolin (0 / 90) are always full (>= 3.9M WU) and include standalone transactions below 1 sat/vB when available. By contrast, CloverPool (79 / 268, 29.5%), Binance Pool (60 / 477, 12.6%), WhitePool (4 / 81, 4.9%), and ULTIMUSPOOL (2 / 68, 2.9%) mine non-full blocks with a ~1 sat/vB floor, pointing to their own ancestor-set backends on at least some blocks.
- **MARA Pool (staged rollout):** Not a single flip. Conclusive v31 share rose from **9.0%** (22 / 244) on 2026-11-11 to 2026-12-10, to **56.1%** (23 / 41) on 2026-12-12 to 2026-12-17, to **90.6%** (29 / 32) since 2026-12-18. All 7 `custom_or_ambiguous` blocks in the dataset are MARA blocks from 2026-11-14 and 2026-11-15.
- **ViaBTC (mixed backends):** Dropped from 100% v31 in June and July to **80.5%** (503 / 625) in November and December. Its ancestor-set blocks share the same payout address and coinbase tag as its v31 blocks, but **64.1%** (414 / 646) of its post-release ancestor-set blocks are non-full (< 3.9M WU) versus 0.04% (1 / 2,529) of its v31 blocks. Feerate checks confirm a ~1 sat/vB floor on the ancestor-set blocks (the same pattern ViaBTC had before switching: 70.6% non-full in April, 63.0% in May), consistent with an older Core/Knots backend still running alongside v31.
- **OCEAN (DATUM, mixed templates):** `57.4%` (461 / 803) of post-release ancestor-set blocks are non-full (< 3.9M WU) vs `1.0%` (2 / 203) of v31 blocks. OCEAN also has `167` post-release `ancestor_set_near` blocks (`188` across the full database, including 21 in April 1 to 14). Sampled blocks (`943542`, `971555`, `975414`) show out-of-place transactions with median youngest input age of 1,174 to 3,907 blocks versus 2 to 5 blocks for the rest of each block (2, 3 and 5 respectively), consistent with Knots' coin-age priority (`-blockprioritysize`).

## How Often Does Cluster Mempool Actually Differ? (#36989 Census)

Across all 37,895 blocks with at least one non-singleton cluster:

- **Diverging clusters** (where the v31 chunk feerate beats the v30 ancestor score): **199,476 clusters** across **27,566 blocks (72.7%)**.
  - **193,516 (97.0%)** have at least one unrelated transaction priced between the two scores ("intervening X"), where ancestor-set and cluster mempool order them differently.
  - Mean max-gap per diverging cluster is **0.562 sat/vB** (`0.551 sat/vB` excluding the 10 blocks with the largest gaps); the largest gap is **1,155.6 sat/vB** (block 960981, a real branching 3-tx CPFP cluster).
  - In the June 2025 control, **78.1%** of blocks with >=1 cluster had diverging clusters.
- **Large clusters (>= 16 txs):** 4,023,872 clusters across 36,320 blocks. Most come from a recurring pattern of branching 25-tx clusters.
  - 16,912 blocks have at least 100 such clusters (mean 196, max 456 in block 980072). Of those blocks, **87.5%** (14,800 / 16,912) still match a model strictly exactly, and **48.7%** (8,241 / 16,912) have zero diverging clusters block-wide.
- **Clusters >= 32 txs:** 6,929 across 3,330 blocks.
- **Oversized clusters (> 64 txs or > 101 kvB, excluded):** 159 across 157 blocks.

## Signal Quality Checks

- **Zero contradicting cluster votes:** Across all 38,022 blocks, bucket 1 (cluster chunk feerate) and bucket 2 (intra-chunk order) cast zero votes against any block's assigned label.
- **Tie-break and unit signals are specific:** Of 11,277 post-release v31 blocks, 2,477 have no bucket 1 or 2 votes (classified via weight-vs-vbyte bucket 3 and tie-break bucket 4). Only 2 precede their pool's first bucket-1 block (`950154` Mining-Dutch and `975369` MARA, both strict exact v31 matches across 6,803 and 7,685 transactions). Never-switched pools have 0 v31 votes in all four buckets across 12,306 blocks.
- **June 2025 exact-match rate (57% vs 82% in April 2026):** Driven by prioritized 0-fee and low-feerate singletons placed near the top of blocks, not model errors. Most non-exact blocks come from AntPool (341 of 846; only 14 of its 358 blocks match exactly) and ViaBTC (191). 843 of the 846 are perfectly v30-ordered after trimming (`mono_v30_score_trimmed = 1.0`).
- **Differential validation:** `block_lin` matches real Bitcoin Core `v30.0`, `v31.0`, and `v32.1` `BlockAssembler` outputs on 555 / 555 cases each (catching all 13 mutants with their own model's reference), and matches two live master `getblocktemplate` snapshots exactly (5,021 and 3,543 transactions).

## Caveats

- **`ancestor_set`** covers any ancestor-set builder: Bitcoin Core <= v30.x, Knots, or custom forks.
- **`cluster_v31`** covers cluster-mempool builders: v31.0 through v32.1 (differential-tested) and master (GBT-verified). Mode 1 cannot distinguish v31.x from v32.1: v32 changed the linearizer, txgraph and the block-weight tail check, but produced byte-identical block orders on all 555 differential cases.
- **Block share approximates hashrate**, with ±3.0 pp (95%) mining-luck variance on a 1,008-block window.
- **April 1 to 14 control** is pre-release but not completely free of cluster-mempool code (v31.0rc1 was tagged 2026-03-11). The June 2025 control is the true negative control.
- **Default policy is assumed** (20 bytes per sigop, 64-tx / 101-kvB cluster limits). Prioritized or accelerated transactions are handled by trimming and cluster-level vote exclusion.
- **Unattributed blocks:** 81 blocks remain `Unknown` (76 post-release, 5 pre-release; 77 of them, 72 post-release, have at least one non-singleton cluster) (UUID coinbase tags).

## Files and Refresh Commands

- `results.sqlite`: main scan (943130 to 981151, 38,022 blocks). `results_v1.sqlite` was the earlier pre-exclusion scan kept for comparison. Neither database is in this repo; `scan` rebuilds them.
- `control_2025.sqlite`: June 2025 negative control (899297 to 901296, 2,000 blocks).
- `report_all.txt`, `report_cluster_evidence.txt`, `report_control_2025.txt`: generated reports.
- `CHANGELOG.md`: chronological history of bug fixes and verification rounds.
- `harness/`: differential references (`v30_order`, `v31_order`, `v32_order`), mutants, and unit/regression tests.

```bash
python3 -I analyze.py scan --db results.sqlite --workers 4 --rpc-cookie ~/.bitcoin/.cookie   # also retags and stores labels
python3 -I analyze.py report --db results.sqlite > report_all.txt
python3 -I analyze.py report --db results.sqlite --cluster-evidence > report_cluster_evidence.txt
python3 -I analyze.py report --db control_2025.sqlite > report_control_2025.txt
python3 -I harness/findings_numbers.py   # figures cited here that the reports don't show
```
