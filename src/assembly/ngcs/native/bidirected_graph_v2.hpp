// -*- coding: utf-8 -*-
#ifndef NGCS_BIDIRECTED_GRAPH_V2_HPP
#define NGCS_BIDIRECTED_GRAPH_V2_HPP

#include "kmer_table_v2.hpp"
#include "read_ec_merger.hpp"

namespace ngcs_v2 {

inline int banded_edit_distance(
    std::string_view a,
    std::string_view b,
    int max_band,
    std::vector<int>& prev,
    std::vector<int>& curr
) {
    int n = static_cast<int>(a.size());
    int m = static_cast<int>(b.size());
    if (std::abs(n - m) > max_band) return max_band + 1;
    if (n == 0) return m;
    if (m == 0) return n;

    const int INF = max_band + 10000;
    const size_t need = static_cast<size_t>(m + 1);
    if (prev.size() < need) prev.resize(need);
    if (curr.size() < need) curr.resize(need);
    std::fill(prev.begin(), prev.begin() + static_cast<ptrdiff_t>(need), INF);
    for (int j = 0; j <= std::min(m, max_band); ++j) prev[static_cast<size_t>(j)] = j;

    for (int i = 1; i <= n; ++i) {
        int j_start = std::max(0, i - max_band);
        int j_end = std::min(m, i + max_band);
        std::fill(curr.begin() + j_start, curr.begin() + j_end + 1, INF);
        if (j_start == 0) curr[0] = i;
        int row_min = INF;
        for (int j = std::max(1, j_start); j <= j_end; ++j) {
            int cost = (a[static_cast<size_t>(i - 1)] == b[static_cast<size_t>(j - 1)]) ? 0 : 1;
            int val = prev[static_cast<size_t>(j - 1)] + cost;
            if (prev[static_cast<size_t>(j)] + 1 < val) val = prev[static_cast<size_t>(j)] + 1;
            if (curr[static_cast<size_t>(j - 1)] + 1 < val) val = curr[static_cast<size_t>(j - 1)] + 1;
            curr[static_cast<size_t>(j)] = val;
            if (val < row_min) row_min = val;
        }
        if (row_min > max_band) return max_band + 1;
        prev.swap(curr);
    }
    return prev[static_cast<size_t>(m)];
}

inline int banded_edit_distance(std::string_view a, std::string_view b, int max_band) {
    std::vector<int> prev, curr;
    return banded_edit_distance(a, b, max_band, prev, curr);
}

// Oriented edge endpoint: node u, dir 0 = forward seq(u), dir 1 = rc(seq(u))
struct OrientNode {
    uint32_t u = 0;
    uint8_t dir = 0; // 0 or 1
    bool operator==(const OrientNode& o) const noexcept { return u == o.u && dir == o.dir; }
    bool operator!=(const OrientNode& o) const noexcept { return !(*this == o); }
    inline OrientNode rc() const noexcept { return {u, static_cast<uint8_t>(1u - dir)}; }
};

struct RepeatNodeReport {
    uint32_t unitig_id = 0;
    size_t length = 0;
    int in_deg = 0;
    int out_deg = 0;
    bool resolved = false;
    std::string reason;
    int supporting_pairs = 0;
};

struct RepeatReport {
    std::string status = "FULLY_RESOLVABLE";
    bool insert_estimated = false;
    double insert_mean = 0.0;
    double insert_std = 0.0;
    size_t n_unique_kmers = 0;
    size_t n_mapped_pairs = 0;
    size_t n_spanning_pairs = 0;
    int n_repeat_nodes = 0;
    int n_resolved_repeats = 0;
    int n_unresolved_repeats = 0;
    std::vector<RepeatNodeReport> nodes;
};

struct NextKStats {
    double lambda_merged = 0.0;
    double lambda_unmerged = 0.0;
    double lambda_eff = 0.0;
    double expected_gaps = 0.0;
    double expected_gap_clusters = 0.0;
    size_t branch_cnt = 0;
    size_t resolvable_branches = 0;
    size_t resolvable_k_branches = 0;
    bool has_repeat_node = false;
    bool has_resolvable_repeat = false;
    bool ok = false;
    bool raw_ladder_net_gain_ok = true;
};

// Bidirected Unitig Graph with iterative simplification and FR repeat resolution
class BidirectedUnitigGraph {
public:
    int k = 31;
    int overlap = 30;
    std::vector<Unitig> nodes;
    // out_adj[u * 2 + dir] = list of target OrientNodes reached from the 3' end of (u, dir)
    // Duality invariant: (u, du) -> (v, dv)  iff  (v, 1-dv) -> (u, 1-du)
    std::vector<std::vector<OrientNode>> out_adj;

    explicit BidirectedUnitigGraph(int k_val) : k(k_val), overlap(k_val - 1) {}

    inline size_t idx_of(OrientNode n) const noexcept {
        return static_cast<size_t>(n.u) * 2u + static_cast<size_t>(n.dir);
    }

    inline std::vector<OrientNode>& outs(OrientNode n) noexcept {
        return out_adj[idx_of(n)];
    }

    inline const std::vector<OrientNode>& outs(OrientNode n) const noexcept {
        return out_adj[idx_of(n)];
    }

    // In-neighbors of (u, dir) are rc of out-neighbors of (u, 1 - dir)
    inline std::vector<OrientNode> ins(OrientNode n) const {
        const auto& r_outs = outs(n.rc());
        std::vector<OrientNode> res;
        res.reserve(r_outs.size());
        for (const auto& t : r_outs) res.push_back(t.rc());
        return res;
    }

    inline int out_deg(OrientNode n) const noexcept { return static_cast<int>(outs(n).size()); }
    inline int in_deg(OrientNode n) const noexcept { return static_cast<int>(outs(n.rc()).size()); }

    inline bool has_edge(OrientNode a, OrientNode b) const noexcept {
        const auto& v = outs(a);
        return std::find(v.begin(), v.end(), b) != v.end();
    }

    inline void add_edge(OrientNode a, OrientNode b) {
        if (!has_edge(a, b)) outs(a).push_back(b);
        OrientNode br = b.rc();
        OrientNode ar = a.rc();
        if (!has_edge(br, ar)) outs(br).push_back(ar);
    }

    inline void remove_edge(OrientNode a, OrientNode b) {
        auto erase_one = [](std::vector<OrientNode>& vec, OrientNode target) {
            auto it = std::find(vec.begin(), vec.end(), target);
            if (it != vec.end()) vec.erase(it);
        };
        erase_one(outs(a), b);
        erase_one(outs(b.rc()), a.rc());
    }

    inline void deactivate_node(uint32_t u) {
        if (!nodes[u].active) return;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode n{u, d};
            auto copy_outs = outs(n);
            for (const auto& t : copy_outs) remove_edge(n, t);
        }
        nodes[u].active = false;
        nodes[u].seq.clear();
    }

    inline std::string orient_seq(OrientNode n) const {
        return (n.dir == 0) ? nodes[n.u].seq : rev_comp_str(nodes[n.u].seq);
    }

    static inline char comp_base_char(char c) noexcept {
        switch (c) {
            case 'A': return 'T';
            case 'a': return 't';
            case 'C': return 'G';
            case 'c': return 'g';
            case 'G': return 'C';
            case 'g': return 'c';
            case 'T': return 'A';
            case 't': return 'a';
            default: return c;
        }
    }

    inline void append_orient_seq(std::string& dst, OrientNode n, size_t skip_prefix) const {
        const std::string& s = nodes[n.u].seq;
        if (s.size() <= skip_prefix) return;
        if (n.dir == 0) {
            dst.append(s.data() + skip_prefix, s.size() - skip_prefix);
        } else {
            size_t len = s.size() - skip_prefix;
            for (size_t i = len; i-- > 0; ) {
                dst.push_back(comp_base_char(s[i]));
            }
        }
    }

    // Build exact (k-1)-mer overlap graph from extracted unitigs using compact uint256_kmer / uint512_kmer map
    template <typename KeyT>
    void build_from_unitigs_impl() {
        KmerCodec<KeyT> k1_codec(overlap);
        FlatRobinHoodMap<KeyT, std::vector<OrientNode>> starts(nodes.size() * 2u + 16, 0.72f);

        auto get_start_k1 = [&](OrientNode n, KeyT& out_key) -> bool {
            const auto& s = nodes[n.u].seq;
            if (static_cast<int>(s.size()) < overlap) return false;
            if (n.dir == 0) {
                return k1_codec.encode(std::string_view(s.data(), static_cast<size_t>(overlap)), 0, out_key);
            } else {
                KeyT tail_km;
                if (!k1_codec.encode(std::string_view(s.data() + s.size() - overlap, static_cast<size_t>(overlap)), 0, tail_km)) {
                    return false;
                }
                out_key = k1_codec.rev_comp(tail_km);
                return true;
            }
        };

        auto get_end_k1 = [&](OrientNode n, KeyT& out_key) -> bool {
            const auto& s = nodes[n.u].seq;
            if (static_cast<int>(s.size()) < overlap) return false;
            if (n.dir == 0) {
                return k1_codec.encode(std::string_view(s.data() + s.size() - overlap, static_cast<size_t>(overlap)), 0, out_key);
            } else {
                KeyT head_km;
                if (!k1_codec.encode(std::string_view(s.data(), static_cast<size_t>(overlap)), 0, head_km)) {
                    return false;
                }
                out_key = k1_codec.rev_comp(head_km);
                return true;
            }
        };

        KeyT key_km;
        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode n{u, d};
                if (get_start_k1(n, key_km)) {
                    auto* vec = starts.find(key_km);
                    if (!vec) {
                        starts.set(key_km, std::vector<OrientNode>{n});
                    } else {
                        vec->push_back(n);
                    }
                }
            }
        }

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode n{u, d};
                if (!get_end_k1(n, key_km)) continue;
                const auto* vec = starts.find(key_km);
                if (!vec) continue;
                for (const auto& tgt : *vec) {
                    if (tgt == n.rc()) continue; // skip hairpin backtrack
                    add_edge(n, tgt);
                }
            }
        }
    }


    void build_from_unitigs(std::vector<Unitig> unitigs);
    size_t compact_active_nodes();
    size_t contract_linear_paths(bool allow_compact = false);
    std::vector<double> compute_component_median_cov(
        std::vector<uint32_t>* comp_id_out = nullptr,
        std::vector<size_t>* comp_len_out = nullptr
    ) const;
    size_t prune_low_local_coverage_branches(const std::string& mode);
    size_t clip_tips(const std::string& mode, double eff_read_len = 0.0);
    size_t pop_bubbles(const std::string& mode, bool post_pe = true, double mean_read_len = 0.0);
    size_t pop_superbubbles(const std::string& mode, bool post_pe = false, double mean_read_len = 0.0);
    size_t remove_weak_bridges(const std::string& mode);
    size_t simplify_until_converged(
        const std::string& mode,
        int max_iters = 16,
        bool post_pe = true,
        double mean_read_len = 0.0
    );
    size_t purify_low_cov_1x_graph(const SnrEstimate& snr, double mean_read_len = 0.0);
    size_t clean_short_isolated_noise(const std::string& mode);
    size_t clean_spectral_valley_isolated_noise(
        const SnrEstimate& snr,
        const std::string& mode,
        double mean_read_len = 0.0
    );
    size_t clean_high_depth_isolated_noise(
        int main_peak,
        const std::string& mode = "metagenome",
        double mean_read_len = 0.0
    );
    RepeatReport resolve_repeats_with_pe(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        int threads,
        const ReadPairPool* pool = nullptr,
        const std::string& mode = "isolate"
    );
    std::vector<Unitig> collect_active_unitigs() const;
    bool write_gfa(const std::string& gfa_path, double mean_read_len = 0.0) const;
};

// Wave 18.1: Poisson-derived gate deciding whether tier-1 k=21 should retain 1x k-mers
// (bypassing Bloom >=2x cutoff) followed by topology-driven graph purification.
inline bool should_use_low_cov_1x_k21(
    const std::string& mode,
    int k,
    bool has_prev_graph,
    uint64_t total_bases,
    size_t ec_peak_k25,
    double mean_read_len
) noexcept {
    if (mode != "isolate" || k != 21 || has_prev_graph) return false;
    if (total_bases == 0ULL || total_bases > 350ULL * 1024ULL * 1024ULL) return false;
    if (ec_peak_k25 == 0u) return false;
    const double est_k21 = (mean_read_len > 25.0)
        ? (static_cast<double>(ec_peak_k25) * (mean_read_len - 20.0) / std::max(1.0, mean_read_len - 24.0))
        : static_cast<double>(ec_peak_k25);
    // Activate when a 0.5x local coverage valley has non-negligible Poisson P(X < 2) gap risk.
    return poisson_lower_tail(0.5 * est_k21, 2) > 1e-4;
}

// Lander-Waterman / Poisson gap criterion for advancing to next_k using exact k'-mer counts.
// Only branches shorter than target_max_k (default next_k) can be resolved by stepping up the ladder.
inline NextKStats evaluate_next_k_support(
    int next_k,
    const BidirectedUnitigGraph& cur_graph,
    const ReadPairPool* pool,
    const MergeReport& merged_pool,
    double merged_frac,
    int c_min,
    bool require_merged_dominant,
    int target_max_k = 0
) {
    NextKStats res;
    if (next_k <= 0) return res;
    const size_t resolvable_len_cap = static_cast<size_t>(target_max_k > next_k ? target_max_k : next_k);
    const size_t next_k_len_cap = static_cast<size_t>(next_k);
    uint64_t g_total_bp = 0u;
    for (const auto& nd : cur_graph.nodes) {
        if (!nd.active) continue;
        g_total_bp += nd.seq.size();
        if (!nd.is_circular) {
            int id = cur_graph.in_deg(OrientNode{nd.id, 0});
            int od = cur_graph.out_deg(OrientNode{nd.id, 0});
            const bool is_resolvable = (nd.seq.size() < resolvable_len_cap);
            const bool is_k_resolvable = (nd.seq.size() < next_k_len_cap);
            if (id >= 2 || od >= 2) {
                res.branch_cnt++;
                if (is_resolvable) {
                    res.resolvable_branches++;
                }
                if (is_k_resolvable) {
                    res.resolvable_k_branches++;
                }
            }
            if (id >= 2 && od >= 2) {
                res.has_repeat_node = true;
                if (is_resolvable) {
                    res.has_resolvable_repeat = true;
                }
            }
        }
    }
    if (g_total_bp == 0u) return res;

    const bool exact_zero_dup = (
        pool != nullptr &&
        pool->loaded &&
        pool->has_r2 &&
        merged_pool.size() > 0u &&
        merged_pool.pair_to_merged.size() == pool->pair_count()
    );

    uint64_t merged_kmers = 0u;
    uint64_t active_merged_reads = 0u;
    for (size_t i = 0; i < merged_pool.size(); ++i) {
        if (exact_zero_dup && merged_pool.is_periodic_or_indel(i)) continue;
        uint64_t mlen = merged_pool.base_offsets[i + 1u] - merged_pool.base_offsets[i];
        if (mlen >= static_cast<uint64_t>(next_k)) {
            merged_kmers += mlen - static_cast<uint64_t>(next_k) + 1u;
            active_merged_reads++;
        }
    }

    double unmerged_kmers = 0.0;
    double active_unmerged_reads = 0.0;
    if (pool && pool->loaded) {
        uint64_t raw_kmers = 0u;
        uint64_t raw_reads = 0u;
        const size_t n_slots = pool->slot_count();
        for (size_t i = 0; i < n_slots; ++i) {
            if (exact_zero_dup) {
                const size_t pi = i >> 1;
                const uint32_t midx = merged_pool.pair_to_merged[pi];
                if (midx != UINT32_MAX && !merged_pool.is_periodic_or_indel(midx)) continue;
            }
            uint64_t rlen = pool->base_offsets[i + 1u] - pool->base_offsets[i];
            if (rlen >= static_cast<uint64_t>(next_k)) {
                raw_kmers += rlen - static_cast<uint64_t>(next_k) + 1u;
                raw_reads++;
            }
        }
        if (exact_zero_dup) {
            unmerged_kmers = static_cast<double>(raw_kmers);
            active_unmerged_reads = static_cast<double>(raw_reads);
        } else {
            const double unmerged_frac = std::clamp(1.0 - merged_frac, 0.0, 1.0);
            unmerged_kmers = unmerged_frac * static_cast<double>(raw_kmers);
            active_unmerged_reads = unmerged_frac * static_cast<double>(raw_reads);
        }
    }

    const double g_bp = static_cast<double>(g_total_bp);
    res.lambda_merged = static_cast<double>(merged_kmers) / g_bp;
    res.lambda_unmerged = unmerged_kmers / g_bp;
    res.lambda_eff = res.lambda_merged + res.lambda_unmerged;

    const int eff_cmin = std::max(2, c_min);
    const double p_drop = poisson_lower_tail(res.lambda_eff, eff_cmin);
    res.expected_gaps = g_bp * p_drop;

    // Exact M/D/infinity down-crossing rate for independent coverage gap clusters below solid floor c=2:
    //   E[gap_clusters] = (G / mean_window) * lambda * P(Pois(lambda) = 1) = (G / mean_window) * lambda^2 * exp(-lambda)
    // Accounts for strong spatial autocorrelation over each read's effective k-mer window (mean_window = valid_kmers / active_reads).
    // For single-copy low-depth transitions, use the actual 0x/1x Poisson lower tail when deciding whether
    // stepping up to next_k will fracture more unique loci than it can resolve:
    //   - Below the 3-sigma floor (lambda - 3*sqrt(lambda) < c_min) AND expected_gap_clusters exceeds both
    //     a minimal genome-scale fraction and 2x resolvable <next_k branches, stop before tearing the graph.
    const double total_valid_kmers = static_cast<double>(merged_kmers) + unmerged_kmers;
    const double total_active_reads = static_cast<double>(active_merged_reads) + active_unmerged_reads;
    const double mean_win = (total_active_reads > 0.0)
        ? std::max(1.0, total_valid_kmers / total_active_reads)
        : 1.0;
    const double eff_segments = g_bp / mean_win;
    if (res.lambda_eff <= 0.0) {
        res.expected_gap_clusters = eff_segments;
    } else if (res.lambda_eff >= 2.0) {
        const double log_rate = 2.0 * std::log(res.lambda_eff) - res.lambda_eff;
        res.expected_gap_clusters = (log_rate > -745.0) ? (eff_segments * std::exp(log_rate)) : 0.0;
    } else {
        res.expected_gap_clusters = eff_segments * poisson_lower_tail(res.lambda_eff, 2);
    }

    const bool source_ok = !require_merged_dominant || (res.lambda_merged > 0.0 && res.lambda_merged >= res.lambda_unmerged);
    const bool sep_ok = (res.lambda_eff - 3.0 * std::sqrt(std::max(0.0, res.lambda_eff))) >= static_cast<double>(eff_cmin);
    const bool has_resolvable_target = (res.resolvable_branches >= 2u) || res.has_resolvable_repeat;
    const bool gap_ok = has_resolvable_target &&
        (res.expected_gaps < std::max(1.0, 0.5 * static_cast<double>(res.resolvable_branches)));
    res.ok = source_ok && sep_ok && gap_ok;

    // Raw high-k net continuity gain gate:
    //   1) Expected 0x/1x gap clusters are tolerable if they remain sparse relative to both
    //      resolvable <next_k branches and the prior-projected backbone survival rate.
    //   2) At very low per-k-mer depth where P(Pois(lambda) < 2) > 0.02 (lambda < 6.0),
    //      0x/1x fractures exceed 2% of all genome positions and outpace prior/local recovery.
    //      When E[gap_clusters] also exceeds 2x resolvable branches (and > 20 clusters), stop cleanly.
    const double p_low_cov_site = poisson_lower_tail(res.lambda_eff, 2);
    const double max_tolerable_clusters = std::max(20.0, 2.0 * static_cast<double>(res.resolvable_k_branches));
    res.raw_ladder_net_gain_ok = (res.lambda_eff >= static_cast<double>(eff_cmin)) &&
        !(p_low_cov_site > 0.02 && res.expected_gap_clusters > max_tolerable_clusters);
    return res;
}

inline bool should_use_merged_in_tier(
    int k,
    double mean_read_len,
    const MergeReport* merged_pool
) noexcept {
    if (merged_pool == nullptr || merged_pool->size() == 0u) return false;
    if (k >= 77) return true;
    return (k >= 55 && mean_read_len > 0.0 && static_cast<double>(k) >= 0.50 * mean_read_len);
}

} // namespace ngcs_v2

#endif // NGCS_BIDIRECTED_GRAPH_V2_HPP
