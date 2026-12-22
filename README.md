# Which miners build blocks with cluster mempool?

Bitcoin Core v31.0 replaced the ancestor-set block builder with cluster mempool. The two score a
cluster of related transactions differently, so they put it in different places in a block, and
the position a miner chose is a heuristic for which builder made the block. Reading that off every
mainnet block since 2026-04-01: as of block 981,151 (2026-12-22), 61.5% of the last 1,008 blocks
were likely built with cluster mempool (±3.0 percentage points from mining luck). Foundry USA,
F2Pool and SpiderPool likely build every block with it; AntPool, Luxor, SECPOOL and Braiins Pool
likely build none; ViaBTC, MARA Pool and OCEAN are mixed.

Two controls from before cluster mempool existed (June 2025, and April 1 to 14, 2026) give
0 cluster mempool blocks out of 1,983 and 1,984. Everything was measured on already-mined mainnet
blocks from a node over RPC.

## Read
- [reports/cluster-mempool-adoption.md](reports/cluster-mempool-adoption.md): the write-up. It
  covers the two heuristics (scores and positioning), the method and controls, adoption per difficulty
  period, who has switched and when, how often the builders differ (bitcoin/bitcoin#36989), and
  caveats.

## Code
- `src/extract.py`: pulls the figures' data from the `cluster-adoption` scan and a node over RPC
  into `results/data/`.
- `src/make_anim.py`: builds the GIFs in `results/figures/` from `results/data/`, frame by frame
  with Pillow.

The scan itself, both block-builder models and their tests live in `cluster-adoption`
(`block_lin.cpp`, `analyze.py`, `harness/`).

## Reproduce
```bash
python3 -I src/extract.py --adoption-dir ~/bitcoin-dev/cluster-adoption   # needs a node over RPC
nix-shell -p python3Packages.pillow dejavu_fonts --run "python3 src/make_anim.py"
```
`results/data/` is committed, so the second step runs without a node.
