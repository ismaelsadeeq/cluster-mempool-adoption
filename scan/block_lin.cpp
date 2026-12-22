// Standalone helper for measuring miner adoption of Bitcoin Core cluster mempool
// block building (v31.0+) vs. legacy ancestor-set block building (<= v30.x / Knots).
//
// Reuses Bitcoin Core directly:
// - CBlock / CTxOut binary parsing (matching /rest/block/<hash>.bin and /rest/spenttxouts/<hash>.bin)
// - GetTransactionSigOpCost(..., STANDARD_SCRIPT_VERIFY_FLAGS) with CCoinsViewCache
// - GetTransactionWeight / GetSigOpsAdjustedWeight / GetVirtualTransactionSize
// - node::GetChunks() (single call on all non-oversized transactions, singletons included)
// - Raw-byte Txid ordering (base_blob::operator<=>)
//
// Usage:
//   block_lin --block-bin <path> --spent-bin <path> [--dump-txs]
//   block_lin --batch                      (reads "<block_bin>\t<spent_bin>" lines on stdin, outputs JSONL)
//   block_lin --gbt-json <path>            (validates L_v31 against a read-only getblocktemplate JSON)
//   block_lin --self-test                  (runs built-in synthetic tests for all 4 buckets + edge cases)

#include <coins.h>
#include <consensus/amount.h>
#include <consensus/consensus.h>
#include <consensus/tx_verify.h>
#include <consensus/validation.h>
#include <core_io.h>
#include <kernel/mempool_limits.h>
#include <node/mini_miner.h>
#include <policy/policy.h>
#include <primitives/block.h>
#include <primitives/transaction.h>
#include <serialize.h>
#include <streams.h>
#include <txgraph.h>
#include <uint256.h>
#include <univalue.h>
#include <util/feefrac.h>
#include <util/hasher.h>
#include <util/strencodings.h>
#include <util/translation.h>

const TranslateFn G_TRANSLATION_FUN{nullptr};

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <iterator>
#include <limits>
#include <numeric>
#include <optional>
#include <set>
#include <span>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {

bool g_diag{false};

class EmptyCoinsView final : public CCoinsView {
public:
    std::optional<Coin> GetCoin(const COutPoint&) const override { return std::nullopt; }
    std::optional<Coin> PeekCoin(const COutPoint&) const override { return std::nullopt; }
    bool HaveCoin(const COutPoint&) const override { return false; }
    uint256 GetBestBlock() const override { return {}; }
    std::vector<uint256> GetHeadBlocks() const override { return {}; }
    void BatchWrite(CoinsViewCacheCursor&, const uint256&) override {}
    size_t EstimateSize() const override { return 0; }
};

struct TxData {
    size_t mined_idx{0}; // index among non-coinbase transactions in the mined block (0..M-1)
    CTransactionRef tx;
    Txid txid;
    CAmount fee{0};
    int64_t weight{0};
    int64_t sigops_cost{0};
    int64_t adj_weight{0};
    int64_t vsize{0};
    std::vector<size_t> parents;
    std::vector<size_t> children;
    size_t comp_id{0};
    bool oversized{false};
    int64_t full_anc_count{1};  // within block, including self (v30 GetCountWithAncestors)
    int64_t full_desc_count{1}; // within block, including self
};

struct DSU {
    std::vector<size_t> parent;
    std::vector<size_t> sz;
    explicit DSU(size_t n) : parent(n), sz(n, 1) { std::iota(parent.begin(), parent.end(), 0); }
    size_t Find(size_t x)
    {
        while (parent[x] != x) {
            parent[x] = parent[parent[x]];
            x = parent[x];
        }
        return x;
    }
    void Unite(size_t a, size_t b)
    {
        a = Find(a);
        b = Find(b);
        if (a == b) return;
        if (sz[a] < sz[b]) std::swap(a, b);
        parent[b] = a;
        sz[a] += sz[b];
    }
};

struct V30Result {
    std::vector<size_t> order;          // local indices 0..N-1
    std::vector<size_t> pkg_id;         // per local tx
    std::vector<FeeFrac> pkg_score_vb;  // v30 min(anc, own) score at selection time (in vB)
    std::vector<FeeFrac> priority_vb;   // running min of pkg_score_vb across steps 0..step (in vB)
    std::vector<FeeFrac> pkg_feerate_vb;// package total fee / total vsize (in vB)
    std::vector<size_t> step_of;        // per local tx
    std::vector<bool> mono_step_ok;     // unused placeholder if needed
};

struct V31Result {
    std::vector<size_t> order;               // local indices 0..N-1
    std::vector<size_t> chunk_id;            // per local tx
    std::vector<FeePerWeight> chunk_feerate; // exact fee / adj_weight per local tx
};

struct BucketCounts {
    uint64_t v31_wins{0};
    uint64_t v30_wins{0};
};

struct AnalysisResult {
    std::string block_hash;
    uint32_t block_time{0};
    int64_t block_weight{0};
    std::string coinbase_scriptsig_hex;
    std::vector<std::string> coinbase_out_scripts_hex;
    std::vector<int64_t> coinbase_out_values;

    size_t n_txs_total{0}; // non-coinbase
    size_t n_txs_used{0};  // after dropping oversized clusters
    size_t n_singletons{0};
    size_t n_non_singleton_clusters{0};
    size_t n_branching_clusters{0};
    size_t n_oversized_clusters{0};
    size_t n_oversized_txs{0};
    size_t max_cluster_tx_count{0};
    int64_t max_cluster_adj_weight{0};
    size_t n_large_clusters_ge_16{0};
    size_t n_large_clusters_ge_32{0};
    size_t n_clusters_gt_25_txs{0};
    size_t n_txs_gt_25_anc_or_desc{0};
    size_t n_1p1c_sub_tenth_sat_vb{0};

    size_t n_diverging_clusters{0};
    size_t n_diverging_clusters_with_intervening_x{0};
    double max_diverging_gap_sat_vb{0.0};
    double sum_diverging_gap_sat_vb{0.0};

    bool strict_exact_v31{false};
    bool strict_exact_v30{false};
    bool trimmed_exact_v31{false};
    bool trimmed_exact_v30{false};
    size_t n_outliers_removed{0};
    size_t n_displaced{0}; // txs in clusters that contain an outlier, excluded from bucket votes
    size_t lis_v31_len{0};
    size_t lis_v30_len{0};

    uint64_t n_disagreeing_pairs_raw{0};
    uint64_t wrong_pairs_v31_raw{0};
    uint64_t wrong_pairs_v30_raw{0};

    uint64_t n_disagreeing_pairs_trimmed{0};
    uint64_t wrong_pairs_v31_trimmed{0};
    uint64_t wrong_pairs_v30_trimmed{0};

    double mono_v31_chunk_raw{1.0};
    double mono_v30_score_raw{1.0};
    double mono_v31_chunk_trimmed{1.0};
    double mono_v30_score_trimmed{1.0};

    BucketCounts b1_cluster_chunk_feerate;
    BucketCounts b2_intra_chunk_order;
    BucketCounts b3_wu_vs_vb;
    BucketCounts b4_equal_feerate_tiebreak;

    bool dump_txs{false};
    std::vector<TxData> dumped_txs;

    std::vector<Txid> v30_order; // L_v30 over non-oversized txs
    std::vector<Txid> v31_order; // L_v31 over non-oversized txs
};

// Compute LIS indices (positions in seq) in O(N log N).
std::vector<bool> ComputeLISMask(const std::vector<size_t>& seq)
{
    const size_t n = seq.size();
    std::vector<bool> in_lis(n, false);
    if (n == 0) return in_lis;

    std::vector<size_t> tail_pos; // index into seq
    std::vector<size_t> prev(n, std::numeric_limits<size_t>::max());
    tail_pos.reserve(n);

    for (size_t i = 0; i < n; ++i) {
        auto it = std::lower_bound(tail_pos.begin(), tail_pos.end(), seq[i],
            [&](size_t pos, size_t val) { return seq[pos] < val; });
        const size_t idx = static_cast<size_t>(it - tail_pos.begin());
        if (idx > 0) prev[i] = tail_pos[idx - 1];
        if (it == tail_pos.end()) {
            tail_pos.push_back(i);
        } else {
            *it = i;
        }
    }
    size_t cur = tail_pos.back();
    while (cur != std::numeric_limits<size_t>::max()) {
        in_lis[cur] = true;
        cur = prev[cur];
    }
    return in_lis;
}

std::vector<uint8_t> ReadFileBytes(const std::string& path)
{
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) throw std::runtime_error("Failed to open file: " + path);
    return std::vector<uint8_t>(std::istreambuf_iterator<char>(ifs), std::istreambuf_iterator<char>());
}

std::string ReadFileText(const std::string& path)
{
    std::ifstream ifs(path);
    if (!ifs) throw std::runtime_error("Failed to open file: " + path);
    return std::string(std::istreambuf_iterator<char>(ifs), std::istreambuf_iterator<char>());
}

std::vector<std::vector<CTxOut>> ParseSpentTxOuts(const std::vector<uint8_t>& bytes)
{
    SpanReader sr{bytes};
    const uint64_t tx_count = ReadCompactSize(sr);
    std::vector<std::vector<CTxOut>> result;
    result.reserve(tx_count);
    for (uint64_t i = 0; i < tx_count; ++i) {
        const uint64_t in_count = ReadCompactSize(sr);
        std::vector<CTxOut> prevouts;
        prevouts.reserve(in_count);
        for (uint64_t j = 0; j < in_count; ++j) {
            CTxOut out;
            out.Unserialize(sr);
            prevouts.push_back(std::move(out));
        }
        result.push_back(std::move(prevouts));
    }
    if (!sr.empty()) {
        throw std::runtime_error("Trailing bytes in spenttxouts binary");
    }
    return result;
}

// Compute faithful v30.0 BlockAssembler::addPackageTxs ordering on the given local DAG.
V30Result RunV30AncestorSet(const std::vector<TxData>& txs,
                            const std::vector<std::vector<size_t>>& local_parents,
                            const std::vector<std::vector<size_t>>& local_children,
                            const std::vector<int64_t>& full_anc_count)
{
    const size_t n = txs.size();
    V30Result res;
    res.order.reserve(n);
    res.pkg_id.assign(n, 0);
    res.pkg_score_vb.assign(n, {});
    res.priority_vb.assign(n, {});
    res.pkg_feerate_vb.assign(n, {});
    res.step_of.assign(n, 0);

    std::vector<CAmount> mod_anc_fee(n, 0);
    std::vector<int64_t> mod_anc_vsize(n, 0);
    std::vector<bool> mined(n, false);

    // Initialize ancestor totals by traversing each tx's local ancestors once.
    // For singletons (parents empty) this is O(1).
    std::vector<size_t> seen_epoch(n, 0);
    size_t cur_epoch = 0;
    std::vector<size_t> stack;
    for (size_t i = 0; i < n; ++i) {
        if (local_parents[i].empty()) {
            mod_anc_fee[i] = txs[i].fee;
            mod_anc_vsize[i] = txs[i].vsize;
            continue;
        }
        ++cur_epoch;
        CAmount f = 0;
        int64_t vs = 0;
        stack.clear();
        stack.push_back(i);
        seen_epoch[i] = cur_epoch;
        while (!stack.empty()) {
            size_t u = stack.back();
            stack.pop_back();
            f += txs[u].fee;
            vs += txs[u].vsize;
            for (size_t p : local_parents[u]) {
                if (seen_epoch[p] != cur_epoch) {
                    seen_epoch[p] = cur_epoch;
                    stack.push_back(p);
                }
            }
        }
        mod_anc_fee[i] = f;
        mod_anc_vsize[i] = vs;
    }

    auto score_of = [&](size_t i) -> FeeFrac {
        // Exact CompareTxMemPoolEntryByAncestorFee::GetModFeeAndSize semantics:
        // min(ancestor_feerate, own_feerate) using sum of rounded-up adjusted vsizes.
        FeeFrac anc{mod_anc_fee[i], static_cast<int32_t>(mod_anc_vsize[i])};
        FeeFrac own{txs[i].fee, static_cast<int32_t>(txs[i].vsize)};
        return (ByRatio{anc} < ByRatio{own}) ? anc : own;
    };

    struct Cmp {
        const std::vector<TxData>* txs;
        const std::vector<CAmount>* mod_anc_fee;
        const std::vector<int64_t>* mod_anc_vsize;
        bool operator()(size_t a, size_t b) const noexcept
        {
            if (a == b) return false;
            FeeFrac anc_a{(*mod_anc_fee)[a], static_cast<int32_t>((*mod_anc_vsize)[a])};
            FeeFrac own_a{(*txs)[a].fee, static_cast<int32_t>((*txs)[a].vsize)};
            FeeFrac sa = (ByRatio{anc_a} < ByRatio{own_a}) ? anc_a : own_a;

            FeeFrac anc_b{(*mod_anc_fee)[b], static_cast<int32_t>((*mod_anc_vsize)[b])};
            FeeFrac own_b{(*txs)[b].fee, static_cast<int32_t>((*txs)[b].vsize)};
            FeeFrac sb = (ByRatio{anc_b} < ByRatio{own_b}) ? anc_b : own_b;

            auto cmp = ByRatio{sa} <=> ByRatio{sb};
            if (cmp != 0) return cmp > 0;
            // v30.0 CompareTxMemPoolEntryByAncestorFee breaks ties purely by raw-byte Txid ascending.
            return (*txs)[a].txid < (*txs)[b].txid;
        }
    };

    std::set<size_t, Cmp> active(Cmp{&txs, &mod_anc_fee, &mod_anc_vsize});
    for (size_t i = 0; i < n; ++i) active.insert(i);

    size_t step = 0;
    FeeFrac running_min{};
    bool have_running_min = false;

    std::vector<size_t> pkg;
    std::vector<size_t> in_pkg_epoch(n, 0);
    size_t pkg_epoch = 0;
    std::vector<size_t> descs;

    while (!active.empty()) {
        size_t best = *active.begin();
        const FeeFrac best_score = score_of(best);
        const FeeFrac best_pkg_fr{mod_anc_fee[best], static_cast<int32_t>(mod_anc_vsize[best])};

        if (!have_running_min || ByRatio{best_score} < ByRatio{running_min}) {
            running_min = best_score;
            have_running_min = true;
        }

        // Gather unmined ancestors of best (including best).
        pkg.clear();
        ++pkg_epoch;
        stack.clear();
        stack.push_back(best);
        in_pkg_epoch[best] = pkg_epoch;
        while (!stack.empty()) {
            size_t u = stack.back();
            stack.pop_back();
            pkg.push_back(u);
            for (size_t p : local_parents[u]) {
                if (!mined[p] && in_pkg_epoch[p] != pkg_epoch) {
                    in_pkg_epoch[p] = pkg_epoch;
                    stack.push_back(p);
                }
            }
        }

        // SortForBlock: full in-block ancestor count ascending, then raw-byte Txid ascending.
        std::sort(pkg.begin(), pkg.end(), [&](size_t a, size_t b) {
            if (full_anc_count[a] != full_anc_count[b]) return full_anc_count[a] < full_anc_count[b];
            return txs[a].txid < txs[b].txid;
        });

        // Remove package entries from active and record results.
        for (size_t u : pkg) {
            active.erase(u);
            mined[u] = true;
            res.order.push_back(u);
            res.pkg_id[u] = step;
            res.pkg_score_vb[u] = best_score;
            res.priority_vb[u] = running_min;
            res.pkg_feerate_vb[u] = best_pkg_fr;
            res.step_of[u] = step;
        }

        // UpdatePackagesForAdded: for each added tx a, subtract (a.fee, a.vsize) once from each
        // unmined descendant d of a. Like CalculateDescendants, the walk goes through descendants
        // mined in this same package (they can only be in this package, by topology).
        for (size_t a : pkg) {
            if (local_children[a].empty()) continue;
            descs.clear();
            ++cur_epoch;
            stack.clear();
            for (size_t c : local_children[a]) {
                if (seen_epoch[c] != cur_epoch) {
                    seen_epoch[c] = cur_epoch;
                    stack.push_back(c);
                }
            }
            while (!stack.empty()) {
                size_t d = stack.back();
                stack.pop_back();
                if (!mined[d]) descs.push_back(d);
                for (size_t c : local_children[d]) {
                    if (seen_epoch[c] != cur_epoch) {
                        seen_epoch[c] = cur_epoch;
                        stack.push_back(c);
                    }
                }
            }
            for (size_t d : descs) {
                active.erase(d);
            }
            for (size_t d : descs) {
                mod_anc_fee[d] -= txs[a].fee;
                mod_anc_vsize[d] -= txs[a].vsize;
            }
            for (size_t d : descs) {
                active.insert(d);
            }
        }
        ++step;
    }
    return res;
}

V31Result RunV31GetChunks(const std::vector<TxData>& txs,
                          const std::vector<node::MiniMinerMempoolEntry>& entries,
                          const kernel::MemPoolLimits& limits,
                          const std::unordered_map<Txid, size_t, SaltedTxidHasher>& txid_to_local)
{
    auto chunks_opt = node::GetChunks(entries, limits);
    if (!chunks_opt) {
        throw std::runtime_error("node::GetChunks returned nullopt unexpectedly after dropping oversized clusters");
    }
    const size_t n = txs.size();
    V31Result res;
    res.order.reserve(n);
    res.chunk_id.assign(n, 0);
    res.chunk_feerate.assign(n, {});

    for (size_t cid = 0; cid < chunks_opt->size(); ++cid) {
        const auto& chunk = (*chunks_opt)[cid];
        for (const Txid& txid : chunk.txids) {
            size_t local = txid_to_local.at(txid);
            res.order.push_back(local);
            res.chunk_id[local] = cid;
            res.chunk_feerate[local] = chunk.feerate;
        }
    }
    if (res.order.size() != n) {
        throw std::runtime_error("L_v31 output size mismatch");
    }
    return res;
}

// Extract all pairs (a, b) where a precedes b in order_x and b precedes a in order_y.
// Complexity: O(N log N + K), where K is the number of disagreeing pairs.
void FindDisagreeingPairs(const std::vector<size_t>& seq_of_y_ranks,
                          const std::vector<size_t>& tx_at_x_pos,
                          const std::function<void(size_t /*a_earlier_in_x*/, size_t /*b_earlier_in_y*/)>& cb)
{
    const size_t n = seq_of_y_ranks.size();
    struct Elem {
        size_t y_rank;
        size_t tx;
    };
    std::vector<Elem> arr(n), tmp(n);
    for (size_t i = 0; i < n; ++i) arr[i] = {seq_of_y_ranks[i], tx_at_x_pos[i]};

    auto merge_sort = [&](auto&& self, size_t lo, size_t hi) -> void {
        if (hi - lo <= 1) return;
        size_t mid = lo + (hi - lo) / 2;
        self(self, lo, mid);
        self(self, mid, hi);
        size_t i = lo, j = mid, k = lo;
        while (i < mid && j < hi) {
            if (arr[i].y_rank <= arr[j].y_rank) {
                tmp[k++] = arr[i++];
            } else {
                // Every element in arr[i..mid-1] has larger y_rank than arr[j],
                // yet appeared earlier in X.
                for (size_t p = i; p < mid; ++p) {
                    cb(arr[p].tx, arr[j].tx);
                }
                tmp[k++] = arr[j++];
            }
        }
        while (i < mid) tmp[k++] = arr[i++];
        while (j < hi) tmp[k++] = arr[j++];
        for (size_t p = lo; p < hi; ++p) arr[p] = tmp[p];
    };
    merge_sort(merge_sort, 0, n);
}

uint64_t CountInversions(std::vector<size_t> seq)
{
    const size_t n = seq.size();
    if (n <= 1) return 0;
    std::vector<size_t> tmp(n);
    uint64_t inv = 0;
    auto merge_sort = [&](auto&& self, size_t lo, size_t hi) -> void {
        if (hi - lo <= 1) return;
        size_t mid = lo + (hi - lo) / 2;
        self(self, lo, mid);
        self(self, mid, hi);
        size_t i = lo, j = mid, k = lo;
        while (i < mid && j < hi) {
            if (seq[i] <= seq[j]) {
                tmp[k++] = seq[i++];
            } else {
                inv += (mid - i);
                tmp[k++] = seq[j++];
            }
        }
        while (i < mid) tmp[k++] = seq[i++];
        while (j < hi) tmp[k++] = seq[j++];
        for (size_t p = lo; p < hi; ++p) seq[p] = tmp[p];
    };
    merge_sort(merge_sort, 0, n);
    return inv;
}

double ComputeMonotonicity(const std::vector<size_t>& mined_local_order,
                           const std::vector<FeeFrac>& score_of_local)
{
    if (mined_local_order.size() <= 1) return 1.0;
    size_t ok = 0;
    const size_t total = mined_local_order.size() - 1;
    for (size_t i = 0; i < total; ++i) {
        if (ByRatio{score_of_local[mined_local_order[i]]} >= ByRatio{score_of_local[mined_local_order[i + 1]]}) {
            ++ok;
        }
    }
    return static_cast<double>(ok) / static_cast<double>(total);
}

AnalysisResult AnalyzeTransactions(std::vector<TxData> all_txs, bool dump_txs = false)
{
    AnalysisResult out;
    out.dump_txs = dump_txs;
    out.n_txs_total = all_txs.size();
    if (dump_txs) out.dumped_txs = all_txs;

    const size_t M = all_txs.size();
    if (M == 0) {
        out.strict_exact_v31 = true;
        out.strict_exact_v30 = true;
        out.trimmed_exact_v31 = true;
        out.trimmed_exact_v30 = true;
        return out;
    }

    std::unordered_map<Txid, size_t, SaltedTxidHasher> txid_to_idx;
    txid_to_idx.reserve(M * 2);
    for (size_t i = 0; i < M; ++i) {
        auto [_, inserted] = txid_to_idx.emplace(all_txs[i].txid, i);
        if (!inserted) throw std::runtime_error("Duplicate txid in block");
    }

    // Build intra-block DAG and connected components.
    DSU dsu(M);
    for (size_t i = 0; i < M; ++i) {
        std::unordered_set<size_t> seen_parents;
        for (const auto& inp : all_txs[i].tx->vin) {
            auto it = txid_to_idx.find(inp.prevout.hash);
            if (it != txid_to_idx.end()) {
                size_t p = it->second;
                if (seen_parents.insert(p).second) {
                    all_txs[i].parents.push_back(p);
                    all_txs[p].children.push_back(i);
                    dsu.Unite(p, i);
                }
            }
        }
    }

    std::unordered_map<size_t, std::vector<size_t>> comps;
    for (size_t i = 0; i < M; ++i) {
        size_t r = dsu.Find(i);
        all_txs[i].comp_id = r;
        comps[r].push_back(i);
    }

    kernel::MemPoolLimits limits{};
    const int64_t max_cluster_weight = limits.cluster_size_vbytes * WITNESS_SCALE_FACTOR;

    // Inspect components: compute full in-block anc/desc counts, policy metadata, and oversized flags.
    std::vector<size_t> seen_epoch(M, 0);
    size_t cur_epoch = 0;
    std::vector<size_t> stack;

    for (const auto& [root, members] : comps) {
        int64_t sum_adj_weight = 0;
        bool has_branching = false;
        for (size_t u : members) {
            sum_adj_weight += all_txs[u].adj_weight;
            if (all_txs[u].children.size() >= 2) has_branching = true;
        }
        out.max_cluster_tx_count = std::max(out.max_cluster_tx_count, members.size());
        out.max_cluster_adj_weight = std::max(out.max_cluster_adj_weight, sum_adj_weight);

        if (members.size() == 1) {
            ++out.n_singletons;
        } else {
            ++out.n_non_singleton_clusters;
            if (has_branching && members.size() >= 3) ++out.n_branching_clusters;
            if (members.size() >= 16) ++out.n_large_clusters_ge_16;
            if (members.size() >= 32) ++out.n_large_clusters_ge_32;
            if (members.size() > 25) ++out.n_clusters_gt_25_txs;
            if (members.size() == 2) {
                // Weak metadata only: non-TRUC 1p1c with parent < 0.1 sat/vB.
                size_t a = members[0], b = members[1];
                size_t parent_idx = all_txs[a].children.empty() ? b : a;
                const auto& ptx = all_txs[parent_idx];
                if (ptx.tx->version != 3 && ptx.fee * 10 < ptx.vsize) {
                    ++out.n_1p1c_sub_tenth_sat_vb;
                }
            }
            // Compute full in-block ancestor & descendant counts (including self).
            for (size_t u : members) {
                ++cur_epoch;
                stack.clear();
                stack.push_back(u);
                seen_epoch[u] = cur_epoch;
                int64_t ac = 0;
                while (!stack.empty()) {
                    size_t v = stack.back();
                    stack.pop_back();
                    ++ac;
                    for (size_t p : all_txs[v].parents) {
                        if (seen_epoch[p] != cur_epoch) {
                            seen_epoch[p] = cur_epoch;
                            stack.push_back(p);
                        }
                    }
                }
                all_txs[u].full_anc_count = ac;

                ++cur_epoch;
                stack.clear();
                stack.push_back(u);
                seen_epoch[u] = cur_epoch;
                int64_t dc = 0;
                while (!stack.empty()) {
                    size_t v = stack.back();
                    stack.pop_back();
                    ++dc;
                    for (size_t c : all_txs[v].children) {
                        if (seen_epoch[c] != cur_epoch) {
                            seen_epoch[c] = cur_epoch;
                            stack.push_back(c);
                        }
                    }
                }
                all_txs[u].full_desc_count = dc;
                if (ac > 25 || dc > 25) ++out.n_txs_gt_25_anc_or_desc;
            }
        }

        if (members.size() > MAX_CLUSTER_COUNT_LIMIT || members.size() > limits.cluster_count || sum_adj_weight > max_cluster_weight) {
            ++out.n_oversized_clusters;
            out.n_oversized_txs += members.size();
            for (size_t u : members) all_txs[u].oversized = true;
        }
    }

    // Build compact list of non-oversized transactions (preserving mined order 0..N-1).
    std::vector<TxData> kept;
    kept.reserve(M - out.n_oversized_txs);
    std::vector<size_t> orig_to_local(M, std::numeric_limits<size_t>::max());
    std::unordered_map<Txid, size_t, SaltedTxidHasher> local_txid_to_idx;
    local_txid_to_idx.reserve(M * 2);

    for (size_t i = 0; i < M; ++i) {
        if (all_txs[i].oversized) continue;
        size_t local = kept.size();
        orig_to_local[i] = local;
        local_txid_to_idx.emplace(all_txs[i].txid, local);
        kept.push_back(all_txs[i]);
    }
    const size_t N = kept.size();
    out.n_txs_used = N;
    if (N == 0) {
        out.strict_exact_v31 = true;
        out.strict_exact_v30 = true;
        out.trimmed_exact_v31 = true;
        out.trimmed_exact_v30 = true;
        return out;
    }

    std::vector<std::vector<size_t>> local_parents(N), local_children(N);
    std::vector<int64_t> full_anc_count(N, 1);
    std::vector<node::MiniMinerMempoolEntry> v31_entries;
    v31_entries.reserve(N);

    for (size_t local = 0; local < N; ++local) {
        full_anc_count[local] = kept[local].full_anc_count;
        for (size_t p_orig : kept[local].parents) {
            local_parents[local].push_back(orig_to_local[p_orig]);
        }
        for (size_t c_orig : kept[local].children) {
            local_children[local].push_back(orig_to_local[c_orig]);
        }
        v31_entries.push_back(node::MiniMinerMempoolEntry{
            .tx = kept[local].tx,
            .feerate = FeePerWeight{kept[local].fee, static_cast<int32_t>(kept[local].adj_weight)},
        });
    }

    // Run L_v31 (single node::GetChunks call on all non-oversized txs, singletons included).
    const V31Result v31 = RunV31GetChunks(kept, v31_entries, limits, local_txid_to_idx);
    // Run L_v30 (faithful v30.0 BlockAssembler::addPackageTxs semantics).
    const V30Result v30 = RunV30AncestorSet(kept, local_parents, local_children, full_anc_count);
    for (size_t local : v30.order) out.v30_order.push_back(kept[local].txid);
    for (size_t local : v31.order) out.v31_order.push_back(kept[local].txid);

    // Compute v31_chunk_vb for branching clusters (size >= 3) so bucket 1 strictly tests
    // cluster chunking vs ancestor-set under the same size unit (vB), avoiding WU-vs-vB leakage.
    std::vector<FeeFrac> v31_chunk_vb = v30.priority_vb; // identical for singletons, 1p1c, chains, multi-parent-1c
    std::unordered_map<size_t, std::vector<size_t>> kept_comps;
    for (size_t local = 0; local < N; ++local) {
        kept_comps[kept[local].comp_id].push_back(local);
    }

    std::vector<bool> tx_in_diverging_cluster(N, false);
    for (const auto& [cid, members] : kept_comps) {
        if (members.size() < 3) continue;
        bool has_branch = false;
        for (size_t u : members) {
            if (local_children[u].size() >= 2) {
                has_branch = true;
                break;
            }
        }
        if (!has_branch) continue;

        std::vector<node::MiniMinerMempoolEntry> vb_entries;
        vb_entries.reserve(members.size());
        for (size_t u : members) {
            vb_entries.push_back(node::MiniMinerMempoolEntry{
                .tx = kept[u].tx,
                .feerate = FeePerWeight{kept[u].fee, static_cast<int32_t>(kept[u].vsize)},
            });
        }
        auto vb_chunks = node::GetChunks(vb_entries, limits);
        if (!vb_chunks) continue;
        double cluster_max_gap = 0.0;
        bool diverges = false;
        for (const auto& ch : *vb_chunks) {
            for (const Txid& txid : ch.txids) {
                size_t u = local_txid_to_idx.at(txid);
                const FeeFrac ch_ff{ch.feerate.fee, ch.feerate.size};
                v31_chunk_vb[u] = ch_ff;
                if (ByRatio{ch_ff} > ByRatio{v30.priority_vb[u]}) {
                    diverges = true;
                    double r_c = static_cast<double>(ch_ff.fee) / static_cast<double>(ch_ff.size);
                    double r_a = static_cast<double>(v30.priority_vb[u].fee) / static_cast<double>(v30.priority_vb[u].size);
                    cluster_max_gap = std::max(cluster_max_gap, r_c - r_a);
                }
            }
        }
        if (diverges) {
            ++out.n_diverging_clusters;
            out.sum_diverging_gap_sat_vb += cluster_max_gap;
            out.max_diverging_gap_sat_vb = std::max(out.max_diverging_gap_sat_vb, cluster_max_gap);
            for (size_t u : members) tx_in_diverging_cluster[u] = true;
        }
    }

    // Ranks: local index 0..N-1 is already the mined order.
    std::vector<size_t> rank_v31(N, 0), rank_v30(N, 0);
    for (size_t pos = 0; pos < N; ++pos) {
        rank_v31[v31.order[pos]] = pos;
        rank_v30[v30.order[pos]] = pos;
    }

    out.strict_exact_v31 = true;
    out.strict_exact_v30 = true;
    for (size_t pos = 0; pos < N; ++pos) {
        if (v31.order[pos] != pos) out.strict_exact_v31 = false;
        if (v30.order[pos] != pos) out.strict_exact_v30 = false;
    }

    // Minimum outlier removal: keep complement of non-(LIS_v31 U LIS_v30).
    // Any single accelerated tx dropped from BOTH LISs is removed without dropping
    // normal txs that merely differ between v30 and v31.
    const auto lis_v31 = ComputeLISMask(rank_v31);
    const auto lis_v30 = ComputeLISMask(rank_v30);
    std::vector<bool> kept_trimmed(N, false);
    std::vector<size_t> trimmed_mined;
    trimmed_mined.reserve(N);
    for (size_t i = 0; i < N; ++i) {
        if (lis_v31[i]) ++out.lis_v31_len;
        if (lis_v30[i]) ++out.lis_v30_len;
        if (lis_v31[i] || lis_v30[i]) {
            kept_trimmed[i] = true;
            trimmed_mined.push_back(i);
        } else {
            ++out.n_outliers_removed;
        }
    }

    if (g_diag) {
        for (size_t i = 0; i < N; ++i) {
            if (lis_v30[i] && lis_v31[i]) continue;
            const auto& t = kept[i];
            std::cerr << "diag pos=" << i << " rank30=" << rank_v30[i] << " rank31=" << rank_v31[i]
                      << " in_lis30=" << lis_v30[i] << " in_lis31=" << lis_v31[i]
                      << " fee=" << t.fee << " vsize=" << t.vsize << " sat_vb=" << (double)t.fee / t.vsize
                      << " v30score=" << (double)v30.priority_vb[i].fee / v30.priority_vb[i].size
                      << " v31chunk=" << 4.0 * v31.chunk_feerate[i].fee / v31.chunk_feerate[i].size
                      << " parents=" << local_parents[i].size() << " children=" << local_children[i].size()
                      << " txid=" << t.txid.GetHex() << "\n";
        }
    }

    // Check trimmed exact match.
    out.trimmed_exact_v31 = true;
    out.trimmed_exact_v30 = true;
    for (size_t k = 1; k < trimmed_mined.size(); ++k) {
        if (rank_v31[trimmed_mined[k - 1]] > rank_v31[trimmed_mined[k]]) out.trimmed_exact_v31 = false;
        if (rank_v30[trimmed_mined[k - 1]] > rank_v30[trimmed_mined[k]]) out.trimmed_exact_v30 = false;
    }

    // Monotonicity on chunk feerate (v31) and ancestor priority score (v30), NOT raw tx feerate.
    std::vector<size_t> raw_mined(N);
    std::iota(raw_mined.begin(), raw_mined.end(), 0);
    std::vector<FeeFrac> v31_scores_ff(N);
    for (size_t i = 0; i < N; ++i) v31_scores_ff[i] = FeeFrac{v31.chunk_feerate[i].fee, v31.chunk_feerate[i].size};
    out.mono_v31_chunk_raw = ComputeMonotonicity(raw_mined, v31_scores_ff);
    out.mono_v30_score_raw = ComputeMonotonicity(raw_mined, v30.priority_vb);
    out.mono_v31_chunk_trimmed = ComputeMonotonicity(trimmed_mined, v31_scores_ff);
    out.mono_v30_score_trimmed = ComputeMonotonicity(trimmed_mined, v30.priority_vb);

    // A tx in neither LIS (e.g. accelerated) means the miner saw different fees for its cluster than
    // both models do, so neither model's scores for the rest of that cluster can be trusted: the
    // whole cluster casts no bucket votes.
    std::unordered_set<size_t> outlier_clusters;
    for (size_t i = 0; i < N; ++i) {
        if (!kept_trimmed[i]) outlier_clusters.insert(kept[i].comp_id);
    }
    std::vector<bool> no_vote(N, false);
    for (size_t i = 0; i < N; ++i) {
        no_vote[i] = outlier_clusters.contains(kept[i].comp_id);
        if (no_vote[i]) ++out.n_displaced;
    }

    // Find ALL disagreeing pairs (a earlier in v30, b earlier in v31).
    std::vector<size_t> v31_ranks_in_v30_order(N);
    for (size_t pos30 = 0; pos30 < N; ++pos30) {
        v31_ranks_in_v30_order[pos30] = rank_v31[v30.order[pos30]];
    }

    std::unordered_set<size_t> diverging_clusters_with_x;
    FindDisagreeingPairs(v31_ranks_in_v30_order, v30.order, [&](size_t a, size_t b) {
        // a precedes b in v30; b precedes a in v31.
        // Local index IS mined order position!
        const bool mined_picks_v31 = (b < a);
        ++out.n_disagreeing_pairs_raw;
        if (mined_picks_v31) {
            ++out.wrong_pairs_v30_raw;
        } else {
            ++out.wrong_pairs_v31_raw;
        }

        // Check bucket 1 even before trimming for the census of intervening X.
        const bool same_v31_chunk = (v31.chunk_id[a] == v31.chunk_id[b]);
        const bool same_v30_pkg = (v30.pkg_id[a] == v30.pkg_id[b]);
        const bool is_b1 = (!same_v31_chunk && !same_v30_pkg) &&
                           (tx_in_diverging_cluster[a] || tx_in_diverging_cluster[b]) &&
                           (ByRatio{v30.priority_vb[a]} > ByRatio{v30.priority_vb[b]}) &&
                           (ByRatio{v31_chunk_vb[b]} > ByRatio{v31_chunk_vb[a]});
        if (is_b1) {
            if (tx_in_diverging_cluster[a]) diverging_clusters_with_x.insert(kept[a].comp_id);
            if (tx_in_diverging_cluster[b]) diverging_clusters_with_x.insert(kept[b].comp_id);
        }

        if (!kept_trimmed[a] || !kept_trimmed[b]) return;

        ++out.n_disagreeing_pairs_trimmed;
        if (mined_picks_v31) {
            ++out.wrong_pairs_v30_trimmed;
        } else {
            ++out.wrong_pairs_v31_trimmed;
        }

        if (no_vote[a] || no_vote[b]) return;

        // Mutually exclusive priority buckets: 1 > 2 > 3 > 4.
        BucketCounts* bucket = nullptr;
        if (is_b1) {
            bucket = &out.b1_cluster_chunk_feerate;
        } else if (same_v31_chunk || same_v30_pkg) {
            bucket = &out.b2_intra_chunk_order;
        } else {
            const bool exact_tie_wu = (ByRatio{v31.chunk_feerate[a]} == ByRatio{v31.chunk_feerate[b]});
            const bool exact_tie_vb = (ByRatio{v30.priority_vb[a]} == ByRatio{v30.priority_vb[b]});
            if (!(exact_tie_wu && exact_tie_vb)) {
                bucket = &out.b3_wu_vs_vb;
            } else {
                bucket = &out.b4_equal_feerate_tiebreak;
            }
        }
        if (mined_picks_v31) {
            ++bucket->v31_wins;
        } else {
            ++bucket->v30_wins;
        }
    });
    out.n_diverging_clusters_with_intervening_x = diverging_clusters_with_x.size();
    return out;
}

AnalysisResult AnalyzeBlockFiles(const std::string& block_path, const std::string& spent_path, bool dump_txs)
{
    const auto block_bytes = ReadFileBytes(block_path);
    const auto spent_bytes = ReadFileBytes(spent_path);

    CBlock block;
    SpanReader br{block_bytes};
    br >> TX_WITH_WITNESS(block);
    if (!br.empty()) throw std::runtime_error("Trailing bytes in block binary: " + block_path);
    if (block.vtx.empty()) throw std::runtime_error("Empty block: " + block_path);

    const auto spent = ParseSpentTxOuts(spent_bytes);
    if (spent.size() != block.vtx.size()) {
        throw std::runtime_error("spenttxouts tx count mismatch in " + block_path);
    }

    EmptyCoinsView base_view;
    CCoinsViewCache view{&base_view};

    std::vector<TxData> txs;
    txs.reserve(block.vtx.size() - 1);

    for (size_t i = 1; i < block.vtx.size(); ++i) {
        const auto& tx = block.vtx[i];
        if (spent[i].size() != tx->vin.size()) {
            throw std::runtime_error("spenttxouts vin count mismatch at tx " + std::to_string(i));
        }
        CAmount in_sum = 0;
        for (size_t j = 0; j < tx->vin.size(); ++j) {
            in_sum += spent[i][j].nValue;
            view.AddCoin(tx->vin[j].prevout, Coin(spent[i][j], /*nHeightIn=*/1, /*fCoinBaseIn=*/false), /*possible_overwrite=*/true);
        }
        CAmount out_sum = 0;
        for (const auto& txout : tx->vout) out_sum += txout.nValue;

        const int64_t weight = GetTransactionWeight(*tx);
        const int64_t sigops = GetTransactionSigOpCost(*tx, view, STANDARD_SCRIPT_VERIFY_FLAGS);
        const int64_t adj_weight = GetSigOpsAdjustedWeight(weight, sigops, DEFAULT_BYTES_PER_SIGOP);
        const int64_t vsize = GetVirtualTransactionSize(weight, sigops, DEFAULT_BYTES_PER_SIGOP);

        TxData td;
        td.mined_idx = i - 1;
        td.tx = tx;
        td.txid = tx->GetHash();
        td.fee = in_sum - out_sum;
        td.weight = weight;
        td.sigops_cost = sigops;
        td.adj_weight = adj_weight;
        td.vsize = vsize;
        txs.push_back(std::move(td));
    }

    AnalysisResult res = AnalyzeTransactions(std::move(txs), dump_txs);
    res.block_hash = block.GetHash().GetHex();
    res.block_time = block.nTime;
    res.block_weight = GetBlockWeight(block);
    const auto& cb = *block.vtx[0];
    if (!cb.vin.empty()) res.coinbase_scriptsig_hex = HexStr(cb.vin[0].scriptSig);
    for (const auto& o : cb.vout) {
        res.coinbase_out_scripts_hex.push_back(HexStr(o.scriptPubKey));
        res.coinbase_out_values.push_back(o.nValue);
    }
    return res;
}

UniValue BucketToJson(const BucketCounts& b)
{
    UniValue o(UniValue::VOBJ);
    o.pushKV("v31", static_cast<uint64_t>(b.v31_wins));
    o.pushKV("v30", static_cast<uint64_t>(b.v30_wins));
    return o;
}

UniValue ResultToJson(const AnalysisResult& r)
{
    UniValue o(UniValue::VOBJ);
    o.pushKV("block_hash", r.block_hash);
    o.pushKV("block_time", static_cast<uint64_t>(r.block_time));
    o.pushKV("block_weight", r.block_weight);
    o.pushKV("coinbase_scriptsig_hex", r.coinbase_scriptsig_hex);
    UniValue cb_outs(UniValue::VARR);
    for (size_t i = 0; i < r.coinbase_out_scripts_hex.size(); ++i) {
        UniValue co(UniValue::VOBJ);
        co.pushKV("script_hex", r.coinbase_out_scripts_hex[i]);
        co.pushKV("value", r.coinbase_out_values[i]);
        cb_outs.push_back(std::move(co));
    }
    o.pushKV("coinbase_outputs", std::move(cb_outs));

    o.pushKV("n_txs_total", static_cast<uint64_t>(r.n_txs_total));
    o.pushKV("n_txs_used", static_cast<uint64_t>(r.n_txs_used));
    o.pushKV("n_singletons", static_cast<uint64_t>(r.n_singletons));
    o.pushKV("n_non_singleton_clusters", static_cast<uint64_t>(r.n_non_singleton_clusters));
    o.pushKV("n_branching_clusters", static_cast<uint64_t>(r.n_branching_clusters));
    o.pushKV("n_oversized_clusters", static_cast<uint64_t>(r.n_oversized_clusters));
    o.pushKV("n_oversized_txs", static_cast<uint64_t>(r.n_oversized_txs));
    o.pushKV("max_cluster_tx_count", static_cast<uint64_t>(r.max_cluster_tx_count));
    o.pushKV("max_cluster_adj_weight", r.max_cluster_adj_weight);
    o.pushKV("n_large_clusters_ge_16", static_cast<uint64_t>(r.n_large_clusters_ge_16));
    o.pushKV("n_large_clusters_ge_32", static_cast<uint64_t>(r.n_large_clusters_ge_32));
    o.pushKV("n_clusters_gt_25_txs", static_cast<uint64_t>(r.n_clusters_gt_25_txs));
    o.pushKV("n_txs_gt_25_anc_or_desc", static_cast<uint64_t>(r.n_txs_gt_25_anc_or_desc));
    o.pushKV("n_1p1c_sub_tenth_sat_vb", static_cast<uint64_t>(r.n_1p1c_sub_tenth_sat_vb));

    o.pushKV("n_diverging_clusters", static_cast<uint64_t>(r.n_diverging_clusters));
    o.pushKV("n_diverging_clusters_with_intervening_x", static_cast<uint64_t>(r.n_diverging_clusters_with_intervening_x));
    o.pushKV("max_diverging_gap_sat_vb", r.max_diverging_gap_sat_vb);
    o.pushKV("sum_diverging_gap_sat_vb", r.sum_diverging_gap_sat_vb);

    o.pushKV("strict_exact_v31", r.strict_exact_v31);
    o.pushKV("strict_exact_v30", r.strict_exact_v30);
    o.pushKV("trimmed_exact_v31", r.trimmed_exact_v31);
    o.pushKV("trimmed_exact_v30", r.trimmed_exact_v30);
    o.pushKV("n_outliers_removed", static_cast<uint64_t>(r.n_outliers_removed));
    o.pushKV("n_displaced", static_cast<uint64_t>(r.n_displaced));
    o.pushKV("lis_v31_len", static_cast<uint64_t>(r.lis_v31_len));
    o.pushKV("lis_v30_len", static_cast<uint64_t>(r.lis_v30_len));

    o.pushKV("n_disagreeing_pairs_raw", r.n_disagreeing_pairs_raw);
    o.pushKV("wrong_pairs_v31_raw", r.wrong_pairs_v31_raw);
    o.pushKV("wrong_pairs_v30_raw", r.wrong_pairs_v30_raw);

    o.pushKV("n_disagreeing_pairs_trimmed", r.n_disagreeing_pairs_trimmed);
    o.pushKV("wrong_pairs_v31_trimmed", r.wrong_pairs_v31_trimmed);
    o.pushKV("wrong_pairs_v30_trimmed", r.wrong_pairs_v30_trimmed);

    o.pushKV("mono_v31_chunk_raw", r.mono_v31_chunk_raw);
    o.pushKV("mono_v30_score_raw", r.mono_v30_score_raw);
    o.pushKV("mono_v31_chunk_trimmed", r.mono_v31_chunk_trimmed);
    o.pushKV("mono_v30_score_trimmed", r.mono_v30_score_trimmed);

    o.pushKV("b1_cluster_chunk_feerate", BucketToJson(r.b1_cluster_chunk_feerate));
    o.pushKV("b2_intra_chunk_order", BucketToJson(r.b2_intra_chunk_order));
    o.pushKV("b3_wu_vs_vb", BucketToJson(r.b3_wu_vs_vb));
    o.pushKV("b4_equal_feerate_tiebreak", BucketToJson(r.b4_equal_feerate_tiebreak));

    if (r.dump_txs) {
        UniValue arr(UniValue::VARR);
        for (const auto& t : r.dumped_txs) {
            UniValue to(UniValue::VOBJ);
            to.pushKV("txid", t.txid.GetHex());
            to.pushKV("fee", t.fee);
            to.pushKV("weight", t.weight);
            to.pushKV("sigops", t.sigops_cost);
            to.pushKV("adj_weight", t.adj_weight);
            to.pushKV("vsize", t.vsize);
            arr.push_back(std::move(to));
        }
        o.pushKV("txs", std::move(arr));
    }
    return o;
}

TxData TxDataFromJson(const UniValue& jt, size_t index)
{
    CMutableTransaction mtx;
    if (!DecodeHexTx(mtx, jt["data"].get_str())) {
        throw std::runtime_error("Failed to decode tx hex at index " + std::to_string(index));
    }
    TxData td;
    td.mined_idx = index;
    td.tx = MakeTransactionRef(std::move(mtx));
    td.txid = td.tx->GetHash();
    td.fee = jt["fee"].getInt<int64_t>();
    td.sigops_cost = jt["sigops"].getInt<int64_t>();
    td.weight = GetTransactionWeight(*td.tx);
    td.adj_weight = GetSigOpsAdjustedWeight(td.weight, td.sigops_cost, DEFAULT_BYTES_PER_SIGOP);
    td.vsize = GetVirtualTransactionSize(td.weight, td.sigops_cost, DEFAULT_BYTES_PER_SIGOP);
    return td;
}

// Print L_v30 and L_v31 for each case in a cases file (same format as harness/v30_order).
void OrderJson(const std::string& path)
{
    UniValue root;
    if (!root.read(ReadFileText(path))) throw std::runtime_error("Failed to parse cases JSON: " + path);
    for (const UniValue& c : root["cases"].getValues()) {
        std::vector<TxData> txs;
        const auto& jtxs = c["transactions"].getValues();
        for (size_t i = 0; i < jtxs.size(); ++i) txs.push_back(TxDataFromJson(jtxs[i], i));
        const AnalysisResult r = AnalyzeTransactions(std::move(txs));
        UniValue v30(UniValue::VARR), v31(UniValue::VARR);
        for (const Txid& t : r.v30_order) v30.push_back(t.GetHex());
        for (const Txid& t : r.v31_order) v31.push_back(t.GetHex());
        UniValue o(UniValue::VOBJ);
        o.pushKV("name", c["name"].get_str());
        o.pushKV("v30", std::move(v30));
        o.pushKV("v31", std::move(v31));
        o.pushKV("n_dropped", static_cast<uint64_t>(r.n_oversized_txs));
        std::cout << o.write() << "\n";
    }
}

UniValue ValidateGbtJson(const std::string& gbt_path)
{
    UniValue gbt;
    if (!gbt.read(ReadFileText(gbt_path))) {
        throw std::runtime_error("Failed to parse GBT JSON: " + gbt_path);
    }
    const UniValue& gbt_txs = gbt["transactions"];
    if (!gbt_txs.isArray()) throw std::runtime_error("GBT JSON missing transactions array");

    std::vector<TxData> txs;
    txs.reserve(gbt_txs.size());
    std::vector<node::MiniMinerMempoolEntry> entries;
    entries.reserve(gbt_txs.size());
    std::unordered_map<Txid, size_t, SaltedTxidHasher> txid_to_local;

    for (size_t i = 0; i < gbt_txs.size(); ++i) {
        const UniValue& jt = gbt_txs[i];
        CMutableTransaction mtx;
        if (!DecodeHexTx(mtx, jt["data"].get_str())) {
            throw std::runtime_error("Failed to decode tx hex at index " + std::to_string(i));
        }
        auto tx = MakeTransactionRef(std::move(mtx));
        const CAmount fee = jt["fee"].getInt<int64_t>();
        const int64_t sigops = jt["sigops"].getInt<int64_t>();
        const int64_t weight = jt.exists("weight") ? jt["weight"].getInt<int64_t>() : GetTransactionWeight(*tx);
        const int64_t adj_weight = GetSigOpsAdjustedWeight(weight, sigops, DEFAULT_BYTES_PER_SIGOP);

        TxData td;
        td.mined_idx = i;
        td.tx = tx;
        td.txid = tx->GetHash();
        td.fee = fee;
        td.weight = weight;
        td.sigops_cost = sigops;
        td.adj_weight = adj_weight;
        td.vsize = GetVirtualTransactionSize(weight, sigops, DEFAULT_BYTES_PER_SIGOP);
        txid_to_local.emplace(td.txid, i);
        entries.push_back(node::MiniMinerMempoolEntry{.tx = tx, .feerate = FeePerWeight{fee, static_cast<int32_t>(adj_weight)}});
        txs.push_back(std::move(td));
    }

    kernel::MemPoolLimits limits{};
    const auto v31 = RunV31GetChunks(txs, entries, limits, txid_to_local);
    bool exact = (v31.order.size() == txs.size());
    std::optional<size_t> first_mismatch;
    for (size_t pos = 0; pos < txs.size(); ++pos) {
        if (v31.order[pos] != pos) {
            exact = false;
            if (!first_mismatch) first_mismatch = pos;
        }
    }
    std::vector<size_t> ranks(txs.size());
    for (size_t pos = 0; pos < txs.size(); ++pos) ranks[v31.order[pos]] = pos;
    const uint64_t wrong_pairs = CountInversions(ranks);

    UniValue out(UniValue::VOBJ);
    out.pushKV("n_txs", static_cast<uint64_t>(txs.size()));
    out.pushKV("exact_match_v31", exact);
    out.pushKV("wrong_pairs_v31", wrong_pairs);
    if (first_mismatch) out.pushKV("first_mismatch_pos", static_cast<uint64_t>(*first_mismatch));
    return out;
}

TxData MakeSyntheticTx(uint8_t tag,
                       const std::vector<COutPoint>& inputs,
                       size_t num_outputs,
                       CAmount fee,
                       int64_t adj_weight)
{
    CMutableTransaction mtx;
    mtx.version = 2;
    for (const auto& inp : inputs) mtx.vin.emplace_back(inp);
    if (mtx.vin.empty()) {
        uint256 dummy;
        std::fill(dummy.begin(), dummy.end(), tag);
        mtx.vin.emplace_back(COutPoint{Txid::FromUint256(dummy), 0});
    }
    for (size_t i = 0; i < num_outputs; ++i) mtx.vout.emplace_back(1000, CScript());
    auto tx = MakeTransactionRef(std::move(mtx));
    TxData td;
    td.tx = tx;
    td.txid = tx->GetHash();
    td.fee = fee;
    td.weight = adj_weight;
    td.sigops_cost = 0;
    td.adj_weight = adj_weight;
    td.vsize = (adj_weight + WITNESS_SCALE_FACTOR - 1) / WITNESS_SCALE_FACTOR;
    return td;
}

void Expect(bool cond, const std::string& msg)
{
    if (!cond) throw std::runtime_error("SELF-TEST FAILED: " + msg);
}

void RunSelfTest()
{
    // 1. Bucket 1: multi-child CPFP (P=1 sat/vB, C1=100 sat/vB, C2=100 sat/vB) vs X=14 sat/vB.
    {
        auto P = MakeSyntheticTx(1, {}, 2, 1000, 4000);
        auto C1 = MakeSyntheticTx(2, {COutPoint{P.txid, 0}}, 1, 10000, 400);
        auto C2 = MakeSyntheticTx(3, {COutPoint{P.txid, 1}}, 1, 10000, 400);
        auto X = MakeSyntheticTx(4, {}, 1, 1400, 400);

        auto r_v31 = AnalyzeTransactions({P, C1, C2, X});
        Expect(r_v31.strict_exact_v31 && !r_v31.strict_exact_v30, "B1 v31 exact match");
        Expect(r_v31.n_diverging_clusters == 1, "B1 diverging cluster count");
        Expect(r_v31.n_diverging_clusters_with_intervening_x == 1, "B1 intervening X count");
        Expect(r_v31.b1_cluster_chunk_feerate.v31_wins == 3 && r_v31.b1_cluster_chunk_feerate.v30_wins == 0, "B1 v31 wins all 3 pairs");
        Expect(r_v31.b2_intra_chunk_order.v31_wins == 0 && r_v31.b3_wu_vs_vb.v31_wins == 0 && r_v31.b4_equal_feerate_tiebreak.v31_wins == 0, "B1 no leakage");

        auto r_v30 = AnalyzeTransactions({X, P, C1, C2});
        Expect(r_v30.strict_exact_v30 && !r_v30.strict_exact_v31, "B1 v30 exact match");
        Expect(r_v30.b1_cluster_chunk_feerate.v30_wins == 3 && r_v30.b1_cluster_chunk_feerate.v31_wins == 0, "B1 v30 wins all 3 pairs");

        // No X in the gap -> no vote!
        auto r_nox = AnalyzeTransactions({P, C1, C2});
        Expect(r_nox.strict_exact_v31 && r_nox.strict_exact_v30, "B1 no-X matches both");
        Expect(r_nox.n_disagreeing_pairs_raw == 0, "B1 no-X zero disagreeing pairs");
        Expect(r_nox.n_diverging_clusters == 1 && r_nox.n_diverging_clusters_with_intervening_x == 0, "B1 no-X census recorded");

        // Accelerated singleton X at index 0 in a v31 block: add high-fee anchor Y=50 sat/vB
        // and low-fee anchor Z=1 sat/vB, put X (14) at index 0 -> LIS drops X as outlier!
        auto Y = MakeSyntheticTx(5, {}, 1, 5000, 400);
        auto Z = MakeSyntheticTx(6, {}, 1, 100, 400);
        auto r_acc = AnalyzeTransactions({Z, Y, P, C1, C2, X});
        Expect(!r_acc.strict_exact_v31 && r_acc.trimmed_exact_v31, "Outlier Z trimmed -> v31 exact");
        Expect(!r_acc.trimmed_exact_v30 && r_acc.n_outliers_removed == 1, "Exactly 1 outlier removed");
    }

    // 2. Bucket 2: multi-parent intra-chunk order (P1=2 sat/vB, P2=5 sat/vB, C=36 sat/vB).
    {
        auto P1 = MakeSyntheticTx(10, {}, 1, 400, 800);
        auto P2 = MakeSyntheticTx(11, {}, 1, 1000, 800);
        // Ensure lower-feerate P1 has smaller raw txid so v30 and v31 disagree.
        if (P2.txid < P1.txid) {
            std::swap(P1, P2);
            P1.fee = 400;
            P2.fee = 1000;
        }
        auto C = MakeSyntheticTx(12, {COutPoint{P1.txid, 0}, COutPoint{P2.txid, 0}}, 1, 3600, 400);
        auto r_v31 = AnalyzeTransactions({P2, P1, C});
        Expect(r_v31.strict_exact_v31 && !r_v31.strict_exact_v30, "B2 v31 exact");
        Expect(r_v31.b2_intra_chunk_order.v31_wins == 1 && r_v31.b1_cluster_chunk_feerate.v31_wins == 0, "B2 mutually exclusive");
        auto r_v30 = AnalyzeTransactions({P1, P2, C});
        Expect(r_v30.strict_exact_v30 && !r_v30.strict_exact_v31, "B2 v30 exact");
        Expect(r_v30.b2_intra_chunk_order.v30_wins == 1, "B2 v30 wins");
    }

    // 3. Bucket 3: WU vs vB strict reversal (A: 141/561 WU vs 141/141 vB; B: 201/800 WU vs 201/200 vB).
    {
        auto A = MakeSyntheticTx(20, {}, 1, 141, 561);
        auto B = MakeSyntheticTx(21, {}, 1, 201, 800);
        auto r_v31 = AnalyzeTransactions({A, B});
        Expect(r_v31.strict_exact_v31 && !r_v31.strict_exact_v30, "B3 v31 exact");
        Expect(r_v31.b3_wu_vs_vb.v31_wins == 1 && r_v31.b4_equal_feerate_tiebreak.v31_wins == 0, "B3 no leakage to B4");
        auto r_v30 = AnalyzeTransactions({B, A});
        Expect(r_v30.strict_exact_v30 && !r_v30.strict_exact_v31, "B3 v30 exact");
        Expect(r_v30.b3_wu_vs_vb.v30_wins == 1, "B3 v30 wins");
    }

    // 4. Bucket 4: equal feerate under both WU and vB (A: 100/400, B: 200/800), B has smaller txid.
    {
        auto A = MakeSyntheticTx(30, {}, 1, 100, 400);
        auto B = MakeSyntheticTx(31, {}, 1, 200, 800);
        if (A.txid < B.txid) {
            std::swap(A, B);
            A.fee = 100; A.weight = 400; A.adj_weight = 400; A.vsize = 100;
            B.fee = 200; B.weight = 800; B.adj_weight = 800; B.vsize = 200;
        }
        auto r_v31 = AnalyzeTransactions({A, B});
        Expect(r_v31.strict_exact_v31 && !r_v31.strict_exact_v30, "B4 v31 exact");
        Expect(r_v31.b4_equal_feerate_tiebreak.v31_wins == 1 && r_v31.b3_wu_vs_vb.v31_wins == 0, "B4 no leakage to B3");
        auto r_v30 = AnalyzeTransactions({B, A});
        Expect(r_v30.strict_exact_v30 && !r_v30.strict_exact_v31, "B4 v30 exact");
        Expect(r_v30.b4_equal_feerate_tiebreak.v30_wins == 1, "B4 v30 wins");
    }

    // 5. v30 min(ancestor_feerate, own_feerate): P=10 sat/vB, C=1 sat/vB, X=5 sat/vB.
    // v30 must put P(10), X(5), C(1) — NOT P, C, X.
    {
        auto P = MakeSyntheticTx(40, {}, 1, 1000, 400);
        auto C = MakeSyntheticTx(41, {COutPoint{P.txid, 0}}, 1, 100, 400);
        auto X = MakeSyntheticTx(42, {}, 1, 500, 400);
        auto r = AnalyzeTransactions({P, X, C});
        Expect(r.strict_exact_v30 && r.strict_exact_v31, "min(anc, own) puts P, X, C in both");
        Expect(r.n_disagreeing_pairs_raw == 0, "min(anc, own) zero disagreement");
    }

    // 6. v30 SortForBlock uses FULL in-block ancestor count (not package-local count):
    // G(1)->P1(1), P2(1)->C(100), where G+P1 gets mined first (0.5 vs ...), then {P2, C} wait:
    // Make G=2, P1=1 (both mined in step 1? No, G=2 alone mined first!), then P2=1 (root, full_anc=1)
    // and P1 (child of G, full_anc=2) both pulled in by C=100!
    // Give P1 smaller txid than P2: full_anc puts P2(1) before P1(2)!
    {
        auto G = MakeSyntheticTx(50, {}, 1, 5000, 400); // 12.5 sat/vB
        // Construct P1 (child of G, full_anc=2) and P2 (root, full_anc=1) such that P1.txid < P2.txid
        // so package-local ancestor count (1 vs 1) would wrongly pick P1 before P2!
        auto make_with_lt = [](uint8_t tag, const std::vector<COutPoint>& ins, CAmount fee, int64_t w, uint32_t lt) {
            CMutableTransaction mtx;
            mtx.version = 2;
            mtx.nLockTime = lt;
            for (const auto& inp : ins) mtx.vin.emplace_back(inp);
            if (mtx.vin.empty()) {
                uint256 dummy;
                std::fill(dummy.begin(), dummy.end(), tag);
                mtx.vin.emplace_back(COutPoint{Txid::FromUint256(dummy), 0});
            }
            mtx.vout.emplace_back(1000, CScript());
            auto tx = MakeTransactionRef(std::move(mtx));
            TxData td;
            td.tx = tx;
            td.txid = tx->GetHash();
            td.fee = fee;
            td.weight = w;
            td.adj_weight = w;
            td.vsize = (w + WITNESS_SCALE_FACTOR - 1) / WITNESS_SCALE_FACTOR;
            return td;
        };
        auto P1 = make_with_lt(51, {COutPoint{G.txid, 0}}, 100, 400, 0);
        auto P2 = make_with_lt(52, {}, 100, 400, 0);
        for (uint32_t lt = 1; !(P1.txid < P2.txid); ++lt) {
            P2 = make_with_lt(52, {}, 100, 400, lt);
        }
        auto C = MakeSyntheticTx(53, {COutPoint{P1.txid, 0}, COutPoint{P2.txid, 0}}, 1, 3000, 400);
        auto r = AnalyzeTransactions({G, P2, P1, C});
        Expect(r.strict_exact_v30 && !r.strict_exact_v31, "SortForBlock full_anc_count orders P2 before P1 (v30); v31 puts smaller-txid P1 first");
    }

    // 7. Oversized cluster (>64 txs) is dropped cleanly from all three orders.
    {
        std::vector<TxData> txs;
        COutPoint prev;
        for (int i = 0; i < 65; ++i) {
            auto t = MakeSyntheticTx(static_cast<uint8_t>(100 + i),
                i == 0 ? std::vector<COutPoint>{} : std::vector<COutPoint>{prev},
                1, 100, 400);
            prev = COutPoint{t.txid, 0};
            txs.push_back(t);
        }
        auto A = MakeSyntheticTx(200, {}, 1, 141, 561);
        auto B = MakeSyntheticTx(201, {}, 1, 201, 800);
        txs.push_back(A);
        txs.push_back(B);
        auto r = AnalyzeTransactions(txs);
        Expect(r.n_oversized_clusters == 1 && r.n_oversized_txs == 65, "Oversized 65-tx cluster detected");
        Expect(r.n_txs_used == 2 && r.strict_exact_v31 && !r.strict_exact_v30, "Oversized dropped cleanly from all 3");
    }

    // 8. 1p1c WU-vs-vB flip must NOT leak into bucket 1 (must land in bucket 3!).
    {
        // P+C: fee = 282, weight = 1122 (561+561), vsize = 282 (141+141) -> 1.0000 sat/vB, 0.25134 sat/WU
        // X:   fee = 201, weight = 800, vsize = 200 -> 1.0050 sat/vB, 0.25125 sat/WU
        auto P = MakeSyntheticTx(210, {}, 1, 100, 561);
        auto C = MakeSyntheticTx(211, {COutPoint{P.txid, 0}}, 1, 182, 561);
        auto X = MakeSyntheticTx(212, {}, 1, 201, 800);
        auto r = AnalyzeTransactions({P, C, X});
        Expect(r.strict_exact_v31 && !r.strict_exact_v30, "1p1c WU-vs-vB v31 exact");
        Expect(r.n_diverging_clusters == 0, "1p1c is NOT a diverging cluster");
        Expect(r.b1_cluster_chunk_feerate.v31_wins == 0, "1p1c WU-vs-vB does NOT leak into B1");
        Expect(r.b3_wu_vs_vb.v31_wins == 2, "1p1c WU-vs-vB lands cleanly in B3");
    }

    // 9. Descendant updates must walk through txs mined in the same package (mainnet block 943131):
    // A(34/283) -> B(40/283) -> C(37/283) -> D(37/283), then X1(18/140), X2(14/110). After {A, B}
    // is added, C and D must drop A from their ancestor totals, so they stay ahead of X1 and X2.
    {
        auto A = MakeSyntheticTx(220, {}, 1, 34, 1132);
        auto B = MakeSyntheticTx(221, {COutPoint{A.txid, 0}}, 1, 40, 1132);
        auto C = MakeSyntheticTx(222, {COutPoint{B.txid, 0}}, 1, 37, 1132);
        auto D = MakeSyntheticTx(223, {COutPoint{C.txid, 0}}, 1, 37, 1132);
        auto X1 = MakeSyntheticTx(224, {}, 1, 18, 560);
        auto X2 = MakeSyntheticTx(225, {}, 1, 14, 440);
        auto r = AnalyzeTransactions({A, B, C, D, X1, X2});
        Expect(r.strict_exact_v30, "v30 descendant update walks through same-package txs");
    }

    // 10. Partly accelerated #36989-shaped cluster (mainnet AntPool 944621 pattern): P (1 sat/vB)
    // and C1 (10) are mined at the top, out of both models' order. C3 (10) is mined at the v31
    // chunk feerate of P+C1+C3 (7), above its v30 score (5.5), after fillers > 7 and before fillers
    // in (5.5, 7). Those pairs look like bucket-1 v31 wins but come from a cluster whose fees the
    // miner saw differently, so the cluster must cast no votes.
    {
        auto P = MakeSyntheticTx(230, {}, 2, 100, 400);
        auto C1 = MakeSyntheticTx(231, {COutPoint{P.txid, 0}}, 1, 1000, 400);
        auto C3 = MakeSyntheticTx(232, {COutPoint{P.txid, 1}}, 1, 1000, 400);
        std::vector<TxData> block{P, C1};
        for (int i = 0; i < 60; ++i) {
            if (i == 52) block.push_back(C3);
            block.push_back(MakeSyntheticTx(static_cast<uint8_t>(i), {}, 1, 2500 - 35 * i, 400));
        }
        auto r = AnalyzeTransactions(block);
        Expect(r.n_outliers_removed == 2, "accelerated P and C1 are outliers");
        Expect(r.n_displaced == 3, "the whole accelerated cluster is excluded from votes");
        Expect(r.b1_cluster_chunk_feerate.v31_wins == 0, "partly accelerated cluster casts no bucket-1 v31 votes");
    }

    // 11. The #36989 census (diverging clusters, intervening X, gaps) depends only on the block's
    // txs and fees, never on where they were mined: the test-10 block with its accelerated
    // cluster moved from the top to the bottom must give the same census.
    {
        auto P = MakeSyntheticTx(230, {}, 2, 100, 400);
        auto C1 = MakeSyntheticTx(231, {COutPoint{P.txid, 0}}, 1, 1000, 400);
        auto C3 = MakeSyntheticTx(232, {COutPoint{P.txid, 1}}, 1, 1000, 400);
        std::vector<TxData> fillers;
        for (int i = 0; i < 60; ++i) fillers.push_back(MakeSyntheticTx(static_cast<uint8_t>(i), {}, 1, 2500 - 35 * i, 400));
        std::vector<TxData> accelerated{P, C1};
        for (int i = 0; i < 60; ++i) {
            if (i == 52) accelerated.push_back(C3);
            accelerated.push_back(fillers[i]);
        }
        std::vector<TxData> at_bottom{fillers};
        at_bottom.insert(at_bottom.end(), {P, C1, C3});
        const auto r1 = AnalyzeTransactions(accelerated);
        const auto r2 = AnalyzeTransactions(at_bottom);
        Expect(r1.n_diverging_clusters == 1 && r1.n_diverging_clusters_with_intervening_x == 1, "census finds the diverging cluster and its X");
        Expect(r1.n_diverging_clusters == r2.n_diverging_clusters &&
                   r1.n_diverging_clusters_with_intervening_x == r2.n_diverging_clusters_with_intervening_x &&
                   r1.max_diverging_gap_sat_vb == r2.max_diverging_gap_sat_vb,
               "census is independent of the mined order");
        Expect(r1.n_outliers_removed > 0 && r2.n_outliers_removed > 0, "both orders deviate from the models");
    }

    std::cout << "{\"self_test\":\"PASS\"}\n";
}

} // namespace

int main(int argc, char** argv)
{
    try {
        if (argc >= 2 && std::string(argv[1]) == "--self-test") {
            RunSelfTest();
            return 0;
        }
        if (argc >= 3 && std::string(argv[1]) == "--order-json") {
            OrderJson(argv[2]);
            return 0;
        }
        if (argc >= 3 && std::string(argv[1]) == "--gbt-json") {
            std::cout << ValidateGbtJson(argv[2]).write() << "\n";
            return 0;
        }
        if (argc >= 2 && std::string(argv[1]) == "--batch") {
            std::string line;
            while (std::getline(std::cin, line)) {
                if (line.empty()) continue;
                auto tab = line.find('\t');
                if (tab == std::string::npos) throw std::runtime_error("Invalid batch line: " + line);
                std::string bp = line.substr(0, tab);
                std::string sp = line.substr(tab + 1);
                auto res = AnalyzeBlockFiles(bp, sp, /*dump_txs=*/false);
                std::cout << ResultToJson(res).write() << "\n" << std::flush;
            }
            return 0;
        }

        std::string block_path, spent_path;
        bool dump_txs = false;
        for (int i = 1; i < argc; ++i) {
            std::string arg = argv[i];
            if (arg == "--block-bin" && i + 1 < argc) {
                block_path = argv[++i];
            } else if (arg == "--spent-bin" && i + 1 < argc) {
                spent_path = argv[++i];
            } else if (arg == "--dump-txs") {
                dump_txs = true;
            } else if (arg == "--diag") {
                g_diag = true;
            } else {
                throw std::runtime_error("Unknown argument: " + arg);
            }
        }
        if (block_path.empty() || spent_path.empty()) {
            std::cerr << "Usage: block_lin --block-bin <path> --spent-bin <path> [--dump-txs]\n"
                      << "       block_lin --batch\n"
                      << "       block_lin --gbt-json <path>\n"
                      << "       block_lin --self-test\n";
            return 2;
        }
        auto res = AnalyzeBlockFiles(block_path, spent_path, dump_txs);
        std::cout << ResultToJson(res).write() << "\n";
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "ERROR: " << e.what() << "\n";
        return 1;
    }
}
