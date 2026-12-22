# Scan

The block scan behind the report: `block_lin` recomputes each block's two model orders and
counts the votes, and `analyze.py` runs the scan over RPC, labels blocks and writes the reports.

- `block_lin.cpp`: both models (cluster mempool via `node::GetChunks`, ancestor-set via a
  re-implementation of v30.0's `addPackageTxs` and `SortForBlock`), pair votes, trimming, and a
  self-test.
- `analyze.py`: `scan`, `report`, `relabel`, `retag` and `validate-gbt` over a node's RPC.
- `FINDINGS.md`, `CHANGELOG.md`, `report_*.txt`: the findings, their history, and the generated
  reports for the snapshot at block 981,151.
- `harness/`: differential tests against the real `BlockAssembler`, mutation tests and unit tests.
- `pools-data/`: pool attribution data (see its README).

The scan databases (`results.sqlite`, ~22 MB, and `control_2025.sqlite`) are not in the repo.
`scan` rebuilds them from a node.

## Build `block_lin`

`block_lin` uses `node::GetChunks`, which is not in a Bitcoin Core release. It comes from commit
[`4a4e65fb4e`](https://github.com/ismaelsadeeq/bitcoin/commit/4a4e65fb4e) ("miniminer: select
transactions by chunk feerate") on branch
[`2026-12-miniminer-cluster`](https://github.com/ismaelsadeeq/bitcoin/tree/2026-12-miniminer-cluster)
(tip [`d9fe4ecb7a`](https://github.com/ismaelsadeeq/bitcoin/commit/d9fe4ecb7a)).

```bash
git clone --branch 2026-12-miniminer-cluster https://github.com/ismaelsadeeq/bitcoin.git
cmake -S bitcoin -B bitcoin/build -DBUILD_TESTS=ON -DENABLE_WALLET=OFF -DENABLE_IPC=OFF
cmake --build bitcoin/build -j4
./build.sh "$PWD/bitcoin"          # builds block_lin and runs its self-test
python3 -I test_pipeline.py        # end-to-end test on a mock node
```

Set `CXX` to choose the compiler (the scan used clang 19).

## Build the reference builders (for `harness/check.sh`)

The differential test runs the real `BlockAssembler` of three releases. Each release is the
tagged source with one patch to `src/node/miner.cpp`, so block capacity and `IsFinalTx` don't
drop transactions: both decide which transactions go in, never their order, and the test cases
use mainnet locktimes on regtest.

| Reference | Tag | Patch |
|---|---|---|
| `harness/v30_order` | [v30.0](https://github.com/bitcoin/bitcoin/tree/v30.0) | [`v30.0-miner.patch`](harness/patches/v30.0-miner.patch) |
| `harness/v31_order` | [v31.0](https://github.com/bitcoin/bitcoin/tree/v31.0) | [`v31.0-miner.patch`](harness/patches/v31.0-miner.patch) |
| `harness/v32_order` | [v32.1](https://github.com/bitcoin/bitcoin/tree/v32.1) | [`v32.1-miner.patch`](harness/patches/v32.1-miner.patch) |

The v31.0 patch, for example:

```diff
--- a/src/node/miner.cpp
+++ b/src/node/miner.cpp
@@ -238,6 +238,7 @@

 bool BlockAssembler::TestChunkBlockLimits(FeePerWeight chunk_feerate, int64_t chunk_sigops_cost) const
 {
+    return true; // cluster-adoption harness: capacity only decides inclusion, never order
     if (nBlockWeight + chunk_feerate.size >= m_options.nBlockMaxWeight) {
         return false;
     }
@@ -252,7 +253,7 @@
 bool BlockAssembler::TestChunkTransactions(const std::vector<CTxMemPoolEntryRef>& txs) const
 {
     for (const auto tx : txs) {
-        if (!IsFinalTx(tx.get().GetTx(), nHeight, m_lock_time_cutoff)) {
+        if (false && !IsFinalTx(tx.get().GetTx(), nHeight, m_lock_time_cutoff)) { // cluster-adoption harness: mainnet locktimes on regtest
             return false;
         }
     }
```

To build one (v31.0 shown; the same for v30.0 and v32.1):

```bash
git clone --depth 1 --branch v31.0 https://github.com/bitcoin/bitcoin.git v31-src
git -C v31-src apply "$PWD/harness/patches/v31.0-miner.patch"
cmake -S v31-src -B v31-src/build -DBUILD_TESTS=ON -DENABLE_WALLET=OFF -DENABLE_IPC=OFF
cmake --build v31-src/build -j4
./build.sh --reference v31 "$PWD/v31-src"
```

If linking needs libevent, pass it with `EXTRA_LIBS`, for example
`EXTRA_LIBS="-levent_core -levent_extra -levent_pthreads -levent"`.

Then, with a node for the real-block cases:

```bash
harness/check.sh                                                # 555 cases against each reference
BITCOIN_SRC="$PWD/bitcoin" python3 -I harness/mutate.py --out harness/mutants
python3 -I harness/run_diff.py --model v31 --cases harness/cases.json --mutants harness/mutants
```

## Run the scan

```bash
python3 -I analyze.py scan --db results.sqlite --workers 4 --rpc-cookie ~/.bitcoin/.cookie
python3 -I analyze.py report --db results.sqlite > report_all.txt
python3 -I analyze.py report --db results.sqlite --cluster-evidence > report_cluster_evidence.txt
python3 -I harness/findings_numbers.py
```

The scan only reads from the node: blocks and their spent outputs over RPC (`getblock` verbosity 0
and 3), so it needs no `-txindex`.
