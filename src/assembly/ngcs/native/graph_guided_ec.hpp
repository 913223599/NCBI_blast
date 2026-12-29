// -*- coding: utf-8 -*-
// Wave 18.2: Graph-Guided Low-Depth Read Error Correction & Dead-End Gap Bridging
// Header-only C++20 module depending only on compact_dbg_v2.hpp and read_ec_merger.hpp.
#ifndef NGCS_GRAPH_GUIDED_EC_HPP
#define NGCS_GRAPH_GUIDED_EC_HPP

#include <algorithm>
#include <array>
#include <cstdint>
#include <limits>
#include <string>
#include <utility>
#include <vector>

#include <omp.h>

#include "compact_dbg_v2.hpp"
#include "read_ec_merger.hpp"

namespace ngcs_v2 {

struct GraphEcReport {
    size_t bases_corrected = 0;
    size_t reads_corrected = 0;
    size_t bridges_emitted = 0;
    std::vector<std::string> bridge_seqs;
    std::vector<HighQOrigBase> orig_bases;
};

namespace detail_graph_ec {

constexpr int SEED_K = 17;
constexpr size_t QUERY_STRIDE = 3u;
constexpr size_t MIN_NODE_LEN = 40u;
constexpr double MIN_INDEX_COV = 2.0;
constexpr double MIN_CORR_COV = 3.0;
constexpr size_t MIN_READ_LEN = 50u;
constexpr int64_t MIN_CASE1_OV = 50;
constexpr uint32_t MIN_CASE1_SPAN = 20u;
constexpr int64_t MIN_BRIDGE_ANCHOR_OV = 25;
constexpr int64_t MAX_BRIDGE_GAP = 45;
constexpr size_t BRIDGE_FLANK_LEN = 60u;

struct SeedLoc {
    uint32_t u = 0;
    uint32_t pos = 0;
    uint8_t is_rc = 0;
    uint8_t ambig = 0;
};

struct SeedHit {
    uint32_t u = 0;
    uint8_t d = 0;
    int64_t off = 0; // rseq[i] aligns to orient_seq({u, d})[off + i]
    uint32_t rp = 0;
};

struct AnchorCluster {
    uint32_t u = 0;
    uint8_t d = 0;
    int64_t off = 0;
    uint32_t hit_cnt = 0;
    uint32_t min_rp = 0;
    uint32_t max_rp = 0;
};

struct BaseMismatch {
    uint32_t rel_pos = 0;
    uint8_t orig_b2 = 0;
    uint8_t new_b2 = 0;
};

struct PendingFix {
    uint32_t slot = 0;
    uint16_t rel_pos = 0;
    uint8_t orig_b2 = 0;
    uint8_t new_b2 = 0;
};

struct BridgeAnchorCand {
    uint32_t u = 0;
    uint8_t d = 0;
    int64_t off = 0;
    int64_t boundary_in_r = 0; // a_end_in_r for left anchor, b_beg_in_r for right anchor
    uint8_t mm_cnt = 0;
    std::array<BaseMismatch, 2> mms{};
};

struct BridgePairKey {
    uint32_t au = 0;
    uint8_t ad = 0;
    uint32_t bu = 0;
    uint8_t bd = 0;

    bool operator==(const BridgePairKey& o) const noexcept {
        return au == o.au && ad == o.ad && bu == o.bu && bd == o.bd;
    }
    bool operator<(const BridgePairKey& o) const noexcept {
        if (au != o.au) return au < o.au;
        if (ad != o.ad) return ad < o.ad;
        if (bu != o.bu) return bu < o.bu;
        return bd < o.bd;
    }
};

struct BridgeEvidence {
    BridgePairKey key{};
    int16_t gap = 0;
    std::string gap_seq;
};

// Return 2-bit base at position `pos` of oriented node sequence (dir=0 forward, dir=1 revcomp).
static inline uint8_t orient_base_2bit(const std::string& seq, uint8_t dir, int64_t pos) noexcept {
    const size_t idx = (dir == 0u)
        ? static_cast<size_t>(pos)
        : (seq.size() - 1u - static_cast<size_t>(pos));
    const uint8_t b = char_to_2bit(seq[idx]);
    if (b == 0xFFu) return 0xFFu;
    return (dir == 0u) ? b : static_cast<uint8_t>(b ^ 3u);
}

// Count mismatches between rseq[ov_beg..ov_end) and orient_seq({u, d})[off+ov_beg..off+ov_end).
// Stops early and returns max_mm + 1 if mismatches exceed max_mm or if reference contains N.
template <size_t Cap>
static inline int collect_overlap_mismatches(
    const std::string& rseq,
    const std::string& nseq,
    uint8_t dir,
    int64_t off,
    int64_t ov_beg,
    int64_t ov_end,
    int max_mm,
    std::array<BaseMismatch, Cap>& out_mms
) noexcept {
    int mm = 0;
    for (int64_t i = ov_beg; i < ov_end; ++i) {
        const uint8_t r_b2 = char_to_2bit(rseq[static_cast<size_t>(i)]);
        const uint8_t ref_b2 = orient_base_2bit(nseq, dir, off + i);
        if (r_b2 == 0xFFu || ref_b2 == 0xFFu) {
            return max_mm + 1;
        }
        if (r_b2 != ref_b2) {
            if (mm >= max_mm) return max_mm + 1;
            if (static_cast<size_t>(mm) < Cap) {
                out_mms[static_cast<size_t>(mm)] = BaseMismatch{
                    static_cast<uint32_t>(i), r_b2, ref_b2
                };
            }
            ++mm;
        }
    }
    return mm;
}

// Build global unique canonical 17-mer index over all active non-circular nodes (len>=40, cov>=2.0).
// Any 17-mer occurring >=2 times across the graph (including repeats, circular plasmids, or short
// high-coverage unitigs) is permanently marked ambiguous so repeat copies are never overwritten.
static inline double compute_single_copy_base_cov(const BidirectedUnitigGraph& graph) {
    auto weighted_median = [&](size_t min_len) -> double {
        std::vector<std::pair<double, uint64_t>> items;
        uint64_t total_len = 0ULL;
        for (const auto& nd : graph.nodes) {
            if (!nd.active || nd.is_circular || nd.cov < MIN_INDEX_COV || nd.seq.size() < min_len) continue;
            items.emplace_back(nd.cov, static_cast<uint64_t>(nd.seq.size()));
            total_len += static_cast<uint64_t>(nd.seq.size());
        }
        if (total_len == 0ULL) return 0.0;
        std::sort(items.begin(), items.end(), [](const auto& a, const auto& b) {
            return a.first < b.first;
        });
        const uint64_t half = total_len / 2ULL;
        uint64_t acc = 0ULL;
        for (const auto& kv : items) {
            acc += kv.second;
            if (acc >= half) return kv.first;
        }
        return items.back().first;
    };
    double base = weighted_median(200u);
    if (base <= 0.0) base = weighted_median(MIN_NODE_LEN);
    return base;
}

static inline size_t build_unique_seed_index(
    const BidirectedUnitigGraph& graph,
    double collapsed_rep_cov,
    FlatRobinHoodMap<uint64_t, SeedLoc>& seed_map
) {
    uint64_t est_kmers = 0ULL;
    for (const auto& nd : graph.nodes) {
        if (!nd.active || nd.is_circular || nd.cov < MIN_INDEX_COV || nd.cov >= collapsed_rep_cov) continue;
        if (nd.seq.size() < MIN_NODE_LEN || nd.seq.size() > static_cast<size_t>(UINT32_MAX)) continue;
        est_kmers += static_cast<uint64_t>(nd.seq.size() - static_cast<size_t>(SEED_K) + 1u);
    }
    if (est_kmers == 0ULL) return 0u;

    seed_map.reserve(static_cast<size_t>(est_kmers));
    const KmerCodec<uint64_t> codec(SEED_K);

    // Pass 1: Index eligible single-copy linear nodes and mark repeated canonical 17-mers ambiguous.
    for (size_t u_idx = 0; u_idx < graph.nodes.size(); ++u_idx) {
        if (u_idx > static_cast<size_t>(UINT32_MAX)) break;
        const auto& nd = graph.nodes[u_idx];
        if (!nd.active || nd.is_circular || nd.cov < MIN_INDEX_COV || nd.cov >= collapsed_rep_cov) continue;
        if (nd.seq.size() < MIN_NODE_LEN || nd.seq.size() > static_cast<size_t>(UINT32_MAX)) continue;

        const std::string& s = nd.seq;
        const size_t slen = s.size();
        uint64_t fwd = 0ULL;
        uint64_t rc = 0ULL;
        int run_len = 0;

        for (size_t i = 0; i < slen; ++i) {
            const uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFFu) {
                run_len = 0;
                fwd = 0ULL;
                rc = 0ULL;
                continue;
            }
            if (run_len < SEED_K - 1) {
                fwd = codec.shift_left(fwd, b);
                ++run_len;
                continue;
            }
            if (run_len == SEED_K - 1) {
                fwd = codec.shift_left(fwd, b);
                rc = codec.rev_comp(fwd);
                run_len = SEED_K;
            } else {
                codec.shift_left_pair(fwd, rc, b);
            }
            const uint8_t is_rc = (rc < fwd) ? 1u : 0u;
            const uint64_t ck = is_rc ? rc : fwd;
            const uint64_t h = splitmix64(ck);
            SeedLoc* existing = seed_map.find_by_hash(ck, h);
            if (existing != nullptr) {
                existing->ambig = 1u;
            } else {
                const uint32_t pos = static_cast<uint32_t>(i + 1u - static_cast<size_t>(SEED_K));
                seed_map.set(ck, SeedLoc{static_cast<uint32_t>(u_idx), pos, is_rc, 0u});
            }
        }
    }

    // Pass 2: Mark seeds shared with circular plasmids, short >=2x repeat cores,
    // or collapsed multi-copy repeat nodes (cov >= collapsed_rep_cov) as ambiguous.
    for (const auto& nd : graph.nodes) {
        if (!nd.active || nd.cov < MIN_INDEX_COV) continue;
        const bool is_excluded_pass1 = nd.is_circular || nd.seq.size() < MIN_NODE_LEN || nd.cov >= collapsed_rep_cov;
        if (!is_excluded_pass1) continue;
        if (nd.seq.size() < static_cast<size_t>(SEED_K)) continue;

        const std::string& s = nd.seq;
        const size_t slen = s.size();
        uint64_t fwd = 0ULL;
        uint64_t rc = 0ULL;
        int run_len = 0;

        for (size_t i = 0; i < slen; ++i) {
            const uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFFu) {
                run_len = 0;
                fwd = 0ULL;
                rc = 0ULL;
                continue;
            }
            if (run_len < SEED_K - 1) {
                fwd = codec.shift_left(fwd, b);
                ++run_len;
                continue;
            }
            if (run_len == SEED_K - 1) {
                fwd = codec.shift_left(fwd, b);
                rc = codec.rev_comp(fwd);
                run_len = SEED_K;
            } else {
                codec.shift_left_pair(fwd, rc, b);
            }
            const uint64_t ck = (rc < fwd) ? rc : fwd;
            const uint64_t h = splitmix64(ck);
            SeedLoc* existing = seed_map.find_by_hash(ck, h);
            if (existing != nullptr) {
                existing->ambig = 1u;
            }
        }
    }

    return seed_map.size();
}

// Verify compatibility of negative-gap overlap between A's 3' tail and B's 5' head.
static inline bool verify_negative_gap_overlap(
    const BidirectedUnitigGraph& graph,
    OrientNode a,
    OrientNode b,
    size_t ov
) noexcept {
    const std::string& sa = graph.nodes[a.u].seq;
    const std::string& sb = graph.nodes[b.u].seq;
    if (ov >= sa.size() || ov >= sb.size()) return false;
    if (ov <= 2u) return true;
    size_t matches = 0u;
    const int64_t a_start = static_cast<int64_t>(sa.size() - ov);
    for (size_t i = 0; i < ov; ++i) {
        const uint8_t ba = orient_base_2bit(sa, a.dir, a_start + static_cast<int64_t>(i));
        const uint8_t bb = orient_base_2bit(sb, b.dir, static_cast<int64_t>(i));
        if (ba != 0xFFu && ba == bb) ++matches;
    }
    return matches * 10u >= ov * 9u;
}

// Case 2: Detect reads spanning a dead-end A (out_deg==0) to a dead-end B (in_deg==0).
// Emits canonicalized bridge evidence and queues anchor-flank mismatch corrections on >=3x nodes.
static inline bool try_collect_dead_end_bridge(
    const BidirectedUnitigGraph& graph,
    const std::vector<uint8_t>& is_dead_out,
    const std::vector<uint8_t>& is_dead_in,
    uint32_t slot,
    const std::string& rseq,
    const std::vector<AnchorCluster>& clusters,
    std::vector<BridgeAnchorCand>& left_cands,
    std::vector<BridgeAnchorCand>& right_cands,
    std::vector<BridgeEvidence>& local_evidences,
    std::vector<PendingFix>& local_fixes
) {
    left_cands.clear();
    right_cands.clear();
    const int64_t rlen_i64 = static_cast<int64_t>(rseq.size());

    for (const auto& cl : clusters) {
        const size_t oidx = static_cast<size_t>(cl.u) * 2u + static_cast<size_t>(cl.d);
        const std::string& nseq = graph.nodes[cl.u].seq;
        const int64_t nlen = static_cast<int64_t>(nseq.size());

        if (is_dead_out[oidx]) {
            const int64_t a_end_in_r = nlen - cl.off;
            if (a_end_in_r >= MIN_BRIDGE_ANCHOR_OV && a_end_in_r <= rlen_i64 - MIN_BRIDGE_ANCHOR_OV) {
                const int64_t ov_beg = std::max<int64_t>(0, -cl.off);
                const int64_t ov_end = a_end_in_r;
                const int64_t ov_len = ov_end - ov_beg;
                if (ov_len >= MIN_BRIDGE_ANCHOR_OV) {
                    std::array<BaseMismatch, 2> mms{};
                    const int mm = collect_overlap_mismatches(
                        rseq, nseq, cl.d, cl.off, ov_beg, ov_end, 2, mms
                    );
                    if (mm <= 2 && static_cast<double>(mm) <= 0.05 * static_cast<double>(ov_len)) {
                        left_cands.push_back(BridgeAnchorCand{
                            cl.u, cl.d, cl.off, a_end_in_r, static_cast<uint8_t>(mm), mms
                        });
                    }
                }
            }
        }

        if (is_dead_in[oidx]) {
            const int64_t b_beg_in_r = -cl.off;
            if (b_beg_in_r >= MIN_BRIDGE_ANCHOR_OV && b_beg_in_r <= rlen_i64 - MIN_BRIDGE_ANCHOR_OV) {
                const int64_t ov_beg = b_beg_in_r;
                const int64_t ov_end = std::min<int64_t>(rlen_i64, nlen - cl.off);
                const int64_t ov_len = ov_end - ov_beg;
                if (ov_len >= MIN_BRIDGE_ANCHOR_OV) {
                    std::array<BaseMismatch, 2> mms{};
                    const int mm = collect_overlap_mismatches(
                        rseq, nseq, cl.d, cl.off, ov_beg, ov_end, 2, mms
                    );
                    if (mm <= 2 && static_cast<double>(mm) <= 0.05 * static_cast<double>(ov_len)) {
                        right_cands.push_back(BridgeAnchorCand{
                            cl.u, cl.d, cl.off, b_beg_in_r, static_cast<uint8_t>(mm), mms
                        });
                    }
                }
            }
        }
    }

    size_t valid_pair_cnt = 0u;
    size_t best_li = 0u;
    size_t best_ri = 0u;
    int64_t best_gap = 0;

    for (size_t li = 0; li < left_cands.size(); ++li) {
        const auto& lc = left_cands[li];
        const size_t len_a = graph.nodes[lc.u].seq.size();
        for (size_t ri = 0; ri < right_cands.size(); ++ri) {
            const auto& rc_cand = right_cands[ri];
            if (lc.u == rc_cand.u) continue;
            const size_t len_b = graph.nodes[rc_cand.u].seq.size();
            const int64_t gap = rc_cand.boundary_in_r - lc.boundary_in_r;
            const int64_t max_neg_ov = std::min<int64_t>(
                std::max<int64_t>(0, static_cast<int64_t>(graph.k - 1)),
                static_cast<int64_t>(std::min(len_a, len_b)) - 1
            );
            if (gap < -max_neg_ov || gap > MAX_BRIDGE_GAP) continue;
            if (gap < 0 && !verify_negative_gap_overlap(
                    graph, OrientNode{lc.u, lc.d}, OrientNode{rc_cand.u, rc_cand.d},
                    static_cast<size_t>(-gap))) {
                continue;
            }
            ++valid_pair_cnt;
            best_li = li;
            best_ri = ri;
            best_gap = gap;
        }
    }

    if (valid_pair_cnt != 1u) return false;

    const auto& lc = left_cands[best_li];
    const auto& rc_cand = right_cands[best_ri];

    // Canonicalize pair key across (A, B) vs (B.rc(), A.rc()); uA != uB guarantees no tie.
    OrientNode a_node{lc.u, lc.d};
    OrientNode b_node{rc_cand.u, rc_cand.d};
    std::string gap_seq;
    if (best_gap > 0) {
        gap_seq = rseq.substr(
            static_cast<size_t>(lc.boundary_in_r),
            static_cast<size_t>(best_gap)
        );
    }
    if (b_node.u < a_node.u) {
        const OrientNode canon_a = b_node.rc();
        const OrientNode canon_b = a_node.rc();
        a_node = canon_a;
        b_node = canon_b;
        if (!gap_seq.empty()) gap_seq = rev_comp_str(gap_seq);
    }

    local_evidences.push_back(BridgeEvidence{
        BridgePairKey{a_node.u, a_node.dir, b_node.u, b_node.dir},
        static_cast<int16_t>(best_gap),
        std::move(gap_seq)
    });

    const int64_t shared_beg = rc_cand.boundary_in_r;
    const int64_t shared_end = lc.boundary_in_r;
    if (graph.nodes[lc.u].cov >= MIN_CORR_COV && lc.mm_cnt > 0u) {
        for (uint8_t mi = 0u; mi < lc.mm_cnt; ++mi) {
            const auto& m = lc.mms[mi];
            if (best_gap < 0 &&
                static_cast<int64_t>(m.rel_pos) >= shared_beg &&
                static_cast<int64_t>(m.rel_pos) < shared_end) {
                const uint8_t b_ref = orient_base_2bit(
                    graph.nodes[rc_cand.u].seq, rc_cand.d,
                    rc_cand.off + static_cast<int64_t>(m.rel_pos)
                );
                if (b_ref != m.new_b2) continue;
            }
            local_fixes.push_back(PendingFix{
                slot, static_cast<uint16_t>(m.rel_pos), m.orig_b2, m.new_b2
            });
        }
    }
    if (graph.nodes[rc_cand.u].cov >= MIN_CORR_COV && rc_cand.mm_cnt > 0u) {
        for (uint8_t mi = 0u; mi < rc_cand.mm_cnt; ++mi) {
            const auto& m = rc_cand.mms[mi];
            if (best_gap < 0 &&
                static_cast<int64_t>(m.rel_pos) >= shared_beg &&
                static_cast<int64_t>(m.rel_pos) < shared_end) {
                continue;
            }
            local_fixes.push_back(PendingFix{
                slot, static_cast<uint16_t>(m.rel_pos), m.orig_b2, m.new_b2
            });
        }
    }
    return true;
}

// Verify a candidate base position on a backbone unitig sits strictly inside a globally unique
// single-copy region (17-mers shared with any collapsed/multi-copy repeat are marked ambig in Pass 2).
static inline bool is_node_site_in_unique_region(
    const BidirectedUnitigGraph& graph,
    const FlatRobinHoodMap<uint64_t, SeedLoc>& seed_map,
    uint32_t u,
    uint8_t d,
    int64_t orient_pos
) noexcept {
    const std::string& seq = graph.nodes[u].seq;
    const size_t slen = seq.size();
    if (slen < static_cast<size_t>(SEED_K) || orient_pos < 0 || static_cast<size_t>(orient_pos) >= slen) {
        return false;
    }
    const size_t np = (d == 0u)
        ? static_cast<size_t>(orient_pos)
        : (slen - 1u - static_cast<size_t>(orient_pos));

    const size_t max_start = slen - static_cast<size_t>(SEED_K);
    const size_t p_left = (np >= static_cast<size_t>(SEED_K - 1)) ? (np - static_cast<size_t>(SEED_K - 1)) : 0u;
    const size_t p_mid = (np >= static_cast<size_t>(SEED_K / 2))
        ? std::min(np - static_cast<size_t>(SEED_K / 2), max_start)
        : 0u;
    const size_t p_right = std::min(np, max_start);
    const KmerCodec<uint64_t> codec(SEED_K);
    const size_t starts[3] = {p_left, p_mid, p_right};
    for (size_t st : starts) {
        uint64_t fwd = 0ULL;
        if (!codec.encode(seq, st, fwd)) return false;
        const uint64_t rc = codec.rev_comp(fwd);
        const uint64_t ck = (rc < fwd) ? rc : fwd;
        const SeedLoc* loc = seed_map.find_by_hash(ck, splitmix64(ck));
        if (loc == nullptr || loc->ambig != 0u || loc->u != u) return false;
    }
    return true;
}

// Case 1: Single-copy backbone anchored error correction (1..3 mm, <=4% divergence).
// Requires hit_cnt >= 2, unique-seed span >= 20 bp, non-collapsed single-copy coverage,
// and site-level unique 17-mer verification so paralog/REP SNPs are never overwritten.
static inline void try_correct_single_backbone(
    const BidirectedUnitigGraph& graph,
    const FlatRobinHoodMap<uint64_t, SeedLoc>& seed_map,
    double collapsed_rep_cov,
    uint32_t slot,
    const std::string& rseq,
    const std::vector<AnchorCluster>& clusters,
    std::vector<PendingFix>& local_fixes
) {
    size_t best_ci = 0u;
    for (size_t ci = 1u; ci < clusters.size(); ++ci) {
        const auto& c = clusters[ci];
        const auto& b = clusters[best_ci];
        const uint32_t c_span = c.max_rp - c.min_rp;
        const uint32_t b_span = b.max_rp - b.min_rp;
        if (c.hit_cnt > b.hit_cnt || (c.hit_cnt == b.hit_cnt && c_span > b_span)) {
            best_ci = ci;
        }
    }

    const auto& best = clusters[best_ci];
    if (best.hit_cnt < 2u || (best.max_rp - best.min_rp) < MIN_CASE1_SPAN) return;

    const auto& bnode = graph.nodes[best.u];
    if (bnode.cov < MIN_CORR_COV || bnode.cov >= collapsed_rep_cov) return;

    const int64_t rlen_i64 = static_cast<int64_t>(rseq.size());
    const int64_t bnlen = static_cast<int64_t>(bnode.seq.size());
    const int64_t ov_beg = std::max<int64_t>(0, -best.off);
    const int64_t ov_end = std::min<int64_t>(rlen_i64, bnlen - best.off);
    const int64_t ov_len = ov_end - ov_beg;
    if (ov_len < MIN_CASE1_OV) return;

    // Reject competing multi-hit alignments overlapping beyond normal DBG (k-1) adjacency
    // (also catches same-node offset shifts from local 1-bp indels).
    const int64_t adj_ov = std::max<int64_t>(0, static_cast<int64_t>(graph.k - 1));
    for (size_t ci = 0u; ci < clusters.size(); ++ci) {
        if (ci == best_ci) continue;
        const auto& oc = clusters[ci];
        if (oc.hit_cnt < 2u) continue;
        const int64_t onlen = static_cast<int64_t>(graph.nodes[oc.u].seq.size());
        const int64_t o_beg = std::max<int64_t>(0, -oc.off);
        const int64_t o_end = std::min<int64_t>(rlen_i64, onlen - oc.off);
        const int64_t inter = std::min(ov_end, o_end) - std::max(ov_beg, o_beg);
        if ((oc.u == best.u && inter >= 1) || inter > adj_ov) {
            return;
        }
    }

    std::array<BaseMismatch, 3> mms{};
    const int mm = collect_overlap_mismatches(
        rseq, bnode.seq, best.d, best.off, ov_beg, ov_end, 3, mms
    );
    if (mm >= 1 && mm <= 3 && static_cast<double>(mm) <= 0.04 * static_cast<double>(ov_len)) {
        for (int mi = 0; mi < mm; ++mi) {
            const auto& m = mms[static_cast<size_t>(mi)];
            const int64_t orient_pos = best.off + static_cast<int64_t>(m.rel_pos);
            if (!is_node_site_in_unique_region(graph, seed_map, best.u, best.d, orient_pos)) {
                continue;
            }
            local_fixes.push_back(PendingFix{
                slot, static_cast<uint16_t>(m.rel_pos), m.orig_b2, m.new_b2
            });
        }
    }
}

// Aggregate dead-end bridge evidence, enforce bilateral 3x dominance on physical dead-end ports,
// and emit deterministic majority-vote consensus bridge sequences.
static inline void emit_consensus_bridges(
    const BidirectedUnitigGraph& graph,
    std::vector<BridgeEvidence>& all_evidences,
    std::vector<std::string>& bridge_seqs_out
) {
    if (all_evidences.empty()) return;

    std::sort(all_evidences.begin(), all_evidences.end(),
        [](const BridgeEvidence& x, const BridgeEvidence& y) {
            if (!(x.key == y.key)) return x.key < y.key;
            if (x.gap != y.gap) return x.gap < y.gap;
            return x.gap_seq < y.gap_seq;
        });

    struct PairGroup {
        BridgePairKey key{};
        size_t beg = 0;
        size_t end = 0;
        size_t count() const noexcept { return end - beg; }
    };

    std::vector<PairGroup> groups;
    for (size_t i = 0; i < all_evidences.size(); ) {
        size_t j = i + 1u;
        while (j < all_evidences.size() && all_evidences[j].key == all_evidences[i].key) ++j;
        groups.push_back(PairGroup{all_evidences[i].key, i, j});
        i = j;
    }

    // Track top-1 and top-2 bridge support counts per physical 3' dead-end port.
    // A bridge (A -> B) connects physical 3' port A and physical 3' port B.rc() (B's 5' end).
    const size_t n_ports = graph.nodes.size() * 2u;
    std::vector<size_t> port_top1(n_ports, 0u);
    std::vector<size_t> port_top2(n_ports, 0u);

    auto record_port_vote = [&](size_t port_idx, size_t cnt) {
        if (port_idx >= n_ports) return;
        if (cnt > port_top1[port_idx]) {
            port_top2[port_idx] = port_top1[port_idx];
            port_top1[port_idx] = cnt;
        } else if (cnt > port_top2[port_idx]) {
            port_top2[port_idx] = cnt;
        }
    };

    for (const auto& grp : groups) {
        const OrientNode a{grp.key.au, grp.key.ad};
        const OrientNode b{grp.key.bu, grp.key.bd};
        const size_t cnt = grp.count();
        record_port_vote(graph.idx_of(a), cnt);
        record_port_vote(graph.idx_of(b.rc()), cnt);
    }

    for (const auto& grp : groups) {
        const size_t total_votes = grp.count();
        if (total_votes < 2u) continue;

        const OrientNode a{grp.key.au, grp.key.ad};
        const OrientNode b{grp.key.bu, grp.key.bd};
        const size_t pa = graph.idx_of(a);
        const size_t pb = graph.idx_of(b.rc());
        if (pa >= n_ports || pb >= n_ports) continue;

        // Bilateral dominance guard: must be strict winner and >= 3x runner-up on both dead-end ports.
        if (total_votes != port_top1[pa] || total_votes < 3u * port_top2[pa]) continue;
        if (total_votes != port_top1[pb] || total_votes < 3u * port_top2[pb]) continue;

        // Mode gap length check: >= 2 votes and >= 75% agreement within the pair.
        int16_t mode_gap = 0;
        size_t mode_votes = 0u;
        for (size_t i = grp.beg; i < grp.end; ) {
            size_t j = i + 1u;
            while (j < grp.end && all_evidences[j].gap == all_evidences[i].gap) ++j;
            const size_t v = j - i;
            if (v > mode_votes) {
                mode_votes = v;
                mode_gap = all_evidences[i].gap;
            }
            i = j;
        }
        if (mode_votes < 2u || mode_votes * 4u < total_votes * 3u) continue;

        const std::string seq_a = graph.orient_seq(a);
        const std::string seq_b = graph.orient_seq(b);
        const size_t len_a = seq_a.size();
        const size_t len_b = seq_b.size();
        if (len_a < MIN_NODE_LEN || len_b < MIN_NODE_LEN) continue;

        if (mode_gap > 0) {
            const size_t glen = static_cast<size_t>(mode_gap);
            std::string gap_cons(glen, 'N');
            bool cons_ok = true;
            for (size_t pos = 0; pos < glen; ++pos) {
                std::array<size_t, 4> base_votes{0u, 0u, 0u, 0u};
                size_t valid_votes = 0u;
                for (size_t ei = grp.beg; ei < grp.end; ++ei) {
                    const auto& ev = all_evidences[ei];
                    if (ev.gap != mode_gap || ev.gap_seq.size() != glen) continue;
                    const uint8_t b2 = char_to_2bit(ev.gap_seq[pos]);
                    if (b2 < 4u) {
                        base_votes[b2]++;
                        valid_votes++;
                    }
                }
                size_t best_v = 0u;
                uint8_t best_b = 0u;
                for (uint8_t b2 = 0u; b2 < 4u; ++b2) {
                    if (base_votes[b2] > best_v) {
                        best_v = base_votes[b2];
                        best_b = b2;
                    }
                }
                if (valid_votes < 2u || best_v * 5u < valid_votes * 3u) {
                    cons_ok = false;
                    break;
                }
                gap_cons[pos] = bit2_to_char(best_b);
            }
            if (!cons_ok) continue;

            const size_t flank_a = std::min<size_t>(len_a, BRIDGE_FLANK_LEN);
            const size_t flank_b = std::min<size_t>(len_b, BRIDGE_FLANK_LEN);
            std::string bridge;
            bridge.reserve(flank_a + glen + flank_b);
            bridge.append(seq_a, len_a - flank_a, flank_a);
            bridge.append(gap_cons);
            bridge.append(seq_b, 0u, flank_b);
            bridge_seqs_out.push_back(std::move(bridge));
        } else {
            const size_t ov = static_cast<size_t>(-mode_gap);
            if (!verify_negative_gap_overlap(graph, a, b, ov)) continue;
            const size_t flank_a = std::min<size_t>(len_a, BRIDGE_FLANK_LEN);
            const size_t flank_b = std::min<size_t>(len_b - ov, BRIDGE_FLANK_LEN);
            std::string bridge;
            bridge.reserve(flank_a + flank_b);
            bridge.append(seq_a, len_a - flank_a, flank_a);
            bridge.append(seq_b, ov, flank_b);
            bridge_seqs_out.push_back(std::move(bridge));
        }
    }
}

} // namespace detail_graph_ec

class GraphGuidedCorrector {
public:
    static inline GraphEcReport correct_and_bridge_from_graph(
        ReadPairPool& pool,
        const BidirectedUnitigGraph& graph,
        int threads,
        const std::string& mode = "isolate",
        const std::vector<uint64_t>* skip_indel_slots = nullptr
    ) {
        GraphEcReport report;
        if (mode != "isolate" || !pool.loaded || pool.slot_count() == 0u || graph.nodes.empty()) {
            return report;
        }

        const int eff_threads = std::max(1, threads);
        const size_t n_nodes = graph.nodes.size();
        const bool has_adj = (graph.out_adj.size() >= n_nodes * 2u);

        const double base_cov = detail_graph_ec::compute_single_copy_base_cov(graph);
        const double collapsed_rep_cov = (base_cov > 0.0) ? (1.65 * base_cov) : 1e30;

        // Build global unique 17-mer seed index (single-copy nodes only; collapsed repeats & plasmids marked ambig).
        FlatRobinHoodMap<uint64_t, detail_graph_ec::SeedLoc> seed_map(64u, 0.72f);
        if (detail_graph_ec::build_unique_seed_index(graph, collapsed_rep_cov, seed_map) == 0u) {
            return report;
        }

        // Precompute dead-end flags for O(1) lookup in the parallel read scan.
        std::vector<uint8_t> is_dead_out(n_nodes * 2u, 0u);
        std::vector<uint8_t> is_dead_in(n_nodes * 2u, 0u);
        if (has_adj) {
            for (size_t u_idx = 0; u_idx < n_nodes; ++u_idx) {
                if (u_idx > static_cast<size_t>(UINT32_MAX)) break;
                const auto& nd = graph.nodes[u_idx];
                if (!nd.active || nd.is_circular || nd.cov < detail_graph_ec::MIN_INDEX_COV ||
                    nd.seq.size() < detail_graph_ec::MIN_NODE_LEN) {
                    continue;
                }
                const uint32_t u = static_cast<uint32_t>(u_idx);
                for (uint8_t d = 0u; d < 2u; ++d) {
                    const OrientNode on{u, d};
                    const size_t idx = graph.idx_of(on);
                    if (graph.out_deg(on) == 0) is_dead_out[idx] = 1u;
                    if (graph.in_deg(on) == 0) is_dead_in[idx] = 1u;
                }
            }
        }

        // Ensure skip_indel_slots is sorted for safe binary_search.
        std::vector<uint64_t> sorted_skip_copy;
        const std::vector<uint64_t>* skip_ptr = nullptr;
        if (skip_indel_slots != nullptr && !skip_indel_slots->empty()) {
            if (std::is_sorted(skip_indel_slots->begin(), skip_indel_slots->end())) {
                skip_ptr = skip_indel_slots;
            } else {
                sorted_skip_copy = *skip_indel_slots;
                std::sort(sorted_skip_copy.begin(), sorted_skip_copy.end());
                skip_ptr = &sorted_skip_copy;
            }
        }

        const size_t n_slots = pool.slot_count();
        std::vector<std::vector<detail_graph_ec::PendingFix>> thread_fixes(static_cast<size_t>(eff_threads));
        std::vector<std::vector<detail_graph_ec::BridgeEvidence>> thread_evidences(static_cast<size_t>(eff_threads));

        // Phase 1: Parallel read-only scan over the read pool (zero data races).
        #pragma omp parallel num_threads(eff_threads)
        {
            const int tid = omp_get_thread_num();
            auto& local_fixes = thread_fixes[static_cast<size_t>(tid)];
            auto& local_evidences = thread_evidences[static_cast<size_t>(tid)];

            const KmerCodec<uint64_t> codec(detail_graph_ec::SEED_K);
            std::string rseq;
            std::vector<detail_graph_ec::SeedHit> hits;
            std::vector<detail_graph_ec::AnchorCluster> clusters;
            std::vector<detail_graph_ec::BridgeAnchorCand> left_cands;
            std::vector<detail_graph_ec::BridgeAnchorCand> right_cands;
            hits.reserve(64u);
            clusters.reserve(16u);
            left_cands.reserve(8u);
            right_cands.reserve(8u);

            #pragma omp for schedule(static, 2048)
            for (int64_t slot_i = 0; slot_i < static_cast<int64_t>(n_slots); ++slot_i) {
                const size_t slot = static_cast<size_t>(slot_i);
                if (slot > static_cast<size_t>(std::numeric_limits<uint32_t>::max())) continue;
                if (skip_ptr != nullptr &&
                    std::binary_search(skip_ptr->begin(), skip_ptr->end(), static_cast<uint64_t>(slot))) {
                    continue;
                }

                const size_t rlen = pool.seq_len(slot);
                if (rlen < detail_graph_ec::MIN_READ_LEN ||
                    rlen > static_cast<size_t>(std::numeric_limits<uint16_t>::max())) {
                    continue;
                }
                if (pool.has_n_in_slot(slot)) continue;

                pool.decode_slot_into(slot, rseq);
                if (rseq.size() != rlen) continue;

                // Roll canonical 17-mers across the read, aborting immediately on any N/invalid base.
                hits.clear();
                uint64_t fwd = 0ULL;
                uint64_t rc = 0ULL;
                int run_len = 0;
                bool has_invalid = false;
                const size_t last_rp = rlen - static_cast<size_t>(detail_graph_ec::SEED_K);

                for (size_t i = 0; i < rlen; ++i) {
                    const uint8_t b = char_to_2bit(rseq[i]);
                    if (b == 0xFFu) {
                        has_invalid = true;
                        break;
                    }
                    if (run_len < detail_graph_ec::SEED_K - 1) {
                        fwd = codec.shift_left(fwd, b);
                        ++run_len;
                        continue;
                    }
                    if (run_len == detail_graph_ec::SEED_K - 1) {
                        fwd = codec.shift_left(fwd, b);
                        rc = codec.rev_comp(fwd);
                        run_len = detail_graph_ec::SEED_K;
                    } else {
                        codec.shift_left_pair(fwd, rc, b);
                    }

                    const size_t rp = i + 1u - static_cast<size_t>(detail_graph_ec::SEED_K);
                    if ((rp % detail_graph_ec::QUERY_STRIDE) != 0u && rp != last_rp) continue;

                    const uint8_t r_is_rc = (rc < fwd) ? 1u : 0u;
                    const uint64_t ck = r_is_rc ? rc : fwd;
                    const detail_graph_ec::SeedLoc* loc = seed_map.find_by_hash(ck, splitmix64(ck));
                    if (loc == nullptr || loc->ambig != 0u) continue;

                    // Unified coordinate: rseq[p] aligns to orient_seq({u, d})[off + p].
                    const uint8_t d = (r_is_rc == loc->is_rc) ? 0u : 1u;
                    const int64_t nlen = static_cast<int64_t>(graph.nodes[loc->u].seq.size());
                    const int64_t orient_pos = (d == 0u)
                        ? static_cast<int64_t>(loc->pos)
                        : (nlen - static_cast<int64_t>(detail_graph_ec::SEED_K) - static_cast<int64_t>(loc->pos));
                    const int64_t off = orient_pos - static_cast<int64_t>(rp);
                    hits.push_back(detail_graph_ec::SeedHit{loc->u, d, off, static_cast<uint32_t>(rp)});
                }
                if (has_invalid || hits.empty()) continue;

                // Group hits by identical (u, d, off) alignment diagonal.
                std::sort(hits.begin(), hits.end(),
                    [](const detail_graph_ec::SeedHit& x, const detail_graph_ec::SeedHit& y) {
                        if (x.u != y.u) return x.u < y.u;
                        if (x.d != y.d) return x.d < y.d;
                        if (x.off != y.off) return x.off < y.off;
                        return x.rp < y.rp;
                    });

                clusters.clear();
                for (size_t i = 0; i < hits.size(); ) {
                    size_t j = i + 1u;
                    while (j < hits.size() &&
                           hits[j].u == hits[i].u &&
                           hits[j].d == hits[i].d &&
                           hits[j].off == hits[i].off) {
                        ++j;
                    }
                    clusters.push_back(detail_graph_ec::AnchorCluster{
                        hits[i].u,
                        hits[i].d,
                        hits[i].off,
                        static_cast<uint32_t>(j - i),
                        hits[i].rp,
                        hits[j - 1u].rp
                    });
                    i = j;
                }

                const uint32_t slot32 = static_cast<uint32_t>(slot);
                if (has_adj && clusters.size() >= 2u &&
                    detail_graph_ec::try_collect_dead_end_bridge(
                        graph, is_dead_out, is_dead_in, slot32, rseq, clusters,
                        left_cands, right_cands, local_evidences, local_fixes)) {
                    continue;
                }

                detail_graph_ec::try_correct_single_backbone(
                    graph, seed_map, collapsed_rep_cov, slot32, rseq, clusters, local_fixes
                );
            }
        }

        // Phase 2: Deterministically merge and apply queued base corrections to the read pool.
        size_t total_fixes = 0u;
        size_t total_evidences = 0u;
        for (int t = 0; t < eff_threads; ++t) {
            total_fixes += thread_fixes[static_cast<size_t>(t)].size();
            total_evidences += thread_evidences[static_cast<size_t>(t)].size();
        }

        if (total_fixes > 0u) {
            std::vector<detail_graph_ec::PendingFix> all_fixes;
            all_fixes.reserve(total_fixes);
            for (int t = 0; t < eff_threads; ++t) {
                auto& fv = thread_fixes[static_cast<size_t>(t)];
                all_fixes.insert(all_fixes.end(), fv.begin(), fv.end());
                fv.clear();
                fv.shrink_to_fit();
            }
            std::sort(all_fixes.begin(), all_fixes.end(),
                [](const detail_graph_ec::PendingFix& a, const detail_graph_ec::PendingFix& b) {
                    if (a.slot != b.slot) return a.slot < b.slot;
                    return a.rel_pos < b.rel_pos;
                });

            report.orig_bases.reserve(all_fixes.size());
            uint32_t prev_slot = std::numeric_limits<uint32_t>::max();
            uint16_t prev_pos = std::numeric_limits<uint16_t>::max();
            bool have_prev = false;

            for (const auto& fx : all_fixes) {
                if (have_prev && fx.slot == prev_slot && fx.rel_pos == prev_pos) continue;
                const uint64_t base_off = pool.base_offsets[fx.slot];
                pool.set_base_2bit_at(base_off + static_cast<uint64_t>(fx.rel_pos), fx.new_b2, 3u);
                report.orig_bases.push_back(HighQOrigBase{fx.slot, fx.rel_pos, fx.orig_b2});
                report.bases_corrected++;
                if (!have_prev || fx.slot != prev_slot) {
                    report.reads_corrected++;
                }
                prev_slot = fx.slot;
                prev_pos = fx.rel_pos;
                have_prev = true;
            }
        }

        // Phase 3: Merge dead-end bridge evidence and emit consensus bridge sequences.
        if (total_evidences > 0u) {
            std::vector<detail_graph_ec::BridgeEvidence> all_evidences;
            all_evidences.reserve(total_evidences);
            for (int t = 0; t < eff_threads; ++t) {
                auto& ev = thread_evidences[static_cast<size_t>(t)];
                for (auto& item : ev) all_evidences.push_back(std::move(item));
                ev.clear();
                ev.shrink_to_fit();
            }
            detail_graph_ec::emit_consensus_bridges(graph, all_evidences, report.bridge_seqs);
            report.bridges_emitted = report.bridge_seqs.size();
        }

        return report;
    }
};

} // namespace ngcs_v2

#endif // NGCS_GRAPH_GUIDED_EC_HPP
