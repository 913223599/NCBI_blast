// -*- coding: utf-8 -*-
#include "deadend_local_assembler.hpp"

#include <algorithm>
#include <cmath>
#include <queue>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>

#include <omp.h>

namespace ngcs_v2 {

namespace {

// Count mapped FR PE pairs bridging ep1 -> ep2 compatible with target_gap, and track competing arms.
inline void inspect_deadend_pe_links(
    const BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    OrientNode ep1,
    OrientNode ep2,
    double target_gap,
    size_t& out_match_pairs,
    size_t& out_best_other_pairs
) {
    out_match_pairs = 0u;
    out_best_other_pairs = 0u;
    if (!rps.has_r2 || rps.mappings.empty() || !rps.ins.estimated) return;
    const double ol = static_cast<double>(g.overlap);
    const double edge_win = rps.ins.mu + 2.5 * rps.ins.sigma;
    const double tol = std::max(80.0, 2.5 * rps.ins.sigma);
    const uint64_t ep2k = DeadEndLocalAssembler::port_key(ep2);
    std::unordered_map<uint64_t, size_t> other_cnt;

    auto calc_dist_end = [&](uint32_t slot) -> double {
        const auto& m = rps.mappings[slot];
        if (m.path_len == 0u) return -1.0;
        const OrientNode* p = rps.path_data(slot);
        if (p[0].u >= g.nodes.size()) return -1.0;
        double d = static_cast<double>(g.nodes[p[0].u].seq.size()) - static_cast<double>(m.start_off);
        for (size_t j = 1u; j < static_cast<size_t>(m.path_len); ++j) {
            if (p[j].u >= g.nodes.size()) return -1.0;
            size_t lj = g.nodes[p[j].u].seq.size();
            d += static_cast<double>(lj > static_cast<size_t>(ol) ? (lj - static_cast<size_t>(ol)) : 0u);
        }
        return d;
    };

    for (uint32_t slot : rps.slots_for_node(ep1.u)) {
        if (!rps.is_unique(slot) || rps.mappings[slot].mm > 1u) continue;
        const auto& m = rps.mappings[slot];
        if (m.path_len == 0u) continue;
        const OrientNode* p1 = rps.path_data(slot);
        if (p1[m.path_len - 1u] != ep1) continue;
        double d1 = calc_dist_end(slot);
        if (d1 < 0.0 || d1 > edge_win) continue;

        uint32_t mate = slot ^ 1u;
        if (mate >= rps.mappings.size() || !rps.is_unique(mate) || rps.mappings[mate].mm > 1u) continue;
        const auto& mm = rps.mappings[mate];
        if (mm.path_len == 0u) continue;
        const OrientNode* p2 = rps.path_data(mate);
        OrientNode t_ep = p2[mm.path_len - 1u];
        if (t_ep == ep1) continue;
        double d2 = calc_dist_end(mate);
        if (d2 < 0.0 || d2 > edge_win) continue;
        const double est_gap = rps.ins.mu - d1 - d2;
        const uint64_t tk = DeadEndLocalAssembler::port_key(t_ep);
        if (tk == ep2k) {
            if (std::fabs(est_gap - target_gap) <= tol) out_match_pairs++;
        } else if (t_ep.u != ep1.u && t_ep.u != ep2.u &&
                   est_gap >= -static_cast<double>(g.k) - 40.0 && est_gap <= rps.ins.mu + rps.ins.sigma) {
            other_cnt[tk]++;
        }
    }
    for (const auto& kv : other_cnt) {
        if (kv.second > out_best_other_pairs) out_best_other_pairs = kv.second;
    }
}

inline bool has_pe_support_for_gap(
    const BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    OrientNode ep1,
    OrientNode ep2,
    double target_gap
) {
    size_t match_p = 0u, other_p = 0u;
    inspect_deadend_pe_links(g, rps, ep1, ep2, target_gap, match_p, other_p);
    return match_p >= 1u;
}

inline bool has_bilateral_pe_conflict(
    const BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    OrientNode ep1,
    OrientNode ep2,
    double target_gap
) {
    size_t m1 = 0u, o1 = 0u, m2 = 0u, o2 = 0u;
    inspect_deadend_pe_links(g, rps, ep1, ep2, target_gap, m1, o1);
    inspect_deadend_pe_links(g, rps, ep2, ep1, target_gap, m2, o2);
    const size_t m_tot = m1 + m2;
    const size_t o_max = std::max(o1, o2);
    return (o_max >= 3u && o_max >= 2u * m_tot) || (m1 == 0u && o1 >= 3u) || (m2 == 0u && o2 >= 3u);
}

// Wave 17.4b: Detect a dead-end short-tip brush where every outgoing edge of a long trunk endpoint
// terminates immediately in a short closed dead-end tip (len < 2*k, in_deg == 1, out_deg == 0).
inline bool is_short_tip_brush(const BidirectedUnitigGraph& g, OrientNode ep) {
    const auto& nx_list = g.outs(ep);
    if (nx_list.size() < 2u) return false;
    const size_t brush_len_cap = static_cast<size_t>(std::max(2 * g.k, 150));
    for (const auto& nx : nx_list) {
        if (nx.u == ep.u || nx.u >= g.nodes.size()) return false;
        const auto& nd = g.nodes[nx.u];
        if (!nd.active || nd.is_circular || nd.seq.size() >= brush_len_cap) return false;
        if (g.out_deg(nx) != 0 || g.in_deg(nx) != 1) return false;
    }
    return true;
}

inline void deactivate_short_tip_brush(BidirectedUnitigGraph& g, OrientNode ep, uint32_t protect_u) {
    if (!is_short_tip_brush(g, ep)) return;
    auto nx_copy = g.outs(ep);
    for (const auto& nx : nx_copy) {
        if (nx.u != ep.u && nx.u != protect_u && nx.u < g.nodes.size() && g.nodes[nx.u].active) {
            g.deactivate_node(nx.u);
        }
    }
}

} // namespace

size_t DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
    BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const ReadPairPool* pool,
    const MergeReport* merged_pool,
    int threads,
    const std::string& mode
) {
    if (pool == nullptr || !pool->loaded) return 0u;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const size_t min_support = is_meta ? 3u : 2u;
    const double cov_lo = is_meta ? 0.55 : 0.40;
    const double cov_hi = is_meta ? 1.80 : 2.50;
    const size_t min_ep_len = static_cast<size_t>(std::max(g.k + 20, 150));
    constexpr int KL = 21;
    constexpr size_t END_WIN = 180u;
    constexpr size_t MIN_FLANK_LEN = 20u;
    constexpr size_t MAX_TRIM = 40u;
    constexpr uint64_t SEED_DUP = UINT64_MAX;
    const int min_signed_gap = -g.k - 40;
    const int n_threads = std::max(1, threads);

    std::vector<OrientNode> dead_ends;
    std::vector<uint8_t> dead_node_mask(g.nodes.size(), 0u);
    for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
        if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
        if (g.nodes[u].seq.size() < min_ep_len) continue;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode ep{u, d};
            if (g.out_deg(ep) == 0) {
                dead_ends.push_back(ep);
                dead_node_mask[u] = 1u;
            } else if (!is_meta && is_short_tip_brush(g, ep)) {
                dead_ends.push_back(ep);
                dead_node_mask[u] = 1u;
                for (const auto& tip : g.outs(ep)) {
                    if (tip.u < dead_node_mask.size()) dead_node_mask[tip.u] = 1u;
                }
            }
        }
    }
    if (dead_ends.size() < 2u) return 0u;

    // Cache oriented tail sequences [len - W, len) for fast alignment & trimming
    std::unordered_map<uint64_t, std::string> ep_tails;
    ep_tails.reserve(dead_ends.size() * 2u);
    std::unordered_map<uint64_t, size_t> ep_full_len;
    ep_full_len.reserve(dead_ends.size() * 2u);

    KmerCodec<uint64_t> codec(KL);
    FlatRobinHoodMap<uint64_t, uint64_t> seed_map(
        std::max<size_t>(1024u, dead_ends.size() * 256u), 0.72f
    );
    for (const auto& ep : dead_ends) {
        const uint64_t epk = port_key(ep);
        std::string s_out = g.orient_seq(ep);
        const size_t full_l = s_out.size();
        const size_t w = std::min(full_l, END_WIN);
        if (w < static_cast<size_t>(KL)) continue;
        std::string tail = s_out.substr(full_l - w);
        ep_full_len[epk] = full_l;
        uint64_t km = 0ULL;
        int valid = 0;
        for (size_t i = 0; i < w; ++i) {
            uint8_t b = char_to_2bit(tail[i]);
            if (b == 0xFFu) { km = 0ULL; valid = 0; continue; }
            km = codec.shift_left(km, b);
            if (++valid >= KL) {
                const uint64_t pos_in_tail = static_cast<uint64_t>(i + 1u - static_cast<size_t>(KL));
                const uint64_t dist_from_end = static_cast<uint64_t>(w) - (pos_in_tail + static_cast<uint64_t>(KL));
                // Pack (epk << 16) | dist_from_end; reject duplicate seeds globally across all dead-end tails
                const uint64_t packed = (epk << 16) | (dist_from_end & 0xFFFFULL);
                uint64_t* existing = seed_map.find(km);
                if (!existing) {
                    seed_map.set(km, packed);
                } else if (*existing != packed) {
                    *existing = SEED_DUP;
                }
            }
        }
        ep_tails.emplace(epk, std::move(tail));
    }

    struct EpHit {
        uint64_t epk = 0;
        int64_t delta_tail = 0; // tail_pos = read_pos + delta_tail
        size_t agree = 0;
        size_t trim = 0;
        size_t clean_end_in_r = 0;
        int64_t raw_end_in_r = 0;
        size_t ov_len = 0;
        size_t mm_clean = 0;
    };

    auto match_single_orient = [&](const std::string& rseq, EpHit& out_hit) -> bool {
        const size_t lm = rseq.size();
        if (lm < static_cast<size_t>(KL + 1)) return false;
        uint64_t best_epk = SEED_DUP;
        int64_t best_delta = 0;
        size_t best_agree = 0u;
        struct Cand {
            uint64_t epk;
            int64_t delta;
            size_t agree;
        };
        std::array<Cand, 4> cands{};
        size_t nc = 0u;
        uint64_t km = 0ULL;
        int valid = 0;
        for (size_t i = 0; i < lm; ++i) {
            uint8_t b = char_to_2bit(rseq[i]);
            if (b == 0xFFu) { km = 0ULL; valid = 0; continue; }
            km = codec.shift_left(km, b);
            if (++valid < KL) continue;
            const uint64_t* hp = seed_map.find(km);
            if (!hp || *hp == SEED_DUP) continue;
            const uint64_t epk = (*hp) >> 16;
            const int64_t d_end = static_cast<int64_t>((*hp) & 0xFFFFULL);
            auto it_t = ep_tails.find(epk);
            if (it_t == ep_tails.end()) continue;
            const int64_t tail_l = static_cast<int64_t>(it_t->second.size());
            const int64_t pm = static_cast<int64_t>(i + 1u - static_cast<size_t>(KL));
            const int64_t seed_tail_pos = tail_l - static_cast<int64_t>(KL) - d_end;
            const int64_t delta = seed_tail_pos - pm;

            bool found = false;
            for (size_t ci = 0; ci < nc; ++ci) {
                if (cands[ci].epk == epk) {
                    if (std::abs(cands[ci].delta - delta) <= 2) {
                        cands[ci].agree++;
                    }
                    found = true;
                    break;
                }
            }
            if (!found) {
                if (nc < cands.size()) {
                    cands[nc++] = Cand{epk, delta, 1u};
                } else {
                    return false;
                }
            }
        }
        size_t n_good = 0u;
        for (size_t ci = 0; ci < nc; ++ci) {
            if (cands[ci].agree >= 2u) {
                best_epk = cands[ci].epk;
                best_delta = cands[ci].delta;
                best_agree = cands[ci].agree;
                n_good++;
            }
        }
        if (n_good != 1u || best_epk == SEED_DUP) return false;

        // Locate high-identity core [clean_beg_r, clean_end_r), stripping noisy tails on BOTH ends
        const std::string& tail = ep_tails.at(best_epk);
        const int64_t tail_l = static_cast<int64_t>(tail.size());
        const int64_t ov_lo = std::max<int64_t>(0, -best_delta);
        const int64_t ov_hi = std::min<int64_t>(static_cast<int64_t>(lm), tail_l - best_delta);
        if (ov_hi - ov_lo < static_cast<int64_t>(MIN_FLANK_LEN)) return false;

        int64_t clean_end_r = -1;
        int64_t match_run = 0;
        for (int64_t rp = ov_hi - 1; rp >= ov_lo; --rp) {
            const int64_t tp = rp + best_delta;
            if (rseq[static_cast<size_t>(rp)] == tail[static_cast<size_t>(tp)]) {
                match_run++;
                if (match_run >= 5) {
                    clean_end_r = rp + match_run;
                    break;
                }
            } else {
                match_run = 0;
            }
        }
        if (clean_end_r < 0) return false;

        int64_t clean_beg_r = -1;
        match_run = 0;
        for (int64_t rp = ov_lo; rp < clean_end_r; ++rp) {
            const int64_t tp = rp + best_delta;
            if (rseq[static_cast<size_t>(rp)] == tail[static_cast<size_t>(tp)]) {
                match_run++;
                if (match_run >= 5) {
                    clean_beg_r = rp - (match_run - 1);
                    break;
                }
            } else {
                match_run = 0;
            }
        }
        if (clean_beg_r < 0 || clean_beg_r - ov_lo > 25) return false;

        const int64_t clean_ov = clean_end_r - clean_beg_r;
        if (clean_ov < static_cast<int64_t>(MIN_FLANK_LEN)) return false;

        int64_t mm = 0;
        for (int64_t rp = clean_beg_r; rp < clean_end_r; ++rp) {
            const char rc_ch = rseq[static_cast<size_t>(rp)];
            const char tc_ch = tail[static_cast<size_t>(rp + best_delta)];
            if (rc_ch == 'N' || rc_ch != tc_ch) mm++;
        }
        // Allow <=1 mismatch on 20..39 bp flanks, <=5% on >=40 bp flanks
        const int64_t max_mm = std::max<int64_t>(1, (clean_ov * 5) / 100);
        if (mm > max_mm) return false;

        const int64_t clean_tail_end = clean_end_r + best_delta;
        const int64_t trim = tail_l - clean_tail_end;
        if (trim < 0 || static_cast<size_t>(trim) > MAX_TRIM) return false;

        out_hit.epk = best_epk;
        out_hit.delta_tail = best_delta;
        out_hit.agree = best_agree;
        out_hit.trim = static_cast<size_t>(trim);
        out_hit.clean_end_in_r = static_cast<size_t>(clean_end_r);
        out_hit.raw_end_in_r = tail_l - best_delta;
        out_hit.ov_len = static_cast<size_t>(clean_ov);
        out_hit.mm_clean = static_cast<size_t>(mm);
        return true;
    };

    struct SpanEvidence {
        uint64_t pair_id = 0;
        int raw_gap = 0;
        int raw_end1 = 0;
        size_t trim1 = 0;
        size_t trim2 = 0;
        size_t mm1 = 0;
        size_t mm2 = 0;
        size_t ov1 = 0;
        size_t ov2 = 0;
        std::string read_seq; // canonical orientation matching (k1 -> k2.rc)
    };
    struct PairKeyHash {
        size_t operator()(const std::pair<uint64_t, uint64_t>& p) const noexcept {
            return static_cast<size_t>(splitmix64(p.first ^ splitmix64(p.second + 0x9E3779B97F4A7C15ULL)));
        }
    };
    using EvMap = std::unordered_map<std::pair<uint64_t, uint64_t>, std::vector<SpanEvidence>, PairKeyHash>;

    auto eval_read_candidate = [&](const std::string& seq, uint64_t pair_id, EvMap& local_map) {
        if (seq.size() < 2u * MIN_FLANK_LEN) return;
        EpHit h1;
        if (!match_single_orient(seq, h1)) return;
        const std::string rc_seq = rev_comp_str(seq);
        EpHit h2;
        if (!match_single_orient(rc_seq, h2)) return;
        if (h1.epk == h2.epk) return;

        const int64_t lm = static_cast<int64_t>(seq.size());
        const int64_t raw_end1 = h1.raw_end_in_r;
        const int64_t raw_beg2 = lm - h2.raw_end_in_r;
        const int64_t rgap = raw_beg2 - raw_end1;
        if (rgap < min_signed_gap || rgap > lm) return;

        if (static_cast<int64_t>(h1.clean_end_in_r) < static_cast<int64_t>(MIN_FLANK_LEN) ||
            static_cast<int64_t>(h2.clean_end_in_r) < static_cast<int64_t>(MIN_FLANK_LEN)) {
            return;
        }

        const uint32_t u1 = static_cast<uint32_t>(h1.epk >> 1);
        const uint32_t u2 = static_cast<uint32_t>(h2.epk >> 1);
        if (u1 == u2 && g.nodes[u1].seq.size() < 1000u) return;

        SpanEvidence ev;
        ev.pair_id = pair_id;
        ev.raw_gap = static_cast<int>(rgap);
        if (h1.epk < h2.epk) {
            ev.raw_end1 = static_cast<int>(raw_end1);
            ev.trim1 = h1.trim;
            ev.trim2 = h2.trim;
            ev.mm1 = h1.mm_clean;
            ev.mm2 = h2.mm_clean;
            ev.ov1 = h1.ov_len;
            ev.ov2 = h2.ov_len;
            ev.read_seq = seq;
            local_map[{h1.epk, h2.epk}].push_back(std::move(ev));
        } else {
            ev.raw_end1 = static_cast<int>(h2.raw_end_in_r);
            ev.trim1 = h2.trim;
            ev.trim2 = h1.trim;
            ev.mm1 = h2.mm_clean;
            ev.mm2 = h1.mm_clean;
            ev.ov1 = h2.ov_len;
            ev.ov2 = h1.ov_len;
            ev.read_seq = rc_seq;
            local_map[{h2.epk, h1.epk}].push_back(std::move(ev));
        }
    };

    const size_t n_slots = pool->slot_count();
    const bool use_merged = (
        pool->has_r2 &&
        merged_pool != nullptr &&
        merged_pool->size() > 0u &&
        merged_pool->pair_to_merged.size() == pool->pair_count()
    );
    const size_t n_pairs = pool->pair_count();

    std::vector<EvMap> t_maps(static_cast<size_t>(n_threads));
    #pragma omp parallel num_threads(n_threads)
    {
        const int tid = omp_get_thread_num();
        auto& lmap = t_maps[static_cast<size_t>(tid)];
        std::string buf;
        buf.reserve(320);

        #pragma omp for schedule(static, 2048)
        for (int64_t s = 0; s < static_cast<int64_t>(n_slots); ++s) {
            const size_t slot = static_cast<size_t>(s);
            if (slot < rps.mappings.size() && rps.is_mapped(slot)) {
                const auto& m = rps.mappings[slot];
                bool near_dead_end = false;
                if (m.path_len == 1u && m.path_off < rps.path_pool.size()) {
                    const uint32_t u0 = rps.path_pool[m.path_off].u;
                    near_dead_end = (u0 < dead_node_mask.size() && dead_node_mask[u0] != 0u &&
                                     (m.start_off <= END_WIN || m.end_off <= END_WIN));
                } else if (m.path_len == 2u && static_cast<size_t>(m.path_off) + 1u < rps.path_pool.size()) {
                    const uint32_t u0 = rps.path_pool[m.path_off].u;
                    const uint32_t u1 = rps.path_pool[m.path_off + 1u].u;
                    near_dead_end = (u0 < dead_node_mask.size() && dead_node_mask[u0] != 0u) ||
                                    (u1 < dead_node_mask.size() && dead_node_mask[u1] != 0u);
                }
                if (!near_dead_end) continue;
            }
            pool->decode_slot_into(slot, buf);
            if (buf.size() < 2u * MIN_FLANK_LEN) continue;
            const uint64_t pid = pool->has_r2 ? (static_cast<uint64_t>(slot) >> 1) : static_cast<uint64_t>(slot);
            eval_read_candidate(buf, pid, lmap);
        }

        if (use_merged) {
            #pragma omp for schedule(static, 2048)
            for (int64_t pi = 0; pi < static_cast<int64_t>(n_pairs); ++pi) {
                const size_t p = static_cast<size_t>(pi);
                const uint32_t midx = merged_pool->pair_to_merged[p];
                if (midx == UINT32_MAX || static_cast<size_t>(midx) >= merged_pool->size()) continue;
                if (p < rps.merged_mappings.size() && rps.has_merged_pair(p)) {
                    const auto& mm = rps.merged_mappings[p];
                    bool near_dead_end = false;
                    if (mm.path_len == 1u && mm.path_off < rps.merged_path_pool.size()) {
                        const uint32_t u0 = rps.merged_path_pool[mm.path_off].u;
                        near_dead_end = (u0 < dead_node_mask.size() && dead_node_mask[u0] != 0u &&
                                         (mm.start_off <= END_WIN || mm.end_off <= END_WIN));
                    } else if (mm.path_len == 2u && static_cast<size_t>(mm.path_off) + 1u < rps.merged_path_pool.size()) {
                        const uint32_t u0 = rps.merged_path_pool[mm.path_off].u;
                        const uint32_t u1 = rps.merged_path_pool[mm.path_off + 1u].u;
                        near_dead_end = (u0 < dead_node_mask.size() && dead_node_mask[u0] != 0u) ||
                                        (u1 < dead_node_mask.size() && dead_node_mask[u1] != 0u);
                    }
                    if (!near_dead_end) continue;
                }
                merged_pool->decode_into(midx, buf);
                if (buf.size() < 2u * MIN_FLANK_LEN) continue;
                eval_read_candidate(buf, static_cast<uint64_t>(p), lmap);
            }
        }
    }

    EvMap all_ev;
    for (auto& lm : t_maps) {
        for (auto& kv : lm) {
            auto& dst = all_ev[kv.first];
            dst.insert(dst.end(), std::make_move_iterator(kv.second.begin()), std::make_move_iterator(kv.second.end()));
        }
    }
    if (all_ev.empty()) return 0u;

    struct DedupStat {
        std::vector<SpanEvidence> evs;
    };
    std::unordered_map<std::pair<uint64_t, uint64_t>, DedupStat, PairKeyHash> dedup_ev;
    std::unordered_map<uint64_t, std::pair<uint64_t, size_t>> best_for, second_for;

    for (auto& kv : all_ev) {
        auto& vec = kv.second;
        std::sort(vec.begin(), vec.end(), [](const SpanEvidence& a, const SpanEvidence& b) {
            if (a.pair_id != b.pair_id) return a.pair_id < b.pair_id;
            return a.raw_gap < b.raw_gap;
        });
        std::vector<SpanEvidence> uniq;
        uniq.reserve(vec.size());
        for (auto& e : vec) {
            if (!uniq.empty() && uniq.back().pair_id == e.pair_id) continue;
            uniq.push_back(std::move(e));
        }
        const size_t cnt = uniq.size();
        // Isolate dual-confirmed single-read rule:
        // (1) 0 mm, >=25 bp flanks, 0 trim, raw_gap <= -12 (exact >=12 bp node overlap), OR
        // (2) 0 mm, >=25 bp flanks, 0 trim, raw_gap in (-12, +80] with >=1 compatible FR PE pair.
        const bool isolate_ov_ok = (
            !is_meta && cnt == 1u &&
            uniq[0].mm1 == 0u && uniq[0].mm2 == 0u &&
            uniq[0].ov1 >= 25u && uniq[0].ov2 >= 25u &&
            uniq[0].trim1 == 0u && uniq[0].trim2 == 0u &&
            uniq[0].raw_gap <= -12
        );
        bool isolate_pe_dual_ok = false;
        if (!is_meta && cnt == 1u && !isolate_ov_ok &&
            uniq[0].mm1 == 0u && uniq[0].mm2 == 0u &&
            uniq[0].ov1 >= 25u && uniq[0].ov2 >= 25u &&
            uniq[0].trim1 == 0u && uniq[0].trim2 == 0u &&
            uniq[0].raw_gap > -12 && uniq[0].raw_gap <= 80) {
            OrientNode t1{static_cast<uint32_t>(kv.first.first >> 1), static_cast<uint8_t>(kv.first.first & 1)};
            OrientNode t2{static_cast<uint32_t>(kv.first.second >> 1), static_cast<uint8_t>(kv.first.second & 1)};
            isolate_pe_dual_ok = has_pe_support_for_gap(g, rps, t1, t2, static_cast<double>(uniq[0].raw_gap));
        }
        if (cnt < min_support && !isolate_ov_ok && !isolate_pe_dual_ok) continue;
        dedup_ev[kv.first].evs = std::move(uniq);

        auto update = [&](uint64_t a, uint64_t b) {
            auto it = best_for.find(a);
            if (it == best_for.end() || cnt > it->second.second) {
                if (it != best_for.end()) second_for[a] = it->second;
                best_for[a] = {b, cnt};
            } else if (!second_for.count(a) || cnt > second_for[a].second) {
                second_for[a] = {b, cnt};
            }
        };
        update(kv.first.first, kv.first.second);
        update(kv.first.second, kv.first.first);
    }

    auto build_gap_consensus = [](
        const std::vector<const SpanEvidence*>& mode_evs,
        int mode_raw_gap,
        size_t trim1,
        size_t trim2,
        std::string& out_seq
    ) -> bool {
        const int eff_gap = mode_raw_gap + static_cast<int>(trim1) + static_cast<int>(trim2);
        if (eff_gap <= 0) {
            out_seq.clear();
            return true;
        }
        out_seq.assign(static_cast<size_t>(eff_gap), 'A');
        size_t agree_total = 0u;
        size_t total_votes = 0u;
        for (int pos = 0; pos < eff_gap; ++pos) {
            std::array<size_t, 4> bc{};
            size_t tot = 0u;
            for (const auto* ep : mode_evs) {
                const int ridx = ep->raw_end1 - static_cast<int>(trim1) + pos;
                if (ridx < 0 || static_cast<size_t>(ridx) >= ep->read_seq.size()) continue;
                uint8_t b = char_to_2bit(ep->read_seq[static_cast<size_t>(ridx)]);
                if (b > 3u) return false;
                bc[b]++;
                tot++;
            }
            if (tot == 0u) return false;
            size_t best_b = 0u;
            for (size_t b = 1u; b < 4u; ++b) {
                if (bc[b] > bc[best_b]) best_b = b;
            }
            out_seq[static_cast<size_t>(pos)] = bit2_to_char(static_cast<uint8_t>(best_b));
            agree_total += bc[best_b];
            total_votes += tot;
        }
        return total_votes > 0u && (agree_total * 10u >= total_votes * 9u);
    };

    // Deterministic key ordering eliminates unordered_map traversal nondeterminism
    std::vector<std::pair<uint64_t, uint64_t>> dedup_keys;
    dedup_keys.reserve(dedup_ev.size());
    for (const auto& kv : dedup_ev) dedup_keys.push_back(kv.first);
    std::sort(dedup_keys.begin(), dedup_keys.end());

    std::unordered_set<uint64_t> used_ep;
    size_t bridged = 0u;
    for (const auto& key_pair : dedup_keys) {
        const uint64_t k1 = key_pair.first;
        const uint64_t k2 = key_pair.second;
        if (used_ep.count(k1) || used_ep.count(k2)) continue;
        if (best_for[k1].first != k2 || best_for[k2].first != k1) continue;
        const auto& evs = dedup_ev.at(key_pair).evs;
        const size_t cnt = evs.size();
        const bool isolate_ov_ok = (
            !is_meta && cnt == 1u &&
            evs[0].mm1 == 0u && evs[0].mm2 == 0u &&
            evs[0].ov1 >= 25u && evs[0].ov2 >= 25u &&
            evs[0].trim1 == 0u && evs[0].trim2 == 0u &&
            evs[0].raw_gap <= -12
        );
        const bool isolate_pe_dual_ok = (
            !is_meta && cnt == 1u && !isolate_ov_ok &&
            evs[0].mm1 == 0u && evs[0].mm2 == 0u &&
            evs[0].ov1 >= 25u && evs[0].ov2 >= 25u &&
            evs[0].trim1 == 0u && evs[0].trim2 == 0u &&
            evs[0].raw_gap > -12 && evs[0].raw_gap <= 80
        );
        if (cnt < min_support && !isolate_ov_ok && !isolate_pe_dual_ok) continue;
        if (second_for.count(k1) && second_for[k1].second * 4u >= cnt) continue;
        if (second_for.count(k2) && second_for[k2].second * 4u >= cnt) continue;

        OrientNode ep1{static_cast<uint32_t>(k1 >> 1), static_cast<uint8_t>(k1 & 1)};
        OrientNode ep2{static_cast<uint32_t>(k2 >> 1), static_cast<uint8_t>(k2 & 1)};
        if (ep1.u >= g.nodes.size() || ep2.u >= g.nodes.size()) continue;
        if (!g.nodes[ep1.u].active || !g.nodes[ep2.u].active) continue;
        if (g.nodes[ep1.u].is_circular || g.nodes[ep2.u].is_circular) continue;
        if (ep1.u == ep2.u && (ep1.dir == ep2.dir || g.nodes[ep1.u].seq.size() < 1000u)) continue;

        double cov_r = g.nodes[ep1.u].cov / std::max(0.1, g.nodes[ep2.u].cov);
        if (cov_r < cov_lo || cov_r > cov_hi) continue;

        // Bucket by trim-invariant geometric raw_gap (mode >= 75%)
        std::unordered_map<int, size_t> gap_hist;
        int mode_raw_gap = 0;
        size_t mode_cnt = 0u;
        for (const auto& e : evs) {
            size_t c = ++gap_hist[e.raw_gap];
            if (c > mode_cnt) {
                mode_cnt = c;
                mode_raw_gap = e.raw_gap;
            }
        }
        if (mode_cnt * 4u < cnt * 3u) continue;

        std::vector<const SpanEvidence*> mode_evs;
        size_t trim1 = 0u;
        size_t trim2 = 0u;
        for (const auto& e : evs) {
            if (e.raw_gap == mode_raw_gap) {
                mode_evs.push_back(&e);
                trim1 = std::max(trim1, e.trim1);
                trim2 = std::max(trim2, e.trim2);
            }
        }
        trim1 = std::min(trim1, MAX_TRIM);
        trim2 = std::min(trim2, MAX_TRIM);
        const int eff_gap = mode_raw_gap + static_cast<int>(trim1) + static_cast<int>(trim2);

        std::string mid_seq;
        if (!build_gap_consensus(mode_evs, mode_raw_gap, trim1, trim2, mid_seq)) continue;
        // Bilateral PE conflict veto across all spanning candidates (including cnt >= 2)
        if (has_bilateral_pe_conflict(g, rps, ep1, ep2, static_cast<double>(eff_gap))) continue;

        OrientNode dst2 = ep2.rc();
        std::string s1 = g.orient_seq(ep1);
        std::string s2 = g.orient_seq(dst2);
        if (s1.size() <= trim1 + static_cast<size_t>(MIN_FLANK_LEN) ||
            s2.size() <= trim2 + static_cast<size_t>(MIN_FLANK_LEN)) {
            continue;
        }
        std::string s1_clean = s1.substr(0u, s1.size() - trim1);
        std::string s2_clean = s2.substr(trim2);
        if (eff_gap < 0) {
            const size_t ov = static_cast<size_t>(-eff_gap);
            if (ov >= s1_clean.size() || ov >= s2_clean.size()) continue;
            size_t mm_ov = 0u;
            for (size_t i = 0u; i < ov; ++i) {
                if (s1_clean[s1_clean.size() - ov + i] != s2_clean[i]) mm_ov++;
            }
            if (mm_ov * 100u > ov * 3u) continue;
        }

        if (ep1.u == ep2.u) {
            deactivate_short_tip_brush(g, ep1, ep1.u);
            deactivate_short_tip_brush(g, ep2, ep1.u);
            if (eff_gap >= 0) {
                if (s1.size() <= trim1 + trim2) continue;
                g.nodes[ep1.u].seq = s1.substr(trim2, s1.size() - trim1 - trim2) + mid_seq;
            } else {
                const size_t ov = static_cast<size_t>(-eff_gap);
                if (s1.size() <= trim1 + trim2 + ov) continue;
                g.nodes[ep1.u].seq = s1.substr(trim2, s1.size() - trim1 - trim2 - ov);
            }
            g.nodes[ep1.u].is_circular = true;
            used_ep.insert(k1);
            used_ep.insert(k2);
            used_ep.insert(port_key(ep1.rc()));
            used_ep.insert(port_key(dst2));
            bridged++;
            continue;
        }

        // Clean any dead-end short-tip brushes hanging off bridged ends before rewiring
        deactivate_short_tip_brush(g, ep1, ep2.u);
        deactivate_short_tip_brush(g, ep2, ep1.u);

        std::vector<OrientNode> preds;
        for (const auto& r_in : g.outs(ep1.rc())) {
            OrientNode p = r_in.rc();
            if (p.u != ep1.u && p.u != ep2.u) preds.push_back(p);
        }
        std::vector<OrientNode> succs;
        for (const auto& nx : g.outs(dst2)) {
            if (nx.u != ep1.u && nx.u != ep2.u) succs.push_back(nx);
        }

        std::string merged_seq;
        if (eff_gap >= 0) {
            merged_seq = s1_clean + mid_seq + s2_clean;
        } else {
            const size_t ov = static_cast<size_t>(-eff_gap);
            merged_seq = s1_clean + s2_clean.substr(ov);
        }

        uint32_t mid_id = static_cast<uint32_t>(g.nodes.size());
        Unitig mu;
        mu.id = mid_id;
        double w1 = static_cast<double>(s1_clean.size());
        double w2 = static_cast<double>(s2_clean.size());
        mu.cov = (g.nodes[ep1.u].cov * w1 + g.nodes[ep2.u].cov * w2) / std::max(1.0, w1 + w2);
        mu.seq = std::move(merged_seq);
        mu.is_circular = false;
        mu.active = true;
        g.deactivate_node(ep1.u);
        g.deactivate_node(ep2.u);
        g.nodes.push_back(std::move(mu));
        g.out_adj.emplace_back();
        g.out_adj.emplace_back();
        OrientNode mn{mid_id, 0};
        for (const auto& p : preds) g.add_edge(p, mn);
        for (const auto& nx : succs) g.add_edge(mn, nx);

        used_ep.insert(k1);
        used_ep.insert(k2);
        used_ep.insert(port_key(ep1.rc()));
        used_ep.insert(port_key(dst2));
        bridged++;
    }
    return bridged;
}

size_t DeadEndLocalAssembler::bridge_dead_ends_by_pe_phasing_consensus(
    BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const ReadPairPool* pool,
    const MergeReport* merged_pool,
    int threads,
    const std::string& mode
) {
    if (!rps.has_r2 || !rps.ins.estimated || pool == nullptr || !pool->loaded) return 0u;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const double cov_lo = is_meta ? 0.65 : 0.45;
    const double cov_hi = is_meta ? 1.55 : 2.25;
    const size_t min_ep_len = is_meta ? 500u : static_cast<size_t>(std::max(2 * g.k, 300));
    const double eff_sigma = std::max(25.0, rps.ins.sigma);
    const double edge_win = std::max(260.0, rps.ins.mu + 2.5 * eff_sigma);
    const size_t max_ov_cap = std::min<size_t>(180u, static_cast<size_t>(std::max(g.k + 40, 120)));
    const double tol_gap = std::max(70.0, 2.2 * eff_sigma);
    const int n_threads = std::max(1, threads);
    constexpr int SK = 21;
    constexpr uint64_t SEED_DUP = UINT64_MAX;

    // 1. Collect active non-circular dead ends (including isolate short-tip brushes)
    std::vector<OrientNode> dead_ends;
    std::vector<uint8_t> dead_node_mask(g.nodes.size(), 0u);
    for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
        if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
        if (g.nodes[u].seq.size() < min_ep_len) continue;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode ep{u, d};
            if (g.out_deg(ep) == 0) {
                dead_ends.push_back(ep);
                dead_node_mask[u] = 1u;
            } else if (!is_meta && is_short_tip_brush(g, ep)) {
                dead_ends.push_back(ep);
                dead_node_mask[u] = 1u;
                for (const auto& tip : g.outs(ep)) {
                    if (tip.u < dead_node_mask.size()) dead_node_mask[tip.u] = 1u;
                }
            }
        }
    }
    if (dead_ends.size() < 2u) return 0u;
    const size_t n_ep = dead_ends.size();

    // 2. Build graph-wide canonical 21-mer frequency table so only globally unique anchors are indexed
    KmerCodec<uint64_t> codec(SK);
    size_t est_k = 0u;
    for (const auto& nd : g.nodes) {
        if (nd.active && nd.seq.size() >= static_cast<size_t>(SK)) {
            est_k += nd.seq.size() - static_cast<size_t>(SK) + 1u;
        }
    }
    FlatRobinHoodMap<uint64_t, uint8_t> k21_freq(
        std::max<size_t>(1024u, est_k + est_k / 3u), 0.72f
    );
    for (const auto& nd : g.nodes) {
        if (!nd.active || nd.seq.size() < static_cast<size_t>(SK)) continue;
        const std::string& s = nd.seq;
        uint64_t fwd = 0ULL, rc = 0ULL;
        int valid = 0;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFFu) { fwd = 0ULL; rc = 0ULL; valid = 0; continue; }
            if (valid < SK) {
                fwd = codec.shift_left(fwd, b);
                if (++valid < SK) continue;
                rc = codec.rev_comp(fwd);
            } else {
                codec.shift_left_pair(fwd, rc, b);
            }
            uint64_t ck = (fwd < rc) ? fwd : rc;
            k21_freq.add_sat_capped(ck, static_cast<uint8_t>(1u), static_cast<uint8_t>(3u));
        }
    }

    // 3. Index globally unique 21-mers in each dead end's outward tail [len - W, len)
    const size_t tail_win = static_cast<size_t>(std::ceil(edge_win)) + 60u;
    std::vector<std::string> ep_tails(n_ep);
    FlatRobinHoodMap<uint64_t, uint64_t> ep_seed_map(
        std::max<size_t>(1024u, n_ep * 256u), 0.72f
    );
    for (size_t ei = 0u; ei < n_ep; ++ei) {
        std::string s_out = g.orient_seq(dead_ends[ei]);
        const size_t w = std::min(s_out.size(), tail_win);
        ep_tails[ei] = s_out.substr(s_out.size() - w);
        const std::string& tail = ep_tails[ei];
        if (tail.size() < static_cast<size_t>(SK)) continue;
        uint64_t fwd = 0ULL, rc = 0ULL;
        int valid = 0;
        for (size_t i = 0; i < tail.size(); ++i) {
            uint8_t b = char_to_2bit(tail[i]);
            if (b == 0xFFu) { fwd = 0ULL; rc = 0ULL; valid = 0; continue; }
            if (valid < SK) {
                fwd = codec.shift_left(fwd, b);
                if (++valid < SK) continue;
                rc = codec.rev_comp(fwd);
            } else {
                codec.shift_left_pair(fwd, rc, b);
            }
            uint64_t ck = (fwd < rc) ? fwd : rc;
            const uint8_t* fp = k21_freq.find(ck);
            if (!fp || *fp != 1u) continue;
            const uint64_t pos_in_tail = static_cast<uint64_t>(i + 1u - static_cast<size_t>(SK));
            const uint64_t dist_from_end = static_cast<uint64_t>(tail.size()) - (pos_in_tail + static_cast<uint64_t>(SK));
            if (dist_from_end > 65000ULL) continue;
            const uint64_t packed = (static_cast<uint64_t>(ei) << 16) | dist_from_end;
            uint64_t* existing = ep_seed_map.find(fwd);
            if (!existing) {
                ep_seed_map.set(fwd, packed);
            } else if (*existing != packed) {
                *existing = SEED_DUP;
            }
        }
    }

    // 5'-clean soft-tail anchoring: allows 3' overhang or strand-specific 3' phasing errors!
    auto anchor_read_5p = [&](const std::string& rseq, uint32_t& out_ei, int64_t& out_d_end) -> bool {
        const size_t lm = rseq.size();
        if (lm < 35u) return false;
        struct Cand {
            uint32_t ei;
            int64_t delta; // tail_pos = read_pos + delta
            uint32_t agree;
        };
        std::array<Cand, 4> cands{};
        size_t nc = 0u;
        uint64_t km = 0ULL;
        int valid = 0;
        for (size_t i = 0; i < lm; ++i) {
            uint8_t b = char_to_2bit(rseq[i]);
            if (b == 0xFFu) { km = 0ULL; valid = 0; continue; }
            km = codec.shift_left(km, b);
            if (++valid < SK) continue;
            const uint64_t* hp = ep_seed_map.find(km);
            if (!hp || *hp == SEED_DUP) continue;
            const uint32_t ei = static_cast<uint32_t>((*hp) >> 16);
            const int64_t d_end = static_cast<int64_t>((*hp) & 0xFFFFULL);
            const int64_t tl = static_cast<int64_t>(ep_tails[ei].size());
            const int64_t pm = static_cast<int64_t>(i + 1u - static_cast<size_t>(SK));
            const int64_t delta = (tl - static_cast<int64_t>(SK) - d_end) - pm;
            bool found = false;
            for (size_t ci = 0; ci < nc; ++ci) {
                if (cands[ci].ei == ei) {
                    if (std::abs(cands[ci].delta - delta) <= 2) cands[ci].agree++;
                    found = true;
                    break;
                }
            }
            if (!found) {
                if (nc < cands.size()) cands[nc++] = Cand{ei, delta, 1u};
                else return false;
            }
        }
        uint32_t best_ei = UINT32_MAX;
        int64_t best_delta = 0;
        size_t n_good = 0u;
        for (size_t ci = 0; ci < nc; ++ci) {
            if (cands[ci].agree >= 2u) {
                best_ei = cands[ci].ei;
                best_delta = cands[ci].delta;
                n_good++;
            }
        }
        if (n_good != 1u || best_ei == UINT32_MAX) return false;

        // Verify clean 5' anchor block (>= 25bp, <= 4% mismatch) without penalizing 3' phasing tail
        const std::string& tail = ep_tails[best_ei];
        const int64_t tl = static_cast<int64_t>(tail.size());
        const int64_t ov_lo = std::max<int64_t>(0, -best_delta);
        const int64_t ov_hi = std::min<int64_t>(static_cast<int64_t>(lm), tl - best_delta);
        if (ov_hi - ov_lo < 25) return false;

        // Find longest high-identity prefix from 5' start (allowing <=3bp 5' soft trim)
        int64_t beg = ov_lo;
        while (beg < ov_hi && beg - ov_lo <= 5 &&
               rseq[static_cast<size_t>(beg)] != tail[static_cast<size_t>(beg + best_delta)]) {
            beg++;
        }
        if (beg - ov_lo > 5 || ov_hi - beg < 25) return false;
        int64_t cur_clean = 0;
        int64_t best_clean = 0;
        int64_t mm_run = 0;
        int64_t consec_mm = 0;
        for (int64_t rp = beg; rp < ov_hi; ++rp) {
            if (rseq[static_cast<size_t>(rp)] == tail[static_cast<size_t>(rp + best_delta)]) {
                consec_mm = 0;
            } else {
                mm_run++;
                if (++consec_mm >= 3) break;
            }
            cur_clean = rp - beg + 1;
            if (cur_clean >= 25 && mm_run * 25 <= cur_clean) {
                best_clean = cur_clean;
            }
        }
        if (best_clean < 25) return false;

        const int64_t d_end = tl - best_delta; // distance from read 5' end to ep end
        if (d_end < 15 || static_cast<double>(d_end) > edge_win) return false;
        out_ei = best_ei;
        out_d_end = d_end;
        return true;
    };

    // 4. Parallel single-pass scan of ReadPairPool to collect phasing-tolerant FR PE links & local reads
    struct PeLinkRec {
        uint32_t pair_id = 0;
        uint32_t ei1 = 0;
        uint32_t ei2 = 0;
        int16_t est_gap = 0;
    };
    struct LocalReadRec {
        uint32_t pair_id = 0;
        uint32_t ref_idx = 0; // slot index or merged_idx
        int16_t d_end = 0;    // distance from oriented read 5' end to ep end
        uint8_t is_merged = 0;
        uint8_t merged_rc = 0;
    };
    struct ThreadData {
        std::vector<PeLinkRec> links;
        std::vector<std::pair<uint32_t, LocalReadRec>> ep_reads;
    };
    std::vector<ThreadData> tdata(static_cast<size_t>(n_threads));

    const size_t n_pairs = pool->pair_count();
    const bool use_merged = (
        merged_pool != nullptr &&
        merged_pool->size() > 0u &&
        merged_pool->pair_to_merged.size() == n_pairs
    );
    const double min_gap_scan = -static_cast<double>(max_ov_cap) - 60.0;
    const double max_gap_scan = rps.ins.mu + eff_sigma;

    #pragma omp parallel num_threads(n_threads)
    {
        const int tid = omp_get_thread_num();
        auto& td = tdata[static_cast<size_t>(tid)];
        std::string r1, r2, mbuf, mbuf_rc;
        r1.reserve(320);
        r2.reserve(320);
        mbuf.reserve(400);

        #pragma omp for schedule(static, 2048)
        for (int64_t pi_i = 0; pi_i < static_cast<int64_t>(n_pairs); ++pi_i) {
            const size_t pi = static_cast<size_t>(pi_i);
            const size_t s1 = pi << 1;
            const size_t s2 = s1 + 1u;

            // Fast skip when BOTH mates are uniquely mapped strictly inside non-dead-end unitigs
            auto mapped_clean_non_dead = [&](size_t sl) noexcept -> bool {
                if (sl >= rps.mappings.size() || !rps.is_unique(sl)) return false;
                const auto& m = rps.mappings[sl];
                if (m.mm > 0u || m.path_len != 1u || m.path_off >= rps.path_pool.size()) return false;
                const uint32_t u0 = rps.path_pool[m.path_off].u;
                return (u0 < dead_node_mask.size() && dead_node_mask[u0] == 0u);
            };
            if (mapped_clean_non_dead(s1) && mapped_clean_non_dead(s2)) continue;

            pool->decode_slot_into(s1, r1);
            pool->decode_slot_into(s2, r2);
            uint32_t ei1 = UINT32_MAX, ei2 = UINT32_MAX;
            int64_t d1 = 0, d2 = 0;
            const bool ok1 = anchor_read_5p(r1, ei1, d1);
            const bool ok2 = anchor_read_5p(r2, ei2, d2);
            if (ok1 && d1 <= 240) {
                td.ep_reads.emplace_back(ei1, LocalReadRec{
                    static_cast<uint32_t>(pi), static_cast<uint32_t>(s1), static_cast<int16_t>(d1), 0u, 0u
                });
            }
            if (ok2 && d2 <= 240) {
                td.ep_reads.emplace_back(ei2, LocalReadRec{
                    static_cast<uint32_t>(pi), static_cast<uint32_t>(s2), static_cast<int16_t>(d2), 0u, 0u
                });
            }
            if (ok1 && ok2 && ei1 != ei2) {
                const double est_gap = rps.ins.mu - static_cast<double>(d1 + d2);
                if (est_gap >= min_gap_scan && est_gap <= max_gap_scan) {
                    const uint32_t a = std::min(ei1, ei2);
                    const uint32_t b = std::max(ei1, ei2);
                    td.links.push_back(PeLinkRec{
                        static_cast<uint32_t>(pi), a, b, static_cast<int16_t>(std::llround(est_gap))
                    });
                }
            }
            if (use_merged && (ok1 || ok2)) {
                const uint32_t midx = merged_pool->pair_to_merged[pi];
                if (midx != UINT32_MAX && static_cast<size_t>(midx) < merged_pool->size() &&
                    !merged_pool->is_periodic_or_indel(midx)) {
                    merged_pool->decode_into(midx, mbuf);
                    uint32_t mei = UINT32_MAX;
                    int64_t md = 0;
                    if (anchor_read_5p(mbuf, mei, md) && md <= 280) {
                        td.ep_reads.emplace_back(mei, LocalReadRec{
                            static_cast<uint32_t>(pi), midx, static_cast<int16_t>(md), 1u, 0u
                        });
                    }
                    mbuf_rc = rev_comp_str(mbuf);
                    if (anchor_read_5p(mbuf_rc, mei, md) && md <= 280) {
                        td.ep_reads.emplace_back(mei, LocalReadRec{
                            static_cast<uint32_t>(pi), midx, static_cast<int16_t>(md), 1u, 1u
                        });
                    }
                }
            }
        }
    }

    // 5. Deterministic reduction of PE links and per-dead-end local reads
    std::vector<std::vector<LocalReadRec>> ep_reads(n_ep);
    struct PairKeyHash {
        size_t operator()(const std::pair<uint32_t, uint32_t>& p) const noexcept {
            return static_cast<size_t>(splitmix64((static_cast<uint64_t>(p.first) << 32) | p.second));
        }
    };
    std::unordered_map<std::pair<uint32_t, uint32_t>, std::vector<int16_t>, PairKeyHash> pair_gaps;
    for (const auto& td : tdata) {
        for (const auto& lk : td.links) {
            pair_gaps[{lk.ei1, lk.ei2}].push_back(lk.est_gap);
        }
        for (const auto& er : td.ep_reads) {
            ep_reads[er.first].push_back(er.second);
        }
    }
    if (pair_gaps.empty()) return 0u;

    for (size_t ei = 0u; ei < n_ep; ++ei) {
        auto& v = ep_reads[ei];
        std::sort(v.begin(), v.end(), [](const LocalReadRec& a, const LocalReadRec& b) {
            if (a.d_end != b.d_end) return a.d_end < b.d_end;
            if (a.pair_id != b.pair_id) return a.pair_id < b.pair_id;
            return a.ref_idx < b.ref_idx;
        });
        if (v.size() > 320u) v.resize(320u);
    }

    // Reciprocal best partner across compatible gap range [-max_ov_cap - 40, +80]
    std::vector<std::pair<uint32_t, size_t>> best_for(n_ep, {UINT32_MAX, 0u});
    std::vector<size_t> second_cnt(n_ep, 0u);
    std::vector<std::pair<uint32_t, uint32_t>> cand_pairs;
    cand_pairs.reserve(pair_gaps.size());
    for (auto& kv : pair_gaps) {
        cand_pairs.push_back(kv.first);
    }
    std::sort(cand_pairs.begin(), cand_pairs.end());

    std::unordered_map<std::pair<uint32_t, uint32_t>, std::vector<int16_t>, PairKeyHash> compat_gaps;
    for (const auto& pk : cand_pairs) {
        const auto& raw_g = pair_gaps.at(pk);
        std::vector<int16_t> cg;
        cg.reserve(raw_g.size());
        for (int16_t gv : raw_g) {
            if (gv >= -static_cast<int>(max_ov_cap) - 40 && gv <= 80) cg.push_back(gv);
        }
        if (cg.empty()) continue;
        std::sort(cg.begin(), cg.end());
        const size_t cnt = cg.size();
        auto upd = [&](uint32_t a, uint32_t b) {
            if (cnt > best_for[a].second) {
                second_cnt[a] = best_for[a].second;
                best_for[a] = {b, cnt};
            } else if (cnt > second_cnt[a]) {
                second_cnt[a] = cnt;
            }
        };
        upd(pk.first, pk.second);
        upd(pk.second, pk.first);
        compat_gaps.emplace(pk, std::move(cg));
    }

    auto decode_local = [&](const LocalReadRec& lr, std::string& out) {
        if (lr.is_merged) {
            merged_pool->decode_into(lr.ref_idx, out);
            if (lr.merged_rc) out = rev_comp_str(out);
        } else {
            pool->decode_slot_into(lr.ref_idx, out);
        }
    };

    // 6. Attempt phasing-tolerant overlap + 5'-weighted pileup consensus closure on locked pairs
    std::unordered_set<uint64_t> used_ep;
    size_t bridged = 0u;
    std::string rbuf;
    rbuf.reserve(400);

    for (const auto& pk : cand_pairs) {
        auto it_cg = compat_gaps.find(pk);
        if (it_cg == compat_gaps.end()) continue;
        const uint32_t ei1 = pk.first;
        const uint32_t ei2 = pk.second;
        if (best_for[ei1].first != ei2 || best_for[ei2].first != ei1) continue;

        const OrientNode ep1 = dead_ends[ei1];
        const OrientNode ep2 = dead_ends[ei2];
        // Strict no-self-circularization guard (protects linear phage ITR ends)
        if (ep1.u == ep2.u) continue;
        const uint64_t k1 = port_key(ep1);
        const uint64_t k2 = port_key(ep2);
        if (used_ep.count(k1) || used_ep.count(k2)) continue;
        if (!g.nodes[ep1.u].active || !g.nodes[ep2.u].active) continue;
        if (g.nodes[ep1.u].is_circular || g.nodes[ep2.u].is_circular) continue;

        const double cov1 = g.nodes[ep1.u].cov;
        const double cov2 = g.nodes[ep2.u].cov;
        const double cov_r = cov1 / std::max(0.1, cov2);
        if (cov_r < cov_lo || cov_r > cov_hi) continue;

        const auto& cg = it_cg->second;
        const size_t n_pe = cg.size();
        const size_t other_max = std::max(second_cnt[ei1], second_cnt[ei2]);
        const double c_pair = 0.5 * (cov1 + cov2);
        const size_t min_pe = is_meta
            ? std::max<size_t>(5u, static_cast<size_t>(std::ceil(0.08 * c_pair)))
            : std::max<size_t>(3u, static_cast<size_t>(std::ceil(0.05 * c_pair)));

        bool require_strict_long_ov = false;
        if (n_pe >= min_pe) {
            if (n_pe < 4u * other_max) continue;
            if (n_pe < 6u && other_max > 1u) continue;
        } else if (!is_meta && n_pe >= 1u && other_max == 0u) {
            require_strict_long_ov = true;
        } else {
            continue;
        }

        const double med_gap = static_cast<double>(cg[n_pe / 2u]);
        // Bilateral non-dead-end PE conflict veto
        if (has_bilateral_pe_conflict(g, rps, ep1, ep2, med_gap)) continue;

        const OrientNode dst2 = ep2.rc();
        const std::string s1 = g.orient_seq(ep1);
        const std::string s2 = g.orient_seq(dst2);
        if (s1.size() < min_ep_len || s2.size() < min_ep_len) continue;
        const size_t L1 = s1.size();
        const size_t L2 = s2.size();
        const size_t max_ov = std::min({max_ov_cap, L1 / 2u, L2 / 2u});

        // Substep C1: collect phasing-tolerant crossing-read gap votes (dedup per pair_id)
        std::unordered_map<int, std::unordered_set<uint32_t>> gap_vote_pids;
        auto scan_crossing_reads = [&](bool from_left) {
            const auto& llist = from_left ? ep_reads[ei1] : ep_reads[ei2];
            for (const auto& lr : llist) {
                decode_local(lr, rbuf);
                const int rlen = static_cast<int>(rbuf.size());
                const int d_e = static_cast<int>(lr.d_end);
                // Only reads reaching near/past the dead end can cross into the opposite end
                if (rlen - d_e < -8) continue;
                int best_g = 0;
                int best_sc = -1000000;
                int sec_sc = -1000000;
                int best_matches = 0;
                int best_ov2 = 0;
                int best_run = 0;

                const int g_lo = std::max(-static_cast<int>(max_ov), static_cast<int>(std::floor(med_gap - tol_gap)));
                const int g_hi = std::min(30, static_cast<int>(std::ceil(med_gap + tol_gap)));
                if (from_left) {
                    for (int g_cand = g_lo; g_cand <= g_hi; ++g_cand) {
                        const int s2_beg_in_r = d_e + g_cand;
                        const int ov_lo = std::max(0, s2_beg_in_r);
                        const int ov_hi = std::min(rlen, s2_beg_in_r + static_cast<int>(L2));
                        const int ov2 = ov_hi - ov_lo;
                        if (ov2 < 18) continue;
                        int m = 0, cur_r = 0, max_r = 0;
                        for (int rp = ov_lo; rp < ov_hi; ++rp) {
                            const int s2p = rp - s2_beg_in_r;
                            if (rbuf[static_cast<size_t>(rp)] == s2[static_cast<size_t>(s2p)]) {
                                m++;
                                if (++cur_r > max_r) max_r = cur_r;
                            } else {
                                cur_r = 0;
                            }
                        }
                        const int sc = 2 * m - 3 * (ov2 - m);
                        if (sc > best_sc) {
                            sec_sc = best_sc;
                            best_sc = sc;
                            best_g = g_cand;
                            best_matches = m;
                            best_ov2 = ov2;
                            best_run = max_r;
                        } else if (sc > sec_sc) {
                            sec_sc = sc;
                        }
                    }
                } else {
                    // Right read reversed into s1->s2 orientation: read's 3' end points left into s1
                    const std::string r_fwd = rev_comp_str(rbuf);
                    for (int g_cand = g_lo; g_cand <= g_hi; ++g_cand) {
                        // s2 starts at 0; r_fwd ends at d_e on s2 -> starts at (d_e - rlen) on s2
                        // s1 ends at -g_cand on s2 -> s1_end_in_rfwd = (-g_cand) - (d_e - rlen) = rlen - d_e - g_cand
                        const int s1_end_in_r = rlen - d_e - g_cand;
                        const int ov_lo = std::max(0, s1_end_in_r - static_cast<int>(L1));
                        const int ov_hi = std::min(rlen, s1_end_in_r);
                        const int ov2 = ov_hi - ov_lo;
                        if (ov2 < 18) continue;
                        int m = 0, cur_r = 0, max_r = 0;
                        for (int rp = ov_lo; rp < ov_hi; ++rp) {
                            const int s1p = static_cast<int>(L1) - s1_end_in_r + rp;
                            if (r_fwd[static_cast<size_t>(rp)] == s1[static_cast<size_t>(s1p)]) {
                                m++;
                                if (++cur_r > max_r) max_r = cur_r;
                            } else {
                                cur_r = 0;
                            }
                        }
                        const int sc = 2 * m - 3 * (ov2 - m);
                        if (sc > best_sc) {
                            sec_sc = best_sc;
                            best_sc = sc;
                            best_g = g_cand;
                            best_matches = m;
                            best_ov2 = ov2;
                            best_run = max_r;
                        } else if (sc > sec_sc) {
                            sec_sc = sc;
                        }
                    }
                }
                if (best_ov2 >= 18 && best_matches >= 14 && best_matches * 100 >= best_ov2 * 72 &&
                    best_run >= 8 && (best_sc - sec_sc) >= 4) {
                    gap_vote_pids[best_g].insert(lr.pair_id);
                }
            }
        };
        scan_crossing_reads(true);
        scan_crossing_reads(false);

        // Substep C2: Kadane phasing-tail-trimmed overlap search over ov in [10, max_ov]
        const size_t min_core = is_meta ? 15u : 8u;
        size_t best_ov = 0u, best_core = 0u, best_mm_core = 0u, best_t1 = 0u, best_t2 = 0u;
        double best_ov_sc = -1e9, sec_ov_sc = -1e9;
        for (size_t ov = 10u; ov <= max_ov; ++ov) {
            if (std::fabs(-static_cast<double>(ov) - med_gap) > tol_gap) continue;
            // Kadane maximum-scoring contiguous core [l, r) inside s1[L1-ov .. L1) vs s2[0 .. ov)
            int cur_s = 0, best_s = 0;
            size_t cur_l = 0u, opt_l = 0u, opt_r = 0u;
            for (size_t i = 0u; i < ov; ++i) {
                const int val = (s1[L1 - ov + i] == s2[i]) ? 2 : -5;
                if (cur_s + val <= 0) {
                    cur_s = 0;
                    cur_l = i + 1u;
                } else {
                    cur_s += val;
                    if (cur_s > best_s) {
                        best_s = cur_s;
                        opt_l = cur_l;
                        opt_r = i + 1u;
                    }
                }
            }
            if (opt_r <= opt_l) continue;
            const size_t t2 = opt_l;
            const size_t t1 = ov - opt_r;
            const size_t core = opt_r - opt_l;
            if (t1 > 35u || t2 > 35u || core < min_core) continue;
            size_t mm_c = 0u;
            for (size_t i = opt_l; i < opt_r; ++i) {
                if (s1[L1 - ov + i] != s2[i]) mm_c++;
            }
            const size_t max_mm_c = (core < 16u) ? 1u : (core * 12u) / 100u;
            if (mm_c > max_mm_c) continue;
            const double sc = static_cast<double>(best_s) - 0.4 * static_cast<double>(t1 + t2);
            if (sc > best_ov_sc) {
                sec_ov_sc = best_ov_sc;
                best_ov_sc = sc;
                best_ov = ov;
                best_core = core;
                best_mm_core = mm_c;
                best_t1 = t1;
                best_t2 = t2;
            } else if (sc > sec_ov_sc) {
                sec_ov_sc = sc;
            }
        }

        bool have_gap = false;
        int chosen_gap = 0;
        if (require_strict_long_ov) {
            if (best_ov >= 35u && best_core >= 35u && best_mm_core <= 1u &&
                best_t1 == 0u && best_t2 == 0u && (best_ov_sc - sec_ov_sc) >= 12.0) {
                have_gap = true;
                chosen_gap = -static_cast<int>(best_ov);
            }
        } else {
            const size_t min_cross_confirm = is_meta ? 4u : 2u;
            if (best_ov > 0u) {
                const int ov_gap = -static_cast<int>(best_ov);
                const size_t ov_votes = gap_vote_pids.count(ov_gap) ? gap_vote_pids[ov_gap].size() : 0u;
                if (best_core >= 18u && best_ov_sc >= 28.0 && (best_ov_sc - sec_ov_sc) >= 8.0) {
                    have_gap = true;
                    chosen_gap = ov_gap;
                } else if (best_core >= min_core && best_ov_sc >= 14.0 && (best_ov_sc - sec_ov_sc) >= 6.0 &&
                           ov_votes >= min_cross_confirm) {
                    have_gap = true;
                    chosen_gap = ov_gap;
                }
            }
            // Substep C3: read-displacement consensus for ultra-short overlaps [0..9] or short gaps [1..25]
            if (!have_gap && !gap_vote_pids.empty()) {
                int mode_g = 0;
                size_t mode_c = 0u, tot_c = 0u;
                for (const auto& kv : gap_vote_pids) {
                    if (kv.first < -static_cast<int>(max_ov) || kv.first > 25) continue;
                    const size_t c = kv.second.size();
                    tot_c += c;
                    if (c > mode_c) {
                        mode_c = c;
                        mode_g = kv.first;
                    }
                }
                const size_t min_mode_votes = is_meta ? 5u : 3u;
                if (mode_c >= min_mode_votes && mode_c * 4u >= tot_c * 3u) {
                    have_gap = true;
                    chosen_gap = mode_g;
                }
            }
        }
        if (!have_gap) continue;

        // Substep D: 5'-weighted (anti-phasing) local pileup consensus across the seam window
        const int64_t L1_i = static_cast<int64_t>(L1);
        const int64_t L2_i = static_cast<int64_t>(L2);
        const int64_t s2_off = L1_i + static_cast<int64_t>(chosen_gap);
        if (s2_off <= 20 || s2_off + L2_i <= L1_i + 20) continue;

        const int64_t win_lo = std::max<int64_t>(0, std::min(L1_i, s2_off) - 16);
        const int64_t win_hi = std::min<int64_t>(s2_off + L2_i, std::max(L1_i, s2_off) + 16);
        if (win_hi <= win_lo) continue;
        const size_t wlen = static_cast<size_t>(win_hi - win_lo);

        std::vector<std::array<double, 4>> votes(wlen, {0.0, 0.0, 0.0, 0.0});
        std::vector<uint32_t> rcov(wlen, 0u);

        // Project left-anchored reads (5' on left -> clean on left, downweighted on 3' phasing tail)
        for (const auto& lr : ep_reads[ei1]) {
            decode_local(lr, rbuf);
            const int64_t rlen = static_cast<int64_t>(rbuf.size());
            const int64_t r_beg = L1_i - static_cast<int64_t>(lr.d_end);
            const int64_t p_lo = std::max(win_lo, r_beg);
            const int64_t p_hi = std::min(win_hi, r_beg + rlen);
            for (int64_t x = p_lo; x < p_hi; ++x) {
                const int64_t j = x - r_beg;
                const uint8_t b = char_to_2bit(rbuf[static_cast<size_t>(j)]);
                if (b > 3u) continue;
                const double frac = static_cast<double>(j) / static_cast<double>(std::max<int64_t>(1, rlen));
                const double w = (frac < 0.50) ? 4.0 : ((frac < 0.75) ? 2.0 : 1.0);
                votes[static_cast<size_t>(x - win_lo)][b] += w;
                rcov[static_cast<size_t>(x - win_lo)]++;
            }
        }
        // Project right-anchored reads (5' on right -> clean on right, downweighted on 3' left tail)
        for (const auto& lr : ep_reads[ei2]) {
            decode_local(lr, rbuf);
            const std::string r_fwd = rev_comp_str(rbuf);
            const int64_t rlen = static_cast<int64_t>(r_fwd.size());
            const int64_t r_end = s2_off + static_cast<int64_t>(lr.d_end);
            const int64_t r_beg = r_end - rlen;
            const int64_t p_lo = std::max(win_lo, r_beg);
            const int64_t p_hi = std::min(win_hi, r_end);
            for (int64_t x = p_lo; x < p_hi; ++x) {
                const int64_t j = x - r_beg;
                const uint8_t b = char_to_2bit(r_fwd[static_cast<size_t>(j)]);
                if (b > 3u) continue;
                const double frac_5p = static_cast<double>(rlen - 1 - j) / static_cast<double>(std::max<int64_t>(1, rlen));
                const double w = (frac_5p < 0.50) ? 4.0 : ((frac_5p < 0.75) ? 2.0 : 1.0);
                votes[static_cast<size_t>(x - win_lo)][b] += w;
                rcov[static_cast<size_t>(x - win_lo)]++;
            }
        }

        // Mild prior from non-tail flanks & consensus verification (strict 0-N!)
        std::string cons_win(wlen, 'A');
        bool cons_ok = true;
        for (size_t wi = 0u; wi < wlen; ++wi) {
            const int64_t x = win_lo + static_cast<int64_t>(wi);
            const bool in_s1 = (x >= 0 && x < L1_i);
            const bool in_s2 = (x >= s2_off && x < s2_off + L2_i);
            if (in_s1 && x < L1_i - 20) {
                uint8_t b1 = char_to_2bit(s1[static_cast<size_t>(x)]);
                if (b1 <= 3u) votes[wi][b1] += 2.0;
            }
            if (in_s2 && x >= s2_off + 20) {
                uint8_t b2 = char_to_2bit(s2[static_cast<size_t>(x - s2_off)]);
                if (b2 <= 3u) votes[wi][b2] += 2.0;
            }
            double tot_w = votes[wi][0] + votes[wi][1] + votes[wi][2] + votes[wi][3];
            size_t best_b = 0u;
            for (size_t b = 1u; b < 4u; ++b) {
                if (votes[wi][b] > votes[wi][best_b]) best_b = b;
            }
            const double best_w = votes[wi][best_b];

            if (!in_s1 && !in_s2) {
                // Positive gap base: require >= 2 covering reads & >= 75% weighted consensus
                if (rcov[wi] < 2u || tot_w <= 0.0 || best_w < 0.75 * tot_w) {
                    cons_ok = false;
                    break;
                }
                cons_win[wi] = bit2_to_char(static_cast<uint8_t>(best_b));
            } else if (in_s1 && in_s2) {
                const char c1 = s1[static_cast<size_t>(x)];
                const char c2 = s2[static_cast<size_t>(x - s2_off)];
                if (c1 == c2) {
                    cons_win[wi] = (tot_w >= 6.0 && best_w >= 0.80 * tot_w)
                        ? bit2_to_char(static_cast<uint8_t>(best_b))
                        : c1;
                } else {
                    if (tot_w > 0.0 && best_w >= 0.55 * tot_w) {
                        cons_win[wi] = bit2_to_char(static_cast<uint8_t>(best_b));
                    } else {
                        // Tie-break by proximity to the clean interior of s1 vs s2
                        const int64_t dist_s1_end = L1_i - x;
                        const int64_t dist_s2_beg = x - s2_off;
                        cons_win[wi] = (dist_s1_end >= dist_s2_beg) ? c1 : c2;
                    }
                }
            } else if (in_s1) {
                cons_win[wi] = (tot_w >= 6.0 && best_w >= 0.80 * tot_w)
                    ? bit2_to_char(static_cast<uint8_t>(best_b))
                    : s1[static_cast<size_t>(x)];
            } else {
                cons_win[wi] = (tot_w >= 6.0 && best_w >= 0.80 * tot_w)
                    ? bit2_to_char(static_cast<uint8_t>(best_b))
                    : s2[static_cast<size_t>(x - s2_off)];
            }
        }
        if (!cons_ok) continue;

        // Materialize merged contig safely, cleaning any dead-end short-tip brushes
        deactivate_short_tip_brush(g, ep1, ep2.u);
        deactivate_short_tip_brush(g, ep2, ep1.u);
        std::vector<OrientNode> preds;
        for (const auto& r_in : g.outs(ep1.rc())) {
            OrientNode p = r_in.rc();
            if (p.u != ep1.u && p.u != ep2.u) preds.push_back(p);
        }
        std::vector<OrientNode> succs;
        for (const auto& nx : g.outs(dst2)) {
            if (nx.u != ep1.u && nx.u != ep2.u) succs.push_back(nx);
        }

        std::string merged_seq;
        merged_seq.reserve(static_cast<size_t>(s2_off + L2_i));
        merged_seq.append(s1.data(), static_cast<size_t>(win_lo));
        merged_seq.append(cons_win);
        const size_t s2_tail_off = static_cast<size_t>(win_hi - s2_off);
        if (s2_tail_off < L2) {
            merged_seq.append(s2.data() + s2_tail_off, L2 - s2_tail_off);
        }

        uint32_t mid_id = static_cast<uint32_t>(g.nodes.size());
        Unitig mu;
        mu.id = mid_id;
        const double w1 = static_cast<double>(L1);
        const double w2 = static_cast<double>(L2);
        mu.cov = (cov1 * w1 + cov2 * w2) / std::max(1.0, w1 + w2);
        mu.seq = std::move(merged_seq);
        mu.is_circular = false;
        mu.active = true;
        g.deactivate_node(ep1.u);
        g.deactivate_node(ep2.u);
        g.nodes.push_back(std::move(mu));
        g.out_adj.emplace_back();
        g.out_adj.emplace_back();
        OrientNode mn{mid_id, 0};
        for (const auto& p : preds) g.add_edge(p, mn);
        for (const auto& nx : succs) g.add_edge(mn, nx);

        used_ep.insert(k1);
        used_ep.insert(k2);
        used_ep.insert(port_key(ep1.rc()));
        used_ep.insert(port_key(dst2));
        bridged++;
    }
    return bridged;
}

size_t DeadEndLocalAssembler::bridge_dead_ends_by_exact_overlap(
    BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const std::string& mode
) {
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const size_t min_ov = is_meta ? 31u : 15u;
    const size_t max_ov = (g.k > 1) ? static_cast<size_t>(g.k - 1) : 0u;
    if (max_ov < min_ov) return 0u;

    const double cov_lo = is_meta ? 0.55 : 0.40;
    const double cov_hi = is_meta ? 1.80 : 2.50;
    const size_t min_ep_len = static_cast<size_t>(std::max(g.k + 20, 150));
    constexpr int OK = 21;
    constexpr int PK = 15;

    std::vector<OrientNode> dead_ends;
    for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
        if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
        if (g.nodes[u].seq.size() < min_ep_len) continue;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode ep{u, d};
            if (g.out_deg(ep) == 0) dead_ends.push_back(ep);
        }
    }
    if (dead_ends.size() < 2u) return 0u;

    // 1. Build graph-wide canonical 21-mer frequency map (capped at 3) across ALL active nodes
    KmerCodec<uint64_t> codec21(OK);
    size_t est_k21 = 0u;
    for (const auto& nd : g.nodes) {
        if (nd.active && nd.seq.size() >= static_cast<size_t>(OK)) {
            est_k21 += nd.seq.size() - static_cast<size_t>(OK) + 1u;
        }
    }
    FlatRobinHoodMap<uint64_t, uint8_t> k21_freq(
        std::max<size_t>(1024u, est_k21 + est_k21 / 3u), 0.72f
    );
    for (const auto& nd : g.nodes) {
        if (!nd.active || nd.seq.size() < static_cast<size_t>(OK)) continue;
        const std::string& s = nd.seq;
        uint64_t fwd = 0ULL, rc = 0ULL;
        int valid = 0;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFFu) { fwd = 0ULL; rc = 0ULL; valid = 0; continue; }
            if (valid < OK) {
                fwd = codec21.shift_left(fwd, b);
                if (++valid < OK) continue;
                rc = codec21.rev_comp(fwd);
            } else {
                codec21.shift_left_pair(fwd, rc, b);
            }
            const uint64_t ck = (fwd < rc) ? fwd : rc;
            uint8_t* ptr = k21_freq.find(ck);
            if (!ptr) k21_freq.set(ck, 1u);
            else if (*ptr < 3u) (*ptr)++;
        }
    }
    auto get_k21_freq = [&](const std::string& seq, size_t off) -> uint8_t {
        uint64_t fwd = 0ULL;
        if (!codec21.encode(seq, off, fwd)) return 3u;
        const uint64_t ck = codec21.canonical(fwd);
        const uint8_t* ptr = k21_freq.find(ck);
        return ptr ? *ptr : 0u;
    };

    // 2. Index leading 15-mer of every dead-end inward entry (ep2.rc())
    KmerCodec<uint64_t> codec15(PK);
    std::unordered_map<uint64_t, std::vector<uint64_t>> entry15;
    std::unordered_map<uint64_t, std::string> out_seqs;
    out_seqs.reserve(dead_ends.size() * 2u);
    for (const auto& ep : dead_ends) {
        const uint64_t epk = port_key(ep);
        std::string s_out = g.orient_seq(ep);
        out_seqs.emplace(epk, s_out);
        std::string s_in = rev_comp_str(s_out);
        uint64_t km = 0ULL;
        if (s_in.size() >= static_cast<size_t>(PK) && codec15.encode(s_in, 0u, km)) {
            entry15[km].push_back(epk);
        }
    }

    // Helper: verify >=1 mapped FR PE pair linking ep1 -> ep2 compatible with overlap ov
    auto has_pe_support = [&](OrientNode ep1, OrientNode ep2, size_t ov) -> bool {
        return has_pe_support_for_gap(g, rps, ep1, ep2, -static_cast<double>(ov));
    };

    struct OvCand {
        uint64_t k1 = 0;
        uint64_t k2 = 0;
        size_t ov = 0;
    };
    std::unordered_map<uint64_t, size_t> deg_k1, deg_k2;
    std::vector<OvCand> cands;

    for (const auto& ep1 : dead_ends) {
        const uint64_t k1 = port_key(ep1);
        const std::string& s1 = out_seqs.at(k1);
        const size_t l1 = s1.size();
        const size_t scan_lo = (l1 > max_ov) ? (l1 - max_ov) : 1u;
        if (l1 <= min_ov) continue;

        std::unordered_map<uint64_t, size_t> best_ov_for_k2;
        uint64_t km = 0ULL;
        int valid = 0;
        for (size_t i = scan_lo; i < l1; ++i) {
            uint8_t b = char_to_2bit(s1[i]);
            if (b == 0xFFu) { km = 0ULL; valid = 0; continue; }
            km = codec15.shift_left(km, b);
            if (++valid < PK) continue;
            const size_t start_pos = i + 1u - static_cast<size_t>(PK);
            const size_t ov = l1 - start_pos;
            if (ov < min_ov || ov > max_ov) continue;
            auto it = entry15.find(km);
            if (it == entry15.end()) continue;
            for (uint64_t k2 : it->second) {
                if (k1 == k2) continue;
                OrientNode ep2{static_cast<uint32_t>(k2 >> 1), static_cast<uint8_t>(k2 & 1)};
                if (ep1.u == ep2.u && (ep1.dir == ep2.dir || l1 < 1000u)) continue;
                double cov_r = g.nodes[ep1.u].cov / std::max(0.1, g.nodes[ep2.u].cov);
                if (cov_r < cov_lo || cov_r > cov_hi) continue;
                const std::string s2 = rev_comp_str(out_seqs.at(k2));
                if (s2.size() <= ov) continue;
                if (std::memcmp(s1.data() + start_pos, s2.data(), ov) != 0) continue;
                auto& cur_best = best_ov_for_k2[k2];
                if (ov > cur_best) cur_best = ov;
            }
        }
        for (const auto& kv : best_ov_for_k2) {
            const uint64_t k2 = kv.first;
            const size_t ov = kv.second;
            cands.push_back(OvCand{k1, k2, ov});
            deg_k1[k1]++;
            deg_k2[k2]++;
        }
    }

    std::sort(cands.begin(), cands.end(), [](const OvCand& a, const OvCand& b) {
        if (a.k1 != b.k1) return a.k1 < b.k1;
        if (a.k2 != b.k2) return a.k2 < b.k2;
        return a.ov > b.ov;
    });

    std::unordered_set<uint64_t> used_ep;
    size_t bridged = 0u;
    for (const auto& cd : cands) {
        if (deg_k1[cd.k1] != 1u || deg_k2[cd.k2] != 1u) continue;
        if (used_ep.count(cd.k1) || used_ep.count(cd.k2)) continue;

        OrientNode ep1{static_cast<uint32_t>(cd.k1 >> 1), static_cast<uint8_t>(cd.k1 & 1)};
        OrientNode ep2{static_cast<uint32_t>(cd.k2 >> 1), static_cast<uint8_t>(cd.k2 & 1)};
        if (!g.nodes[ep1.u].active || !g.nodes[ep2.u].active) continue;
        if (g.nodes[ep1.u].is_circular || g.nodes[ep2.u].is_circular) continue;

        std::string s1 = g.orient_seq(ep1);
        std::string s2 = g.orient_seq(ep2.rc());
        if (s1.size() <= cd.ov || s2.size() <= cd.ov) continue;

        // Global uniqueness check: overlap must not appear at any 3rd locus in the active graph
        bool unique_ok = false;
        if (cd.ov >= static_cast<size_t>(OK)) {
            unique_ok = true;
            const size_t ov_start = s1.size() - cd.ov;
            for (size_t off = ov_start; off + static_cast<size_t>(OK) <= s1.size(); ++off) {
                if (get_k21_freq(s1, off) > 2u) {
                    unique_ok = false;
                    break;
                }
            }
            if (!unique_ok) continue;
            if (is_meta || cd.ov < 25u) {
                if (!has_pe_support(ep1, ep2, cd.ov)) continue;
            } else {
                // Unassisted exact global-unique overlap (>=25 bp) requires both ends >= 300 bp
                if (s1.size() < 300u || s2.size() < 300u) continue;
            }
        } else {
            // 15..20 bp exact overlap (isolate only): flanking 21-mers globally unique + >=1 PE pair
            if (is_meta) continue;
            if (get_k21_freq(s1, s1.size() - static_cast<size_t>(OK)) != 1u) continue;
            if (get_k21_freq(s2, 0u) != 1u) continue;
            if (!has_pe_support(ep1, ep2, cd.ov)) continue;
        }
        if (has_bilateral_pe_conflict(g, rps, ep1, ep2, -static_cast<double>(cd.ov))) continue;

        if (ep1.u == ep2.u) {
            if (s1.size() <= cd.ov) continue;
            g.nodes[ep1.u].seq = s1.substr(0u, s1.size() - cd.ov);
            g.nodes[ep1.u].is_circular = true;
        } else {
            OrientNode dst2 = ep2.rc();
            std::vector<OrientNode> preds;
            for (const auto& r_in : g.outs(ep1.rc())) {
                OrientNode p = r_in.rc();
                if (p.u != ep1.u && p.u != ep2.u) preds.push_back(p);
            }
            std::vector<OrientNode> succs;
            for (const auto& nx : g.outs(dst2)) {
                if (nx.u != ep1.u && nx.u != ep2.u) succs.push_back(nx);
            }
            uint32_t mid_id = static_cast<uint32_t>(g.nodes.size());
            Unitig mu;
            mu.id = mid_id;
            double w1 = static_cast<double>(s1.size());
            double w2 = static_cast<double>(s2.size());
            mu.cov = (g.nodes[ep1.u].cov * w1 + g.nodes[ep2.u].cov * w2) / std::max(1.0, w1 + w2);
            mu.seq = s1 + s2.substr(cd.ov);
            mu.is_circular = false;
            mu.active = true;
            g.deactivate_node(ep1.u);
            g.deactivate_node(ep2.u);
            g.nodes.push_back(std::move(mu));
            g.out_adj.emplace_back();
            g.out_adj.emplace_back();
            OrientNode mn{mid_id, 0};
            for (const auto& p : preds) g.add_edge(p, mn);
            for (const auto& nx : succs) g.add_edge(mn, nx);
        }

        used_ep.insert(cd.k1);
        used_ep.insert(cd.k2);
        used_ep.insert(port_key(ep1.rc()));
        used_ep.insert(port_key(ep2.rc()));
        bridged++;
    }
    return bridged;
}

size_t DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
    BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const ReadPairPool* pool,
    const MergeReport* merged_pool,
    int threads,
    const std::string& mode
) {
    if (pool == nullptr || !pool->loaded) return 0u;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const double cov_lo = is_meta ? 0.55 : 0.40;
    const double cov_hi = is_meta ? 1.80 : 2.50;
    const size_t min_ep_len = static_cast<size_t>(std::max(g.k + 20, 150));
    constexpr int KL = 21;
    constexpr size_t END_WIN = 200u;
    constexpr size_t MAX_BACK = 35u;
    constexpr size_t MAX_WALK = 260u;
    constexpr size_t MAX_READS_PER_EP = 400u;
    constexpr uint64_t SEED_DUP = UINT64_MAX;
    const int n_threads = std::max(1, threads);

    // 1. Collect active non-circular effective dead ends (bare dead ends + isolate short-tip brushes)
    std::vector<OrientNode> dead_ends;
    std::vector<uint8_t> dead_node_mask(g.nodes.size(), 0u);
    for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
        if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
        if (g.nodes[u].seq.size() < min_ep_len) continue;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode ep{u, d};
            if (g.out_deg(ep) == 0) {
                dead_ends.push_back(ep);
                dead_node_mask[u] = 1u;
            } else if (!is_meta && is_short_tip_brush(g, ep)) {
                dead_ends.push_back(ep);
                dead_node_mask[u] = 1u;
                for (const auto& tip : g.outs(ep)) {
                    if (tip.u < dead_node_mask.size()) dead_node_mask[tip.u] = 1u;
                }
            }
        }
    }
    if (dead_ends.size() < 2u) return 0u;
    std::sort(dead_ends.begin(), dead_ends.end(), [](const OrientNode& a, const OrientNode& b) {
        return port_key(a) < port_key(b);
    });

    const size_t n_de = dead_ends.size();
    std::unordered_map<uint64_t, size_t> epk_to_idx;
    epk_to_idx.reserve(n_de * 2u);
    std::vector<std::string> ep_tails(n_de);
    std::vector<std::string> ep_entries(n_de);
    for (size_t i = 0; i < n_de; ++i) {
        const uint64_t epk = port_key(dead_ends[i]);
        epk_to_idx[epk] = i;
        std::string s_out = g.orient_seq(dead_ends[i]);
        const size_t w = std::min(s_out.size(), END_WIN);
        ep_tails[i] = s_out.substr(s_out.size() - w);
        std::string s_in = rev_comp_str(s_out);
        ep_entries[i] = s_in.substr(0u, std::min(s_in.size(), END_WIN));
    }

    // 2. Graph-wide canonical 21-mer frequency map (capped at 3) across ALL active nodes
    KmerCodec<uint64_t> codec(KL);
    size_t est_k21 = 0u;
    for (const auto& nd : g.nodes) {
        if (nd.active && nd.seq.size() >= static_cast<size_t>(KL)) {
            est_k21 += nd.seq.size() - static_cast<size_t>(KL) + 1u;
        }
    }
    FlatRobinHoodMap<uint64_t, uint8_t> k21_freq(
        std::max<size_t>(1024u, est_k21 + est_k21 / 3u), 0.72f
    );
    for (const auto& nd : g.nodes) {
        if (!nd.active || nd.seq.size() < static_cast<size_t>(KL)) continue;
        const std::string& s = nd.seq;
        uint64_t fwd = 0ULL, rc = 0ULL;
        int valid = 0;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFFu) { fwd = 0ULL; rc = 0ULL; valid = 0; continue; }
            if (valid < KL) {
                fwd = codec.shift_left(fwd, b);
                if (++valid < KL) continue;
                rc = codec.rev_comp(fwd);
            } else {
                codec.shift_left_pair(fwd, rc, b);
            }
            const uint64_t ck = (fwd < rc) ? fwd : rc;
            uint8_t* ptr = k21_freq.find(ck);
            if (!ptr) k21_freq.set(ck, 1u);
            else if (*ptr < 3u) (*ptr)++;
        }
    }
    auto get_k21_freq = [&](uint64_t fwd_km) -> uint8_t {
        const uint64_t ck = codec.canonical(fwd_km);
        const uint8_t* ptr = k21_freq.find(ck);
        return ptr ? *ptr : 0u;
    };

    // 3. Globally unique canonical seed recall map + directional entry anchor map
    FlatRobinHoodMap<uint64_t, uint64_t> canon_seed_to_idx(
        std::max<size_t>(1024u, n_de * 256u), 0.72f
    );
    // Maps forward 21-mer inside ep.rc() head window -> (ep_idx << 16) | off_from_entry
    FlatRobinHoodMap<uint64_t, uint64_t> entry_anchor_map(
        std::max<size_t>(1024u, n_de * 256u), 0.72f
    );
    for (size_t i = 0; i < n_de; ++i) {
        const std::string& tail = ep_tails[i];
        uint64_t fwd = 0ULL, rc = 0ULL;
        int valid = 0;
        for (size_t p = 0; p < tail.size(); ++p) {
            uint8_t b = char_to_2bit(tail[p]);
            if (b == 0xFFu) { fwd = 0ULL; rc = 0ULL; valid = 0; continue; }
            if (valid < KL) {
                fwd = codec.shift_left(fwd, b);
                if (++valid < KL) continue;
                rc = codec.rev_comp(fwd);
            } else {
                codec.shift_left_pair(fwd, rc, b);
            }
            const uint64_t ck = (fwd < rc) ? fwd : rc;
            const uint8_t* fp = k21_freq.find(ck);
            if (!fp || *fp != 1u) continue;
            uint64_t* sp = canon_seed_to_idx.find(ck);
            if (!sp) canon_seed_to_idx.set(ck, static_cast<uint64_t>(i));
            else if (*sp != static_cast<uint64_t>(i)) *sp = SEED_DUP;
        }
        const std::string& entry = ep_entries[i];
        fwd = 0ULL;
        valid = 0;
        for (size_t p = 0; p < entry.size(); ++p) {
            uint8_t b = char_to_2bit(entry[p]);
            if (b == 0xFFu) { fwd = 0ULL; valid = 0; continue; }
            fwd = codec.shift_left(fwd, b);
            if (++valid < KL) continue;
            const uint64_t off = static_cast<uint64_t>(p + 1u - static_cast<size_t>(KL));
            const uint64_t ck = codec.canonical(fwd);
            const uint8_t* fp = k21_freq.find(ck);
            if (!fp || *fp != 1u) continue;
            const uint64_t packed = (static_cast<uint64_t>(i) << 16) | (off & 0xFFFFULL);
            uint64_t* ap = entry_anchor_map.find(fwd);
            if (!ap) entry_anchor_map.set(fwd, packed);
            else if (*ap != packed) *ap = SEED_DUP;
        }
    }

    // 4. Collect per-dead-end read buckets deterministically: (is_merged << 63) | id
    struct ReadRef {
        uint64_t key = 0;
        bool operator<(const ReadRef& o) const noexcept { return key < o.key; }
        bool operator==(const ReadRef& o) const noexcept { return key == o.key; }
    };
    std::vector<std::vector<ReadRef>> ep_reads(n_de);

    // Source 1: mapped reads near dead-end + their unmapped/dead-end mates
    const double pe_edge_win = (rps.ins.estimated ? (rps.ins.mu + 2.5 * rps.ins.sigma) : 650.0);
    for (size_t i = 0; i < n_de; ++i) {
        OrientNode ep = dead_ends[i];
        auto& bucket = ep_reads[i];
        for (uint32_t slot : rps.slots_for_node(ep.u)) {
            if (bucket.size() >= MAX_READS_PER_EP * 2u) break;
            if (!rps.is_unique(slot) || rps.mappings[slot].mm > 1u) continue;
            const auto& m = rps.mappings[slot];
            if (m.path_len == 0u) continue;
            const OrientNode* p1 = rps.path_data(slot);
            if (p1[m.path_len - 1u] != ep) continue;
            double d_out = static_cast<double>(g.nodes[p1[0].u].seq.size()) - static_cast<double>(m.start_off);
            for (size_t j = 1u; j < static_cast<size_t>(m.path_len); ++j) {
                size_t lj = g.nodes[p1[j].u].seq.size();
                d_out += static_cast<double>(lj > static_cast<size_t>(g.overlap) ? (lj - static_cast<size_t>(g.overlap)) : 0u);
            }
            if (d_out < 0.0 || d_out > pe_edge_win) continue;
            if (d_out <= static_cast<double>(END_WIN + 150u)) {
                bucket.push_back(ReadRef{static_cast<uint64_t>(slot)});
            }
            if (rps.has_r2) {
                uint32_t mate = slot ^ 1u;
                if (mate < pool->slot_count() && mate < rps.mappings.size()) {
                    if (!rps.is_mapped(mate)) {
                        bucket.push_back(ReadRef{static_cast<uint64_t>(mate)});
                    } else if (rps.mappings[mate].path_len == 1u &&
                               rps.path_data(mate)[0].u < dead_node_mask.size() &&
                               dead_node_mask[rps.path_data(mate)[0].u] != 0u) {
                        bucket.push_back(ReadRef{static_cast<uint64_t>(mate)});
                    }
                }
            }
        }
    }

    // Source 2: OpenMP parallel recall of unmapped / near-dead-end raw reads & merged pseudo-long reads
    const size_t n_slots = pool->slot_count();
    const bool use_merged = (
        pool->has_r2 &&
        merged_pool != nullptr &&
        merged_pool->size() > 0u &&
        merged_pool->pair_to_merged.size() == pool->pair_count()
    );
    const size_t n_pairs = pool->pair_count();
    std::vector<std::vector<std::vector<ReadRef>>> t_reads(
        static_cast<size_t>(n_threads), std::vector<std::vector<ReadRef>>(n_de)
    );
    #pragma omp parallel num_threads(n_threads)
    {
        const int tid = omp_get_thread_num();
        auto& lvec = t_reads[static_cast<size_t>(tid)];
        std::string buf;
        buf.reserve(320);
        std::array<std::pair<uint64_t, uint8_t>, 6> hits{};

        auto recall_seq = [&](const std::string& seq, uint64_t rkey) {
            if (seq.size() < static_cast<size_t>(KL + 4)) return;
            size_t nh = 0u;
            uint64_t fwd = 0ULL, rc = 0ULL;
            int valid = 0;
            for (size_t p = 0; p < seq.size(); ++p) {
                uint8_t b = char_to_2bit(seq[p]);
                if (b == 0xFFu) { fwd = 0ULL; rc = 0ULL; valid = 0; continue; }
                if (valid < KL) {
                    fwd = codec.shift_left(fwd, b);
                    if (++valid < KL) continue;
                    rc = codec.rev_comp(fwd);
                } else {
                    codec.shift_left_pair(fwd, rc, b);
                }
                const uint64_t ck = (fwd < rc) ? fwd : rc;
                const uint64_t* sp = canon_seed_to_idx.find(ck);
                if (!sp || *sp == SEED_DUP) continue;
                bool found = false;
                for (size_t hi = 0; hi < nh; ++hi) {
                    if (hits[hi].first == *sp) {
                        if (hits[hi].second < 255u) hits[hi].second++;
                        found = true;
                        break;
                    }
                }
                if (!found && nh < hits.size()) hits[nh++] = {*sp, 1u};
            }
            for (size_t hi = 0; hi < nh; ++hi) {
                if (hits[hi].second >= 2u) {
                    auto& dst = lvec[static_cast<size_t>(hits[hi].first)];
                    if (dst.size() < MAX_READS_PER_EP * 2u) dst.push_back(ReadRef{rkey});
                }
            }
        };

        #pragma omp for schedule(static, 2048)
        for (int64_t s = 0; s < static_cast<int64_t>(n_slots); ++s) {
            const size_t slot = static_cast<size_t>(s);
            if (slot < rps.mappings.size() && rps.is_mapped(slot)) {
                const auto& m = rps.mappings[slot];
                bool near_de = false;
                if (m.path_len == 1u && m.path_off < rps.path_pool.size()) {
                    const uint32_t u0 = rps.path_pool[m.path_off].u;
                    near_de = (u0 < dead_node_mask.size() && dead_node_mask[u0] != 0u &&
                               (m.start_off <= END_WIN || m.end_off <= END_WIN));
                } else if (m.path_len == 2u && static_cast<size_t>(m.path_off) + 1u < rps.path_pool.size()) {
                    const uint32_t u0 = rps.path_pool[m.path_off].u;
                    const uint32_t u1 = rps.path_pool[m.path_off + 1u].u;
                    near_de = (u0 < dead_node_mask.size() && dead_node_mask[u0] != 0u) ||
                              (u1 < dead_node_mask.size() && dead_node_mask[u1] != 0u);
                }
                if (!near_de) continue;
            }
            pool->decode_slot_into(slot, buf);
            recall_seq(buf, static_cast<uint64_t>(slot));
        }

        if (use_merged) {
            #pragma omp for schedule(static, 2048)
            for (int64_t pi = 0; pi < static_cast<int64_t>(n_pairs); ++pi) {
                const size_t p = static_cast<size_t>(pi);
                const uint32_t midx = merged_pool->pair_to_merged[p];
                if (midx == UINT32_MAX || static_cast<size_t>(midx) >= merged_pool->size()) continue;
                if (merged_pool->is_periodic_or_indel(midx)) continue;
                if (p < rps.merged_mappings.size() && rps.has_merged_pair(p)) {
                    const auto& mm = rps.merged_mappings[p];
                    bool near_de = false;
                    if (mm.path_len == 1u && mm.path_off < rps.merged_path_pool.size()) {
                        const uint32_t u0 = rps.merged_path_pool[mm.path_off].u;
                        near_de = (u0 < dead_node_mask.size() && dead_node_mask[u0] != 0u &&
                                   (mm.start_off <= END_WIN || mm.end_off <= END_WIN));
                    } else if (mm.path_len == 2u && static_cast<size_t>(mm.path_off) + 1u < rps.merged_path_pool.size()) {
                        const uint32_t u0 = rps.merged_path_pool[mm.path_off].u;
                        const uint32_t u1 = rps.merged_path_pool[mm.path_off + 1u].u;
                        near_de = (u0 < dead_node_mask.size() && dead_node_mask[u0] != 0u) ||
                                  (u1 < dead_node_mask.size() && dead_node_mask[u1] != 0u);
                    }
                    if (!near_de) continue;
                }
                merged_pool->decode_into(midx, buf);
                recall_seq(buf, (1ULL << 63) | static_cast<uint64_t>(midx));
            }
        }
    }

    for (size_t i = 0; i < n_de; ++i) {
        auto& dst = ep_reads[i];
        for (int t = 0; t < n_threads; ++t) {
            auto& src = t_reads[static_cast<size_t>(t)][i];
            dst.insert(dst.end(), src.begin(), src.end());
        }
        std::sort(dst.begin(), dst.end());
        dst.erase(std::unique(dst.begin(), dst.end()), dst.end());
        if (dst.size() > MAX_READS_PER_EP) dst.resize(MAX_READS_PER_EP);
    }

    auto decode_ref = [&](ReadRef rr, std::string& out) {
        if (rr.key & (1ULL << 63)) {
            const size_t midx = static_cast<size_t>(rr.key & ~(1ULL << 63));
            merged_pool->decode_into(midx, out);
        } else {
            pool->decode_slot_into(static_cast<size_t>(rr.key), out);
        }
    };

    auto add_seq_to_ktab = [&](FlatRobinHoodMap<uint64_t, uint32_t>& ktab, std::string_view sv, uint32_t delta) {
        if (sv.size() < static_cast<size_t>(KL)) return;
        uint64_t km = 0ULL;
        int valid = 0;
        for (size_t i = 0; i < sv.size(); ++i) {
            uint8_t b = char_to_2bit(sv[i]);
            if (b == 0xFFu) { km = 0ULL; valid = 0; continue; }
            km = codec.shift_left(km, b);
            if (++valid >= KL) ktab.add_sat_capped(km, delta, 10000u);
        }
    };

    auto prune_1x_tips = [&](FlatRobinHoodMap<uint64_t, uint32_t>& ktab, uint64_t protect_a, uint64_t protect_b) {
        for (int pr = 0; pr < 12; ++pr) {
            std::vector<uint64_t> del_list;
            ktab.for_each([&](uint64_t km, uint32_t val) {
                if (val != 1u || km == protect_a || km == protect_b) return;
                bool has_in = false, has_out = false;
                for (uint8_t b = 0; b < 4; ++b) {
                    if (!has_in) {
                        const uint32_t* ip = ktab.find(codec.shift_right(km, b));
                        if (ip && *ip > 0u) has_in = true;
                    }
                    if (!has_out) {
                        const uint32_t* op = ktab.find(codec.shift_left(km, b));
                        if (op && *op > 0u) has_out = true;
                    }
                    if (has_in && has_out) break;
                }
                if (!has_in || !has_out) del_list.push_back(km);
            });
            if (del_list.empty()) break;
            for (uint64_t km : del_list) ktab.set(km, 0u);
        }
    };

    auto pick_unique_anchor = [&](
        const FlatRobinHoodMap<uint64_t, uint32_t>& ktab,
        const std::string& seq,
        bool from_tail,
        uint64_t& out_km,
        size_t& out_back
    ) -> bool {
        if (seq.size() < static_cast<size_t>(KL)) return false;
        const size_t max_b = std::min<size_t>(MAX_BACK, seq.size() - static_cast<size_t>(KL));
        uint32_t max_cv = 0u;
        std::vector<uint32_t> covs(max_b + 1u, 0u);
        std::vector<uint64_t> kms(max_b + 1u, 0ULL);
        std::vector<uint8_t> uniq(max_b + 1u, 0u);
        for (size_t b = 0; b <= max_b; ++b) {
            size_t pos = from_tail ? (seq.size() - static_cast<size_t>(KL) - b) : b;
            uint64_t km = 0ULL;
            if (!codec.encode(seq, pos, km)) continue;
            if (get_k21_freq(km) != 1u) continue;
            const uint32_t* cp = ktab.find(km);
            uint32_t cv = cp ? *cp : 0u;
            kms[b] = km;
            covs[b] = cv;
            uniq[b] = 1u;
            if (cv > max_cv) max_cv = cv;
        }
        if (max_cv < 2u) return false;
        const uint32_t thr = std::max<uint32_t>(3u, static_cast<uint32_t>(std::ceil(0.6 * static_cast<double>(max_cv))));
        for (size_t b = 0; b <= max_b; ++b) {
            if (uniq[b] && covs[b] >= thr) {
                out_km = kms[b];
                out_back = b;
                return true;
            }
        }
        for (size_t b = 0; b <= max_b; ++b) {
            if (uniq[b] && covs[b] == max_cv) {
                out_km = kms[b];
                out_back = b;
                return true;
            }
        }
        return false;
    };

    // 5. Explore local k=21 walk candidates per dead end in parallel
    struct WalkCand {
        size_t i1 = 0;
        size_t i2 = 0;
        size_t back1 = 0;
        size_t off2 = 0;
        uint32_t min_cov = 0;
        size_t n_1x = 0;
        bool valid = false;
    };
    constexpr size_t MAX_FRONTIER_KMS = 96u;
    std::vector<WalkCand> walk_cands(n_de);
    std::vector<std::vector<uint64_t>> ext_kms(n_de);

    auto run_single_walk = [&](size_t i, std::string& rbuf, WalkCand& out_cand, std::vector<uint64_t>& out_ext) {
        out_cand = WalkCand{};
        out_ext.clear();
        if (ep_reads[i].empty()) return;
        FlatRobinHoodMap<uint64_t, uint32_t> ktab(1024u, 0.70f);
        add_seq_to_ktab(ktab, ep_tails[i], 2u);
        for (const auto& rr : ep_reads[i]) {
            decode_ref(rr, rbuf);
            add_seq_to_ktab(ktab, rbuf, 1u);
            add_seq_to_ktab(ktab, rev_comp_str(rbuf), 1u);
        }
        uint64_t start_km = 0ULL;
        size_t back1 = 0u;
        if (!pick_unique_anchor(ktab, ep_tails[i], true, start_km, back1)) return;
        prune_1x_tips(ktab, start_km, SEED_DUP);

        uint64_t cur = start_km;
        uint32_t min_cv = UINT32_MAX;
        size_t n_1x = 0u;
        std::unordered_set<uint64_t> seen;
        seen.insert(cur);
        bool hit_valid = false;
        size_t hit_i2 = 0u, hit_off2 = 0u;
        bool multi_hit = false;

        for (size_t step = 0u; step < MAX_WALK + back1; ++step) {
            uint8_t best_b = 0u;
            uint32_t best_c = 0u;
            uint32_t second_c = 0u;
            int n_ge2 = 0;
            int n_all = 0;
            uint8_t sole_1x_b = 0u;
            for (uint8_t b = 0u; b < 4u; ++b) {
                uint64_t nxt = codec.shift_left(cur, b);
                const uint32_t* cp = ktab.find(nxt);
                if (!cp || *cp == 0u) continue;
                n_all++;
                sole_1x_b = b;
                if (*cp >= 2u) {
                    n_ge2++;
                    if (*cp > best_c) {
                        second_c = best_c;
                        best_c = *cp;
                        best_b = b;
                    } else if (*cp > second_c) {
                        second_c = *cp;
                    }
                }
            }
            if (n_all == 0) break;
            uint8_t pick_b = 0u;
            uint32_t pick_c = 0u;
            if (n_ge2 > 0) {
                if (n_ge2 >= 2 && best_c < 3u * second_c) break;
                pick_b = best_b;
                pick_c = best_c;
            } else {
                if (is_meta || n_all != 1) break;
                if (n_1x >= 120u) break;
                pick_b = sole_1x_b;
                pick_c = 1u;
            }
            uint64_t nxt = codec.shift_left(cur, pick_b);
            if (get_k21_freq(nxt) >= 3u) break;
            if (!seen.insert(nxt).second) break;
            if (pick_c == 1u) n_1x++;
            if (pick_c < min_cv) min_cv = pick_c;
            cur = nxt;
            if (get_k21_freq(cur) == 0u) {
                out_ext.push_back(cur);
            }

            const uint64_t* ap = entry_anchor_map.find(cur);
            if (ap && *ap != SEED_DUP) {
                const size_t cand_i2 = static_cast<size_t>((*ap) >> 16);
                const size_t off2 = static_cast<size_t>((*ap) & 0xFFFFULL);
                if (cand_i2 != i && off2 <= MAX_BACK) {
                    const std::string& ent2 = ep_entries[cand_i2];
                    // Confirm next 2 bp match ep2.rc() (full path validation happens in joint Dijkstra)
                    const size_t check_n = std::min<size_t>(2u, ent2.size() > off2 + static_cast<size_t>(KL) ? (ent2.size() - off2 - static_cast<size_t>(KL)) : 0u);
                    uint64_t probe = cur;
                    bool ok5 = true;
                    for (size_t ci = 0; ci < check_n; ++ci) {
                        uint8_t nb = char_to_2bit(ent2[off2 + static_cast<size_t>(KL) + ci]);
                        if (nb == 0xFFu) { ok5 = false; break; }
                        probe = codec.shift_left(probe, nb);
                        const uint32_t* pp = ktab.find(probe);
                        if (!pp || *pp == 0u) { ok5 = false; break; }
                    }
                    if (ok5) {
                        if (hit_valid && hit_i2 != cand_i2) {
                            multi_hit = true;
                            break;
                        }
                        if (!hit_valid) {
                            hit_valid = true;
                            hit_i2 = cand_i2;
                            hit_off2 = off2;
                        }
                    }
                }
            }
        }
        if (hit_valid && !multi_hit) {
            out_cand = WalkCand{i, hit_i2, back1, hit_off2, (min_cv == UINT32_MAX ? 0u : min_cv), n_1x, true};
        } else if (out_ext.size() > MAX_FRONTIER_KMS) {
            out_ext.erase(out_ext.begin(), out_ext.begin() + static_cast<ptrdiff_t>(out_ext.size() - MAX_FRONTIER_KMS));
        }
    };

    #pragma omp parallel num_threads(n_threads)
    {
        std::string rbuf;
        rbuf.reserve(320);
        #pragma omp for schedule(dynamic, 8)
        for (int64_t ii = 0; ii < static_cast<int64_t>(n_de); ++ii) {
            const size_t i = static_cast<size_t>(ii);
            run_single_walk(i, rbuf, walk_cands[i], ext_kms[i]);
        }
    }

    // 5b. Lightweight 2-hop read recall along unmatched unique frontiers (captures gap-interior relay reads)
    size_t frontier_seeds_est = 0u;
    for (size_t i = 0; i < n_de; ++i) {
        if (!walk_cands[i].valid && ext_kms[i].size() >= 8u) {
            frontier_seeds_est += ext_kms[i].size();
        }
    }
    if (frontier_seeds_est > 0u) {
        FlatRobinHoodMap<uint64_t, uint64_t> frontier_seed_to_idx(
            std::max<size_t>(64u, frontier_seeds_est * 2u), 0.70f
        );
        size_t active_frontier_seeds = 0u;
        for (size_t i = 0; i < n_de; ++i) {
            if (walk_cands[i].valid || ext_kms[i].size() < 8u) continue;
            for (uint64_t fwd : ext_kms[i]) {
                const uint64_t ck = codec.canonical(fwd);
                if (canon_seed_to_idx.find(ck) != nullptr) continue;
                uint64_t* sp = frontier_seed_to_idx.find(ck);
                if (!sp) {
                    frontier_seed_to_idx.set(ck, static_cast<uint64_t>(i));
                    active_frontier_seeds++;
                } else if (*sp != static_cast<uint64_t>(i)) {
                    *sp = SEED_DUP;
                }
            }
        }
        if (active_frontier_seeds > 0u) {
            std::vector<std::vector<std::vector<ReadRef>>> t_reads2(
                static_cast<size_t>(n_threads), std::vector<std::vector<ReadRef>>(n_de)
            );
            #pragma omp parallel num_threads(n_threads)
            {
                const int tid = omp_get_thread_num();
                auto& lvec = t_reads2[static_cast<size_t>(tid)];
                std::string buf;
                buf.reserve(320);
                std::array<std::pair<uint64_t, uint8_t>, 6> hits{};

                auto recall_frontier = [&](const std::string& seq, uint64_t rkey) {
                    if (seq.size() < static_cast<size_t>(KL + 4)) return;
                    size_t nh = 0u;
                    uint64_t fwd = 0ULL, rc = 0ULL;
                    int valid = 0;
                    for (size_t p = 0; p < seq.size(); ++p) {
                        uint8_t b = char_to_2bit(seq[p]);
                        if (b == 0xFFu) { fwd = 0ULL; rc = 0ULL; valid = 0; continue; }
                        if (valid < KL) {
                            fwd = codec.shift_left(fwd, b);
                            if (++valid < KL) continue;
                            rc = codec.rev_comp(fwd);
                        } else {
                            codec.shift_left_pair(fwd, rc, b);
                        }
                        const uint64_t ck = (fwd < rc) ? fwd : rc;
                        const uint64_t* sp = frontier_seed_to_idx.find(ck);
                        if (!sp || *sp == SEED_DUP) continue;
                        bool found = false;
                        for (size_t hi = 0; hi < nh; ++hi) {
                            if (hits[hi].first == *sp) {
                                if (hits[hi].second < 255u) hits[hi].second++;
                                found = true;
                                break;
                            }
                        }
                        if (!found && nh < hits.size()) hits[nh++] = {*sp, 1u};
                    }
                    for (size_t hi = 0; hi < nh; ++hi) {
                        if (hits[hi].second >= 2u) {
                            auto& dst = lvec[static_cast<size_t>(hits[hi].first)];
                            if (dst.size() < MAX_READS_PER_EP * 2u) dst.push_back(ReadRef{rkey});
                        }
                    }
                };

                #pragma omp for schedule(static, 2048)
                for (int64_t s = 0; s < static_cast<int64_t>(n_slots); ++s) {
                    const size_t slot = static_cast<size_t>(s);
                    if (slot < rps.mappings.size() && rps.is_mapped(slot)) {
                        const auto& m = rps.mappings[slot];
                        const bool near_de = (
                            m.path_len == 1u &&
                            m.path_off < rps.path_pool.size() &&
                            rps.path_pool[m.path_off].u < dead_node_mask.size() &&
                            dead_node_mask[rps.path_pool[m.path_off].u] != 0u &&
                            (m.start_off <= END_WIN || m.end_off <= END_WIN)
                        );
                        if (!near_de) continue;
                    }
                    pool->decode_slot_into(slot, buf);
                    recall_frontier(buf, static_cast<uint64_t>(slot));
                }

                if (use_merged) {
                    #pragma omp for schedule(static, 2048)
                    for (int64_t pi = 0; pi < static_cast<int64_t>(n_pairs); ++pi) {
                        const size_t p = static_cast<size_t>(pi);
                        const uint32_t midx = merged_pool->pair_to_merged[p];
                        if (midx == UINT32_MAX || static_cast<size_t>(midx) >= merged_pool->size()) continue;
                        if (merged_pool->is_periodic_or_indel(midx)) continue;
                        if (p < rps.merged_mappings.size() &&
                            rps.has_merged_pair(p) &&
                            rps.merged_mappings[p].path_len == 1u) {
                            const auto& mm = rps.merged_mappings[p];
                            const bool near_de = (
                                mm.path_off < rps.merged_path_pool.size() &&
                                rps.merged_path_pool[mm.path_off].u < dead_node_mask.size() &&
                                dead_node_mask[rps.merged_path_pool[mm.path_off].u] != 0u &&
                                (mm.start_off <= END_WIN || mm.end_off <= END_WIN)
                            );
                            if (!near_de) continue;
                        }
                        merged_pool->decode_into(midx, buf);
                        recall_frontier(buf, (1ULL << 63) | static_cast<uint64_t>(midx));
                    }
                }
            }

            std::vector<size_t> rerun_ids;
            for (size_t i = 0; i < n_de; ++i) {
                if (walk_cands[i].valid) continue;
                auto& dst = ep_reads[i];
                const size_t old_sz = dst.size();
                bool any_new = false;
                for (int t = 0; t < n_threads; ++t) {
                    auto& src = t_reads2[static_cast<size_t>(t)][i];
                    if (!src.empty()) {
                        any_new = true;
                        dst.insert(dst.end(), src.begin(), src.end());
                    }
                }
                if (!any_new) continue;
                std::sort(dst.begin(), dst.end());
                dst.erase(std::unique(dst.begin(), dst.end()), dst.end());
                if (dst.size() > MAX_READS_PER_EP) dst.resize(MAX_READS_PER_EP);
                if (dst.size() > old_sz) rerun_ids.push_back(i);
            }
            if (!rerun_ids.empty()) {
                #pragma omp parallel num_threads(n_threads)
                {
                    std::string rbuf;
                    rbuf.reserve(320);
                    #pragma omp for schedule(dynamic, 8)
                    for (int64_t ri = 0; ri < static_cast<int64_t>(rerun_ids.size()); ++ri) {
                        const size_t i = rerun_ids[static_cast<size_t>(ri)];
                        run_single_walk(i, rbuf, walk_cands[i], ext_kms[i]);
                    }
                }
            }
        }
    }

    // 6. Deduplicate undirected pairs deterministically (direct hits + bidirectional frontier meet-in-the-middle)
    std::vector<std::pair<size_t, size_t>> pair_cands;
    std::vector<std::unordered_set<size_t>> targets_of(n_de);
    for (size_t i = 0; i < n_de; ++i) {
        if (!walk_cands[i].valid) continue;
        size_t j = walk_cands[i].i2;
        targets_of[i].insert(j);
        size_t a = std::min(i, j);
        size_t b = std::max(i, j);
        pair_cands.emplace_back(a, b);
    }

    // 5c. Bidirectional frontier meet-in-the-middle discovery (reverse-complement exact overlap >= 23 bp)
    size_t mim_est = 0u;
    for (size_t i = 0; i < n_de; ++i) {
        if (!walk_cands[i].valid && ext_kms[i].size() >= 3u) mim_est += ext_kms[i].size();
    }
    if (mim_est > 0u) {
        FlatRobinHoodMap<uint64_t, uint64_t> walk_fwd_owner(
            std::max<size_t>(64u, mim_est * 2u), 0.70f
        );
        for (size_t i = 0; i < n_de; ++i) {
            if (walk_cands[i].valid || ext_kms[i].size() < 3u) continue;
            for (uint64_t km : ext_kms[i]) {
                if (get_k21_freq(km) != 0u) continue;
                uint64_t* op = walk_fwd_owner.find(km);
                if (!op) walk_fwd_owner.set(km, static_cast<uint64_t>(i));
                else if (*op != static_cast<uint64_t>(i)) *op = SEED_DUP;
            }
        }
        for (size_t i = 0; i < n_de; ++i) {
            if (walk_cands[i].valid || ext_kms[i].size() < 3u) continue;
            size_t sole_j = 0u;
            size_t hit_cnt = 0u;
            bool multi = false;
            for (uint64_t km : ext_kms[i]) {
                if (get_k21_freq(km) != 0u) continue;
                const uint64_t rkm = codec.rev_comp(km);
                const uint64_t* op = walk_fwd_owner.find(rkm);
                if (!op || *op == SEED_DUP) continue;
                const size_t j = static_cast<size_t>(*op);
                if (j == i) continue;
                if (hit_cnt == 0u) {
                    sole_j = j;
                    hit_cnt = 1u;
                } else if (sole_j == j) {
                    hit_cnt++;
                } else {
                    multi = true;
                    break;
                }
            }
            if (!multi && hit_cnt >= 3u) {
                targets_of[i].insert(sole_j);
                targets_of[sole_j].insert(i);
                pair_cands.emplace_back(std::min(i, sole_j), std::max(i, sole_j));
            }
        }
    }
    std::sort(pair_cands.begin(), pair_cands.end());
    pair_cands.erase(std::unique(pair_cands.begin(), pair_cands.end()), pair_cands.end());

    std::unordered_set<uint64_t> used_ep;
    size_t bridged = 0u;
    std::string rbuf;
    rbuf.reserve(320);

    for (const auto& [i1, i2] : pair_cands) {
        // Mutual non-competition check
        if (targets_of[i1].size() > 1u || targets_of[i2].size() > 1u) continue;
        if (!targets_of[i1].empty() && *targets_of[i1].begin() != i2) continue;
        if (!targets_of[i2].empty() && *targets_of[i2].begin() != i1) continue;

        OrientNode ep1 = dead_ends[i1];
        OrientNode ep2 = dead_ends[i2];
        uint64_t k1 = port_key(ep1);
        uint64_t k2 = port_key(ep2);
        if (used_ep.count(k1) || used_ep.count(k2)) continue;
        if (!g.nodes[ep1.u].active || !g.nodes[ep2.u].active) continue;
        if (g.nodes[ep1.u].is_circular || g.nodes[ep2.u].is_circular) continue;
        if (ep1.u == ep2.u && (ep1.dir == ep2.dir || g.nodes[ep1.u].seq.size() < 1000u)) continue;

        double cov_r = g.nodes[ep1.u].cov / std::max(0.1, g.nodes[ep2.u].cov);
        if (cov_r < cov_lo || cov_r > cov_hi) continue;

        // Build joint local k=21 graph from union of reads(i1) and reads(i2)
        std::vector<ReadRef> ureads;
        ureads.reserve(ep_reads[i1].size() + ep_reads[i2].size());
        ureads.insert(ureads.end(), ep_reads[i1].begin(), ep_reads[i1].end());
        ureads.insert(ureads.end(), ep_reads[i2].begin(), ep_reads[i2].end());
        std::sort(ureads.begin(), ureads.end());
        ureads.erase(std::unique(ureads.begin(), ureads.end()), ureads.end());

        FlatRobinHoodMap<uint64_t, uint32_t> jtab(2048u, 0.70f);
        add_seq_to_ktab(jtab, ep_tails[i1], 2u);
        add_seq_to_ktab(jtab, ep_entries[i2], 2u);
        std::vector<std::string> decoded_reads;
        decoded_reads.reserve(ureads.size());
        for (const auto& rr : ureads) {
            decode_ref(rr, rbuf);
            add_seq_to_ktab(jtab, rbuf, 1u);
            add_seq_to_ktab(jtab, rev_comp_str(rbuf), 1u);
            decoded_reads.push_back(rbuf);
        }

        uint64_t start_km = 0ULL, goal_km = 0ULL;
        size_t back1 = 0u, back2 = 0u;
        if (!pick_unique_anchor(jtab, ep_tails[i1], true, start_km, back1)) continue;
        if (!pick_unique_anchor(jtab, ep_entries[i2], false, goal_km, back2)) continue;
        prune_1x_tips(jtab, start_km, goal_km);

        // Max-bottleneck Dijkstra checking path uniqueness and repeat avoidance
        const int max_steps = static_cast<int>(MAX_WALK + back1 + back2);
        auto run_dijkstra = [&](uint32_t min_k_cov, std::string& out_walk, uint32_t& out_min_cov) -> bool {
            struct DjkSt {
                uint32_t mc;
                int dist;
                uint64_t km;
                bool operator<(const DjkSt& o) const noexcept {
                    if (mc != o.mc) return mc < o.mc;
                    return dist > o.dist;
                }
            };
            std::priority_queue<DjkSt> pq;
            std::unordered_map<uint64_t, std::pair<uint64_t, char>> parent;
            std::unordered_map<uint64_t, uint32_t> best_mc;
            std::unordered_map<uint64_t, int> best_dist;
            pq.push({UINT32_MAX, 0, start_km});
            best_mc[start_km] = UINT32_MAX;
            best_dist[start_km] = 0;

            int goal_found = 0;
            uint32_t best_g_cov = 0u, sec_g_cov = 0u;
            int best_g_dist = max_steps + 1;
            std::pair<uint64_t, char> goal_par{0ULL, 'A'};
            constexpr size_t MAX_POPS = 4000u;
            size_t popped = 0u;

            while (!pq.empty() && popped < MAX_POPS) {
                DjkSt st = pq.top();
                pq.pop();
                auto itc = best_mc.find(st.km);
                auto itd = best_dist.find(st.km);
                if (itc == best_mc.end() || itd == best_dist.end()) continue;
                if (st.mc < itc->second || (st.mc == itc->second && st.dist > itd->second)) continue;
                if (goal_found >= 1 && static_cast<double>(st.mc) < 0.35 * static_cast<double>(best_g_cov)) break;
                popped++;
                if (st.dist >= max_steps) continue;

                for (uint8_t b = 0u; b < 4u; ++b) {
                    uint64_t nxt = codec.shift_left(st.km, b);
                    if (nxt != goal_km && get_k21_freq(nxt) >= 3u) continue;
                    const uint32_t* cp = jtab.find(nxt);
                    if (!cp || *cp < min_k_cov) continue;
                    uint32_t cand_mc = (nxt == goal_km)
                        ? ((st.mc == UINT32_MAX) ? *cp : st.mc)
                        : std::min(st.mc, *cp);
                    int cand_d = st.dist + 1;

                    if (nxt == goal_km) {
                        if (goal_found == 0) {
                            goal_found = 1;
                            best_g_cov = cand_mc;
                            best_g_dist = cand_d;
                            goal_par = {st.km, bit2_to_char(b)};
                        } else if (cand_mc > best_g_cov || (cand_mc == best_g_cov && cand_d < best_g_dist)) {
                            if (st.km != goal_par.first) {
                                sec_g_cov = std::max(sec_g_cov, best_g_cov);
                                goal_found = 2;
                            }
                            best_g_cov = cand_mc;
                            best_g_dist = cand_d;
                            goal_par = {st.km, bit2_to_char(b)};
                        } else if (st.km != goal_par.first) {
                            sec_g_cov = std::max(sec_g_cov, cand_mc);
                            goal_found = 2;
                        }
                        continue;
                    }
                    auto nci = best_mc.find(nxt);
                    if (nci != best_mc.end()) {
                        int nd = best_dist[nxt];
                        if (cand_mc < nci->second || (cand_mc == nci->second && cand_d >= nd)) continue;
                    }
                    best_mc[nxt] = cand_mc;
                    best_dist[nxt] = cand_d;
                    parent[nxt] = {st.km, bit2_to_char(b)};
                    pq.push({cand_mc, cand_d, nxt});
                }
            }
            if (goal_found == 0) return false;
            if (goal_found >= 2 && static_cast<double>(sec_g_cov) >= 0.35 * static_cast<double>(best_g_cov)) {
                return false;
            }
            std::string w;
            w.push_back(goal_par.second);
            uint64_t cur = goal_par.first;
            int guard = 0;
            while (cur != start_km) {
                if (++guard > max_steps + 5) return false;
                auto it = parent.find(cur);
                if (it == parent.end()) return false;
                w.push_back(it->second.second);
                cur = it->second.first;
            }
            std::reverse(w.begin(), w.end());
            out_walk = std::move(w);
            out_min_cov = best_g_cov;
            return true;
        };

        std::string walk;
        uint32_t path_min_cov = 0u;
        bool ok_p = run_dijkstra(2u, walk, path_min_cov);
        if (!ok_p && !is_meta) {
            ok_p = run_dijkstra(1u, walk, path_min_cov);
        }
        if (!ok_p) continue;

        // Compute exact signed gap between clean s1 and clean s2:
        // walk starts right after start_km (last base at s1_len - back1) and ends at goal_km (ending at s2 pos back2 + KL).
        // Therefore total_len(s1_clean + s2_clean + gap) = (s1_len - back1) + walk.size() - KL + (s2_len - back2)
        const int eff_gap = static_cast<int>(walk.size()) - KL;
        // Guard against unreasonable gaps / negative overlaps exceeding graph k
        if (eff_gap < -static_cast<int>(g.k) - 20 || eff_gap > static_cast<int>(MAX_WALK)) continue;

        // PE compatibility and bilateral conflicting-arm check
        size_t pe_match = 0u, pe_other = 0u;
        inspect_deadend_pe_links(g, rps, ep1, ep2, static_cast<double>(eff_gap), pe_match, pe_other);
        if (has_bilateral_pe_conflict(g, rps, ep1, ep2, static_cast<double>(eff_gap))) continue;

        std::string s1 = g.orient_seq(ep1);
        std::string s2 = g.orient_seq(ep2.rc());
        if (s1.size() <= back1 + static_cast<size_t>(KL) || s2.size() <= back2 + static_cast<size_t>(KL)) continue;

        // Strict 1x path guard (metagenome never allows 1x paths)
        if (path_min_cov < 2u) {
            if (is_meta) continue;
            if (eff_gap > 120) continue;
            // Count contiguous 1x run length along the walk (via jtab)
            size_t run1x = 0u, max_run1x = 0u;
            uint64_t wk = start_km;
            for (char ch : walk) {
                uint8_t b = char_to_2bit(ch);
                if (b == 0xFFu) { max_run1x = 9999u; break; }
                wk = codec.shift_left(wk, b);
                if (wk == goal_km) break;
                const uint32_t* cp = jtab.find(wk);
                if (cp && *cp <= 1u) {
                    run1x++;
                    if (run1x > max_run1x) max_run1x = run1x;
                } else {
                    run1x = 0u;
                }
            }
            if (max_run1x > 80u) continue;
            if (eff_gap > 0 && pe_match == 0u) {
                if (s1.size() < 400u || s2.size() < 400u) continue;
                // Require clean read-path continuity: verify each walk k-mer (excluding anchors)
                // sits inside at least one full read (no isolated chimeric stitch of two dead ends).
                std::string full_mid;
                full_mid.reserve(static_cast<size_t>(KL) + walk.size());
                uint64_t tmp_k = start_km;
                for (int t = KL - 1; t >= 0; --t) full_mid.push_back(bit2_to_char(static_cast<uint8_t>((tmp_k >> (2 * t)) & 3ULL)));
                full_mid.append(walk);
                bool read_supported = true;
                for (size_t p = 1u; p + static_cast<size_t>(KL) < full_mid.size(); ++p) {
                    std::string_view km_sv(full_mid.data() + p, static_cast<size_t>(KL));
                    // Verify at least one decoded read contains km_sv plus >=1 base on both left & right
                    std::string_view ext_sv(full_mid.data() + (p - 1u), static_cast<size_t>(KL) + 2u);
                    std::string ext_rc = rev_comp_str(ext_sv);
                    bool found_r = false;
                    for (const auto& dr : decoded_reads) {
                        if (dr.find(ext_sv) != std::string::npos || dr.find(ext_rc) != std::string::npos) {
                            found_r = true;
                            break;
                        }
                    }
                    if (!found_r) {
                        // Allow anchor overlap edges directly matching s1/s2 tails
                        if (ep_tails[i1].find(km_sv) == std::string::npos &&
                            ep_entries[i2].find(km_sv) == std::string::npos) {
                            read_supported = false;
                            break;
                        }
                    }
                }
                if (!read_supported) continue;
            }
        }

        std::string s1_clean = s1.substr(0u, s1.size() - back1);
        std::string s2_clean = s2.substr(back2);
        if (eff_gap < 0) {
            const size_t ov = static_cast<size_t>(-eff_gap);
            if (ov >= s1_clean.size() || ov >= s2_clean.size()) continue;
            size_t mm_ov = 0u;
            for (size_t oi = 0u; oi < ov; ++oi) {
                if (s1_clean[s1_clean.size() - ov + oi] != s2_clean[oi]) mm_ov++;
            }
            if (mm_ov * 100u > ov * 3u) continue;
        }

        if (ep1.u == ep2.u) {
            deactivate_short_tip_brush(g, ep1, ep1.u);
            deactivate_short_tip_brush(g, ep2, ep1.u);
            if (eff_gap >= 0) {
                if (s1.size() <= back1 + back2) continue;
                g.nodes[ep1.u].seq = s1.substr(back2, s1.size() - back1 - back2) + walk.substr(0u, static_cast<size_t>(eff_gap));
            } else {
                const size_t ov = static_cast<size_t>(-eff_gap);
                if (s1.size() <= back1 + back2 + ov) continue;
                g.nodes[ep1.u].seq = s1.substr(back2, s1.size() - back1 - back2 - ov);
            }
            g.nodes[ep1.u].is_circular = true;
        } else {
            deactivate_short_tip_brush(g, ep1, ep2.u);
            deactivate_short_tip_brush(g, ep2, ep1.u);
            OrientNode dst2 = ep2.rc();
            std::vector<OrientNode> preds;
            for (const auto& r_in : g.outs(ep1.rc())) {
                OrientNode p = r_in.rc();
                if (p.u != ep1.u && p.u != ep2.u) preds.push_back(p);
            }
            std::vector<OrientNode> succs;
            for (const auto& nx : g.outs(dst2)) {
                if (nx.u != ep1.u && nx.u != ep2.u) succs.push_back(nx);
            }
            std::string merged_seq;
            if (eff_gap >= 0) {
                merged_seq = s1_clean + walk.substr(0u, static_cast<size_t>(eff_gap)) + s2_clean;
            } else {
                const size_t ov = static_cast<size_t>(-eff_gap);
                merged_seq = s1_clean + s2_clean.substr(ov);
            }
            uint32_t mid_id = static_cast<uint32_t>(g.nodes.size());
            Unitig mu;
            mu.id = mid_id;
            double w1 = static_cast<double>(s1_clean.size());
            double w2 = static_cast<double>(s2_clean.size());
            mu.cov = (g.nodes[ep1.u].cov * w1 + g.nodes[ep2.u].cov * w2) / std::max(1.0, w1 + w2);
            mu.seq = std::move(merged_seq);
            mu.is_circular = false;
            mu.active = true;
            g.deactivate_node(ep1.u);
            g.deactivate_node(ep2.u);
            g.nodes.push_back(std::move(mu));
            g.out_adj.emplace_back();
            g.out_adj.emplace_back();
            OrientNode mn{mid_id, 0};
            for (const auto& p : preds) g.add_edge(p, mn);
            for (const auto& nx : succs) g.add_edge(mn, nx);
        }

        used_ep.insert(k1);
        used_ep.insert(k2);
        used_ep.insert(port_key(ep1.rc()));
        used_ep.insert(port_key(ep2.rc()));
        bridged++;
    }
    return bridged;
}

size_t DeadEndLocalAssembler::bridge_dead_ends(
    BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const ReadPairPool* pool,
    int threads,
    const std::string& mode
) {
    if (!rps.has_r2 || pool == nullptr || !pool->loaded) return 0;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const size_t min_cnt = is_meta ? 6u : 3u;
    const double cov_lo = is_meta ? 0.55 : 0.40;
    const double cov_hi = is_meta ? 1.80 : 2.50;
    const size_t ol = static_cast<size_t>(g.overlap);
    const double edge_win = rps.ins.mu + 2.5 * rps.ins.sigma;
    (void)threads;

    auto pair_key = [](uint64_t a, uint64_t b) noexcept -> std::pair<uint64_t, uint64_t> {
        return (a <= b) ? std::make_pair(a, b) : std::make_pair(b, a);
    };
    struct PairHash {
        size_t operator()(const std::pair<uint64_t, uint64_t>& p) const noexcept {
            return static_cast<size_t>(splitmix64(p.first ^ splitmix64(p.second + 0x9E3779B97F4A7C15ULL)));
        }
    };
    struct SlotDist {
        uint32_t slot = 0;
        float dist = 0.0f;
    };
    struct PairSlotDist {
        uint32_t s1 = 0;
        uint32_t s2 = 0;
        float dist_sum = 0.0f;
    };
    struct DeadPairStat {
        std::vector<int64_t> est_gaps;
        std::vector<PairSlotDist> read_pairs;
    };

    auto dist_from_read_5p_to_idx_end = [&](size_t slot, size_t idx) -> double {
        const auto& m = rps.mappings[slot];
        const OrientNode* p = rps.path_data(slot);
        if (idx >= static_cast<size_t>(m.path_len)) return -1.0;
        uint32_t u0 = p[0].u;
        if (u0 >= g.nodes.size()) return -1.0;
        double d = static_cast<double>(g.nodes[u0].seq.size()) - static_cast<double>(m.start_off);
        for (size_t j = 1u; j <= idx; ++j) {
            uint32_t uj = p[j].u;
            if (uj >= g.nodes.size()) return -1.0;
            size_t lj = g.nodes[uj].seq.size();
            d += static_cast<double>(lj > ol ? (lj - ol) : 0u);
        }
        return d;
    };

    constexpr int KL = 25;
    KmerCodec<uint64_t> codec(KL);
    size_t total_bridged = 0;

    // Single bridging pass; caller drives round 2 after contract_linear_paths + incremental ReadPathStore refresh
    for (int round = 0; round < 1; ++round) {
    std::vector<OrientNode> dead_ends;
    for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
        if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
        if (g.nodes[u].seq.size() < 300u) continue;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode ep{u, d};
            if (g.out_deg(ep) == 0) dead_ends.push_back(ep);
        }
    }
    if (dead_ends.size() < 2u) break;

    std::unordered_set<uint64_t> dead_set;
    for (const auto& ep : dead_ends) dead_set.insert(port_key(ep));

    // Build unique 25-mer index over the first 250 bp of each dead-end inward entry (ep.rc())
    // so short-insert pairs where one mate steps across an unbridged gap (and is thus unmapped in rps)
    // still geometrically anchor and vote for (ep1, ep2) without any magic-number tuning.
    static constexpr uint64_t ENTRY_DUP = UINT64_MAX;
    FlatRobinHoodMap<uint64_t, uint64_t> entry_seed_map(std::max<size_t>(1024u, dead_ends.size() * 256u), 0.72f);
    for (const auto& ep : dead_ends) {
        const uint64_t epk = port_key(ep);
        const std::string s_in = g.orient_seq(ep.rc());
        const size_t scan_lim = std::min<size_t>(s_in.size(), 250u);
        if (scan_lim < static_cast<size_t>(KL)) continue;
        uint64_t km = 0;
        int valid = 0;
        for (size_t i = 0; i < scan_lim; ++i) {
            const uint8_t b = char_to_2bit(s_in[i]);
            if (b == 0xFFu) { km = 0; valid = 0; continue; }
            km = codec.shift_left(km, b);
            if (++valid >= KL) {
                const uint64_t off = static_cast<uint64_t>(i + 1u - static_cast<size_t>(KL));
                const uint64_t packed = (epk << 16) | (off & 0xFFFFULL);
                uint64_t* existing = entry_seed_map.find(km);
                if (!existing) {
                    entry_seed_map.set(km, packed);
                } else if (*existing != packed) {
                    *existing = ENTRY_DUP;
                }
            }
        }
    }

    std::unordered_map<std::pair<uint64_t, uint64_t>, DeadPairStat, PairHash> stats;
    std::unordered_map<uint64_t, std::vector<SlotDist>> unmapped_mates;
    std::string mate_buf;
    mate_buf.reserve(320);

    for (const auto& ep : dead_ends) {
        uint64_t epk = port_key(ep);
        const size_t Lu = g.nodes[ep.u].seq.size();
        for (uint32_t slot : rps.slots_for_node(ep.u)) {
            if (!rps.is_unique(slot) || rps.mappings[slot].mm > 1u) continue;
            const auto& m = rps.mappings[slot];
            if (m.path_len == 0u) continue;
            const OrientNode* p1 = rps.path_data(slot);
            // 放行 path_len >= 2 跨节点读段，仅要求其末节点指向当前死端 ep
            if (p1[m.path_len - 1u] != ep) continue;
            double dist_out = dist_from_read_5p_to_idx_end(slot, static_cast<size_t>(m.path_len - 1u));
            if (dist_out < 0.0 || dist_out > edge_win) continue;

            uint32_t mate = slot ^ 1u;
            if (mate >= rps.mappings.size()) continue;
            if (!rps.is_mapped(mate)) {
                unmapped_mates[epk].push_back(SlotDist{mate, static_cast<float>(dist_out)});
                if (mate < pool->slot_count()) {
                    pool->decode_slot_into(mate, mate_buf);
                    const std::string mate_fwd = rev_comp_str(mate_buf);
                    const size_t lm = mate_fwd.size();
                    if (lm >= static_cast<size_t>(KL + 1)) {
                        uint64_t matched_ep2k = ENTRY_DUP;
                        int64_t matched_delta = 0;
                        size_t agree_seeds = 0u;
                        bool conflict = false;
                        uint64_t km = 0;
                        int valid = 0;
                        for (size_t i = 0; i < lm; ++i) {
                            const uint8_t b = char_to_2bit(mate_fwd[i]);
                            if (b == 0xFFu) { km = 0; valid = 0; continue; }
                            km = codec.shift_left(km, b);
                            if (++valid < KL) continue;
                            const uint64_t* hit = entry_seed_map.find(km);
                            if (!hit || *hit == ENTRY_DUP) continue;
                            const uint64_t cand_ep2k = (*hit) >> 16;
                            const int64_t cand_off = static_cast<int64_t>((*hit) & 0xFFFFULL);
                            const int64_t pm = static_cast<int64_t>(i + 1u - static_cast<size_t>(KL));
                            const int64_t delta = cand_off - pm;
                            if (matched_ep2k == ENTRY_DUP) {
                                matched_ep2k = cand_ep2k;
                                matched_delta = delta;
                                agree_seeds = 1u;
                            } else if (cand_ep2k == matched_ep2k && std::abs(delta - matched_delta) <= 2) {
                                agree_seeds++;
                            } else if (cand_ep2k != matched_ep2k) {
                                conflict = true;
                                break;
                            }
                        }
                        if (!conflict && matched_ep2k != ENTRY_DUP && agree_seeds >= 2u && dead_set.count(matched_ep2k)) {
                            OrientNode ep2{static_cast<uint32_t>(matched_ep2k >> 1), static_cast<uint8_t>(matched_ep2k & 1)};
                            if (!(ep2.u == ep.u && (ep2.dir == ep.dir || Lu < 1000u))) {
                                // Verify overlap mismatch rate (<= 4%) between mate_fwd and ep2.rc() entry
                                const std::string s_in2 = g.orient_seq(ep2.rc());
                                size_t ov_cmp = 0u, ov_mm = 0u;
                                for (size_t mi = 0u; mi < lm; ++mi) {
                                    const int64_t rpos = static_cast<int64_t>(mi) + matched_delta;
                                    if (rpos >= 0 && static_cast<size_t>(rpos) < s_in2.size()) {
                                        ov_cmp++;
                                        if (mate_fwd[mi] != s_in2[static_cast<size_t>(rpos)]) ov_mm++;
                                    }
                                }
                                const bool mm_ok = (ov_cmp >= static_cast<size_t>(KL)) &&
                                                   (ov_mm * 25u <= ov_cmp); // <= 4% mismatch
                                if (!mm_ok) continue;
                                const double dist2 = static_cast<double>(matched_delta) + static_cast<double>(lm);
                                if (dist2 >= 0.0 && dist2 <= edge_win) {
                                    const double est_gap = rps.ins.mu - dist_out - dist2;
                                    const double min_est_gap = std::min(-200.0, -static_cast<double>(g.k) - 40.0);
                                    if (est_gap >= min_est_gap && est_gap <= rps.ins.mu + rps.ins.sigma) {
                                        auto pk = pair_key(epk, matched_ep2k);
                                        auto& st = stats[pk];
                                        st.est_gaps.push_back(static_cast<int64_t>(std::round(est_gap)));
                                        st.read_pairs.push_back(PairSlotDist{slot, mate, static_cast<float>(dist_out + dist2)});
                                    }
                                }
                            }
                        }
                    }
                }
                continue;
            }
            if (!rps.is_unique(mate) || rps.mappings[mate].mm > 1u) continue;
            const auto& mm = rps.mappings[mate];
            if (mm.path_len == 0u) continue;
            const OrientNode* p2 = rps.path_data(mate);
            OrientNode ep2 = p2[mm.path_len - 1u];
            if (ep2.u == ep.u && (ep2.dir == ep.dir || Lu < 1000u)) continue;
            uint64_t ep2k = port_key(ep2);
            if (!dead_set.count(ep2k)) continue;
            double dist2 = dist_from_read_5p_to_idx_end(mate, static_cast<size_t>(mm.path_len - 1u));
            if (dist2 < 0.0 || dist2 > edge_win) continue;

            double est_gap = rps.ins.mu - dist_out - dist2;
            double min_est_gap = std::min(-200.0, -static_cast<double>(g.k) - 40.0);
            if (est_gap < min_est_gap || est_gap > rps.ins.mu + rps.ins.sigma) continue;

            auto pk = pair_key(epk, ep2k);
            auto& st = stats[pk];
            st.est_gaps.push_back(static_cast<int64_t>(std::round(est_gap)));
            st.read_pairs.push_back(PairSlotDist{slot, mate, static_cast<float>(dist_out + dist2)});
        }
    }

    // 按离端距离升序排序，消除先到先得截断偏置
    for (auto& kv : unmapped_mates) {
        auto& v = kv.second;
        std::sort(v.begin(), v.end(), [](const SlotDist& a, const SlotDist& b) {
            if (a.dist != b.dist) return a.dist < b.dist;
            return a.slot < b.slot;
        });
        if (v.size() > 400u) v.resize(400u);
    }

    // Reciprocal best dead-end partner selection
    std::unordered_map<uint64_t, std::pair<uint64_t, size_t>> best_for, second_for;
    for (const auto& kv : stats) {
        size_t cnt = kv.second.est_gaps.size();
        if (cnt < min_cnt) continue;
        auto update = [&](uint64_t a, uint64_t b) {
            auto it = best_for.find(a);
            if (it == best_for.end() || cnt > it->second.second) {
                if (it != best_for.end()) second_for[a] = it->second;
                best_for[a] = {b, cnt};
            } else if (!second_for.count(a) || cnt > second_for[a].second) {
                second_for[a] = {b, cnt};
            }
        };
        update(kv.first.first, kv.first.second);
        update(kv.first.second, kv.first.first);
    }

    // Deterministic ordering of stats keys
    std::vector<std::pair<uint64_t, uint64_t>> stat_keys;
    stat_keys.reserve(stats.size());
    for (const auto& kv : stats) stat_keys.push_back(kv.first);
    std::sort(stat_keys.begin(), stat_keys.end());

    std::unordered_set<uint64_t> used_ep;
    size_t bridged = 0;

    for (const auto& sk : stat_keys) {
        const auto& stat_val = stats.at(sk);
        uint64_t k1 = sk.first;
        uint64_t k2 = sk.second;
        if (used_ep.count(k1) || used_ep.count(k2)) continue;
        if (best_for[k1].first != k2 || best_for[k2].first != k1) continue;
        size_t cnt = stat_val.est_gaps.size();
        if (cnt < min_cnt) continue;
        if (second_for.count(k1) && cnt < 2u * second_for[k1].second) continue;
        if (second_for.count(k2) && cnt < 2u * second_for[k2].second) continue;

        std::vector<int64_t> gaps = stat_val.est_gaps;
        std::sort(gaps.begin(), gaps.end());
        double med_gap = static_cast<double>(gaps[gaps.size() / 2]);
        double min_med_gap = -static_cast<double>(g.k) - 40.0;
        if (med_gap < min_med_gap || med_gap > rps.ins.mu + rps.ins.sigma) continue;

        OrientNode ep1{static_cast<uint32_t>(k1 >> 1), static_cast<uint8_t>(k1 & 1)};
        OrientNode ep2{static_cast<uint32_t>(k2 >> 1), static_cast<uint8_t>(k2 & 1)};
        if (!g.nodes[ep1.u].active || !g.nodes[ep2.u].active) continue;
        if (ep1.u == ep2.u && (ep1.dir == ep2.dir || g.nodes[ep1.u].seq.size() < 1000u || g.nodes[ep1.u].is_circular)) continue;
        double cov_r = g.nodes[ep1.u].cov / std::max(0.1, g.nodes[ep2.u].cov);
        if (cov_r < cov_lo || cov_r > cov_hi) continue;
        // ep1 points outward; ep2 points outward so entry into ep2.rc() continues the chain
        OrientNode dst2 = ep2.rc();
        std::string s1 = g.orient_seq(ep1);
        std::string s2 = g.orient_seq(dst2);
        if (s1.size() < 200u || s2.size() < 200u) continue;

        double tol = std::max(80.0, 2.5 * rps.ins.sigma);

        // Negative-gap / short-overlap closure without inserting N bases
        if (med_gap < 15.0) {
            const size_t min_ov = 12u;
            const size_t max_ov = std::min({
                static_cast<size_t>(g.k) + 40u,
                size_t(180u),
                s1.size() / 2u,
                s2.size() / 2u
            });
            size_t found_ov = 0;
            if (max_ov >= min_ov) {
                for (size_t ov = max_ov; ov >= min_ov; --ov) {
                    if (std::memcmp(s1.data() + (s1.size() - ov), s2.data(), ov) == 0) {
                        found_ov = ov;
                        break;
                    }
                }
                if (found_ov == 0u) {
                    std::vector<int> ov_prev, ov_curr;
                    std::string_view s1v(s1), s2v(s2);
                    for (size_t ov = max_ov; ov >= min_ov; --ov) {
                        int ed = banded_edit_distance(
                            s1v.substr(s1v.size() - ov, ov),
                            s2v.substr(0u, ov),
                            1,
                            ov_prev,
                            ov_curr
                        );
                        if (ed <= 1) {
                            found_ov = ov;
                            break;
                        }
                    }
                }
            }
            if (found_ov > 0u && std::fabs(med_gap + static_cast<double>(found_ov)) <= tol) {
                if (ep1.u == ep2.u) {
                    g.nodes[ep1.u].seq = s1.substr(0, s1.size() - found_ov);
                    g.nodes[ep1.u].is_circular = true;
                    used_ep.insert(k1);
                    used_ep.insert(k2);
                    bridged++;
                    continue;
                }
                // Merge two distinct unitigs directly across the detected suffix-prefix overlap
                std::vector<OrientNode> preds;
                for (const auto& r_in : g.outs(ep1.rc())) {
                    OrientNode p = r_in.rc();
                    if (p.u != ep1.u && p.u != ep2.u) preds.push_back(p);
                }
                std::vector<OrientNode> succs;
                for (const auto& nx : g.outs(dst2)) {
                    if (nx.u != ep1.u && nx.u != ep2.u) succs.push_back(nx);
                }
                uint32_t mid = static_cast<uint32_t>(g.nodes.size());
                Unitig mu;
                mu.id = mid;
                double w1 = static_cast<double>(s1.size());
                double w2 = static_cast<double>(s2.size());
                mu.cov = (g.nodes[ep1.u].cov * w1 + g.nodes[ep2.u].cov * w2) / std::max(1.0, w1 + w2);
                mu.seq = s1 + s2.substr(found_ov);
                mu.is_circular = false;
                mu.active = true;
                g.deactivate_node(ep1.u);
                g.deactivate_node(ep2.u);
                g.nodes.push_back(std::move(mu));
                g.out_adj.emplace_back();
                g.out_adj.emplace_back();
                OrientNode mn{mid, 0};
                for (const auto& p : preds) g.add_edge(p, mn);
                for (const auto& nx : succs) g.add_edge(mn, nx);
                used_ep.insert(k1);
                used_ep.insert(k2);
                used_ep.insert(port_key(ep1.rc()));
                used_ep.insert(port_key(dst2));
                bridged++;
                continue;
            }
        }

        // Collect local reads for micro-assembly (按离端距离优先保留最接近死端的读段)
        FlatRobinHoodMap<uint64_t, uint32_t> ktab(4096, 0.72f);
        auto add_seq_kmers = [&](std::string_view sv, uint32_t delta) {
            if (sv.size() < static_cast<size_t>(KL)) return;
            uint64_t curr = 0;
            int valid = 0;
            for (size_t i = 0; i < sv.size(); ++i) {
                uint8_t b = char_to_2bit(sv[i]);
                if (b == 0xFF) { curr = 0; valid = 0; continue; }
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid >= KL) ktab.add_sat_capped(curr, delta, 10000u);
            }
        };
        std::string flank1 = s1.substr(s1.size() - std::min<size_t>(s1.size(), 260u));
        std::string flank2 = s2.substr(0, std::min<size_t>(s2.size(), 260u));
        add_seq_kmers(flank1, 2u);
        add_seq_kmers(flank2, 2u);
        std::string rbuf;
        auto ingest_slot = [&](uint32_t sl) {
            if (sl >= pool->slot_count()) return;
            pool->decode_slot_into(sl, rbuf);
            add_seq_kmers(rbuf, 1u);
            add_seq_kmers(rev_comp_str(rbuf), 1u);
        };
        std::vector<PairSlotDist> rpairs = stat_val.read_pairs;
        std::sort(rpairs.begin(), rpairs.end(), [](const PairSlotDist& a, const PairSlotDist& b) {
            if (a.dist_sum != b.dist_sum) return a.dist_sum < b.dist_sum;
            return a.s1 < b.s1;
        });
        const size_t n_rp_keep = std::min<size_t>(rpairs.size(), 600u);
        for (size_t ri = 0; ri < n_rp_keep; ++ri) {
            ingest_slot(rpairs[ri].s1);
            ingest_slot(rpairs[ri].s2);
        }
        if (unmapped_mates.count(k1)) for (const auto& sd : unmapped_mates[k1]) ingest_slot(sd.slot);
        if (unmapped_mates.count(k2)) for (const auto& sd : unmapped_mates[k2]) ingest_slot(sd.slot);

        // 死端末端向内回退 0..40 bp 寻找高覆盖无错配 25-mer 锚点（优先达到窗口峰值 70% 的最靠端锚点）
        uint64_t start_km = 0, goal_km = 0;
        size_t back1 = 0u, back2 = 0u;
        uint32_t max_cv1 = 0u, max_cv2 = 0u;
        const size_t max_b1 = std::min<size_t>(40u, flank1.size() - static_cast<size_t>(KL));
        const size_t max_b2 = std::min<size_t>(40u, flank2.size() - static_cast<size_t>(KL));
        std::vector<uint32_t> cov_b1(max_b1 + 1u, 0u), cov_b2(max_b2 + 1u, 0u);
        std::vector<uint64_t> km_b1(max_b1 + 1u, 0ULL), km_b2(max_b2 + 1u, 0ULL);
        for (size_t b = 0u; b <= max_b1; ++b) {
            uint64_t km = 0;
            if (!codec.encode(flank1, flank1.size() - static_cast<size_t>(KL) - b, km)) continue;
            const uint32_t* cp = ktab.find(km);
            uint32_t cv = cp ? *cp : 0u;
            km_b1[b] = km;
            cov_b1[b] = cv;
            if (cv > max_cv1) max_cv1 = cv;
        }
        for (size_t b = 0u; b <= max_b2; ++b) {
            uint64_t km = 0;
            if (!codec.encode(flank2, b, km)) continue;
            const uint32_t* cp = ktab.find(km);
            uint32_t cv = cp ? *cp : 0u;
            km_b2[b] = km;
            cov_b2[b] = cv;
            if (cv > max_cv2) max_cv2 = cv;
        }
        bool found_s = false, found_g = false;
        const uint32_t thr_cv1 = std::max<uint32_t>(3u, static_cast<uint32_t>(std::ceil(0.7 * static_cast<double>(max_cv1))));
        const uint32_t thr_cv2 = std::max<uint32_t>(3u, static_cast<uint32_t>(std::ceil(0.7 * static_cast<double>(max_cv2))));
        for (size_t b = 0u; b <= max_b1; ++b) {
            if (cov_b1[b] >= thr_cv1) {
                start_km = km_b1[b];
                back1 = b;
                found_s = true;
                break;
            }
        }
        if (!found_s && max_cv1 > 0u) {
            for (size_t b = 0u; b <= max_b1; ++b) {
                if (cov_b1[b] == max_cv1) { start_km = km_b1[b]; back1 = b; found_s = true; break; }
            }
        }
        for (size_t b = 0u; b <= max_b2; ++b) {
            if (cov_b2[b] >= thr_cv2) {
                goal_km = km_b2[b];
                back2 = b;
                found_g = true;
                break;
            }
        }
        if (!found_g && max_cv2 > 0u) {
            for (size_t b = 0u; b <= max_b2; ++b) {
                if (cov_b2[b] == max_cv2) { goal_km = km_b2[b]; back2 = b; found_g = true; break; }
            }
        }
        if (!found_s || !found_g) continue;

        // Prune isolated 1x dead-end tips while preserving connected 1x bridge paths
        for (int pr_round = 0; pr_round < KL; ++pr_round) {
            std::vector<uint64_t> to_prune;
            ktab.for_each([&](uint64_t km, uint32_t val) {
                if (val != 1u || km == start_km || km == goal_km) return;
                bool has_in = false, has_out = false;
                for (uint8_t b = 0; b < 4; ++b) {
                    if (!has_in) {
                        const uint32_t* ip = ktab.find(codec.shift_right(km, b));
                        if (ip && *ip > 0u) has_in = true;
                    }
                    if (!has_out) {
                        const uint32_t* op = ktab.find(codec.shift_left(km, b));
                        if (op && *op > 0u) has_out = true;
                    }
                    if (has_in && has_out) break;
                }
                if (!has_in || !has_out) to_prune.push_back(km);
            });
            if (to_prune.empty()) break;
            for (uint64_t km : to_prune) ktab.set(km, 0u);
        }

        int max_steps = std::max(60, static_cast<int>(std::round(med_gap + static_cast<double>(back1 + back2) + 2.0 * rps.ins.sigma + 150.0)));
        auto dijkstra_find = [&](uint32_t min_k_cov, std::string& out_interior) -> bool {
            struct DjkState {
                uint32_t min_cov;
                int dist;
                uint64_t km;
                bool operator<(const DjkState& o) const noexcept {
                    if (min_cov != o.min_cov) return min_cov < o.min_cov;
                    return dist > o.dist;
                }
            };
            std::priority_queue<DjkState> pq;
            std::unordered_map<uint64_t, std::pair<uint64_t, char>> parent;
            std::unordered_map<uint64_t, uint32_t> best_cov;
            std::unordered_map<uint64_t, int> best_dist;

            pq.push({UINT32_MAX, 0, start_km});
            best_cov[start_km] = UINT32_MAX;
            best_dist[start_km] = 0;

            int goal_found = 0;
            uint32_t best_goal_cov = 0u;
            uint32_t second_goal_cov = 0u;
            int best_goal_dist = max_steps + 1;
            std::pair<uint64_t, char> goal_parent{0, 'A'};
            constexpr size_t MAX_STATES = 8000u;
            size_t popped = 0u;

            while (!pq.empty() && popped < MAX_STATES) {
                DjkState st = pq.top();
                pq.pop();
                auto it_c = best_cov.find(st.km);
                auto it_d = best_dist.find(st.km);
                if (it_c == best_cov.end() || it_d == best_dist.end()) continue;
                if (st.min_cov < it_c->second || (st.min_cov == it_c->second && st.dist > it_d->second)) continue;
                if (goal_found >= 1 &&
                    static_cast<double>(st.min_cov) < 0.35 * static_cast<double>(best_goal_cov)) {
                    break;
                }
                popped++;
                if (st.dist >= max_steps) continue;

                for (uint8_t b = 0; b < 4; ++b) {
                    uint64_t nxt = codec.shift_left(st.km, b);
                    const uint32_t* cp = ktab.find(nxt);
                    if (!cp || *cp < min_k_cov) continue;
                    uint32_t cand_cov = (nxt == goal_km)
                        ? ((st.min_cov == UINT32_MAX) ? *cp : st.min_cov)
                        : std::min(st.min_cov, *cp);
                    int cand_dist = st.dist + 1;

                    if (nxt == goal_km) {
                        if (goal_found == 0) {
                            goal_found = 1;
                            best_goal_cov = cand_cov;
                            best_goal_dist = cand_dist;
                            goal_parent = {st.km, bit2_to_char(b)};
                        } else if (cand_cov > best_goal_cov ||
                                   (cand_cov == best_goal_cov && cand_dist < best_goal_dist)) {
                            if (st.km != goal_parent.first) {
                                second_goal_cov = std::max(second_goal_cov, best_goal_cov);
                                goal_found = 2;
                            }
                            best_goal_cov = cand_cov;
                            best_goal_dist = cand_dist;
                            goal_parent = {st.km, bit2_to_char(b)};
                        } else if (st.km != goal_parent.first) {
                            second_goal_cov = std::max(second_goal_cov, cand_cov);
                            goal_found = 2;
                        }
                        continue;
                    }

                    auto nc_it = best_cov.find(nxt);
                    if (nc_it != best_cov.end()) {
                        int nd = best_dist[nxt];
                        if (cand_cov < nc_it->second || (cand_cov == nc_it->second && cand_dist >= nd)) continue;
                    }
                    best_cov[nxt] = cand_cov;
                    best_dist[nxt] = cand_dist;
                    parent[nxt] = {st.km, bit2_to_char(b)};
                    pq.push({cand_cov, cand_dist, nxt});
                }
            }
            if (goal_found == 0) return false;
            if (goal_found >= 2 &&
                static_cast<double>(second_goal_cov) >= 0.35 * static_cast<double>(best_goal_cov)) {
                return false;
            }
            std::string walk;
            walk.push_back(goal_parent.second);
            uint64_t cur = goal_parent.first;
            int trace_steps = 0;
            while (cur != start_km) {
                if (++trace_steps > max_steps + 5) return false;
                auto it = parent.find(cur);
                if (it == parent.end()) return false;
                walk.push_back(it->second.second);
                cur = it->second.first;
            }
            std::reverse(walk.begin(), walk.end());
            if (walk.size() < static_cast<size_t>(KL)) return false;
            out_interior = walk.substr(0, walk.size() - static_cast<size_t>(KL));
            return true;
        };

        std::string interior;
        bool used_1x = false;
        bool ok_bfs = dijkstra_find(2u, interior);
        if (!ok_bfs && !is_meta && cnt >= 5u && med_gap <= 200.0) {
            ok_bfs = dijkstra_find(1u, interior);
            used_1x = ok_bfs;
        }
        if (!ok_bfs) continue;

        double exp_int = std::max(0.0, med_gap) + static_cast<double>(back1 + back2);
        double max_dev = used_1x ? std::min(tol, std::max(30.0, rps.ins.sigma)) : tol;
        if (std::fabs(static_cast<double>(interior.size()) - exp_int) > max_dev) continue;

        if (s1.size() <= back1 + ol || s2.size() <= back2 + ol) continue;
        std::string s1_trim = s1.substr(0, s1.size() - back1);
        std::string s2_trim = s2.substr(back2);

        if (ep1.u == ep2.u) {
            if (s1.size() <= back1 + back2) continue;
            g.nodes[ep1.u].seq = s1.substr(back2, s1.size() - back1 - back2) + interior;
            g.nodes[ep1.u].is_circular = true;
            used_ep.insert(k1);
            used_ep.insert(k2);
            bridged++;
            continue;
        }

        // Attach bridge node respecting bidirected overlap contract
        if (back1 > 0u) {
            g.nodes[ep1.u].seq = (ep1.dir == 0u) ? s1_trim : rev_comp_str(s1_trim);
        }
        if (back2 > 0u) {
            g.nodes[ep2.u].seq = (dst2.dir == 0u) ? s2_trim : rev_comp_str(s2_trim);
        }
        std::string bridge_seq = s1_trim.substr(s1_trim.size() - ol) + interior + s2_trim.substr(0, ol);
        uint32_t bid = static_cast<uint32_t>(g.nodes.size());
        Unitig bu;
        bu.id = bid;
        bu.seq = std::move(bridge_seq);
        bu.cov = 0.5 * (g.nodes[ep1.u].cov + g.nodes[ep2.u].cov);
        bu.is_circular = false;
        bu.active = true;
        g.nodes.push_back(std::move(bu));
        g.out_adj.emplace_back();
        g.out_adj.emplace_back();
        g.add_edge(ep1, OrientNode{bid, 0});
        g.add_edge(OrientNode{bid, 0}, dst2);

        used_ep.insert(k1);
        used_ep.insert(k2);
        bridged++;
    }
    total_bridged += bridged;
    if (bridged == 0u) break;
    }
    return total_bridged;
}

std::vector<std::string> DeadEndLocalAssembler::extend_dead_ends_local_dbg(
    const BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const ReadPairPool* pool,
    size_t min_ext_len,
    const std::string& mode,
    size_t max_dead_ends
) {
    std::vector<std::string> out_exts;
    if (!rps.has_r2 || pool == nullptr || !pool->loaded) return out_exts;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const uint32_t min_loc_cov = is_meta ? 3u : 2u;
    const double edge_win = rps.ins.mu + 2.5 * rps.ins.sigma;
    constexpr size_t MAX_READS_PER_EP = 300u;
    constexpr size_t MAX_EXT_STEPS = 400u;
    constexpr size_t ANCHOR_KEEP = 180u;

    std::vector<OrientNode> dead_ends;
    for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
        if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
        if (g.nodes[u].seq.size() < 300u) continue;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode ep{u, d};
            if (g.out_deg(ep) == 0) dead_ends.push_back(ep);
        }
    }
    if (dead_ends.empty()) return out_exts;
    if (dead_ends.size() > max_dead_ends) dead_ends.resize(max_dead_ends);

    auto try_extend_with_k = [&](const std::string& ep_seq, const std::vector<std::string>& reads, int kl, std::string& out_seq) -> bool {
        if (ep_seq.size() < static_cast<size_t>(kl + 10) || reads.size() < 4u) return false;
        KmerCodec<uint64_t> codec(kl);
        FlatRobinHoodMap<uint64_t, uint32_t> ktab(1024, 0.70f);
        auto add_seq = [&](const std::string& s) {
            if (s.size() < static_cast<size_t>(kl)) return;
            uint64_t km = 0ULL;
            int v = 0;
            for (char ch : s) {
                uint8_t b = char_to_2bit(ch);
                if (b == 0xFFu) { km = 0ULL; v = 0; continue; }
                km = codec.shift_left(km, b);
                if (++v >= kl) ktab.add_sat_capped(km, 1u, 10000u);
            }
        };
        // Seed anchor tail window + local reads (and RC for unoriented coverage consistency)
        const size_t anc_off = (ep_seq.size() > 300u) ? (ep_seq.size() - 300u) : 0u;
        add_seq(ep_seq.substr(anc_off));
        for (const auto& r : reads) {
            add_seq(r);
            add_seq(rev_comp_str(r));
        }
        // Allow backing off 0..30 bp from dead-end tip to skip low-coverage terminal glitches
        const size_t max_back = std::min<size_t>(30u, ep_seq.size() - static_cast<size_t>(kl));
        for (size_t back = 0u; back <= max_back; ++back) {
            const size_t st_pos = ep_seq.size() - static_cast<size_t>(kl) - back;
            uint64_t cur = 0ULL;
            if (!codec.encode(ep_seq, st_pos, cur)) continue;
            std::unordered_set<uint64_t> seen;
            seen.insert(cur);
            std::string ext;
            for (size_t step = 0u; step < MAX_EXT_STEPS + back; ++step) {
                uint8_t best_b = 0u;
                uint32_t best_c = 0u;
                uint32_t second_c = 0u;
                int n_valid = 0;
                for (uint8_t b = 0u; b < 4u; ++b) {
                    uint64_t nxt = codec.shift_left(cur, b);
                    const uint32_t* cp = ktab.find(nxt);
                    if (!cp || *cp < min_loc_cov) continue;
                    n_valid++;
                    if (*cp > best_c) {
                        second_c = best_c;
                        best_c = *cp;
                        best_b = b;
                    } else if (*cp > second_c) {
                        second_c = *cp;
                    }
                }
                if (n_valid == 0) break;
                // Reject genuine branch forks unless dominant arm >= 4x secondary noise
                if (n_valid >= 2 && best_c < 4u * second_c) break;
                uint64_t nxt = codec.shift_left(cur, best_b);
                if (!seen.insert(nxt).second) break;
                ext.push_back(bit2_to_char(best_b));
                cur = nxt;
            }
            if (ext.size() > back + min_ext_len) {
                const size_t keep_a = std::min(ANCHOR_KEEP, ep_seq.size() - back);
                out_seq = ep_seq.substr(ep_seq.size() - back - keep_a, keep_a) + ext;
                return true;
            }
        }
        return false;
    };

    std::string buf;
    std::vector<std::string> local_reads;
    std::unordered_set<uint32_t> seen_slots;
    for (const auto& ep : dead_ends) {
        const std::string ep_seq = g.orient_seq(ep);
        const size_t Lu = ep_seq.size();
        local_reads.clear();
        seen_slots.clear();
        for (uint32_t slot : rps.slots_for_node(ep.u)) {
            if (local_reads.size() >= MAX_READS_PER_EP) break;
            if (!rps.is_unique(slot) || rps.mappings[slot].mm > 1u) continue;
            const auto& m = rps.mappings[slot];
            if (m.path_len == 0u) continue;
            const OrientNode* p1 = rps.path_data(slot);
            if (p1[m.path_len - 1u] != ep) continue;
            double d_out = static_cast<double>(Lu) - static_cast<double>(m.start_off);
            if (m.path_len > 1u) {
                d_out = static_cast<double>(g.nodes[p1[0].u].seq.size()) - static_cast<double>(m.start_off);
                const size_t ol = static_cast<size_t>(g.overlap);
                for (size_t j = 1u; j < static_cast<size_t>(m.path_len); ++j) {
                    size_t lj = g.nodes[p1[j].u].seq.size();
                    d_out += static_cast<double>(lj > ol ? (lj - ol) : 0u);
                }
            }
            if (d_out < 0.0 || d_out > edge_win) continue;
            if (seen_slots.insert(slot).second && slot < pool->slot_count()) {
                pool->decode_slot_into(slot, buf);
                if (!buf.empty()) local_reads.push_back(buf);
            }
            uint32_t mate = slot ^ 1u;
            const bool mate_usable = (mate < rps.mappings.size()) && (
                !rps.is_mapped(mate) ||
                (rps.path_size(mate) > 0u && rps.path_data(mate)[0].u != ep.u)
            );
            if (mate_usable && mate < pool->slot_count() &&
                local_reads.size() < MAX_READS_PER_EP && seen_slots.insert(mate).second) {
                pool->decode_slot_into(mate, buf);
                if (!buf.empty()) local_reads.push_back(rev_comp_str(buf));
            }
        }
        if (local_reads.size() < 6u) continue;
        std::string ext_seq;
        if (try_extend_with_k(ep_seq, local_reads, 31, ext_seq) ||
            try_extend_with_k(ep_seq, local_reads, 21, ext_seq)) {
            out_exts.push_back(std::move(ext_seq));
        }
    }
    return out_exts;
}

inline bool has_bilateral_pe_conflict(
    const BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    OrientNode ep1,
    OrientNode ep2,
    double target_gap
) {
    size_t m1 = 0u, o1 = 0u, m2 = 0u, o2 = 0u;
    inspect_deadend_pe_links(g, rps, ep1, ep2, target_gap, m1, o1);
    inspect_deadend_pe_links(g, rps, ep2, ep1, target_gap, m2, o2);
    const size_t m_tot = m1 + m2;
    const size_t o_max = std::max(o1, o2);
    return (o_max >= 3u && o_max >= 2u * m_tot) || (m1 == 0u && o1 >= 3u) || (m2 == 0u && o2 >= 3u);
}

} // namespace ngcs_v2
