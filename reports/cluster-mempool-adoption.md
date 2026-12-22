# Which Miners Build Blocks With Cluster Mempool?

## Introduction

Bitcoin Core v31.0 (released 2026-04-15) replaced the ancestor-set block builder with cluster
mempool. Miners don't announce which software builds their templates, and v31 blocks look the
same as v30 blocks at a glance: same transactions, same fees, a valid block. This post shows how
to read the builder off a mined block, and uses that to measure how much of the hashrate has
switched. It is also a data point for bitcoin/bitcoin#36989, where the question is how often the two
builders order a block differently.

As of block 981,151 (2026-12-22), **61.5%** of the last 1,008 blocks were likely built with cluster
mempool (±3.0 percentage points, the 95% interval from mining luck), and **60.7%** of the last
2,016 (±2.1 percentage points). Foundry USA,
F2Pool and SpiderPool likely build every block with it. AntPool, Luxor, SECPOOL and Braiins Pool
likely build none. ViaBTC, MARA Pool and OCEAN are mixed.

Everything here was measured on mainnet blocks that were already mined, from a node over RPC.
Nothing depends on watching a miner's mempool.

## How the signal works

### Heuristic 1: one cluster, two scores

![two scores](../results/figures/two_scores.gif)
*One real cluster from block 980,003, scored by each builder: 1.423 sat/vB as an ancestor set,
2.120 sat/vB as a chunk.*

Both builders see the same fees. They differ in the score they give a transaction with unconfirmed
parents, and so in where they put it.

This is a heuristic. The scores come from our models of each builder, checked against real Core
builds; miners don't say what software they run, so the scores are what each builder would compute,
not what the miner did.

The **ancestor-set builder** (Core v30 and earlier, Knots) scores each transaction together with
all of its unconfirmed ancestors, and takes the best such set first. Here a parent P pays
1.000 sat/vB and three children pay 7.9 to 9.1 sat/vB. The best ancestor set is P with one child:
(2,116 + 1,092) sat / (2,116 + 138) vB = **1.423 sat/vB**. P plus the other child ties.

**Cluster mempool** (Core v31 and later) linearizes the whole cluster and splits it into chunks,
each scored as a unit. Here the best chunk is all four transactions:
5,298 sat / (9,997 WU / 4) = **2.120 sat/vB**.

Each builder places the cluster after every transaction scored above its own score, and before
every transaction scored below it. A cluster whose two scores differ is a diverging cluster, and
any unrelated transaction with a feerate between the two scores ends up on a different side of it
depending on the builder. The cluster's position in the mined block likely shows which score the
builder used.

The two builders also measure size in different units [^1]. The ancestor-set builder divides fees
by whole vB (weight / 4 rounded up, adjusted for sigops). Cluster mempool divides by weight / 4
(adjusted for sigops) and keeps the fraction. At four decimals the unit matters, so every number
below is in the arithmetic of the builder it is about.

### Heuristic 2: positioning, reading the builder off a block

![placement](../results/figures/placement.gif)
*Two blocks, three blocks apart, with clusters of the same shape. Foundry put its cluster at the
chunk feerate; AntPool put its cluster at the ancestor-set score.*

Block 980,003 (Foundry USA, 3,304 transactions) put the cluster above at positions 2,751 to 2,754.
Its nearest standalone neighbours pay 2.1239 and 2.1191 sat/vB, either side of the 2.1198 chunk
feerate. Cluster mempool's own order for this block puts the cluster at 2,750. The ancestor-set
order puts it at 3,300, after every transaction above 1.4232 sat/vB.

Block 980,000 (AntPool, 3,467 transactions) has a 3-transaction cluster with an ancestor-set score
of 3.2837 sat/vB and a chunk feerate of 4.0082. The miner put it at 1,563 to 1,565, between
standalone transactions at 3.2877 and 3.2834: exactly at the ancestor-set score. The ancestor-set
order puts it at 1,562; cluster mempool's order puts it at 1,001.

Positioning is a heuristic too. A cluster sitting where one builder's score puts it is evidence
for that builder, not proof: other software, or a miner's own fee adjustments, could put it there.
That is why a block is labelled only from at least 100 disagreeing pairs, and why a label means "ordered
like cluster mempool" or "ordered like an ancestor-set builder".

The neighbours are an illustration, not the test. The test compares whole orders. In block 980,003,
the ancestor-set order puts 551 transactions on the other side of the cluster from where the miner
put them, and cluster mempool's order puts 1. In block 980,000 it is the other way round:
592 for cluster mempool's order, 1 for the ancestor-set order.

### How often the two builders differ

For bitcoin/bitcoin#36989, the scan described below also counts diverging clusters, where the
chunk feerate beats the ancestor-set score.

| | Count |
|---|---|
| Blocks with at least one diverging cluster | 27,566 of 37,895 (72.7%) |
| Diverging clusters | 199,476 |
| ... with an unrelated transaction whose feerate is between the two scores | 193,516 (97.0%) |
| Mean largest gap per diverging cluster | 0.562 sat/vB |
| Largest gap | 1,155.6 sat/vB (block 960,981, a branching 3-transaction CPFP) |

The June 2025 control (see Validation) has the same pattern: 78.1% of its blocks with a cluster have a diverging
cluster. So most blocks carry the signal, whichever builder made them. Diverging clusters are the
normal case, not a rare edge.

### From one cluster to a whole block

A block isn't labelled from one cluster. For every block since 2026-04-01 the scan:

1. **Recomputes both builders' orders** from the block's own transactions, fees and sigops. For
   cluster mempool that is `node::GetChunks`; for the ancestor-set builder, v30.0's
   `addPackageTxs` and `SortForBlock`.
2. **Takes every pair of transactions the two orders disagree on.** The mined order decides each
   pair, so each pair is a vote for one builder.
3. **Trims transactions that are out of place under both orders**, likely accelerated or
   prioritised transactions, so they don't vote (see the appendix).
4. **Labels the block** cluster mempool or ancestor-set from the votes, or inconclusive if there
   are fewer than 100 disagreeing pairs.

A **disagreeing pair** is two transactions the builders put in opposite order: the ancestor-set
builder puts A before B, cluster mempool puts B before A. Only these pairs can tell the builders
apart; for every other pair both builders agree, and the mined order says nothing about which was
used. One diverging cluster generates many of them: every transaction whose feerate falls between
the cluster's two scores pairs with each transaction of the cluster.

Below 100 such pairs, the evidence is too thin to call, and the block is labelled inconclusive
rather than guessed. In practice the threshold almost never matters:

| | Disagreeing pairs |
|---|---|
| Median block with a cluster | ~235,000 |
| 90% of blocks with a cluster | more than ~70,000 |
| Block 980,003 (Foundry USA) | 118,572, all decided the cluster mempool way |
| Block 980,000 (AntPool) | 118,118, all decided the ancestor-set way |
| Blocks below 100 | 52 of 37,895 (4 with none) |

A block of standalone transactions orders the same under both builders and says nothing, so every
share below counts only blocks with at least one multi-transaction cluster: 37,895 of the 38,022
blocks from 2026-04-01 to 2026-12-22.

### Validation

Both models match the real `BlockAssembler` of v30.0, v31.0 and v32.1 on 555 of 555 test cases
each, and match two live `getblocktemplate` results from master exactly (5,021 and 3,543
transactions).

Two controls check that the signal doesn't invent cluster mempool blocks:

| Control | Blocks with a cluster | Labelled cluster mempool |
|---|---|---|
| June 2025, before any cluster mempool code existed (899,297 to 901,296) | 1,983 | 0 |
| April 1 to 14, 2026, before the v31.0 release | 1,984 | 0 |

The votes are also consistent. Across all 38,022 blocks, no vote from a chunk feerate or from the
order inside a chunk contradicts its block's label.

## Results

### How much of the hashrate

![adoption](../results/figures/adoption.gif)
*Cluster mempool share per difficulty period, with the 95% interval from mining luck. Green: the
day each large pool's 7-day share passed 50% for good.*

Within one difficulty period every block needs the same expected work, so the share of blocks
labelled cluster mempool estimates the share of hashrate, up to mining luck [^2].

| Window | Blocks | Cluster mempool share |
|---|---|---|
| Last 1,008 blocks (980,143 to 981,151, Dec 14 to 22) | 1,008 | 61.5% (±3.0 pp) |
| Current difficulty period so far (979,776 to 981,151, Dec 12 to 22) | 1,371 | 61.6% (±2.6 pp) |
| Last 2,016 blocks (979,128 to 981,151, Dec 7 to 22) | 2,016 | 60.7% (±2.1 pp) |
| Since the v31.0 release (from 2026-04-15) | 35,911 | 31.4% |

The ± values are 95% intervals from mining luck alone, in percentage points (pp): with 1,371
blocks at 61.6%, the observed share lands within 61.6 ± 2.6, so 59.0% to 64.1%, 95% of the time
even if the true hashrate share were exactly 61.6%. By block weight instead of block count the
last 1,008 blocks are 62.2% cluster mempool.

The share rose in steps, each likely from one large pool switching: 5.0% in the period ending May 15 (F2Pool), 21.5% by
mid-June (ViaBTC, TrustPool), 33.5% by early August (SpiderPool), then between 31.8% and 35.4%
until Foundry USA switched in November, and 61.6% in the current period.

### Who has switched

![pools](../results/figures/pools.gif)
*The last 2,016 blocks by pool and builder. None of them was inconclusive.*

| Pool | Share of the last 2,016 blocks | Labelled cluster mempool |
|---|---|---|
| Foundry USA | 24.9% | 100% (501 of 501) |
| AntPool | 21.0% | 0% (0 of 424) |
| F2Pool | 13.8% | 100% (279 of 279) |
| SpiderPool | 9.9% | 100% (199 of 199) |
| ViaBTC | 9.2% | 80% (149 of 186) |
| MARA Pool | 5.6% | 48% (54 of 112) |
| Luxor | 5.4% | 0% (0 of 108) |
| SECPOOL | 4.2% | 0% (0 of 84) |
| OCEAN | 2.8% | 51% (29 of 57) |
| Braiins Pool | 1.8% | 0% (0 of 36) |
| The rest (6 smaller pools and unattributed blocks) | 1.5% | 40% (12 of 30) |

![monthly](../results/figures/monthly.gif)
*Each pool's monthly share of blocks labelled cluster mempool. April counts from the release on
the 15th; December runs to the 22nd.*

Switches are staged, not one-day flips. The table gives, for each pool with at least 100 conclusive
blocks since the release, the day of its first cluster mempool block, and the first day from which
its share over every trailing 7 days stays at or above 50% (majority) and 90% (full) through the
snapshot. Seven-day windows with fewer than 5 conclusive blocks are skipped.

| Pool | First cluster mempool block | Majority from | Full from |
|---|---|---|---|
| F2Pool | 2026-04-24 | 2026-05-14 | 2026-05-17 |
| ViaBTC | 2026-05-12 | 2026-05-27 | not reached |
| TrustPool | 2026-05-27 | 2026-05-30 | 2026-05-30 |
| SpiderPool | 2026-07-04 | 2026-07-31 | 2026-08-05 |
| OCEAN | 2026-07-10 | not reached | not reached |
| NiceHash | 2026-08-26 | 2026-08-28 | 2026-09-01 |
| Foundry USA | 2026-11-03 | 2026-11-09 | 2026-11-16 |
| MARA Pool | 2026-11-11 | 2026-12-17 | not reached |

AntPool, Luxor, SECPOOL, Braiins Pool, Binance Pool, CloverPool, Poolin, WhitePool, ULTIMUSPOOL
and SBI Crypto likely never built a block with cluster mempool: zero cluster mempool votes in
their 12,306 blocks since 2026-04-01 (12,275 with a multi-transaction cluster). Those of them in the last 2,016 blocks mined 665 of them (33.0%).

Three pools are mixed, each for a different reason.

- **ViaBTC** went from 100% in June and July to about 80% in November and December. Its ancestor-set
  blocks carry the same coinbase tag and payout address as its cluster mempool blocks, but since the
  release 64.1% of them are not full (under 3.9M WU) against 0.04% of its cluster mempool blocks, with a ~1 sat/vB
  floor. That is likely an older Core or Knots backend still running beside v31.
- **MARA Pool** likely rolled out in stages. Its share was 9.0% (22 of 244 conclusive blocks) from Nov 11 to Dec 10,
  56.1% (23 of 41) from Dec 12 to 17, and 90.6% (29 of 32) from Dec 18. The seven blocks in the
  whole scan that fit neither model are all MARA blocks from Nov 14 and 15.
- **OCEAN** pays miners who build their own templates over DATUM, so its blocks likely come from many
  builders. In three sampled ancestor-set blocks, the transactions out of place have a median
  youngest input 1,174 to 3,907 blocks old, against 2 to 5 blocks for the rest of the block. That
  is likely Knots' coin-age priority (`-blockprioritysize`).

## Caveats

- **The labels are heuristic.** Both the scores (our models of each builder) and the positioning
  (inferring the builder from where clusters sit) are heuristics. A label says a block is ordered
  like one builder, not which software the miner ran.
- **"Cluster mempool" means Core v31.0 to v32.1 or master.** These versions ordered all 555 test
  cases identically, so the signal can't tell them apart. "Ancestor-set" means Core v30 or earlier,
  Knots, or a fork with an ancestor-set builder.
- **Block share estimates hashrate share** only up to mining luck, given by the ± intervals. The
  2,016-block window crosses the Dec 12 adjustment (−7.2% difficulty); weighting each block by its
  difficulty moves its share by 0.05 pp (60.66% to 60.62%).
- **Default policy is assumed**: 20 vB per sigop, and clusters of at most 64 transactions and
  101 kvB. The 159 larger clusters in the 37,895 blocks with a multi-transaction cluster are left out of the mined order and both
  models' orders.
- **Pools are attributed** from coinbase tags and payout addresses, using mempool.space's
  `mining-pools` list. 81 of the 38,022 blocks are unattributed.

## Reproduce

The scan, both models and their tests are in [`scan/`](../scan), with build and test steps in
[`scan/README.md`](../scan/README.md). The figures' data is extracted from the scan and drawn:

```bash
python3 -I src/extract.py   # needs scan/results.sqlite and a node over RPC
nix-shell -p python3Packages.pillow dejavu_fonts --run "python3 src/make_anim.py"
```

`results/data/` holds the extracted data, so the second step runs without a node. Every number
drawn in the figures is read from it.

## Appendix: Prioritised and accelerated transactions

A miner can mine a transaction above where its fee would put it: an accelerated or prioritised
transaction, or the pool's own payout. Such a transaction is out of place under both builders, and
left in, it would cast votes that say nothing about the builder. The scan finds and removes them:

1. For each model, it finds the longest subsequence of the mined order that the model's ranks agree
   with.
2. A transaction in neither subsequence is out of place under both models, and is removed.
3. Its whole cluster stops voting. If the miner used a different fee for one member, neither
   model's scores for the rest of that cluster can be trusted.
4. A block can still be labelled after trimming if one model needs at most max(5, 1% of the block's
   transactions) removed and the other needs at least 10 times as many.

Some recent examples. Positions count from the coinbase at 0, as in the rest of this report; the
model columns give where each model puts the transaction.

| Block | Pool | Mined at | Ancestor-set position | Cluster mempool position | Feerate |
|---|---|---|---|---|---|
| 981,145 | F2Pool | 1 | 3,781 (last) | 3,781 (last) | 0.000 sat/vB |
| 981,103 | AntPool | 3 | 2,889 (last) | 2,889 (last) | 0.497 sat/vB |
| 981,105 | AntPool | 34 | 3,523 (last) | 3,523 (last) | 1.000 sat/vB |
| 981,144 | Foundry USA | 33 | 3,199 | 3,189 | 3.500 sat/vB |
| 981,132 | Foundry USA | 116 | 2,668 | 2,668 | 3.150 sat/vB |

Block 981,132 shows why the whole cluster stops voting. The transaction at 116 is a parent, and both
models put its child right after it, at 2,669. The miner put the child at 1,031, far from either
model, so it was likely working from different fees for that cluster. The examples come from both
cluster mempool pools (F2Pool, Foundry USA) and an ancestor-set pool (AntPool), so trimming doesn't
favour either label.

Across the 37,895 blocks with a cluster:

| | Count |
|---|---|
| Blocks with at least one out-of-place transaction | 7,971 (21.0%) |
| Out-of-place transactions removed | 44,322 (0.026% of all transactions) |
| Transactions whose cluster stops voting | 47,545 |
| Out-of-place transactions per affected block | median 1, 90th percentile 7, max 571 |
| Blocks matching one model exactly, as mined | 29,903 (29,899 with at least one disagreeing pair) |
| Blocks matching one model exactly, after trimming | 37,801 |
| Blocks with no disagreeing pairs (in both counts above; they match both models trivially) | 4 |
| Blocks labelled through trimming | 7,768 (2,892 cluster mempool, 4,876 ancestor-set) |

Most pools have out-of-place transactions in 13.9% to 24.0% of their blocks; SECPOOL has none, and
ViaBTC has them in 55.4%. The two largest totals likely come from deliberate non-standard ordering rather
than acceleration: OCEAN (19,238, whose DATUM miners include Knots with coin-age priority) and
MARA Pool (4,826, mostly from its Nov 14 and 15 blocks, such as 571 of 1,721 in block 975,914).
Out-of-place transactions also explain why only 57% of the June 2025 control's blocks match a model
exactly, against 82% in April 2026: zero-fee and low-feerate transactions placed near the top.

Trimming can't catch a prioritised transaction that happens to land where one model would put it.
That transaction stays in and could cast a wrong vote. The zero contradicting chunk-feerate and
intra-chunk votes, and the zero cluster mempool blocks in both controls, mean this likely hasn't
changed any label.

[^1]: The units matter at four decimals. In block 980,003, measured in whole vB instead of
weight / 4, the cluster's neighbours become 2.1127 and 2.1125 sat/vB and its chunk feerate
2.1175, so the neighbours no longer straddle it. In each builder's own unit they do.

[^2]: Network hashrate itself isn't observed; it is estimated as difficulty × 2³² / block
interval. A block share needs no such estimate, because within one period every block has the
same expected work.
