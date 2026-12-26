// -*- coding: utf-8 -*-
// NGCS v3 Local Dead-End Assembly, Multi-Bubble Haplotype Phasing,
// exSPAnder-Style Path Resolver & PE-Verified Circularization
#ifndef NGCS_PATH_EXPANDER_PHASING_HPP
#define NGCS_PATH_EXPANDER_PHASING_HPP

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <functional>
#include <limits>
#include <queue>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

#include <omp.h>

#include "compact_dbg_v2.hpp"
#include "read_path_index.hpp"

namespace ngcs_v2 {

// ---------------------------------------------------------------------------
// 1. DeadEndLocalAssembler: bridges short high-GC 0x/1x dropout gaps via k=25
// ---------------------------------------------------------------------------
class DeadEndLocalAssembler {
public:
    static inline uint64_t port_key(OrientNode n) noexcept {
        return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
    }

    static size_t bridge_dead_ends(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const ReadPairPool* pool,
        int threads,
        const std::string& mode = "isolate"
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

        std::unordered_set<uint64_t> used_ep;
        size_t bridged = 0;

        for (const auto& kv : stats) {
            uint64_t k1 = kv.first.first;
            uint64_t k2 = kv.first.second;
            if (used_ep.count(k1) || used_ep.count(k2)) continue;
            if (best_for[k1].first != k2 || best_for[k2].first != k1) continue;
            size_t cnt = kv.second.est_gaps.size();
            if (cnt < min_cnt) continue;
            if (second_for.count(k1) && cnt < 2u * second_for[k1].second) continue;
            if (second_for.count(k2) && cnt < 2u * second_for[k2].second) continue;

            std::vector<int64_t> gaps = kv.second.est_gaps;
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
                const size_t min_ov = 15u;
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
            std::vector<PairSlotDist> rpairs = kv.second.read_pairs;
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

            // 死端末端向内回退 0..40 bp 寻找高覆盖无错配 25-mer 锚点
            uint64_t start_km = 0, goal_km = 0;
            size_t back1 = 0u, back2 = 0u;
            uint32_t best_sc1 = 0u, best_sc2 = 0u;
            const size_t max_b1 = std::min<size_t>(40u, flank1.size() - static_cast<size_t>(KL));
            const size_t max_b2 = std::min<size_t>(40u, flank2.size() - static_cast<size_t>(KL));
            bool found_s = false, found_g = false;
            for (size_t b = 0u; b <= max_b1; ++b) {
                uint64_t km = 0;
                if (!codec.encode(flank1, flank1.size() - static_cast<size_t>(KL) - b, km)) continue;
                const uint32_t* cp = ktab.find(km);
                uint32_t cv = cp ? *cp : 0u;
                // 优先选择有读段支持（cv >= 3，因为 flank 本身贡献 2）且最靠端的锚点；否则取最高覆盖
                if (!found_s || (best_sc1 < 3u && cv > best_sc1)) {
                    start_km = km;
                    back1 = b;
                    best_sc1 = cv;
                    found_s = true;
                }
                if (cv >= 4u) break;
            }
            for (size_t b = 0u; b <= max_b2; ++b) {
                uint64_t km = 0;
                if (!codec.encode(flank2, b, km)) continue;
                const uint32_t* cp = ktab.find(km);
                uint32_t cv = cp ? *cp : 0u;
                if (!found_g || (best_sc2 < 3u && cv > best_sc2)) {
                    goal_km = km;
                    back2 = b;
                    best_sc2 = cv;
                    found_g = true;
                }
                if (cv >= 4u) break;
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
};

// ---------------------------------------------------------------------------
// 2. HaplotypeBubblePhaser: phases continuous multi-SNP superbubble chains
// ---------------------------------------------------------------------------
class HaplotypeBubblePhaser {
public:
    struct Site {
        OrientNode entry;
        OrientNode exit;
        OrientNode b[2];
        OrientNode b_exit[2]; // last internal node connecting directly into exit (equals b[i] for 1-node arms)
        double cov[2] = {0.0, 0.0};
        double pos_bp = 0.0; // approximate start coordinate along chain
        size_t span_bp = 0;  // average net interior length
    };

    struct LinkAcc {
        double w[2][2] = {{0.0, 0.0}, {0.0, 0.0}};
        uint32_t c[2][2] = {{0, 0}, {0, 0}};
        double same_w() const noexcept { return w[0][0] + w[1][1]; }
        double cross_w() const noexcept { return w[0][1] + w[1][0]; }
        uint32_t same_c() const noexcept { return c[0][0] + c[1][1]; }
        uint32_t cross_c() const noexcept { return c[0][1] + c[1][0]; }
    };

    // 供中阶 k（如 metagenome k=77）提前解相长路径：禁止无 PE 纯覆盖度强接防止 Switch Error 注入高阶
    static size_t phase_at_mid_tier(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const std::string& mode
    ) {
        return phase_bubble_chains(g, rps, mode, /*allow_cov_bridge=*/false);
    }

    static size_t phase_bubble_chains(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const std::string& mode,
        bool allow_cov_bridge = true
    ) {
        const bool is_meta = (mode == "metagenome" || mode == "meta");
        const size_t max_bubble_len = std::max<size_t>(static_cast<size_t>(12 * g.k), 3000u);
        const double min_cov_ratio = is_meta ? 0.08 : 0.15;
        const size_t ol = static_cast<size_t>(g.overlap);

        std::vector<int> dp_prev, dp_curr;
        auto try_make_site = [&](OrientNode entry, Site& out_s) -> bool {
            if (!g.nodes[entry.u].active || g.nodes[entry.u].is_circular) return false;
            const int od_entry = g.out_deg(entry);
            if (od_entry < 2 || od_entry > 6) return false;

            // 沿单入单出节点追踪最多 2-节点内部链直到汇合点
            struct Arm {
                OrientNode first{};
                OrientNode last{};
                OrientNode exit{};
                double cov = 0.0;
                size_t total_len = 0;
                std::string seq;
                bool ok = false;
            };
            auto trace_arm = [&](OrientNode start) -> Arm {
                Arm a;
                a.first = start;
                a.last = start;
                if (start.u == entry.u || !g.nodes[start.u].active || g.nodes[start.u].is_circular) return a;
                if (g.in_deg(start) != 1 || g.out_deg(start) != 1) return a;
                size_t l0 = g.nodes[start.u].seq.size();
                if (l0 < ol || l0 > max_bubble_len) return a;
                OrientNode cur = start;
                OrientNode nxt = g.outs(cur)[0];
                double wsum = static_cast<double>(std::max<size_t>(1u, l0 - ol));
                double cwsum = g.nodes[start.u].cov * wsum;
                size_t tlen = l0;
                std::string s_acc = g.orient_seq(start);
                // 允许最多 2-节点内部链（单中间简单节点）
                if (g.nodes[nxt.u].active && !g.nodes[nxt.u].is_circular &&
                    nxt.u != entry.u && nxt.u != start.u &&
                    g.in_deg(nxt) == 1 && g.out_deg(nxt) == 1) {
                    size_t l1 = g.nodes[nxt.u].seq.size();
                    if (l1 >= ol && tlen + (l1 - ol) <= max_bubble_len) {
                        double w1 = static_cast<double>(std::max<size_t>(1u, l1 - ol));
                        wsum += w1;
                        cwsum += g.nodes[nxt.u].cov * w1;
                        tlen += (l1 - ol);
                        g.append_orient_seq(s_acc, nxt, ol);
                        cur = nxt;
                        nxt = g.outs(cur)[0];
                    }
                }
                if (!g.nodes[nxt.u].active || g.nodes[nxt.u].is_circular) return a;
                if (nxt.u == entry.u || nxt.u == start.u || nxt.u == cur.u) return a;
                a.last = cur;
                a.exit = nxt;
                a.cov = cwsum / std::max(1.0, wsum);
                a.total_len = tlen;
                a.seq = std::move(s_acc);
                a.ok = true;
                return a;
            };

            const auto& outs_e = g.outs(entry);
            std::vector<Arm> arms;
            arms.reserve(outs_e.size());
            for (const auto& cand : outs_e) {
                Arm a = trace_arm(cand);
                if (a.ok) arms.push_back(std::move(a));
            }
            if (arms.size() < 2u) return false;

            // 按汇合节点分组，兼容二分支及扁平 K>=3 多亚株气泡（挑选相同 exit 下覆盖度最强且可分相的两条主分支）
            std::unordered_map<uint64_t, std::vector<size_t>> by_ex;
            auto ek = [](OrientNode n) noexcept -> uint64_t {
                return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
            };
            for (size_t i = 0; i < arms.size(); ++i) by_ex[ek(arms[i].exit)].push_back(i);

            size_t pick0 = 0, pick1 = 0;
            OrientNode chosen_ex{UINT32_MAX, 0};
            double best_pair_cov = -1.0;
            for (auto& kv : by_ex) {
                auto& idxs = kv.second;
                if (idxs.size() < 2u) continue;
                OrientNode ex = arms[idxs[0]].exit;
                int id_ex = g.in_deg(ex);
                // 仅允许干净封闭的超气泡：K==2 时要求 in_deg(ex)==2；扁平 K>=3 亚株气泡要求 in_deg(ex)==idxs.size()
                if (static_cast<size_t>(id_ex) != idxs.size() && !(idxs.size() >= 2u && id_ex == od_entry)) continue;
                std::sort(idxs.begin(), idxs.end(), [&](size_t a, size_t b) {
                    return arms[a].cov > arms[b].cov;
                });
                const Arm& a0 = arms[idxs[0]];
                const Arm& a1 = arms[idxs[1]];
                if (a0.first.u == a1.first.u || a0.last.u == a1.last.u) continue;
                // Verify both 1-node and 2-node internal arm chains terminate at ex via their last node
                if (a0.exit != ex || a1.exit != ex) continue;
                if (!g.has_edge(a0.last, ex) || !g.has_edge(a1.last, ex)) continue;
                if (idxs.size() == 2u && (od_entry != 2 || id_ex != 2)) {
                    // 多亚株情况下若第三分支仅是低深噪点，仍允许分相前两条最强分支
                    if (g.in_deg(ex) != 2 && id_ex > 6) continue;
                }
                double sum_c = a0.cov + a1.cov;
                if (sum_c > best_pair_cov) {
                    best_pair_cov = sum_c;
                    pick0 = idxs[0];
                    pick1 = idxs[1];
                    chosen_ex = ex;
                }
            }
            if (chosen_ex.u == UINT32_MAX) return false;

            const Arm& arm0 = arms[pick0];
            const Arm& arm1 = arms[pick1];
            OrientNode b0 = arm0.first;
            OrientNode b1 = arm1.first;
            size_t l0 = arm0.total_len;
            size_t l1 = arm1.total_len;
            size_t max_l = std::max(l0, l1);
            size_t min_l = std::min(l0, l1);
            if (max_l > max_bubble_len || min_l < ol) return false;

            double c0 = arm0.cov;
            double c1 = arm1.cov;
            double hi = std::max(c0, c1);
            double lo = std::min(c0, c1);
            if (hi <= 0.0) return false;
            double ratio = lo / hi;
            if (ratio < min_cov_ratio) return false;
            if (is_meta && lo <= 2.5 && ratio < 0.15) return false;

            int len_diff = static_cast<int>(max_l - min_l);
            if (len_diff > std::max(20, static_cast<int>(0.12 * static_cast<double>(max_l)))) return false;
            int max_ed = std::max(1, static_cast<int>(std::floor(0.12 * static_cast<double>(max_l))));
            int ed = banded_edit_distance(arm0.seq, arm1.seq, std::min(max_ed, std::max(10, len_diff + 4)), dp_prev, dp_curr);
            if (ed > max_ed) return false;
            if (1.0 - static_cast<double>(ed) / static_cast<double>(max_l) < 0.88) return false;

            out_s.entry = entry;
            out_s.exit = chosen_ex;
            out_s.b[0] = b0;
            out_s.b[1] = b1;
            out_s.b_exit[0] = arm0.last;
            out_s.b_exit[1] = arm1.last;
            out_s.cov[0] = c0;
            out_s.cov[1] = c1;
            out_s.span_bp = (l0 + l1) / 2u - std::min((l0 + l1) / 2u, ol);
            return true;
        };

        auto flip_site = [](const Site& s) -> Site {
            Site r;
            r.entry = s.exit.rc();
            r.exit = s.entry.rc();
            r.b[0] = s.b_exit[0].rc();
            r.b[1] = s.b_exit[1].rc();
            r.b_exit[0] = s.b[0].rc();
            r.b_exit[1] = s.b[1].rc();
            r.cov[0] = s.cov[0];
            r.cov[1] = s.cov[1];
            r.pos_bp = s.pos_bp;
            r.span_bp = s.span_bp;
            return r;
        };

        // 1. Extract all bubble sites and index both canonical orientations so chains link regardless of node dir
        std::vector<Site> all_sites;
        std::unordered_map<uint64_t, std::pair<size_t, bool>> by_entry, by_exit;
        auto pkey = [](OrientNode n) noexcept -> uint64_t {
            return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
        };
        std::vector<uint8_t> used_node(g.nodes.size(), 0u);

        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode en{u, d};
                int od_en = g.out_deg(en);
                if (od_en < 2 || od_en > 6) continue;
                Site s;
                if (!try_make_site(en, s)) continue;
                if (used_node[s.b[0].u] || used_node[s.b[1].u] ||
                    used_node[s.b_exit[0].u] || used_node[s.b_exit[1].u]) continue;
                used_node[s.b[0].u] = 1u;
                used_node[s.b[1].u] = 1u;
                used_node[s.b_exit[0].u] = 1u;
                used_node[s.b_exit[1].u] = 1u;
                size_t si = all_sites.size();
                by_entry[pkey(s.entry)] = {si, false};
                by_exit[pkey(s.exit)] = {si, false};
                by_entry[pkey(s.exit.rc())] = {si, true};
                by_exit[pkey(s.entry.rc())] = {si, true};
                all_sites.push_back(s);
            }
        }
        if (all_sites.size() < 2u) return 0;

        // 2. Chain adjacent sites in consistent orientation (allowing 0 or 1 short plain intermediate node)
        std::vector<uint8_t> site_used(all_sites.size(), 0u);
        std::vector<std::vector<size_t>> chains;
        const size_t max_spacer_len = std::max<size_t>(static_cast<size_t>(8 * g.k), 1200u);
        // Helper: find unique bounded shared chain [M_0, ..., M_r] (r <= 2) from cur_exit to a target site entry (or any site entry if target.u == UINT32_MAX)
        auto trace_shared_chain = [&](OrientNode cur_exit, OrientNode target_entry, std::vector<OrientNode>& out_chain) -> bool {
            out_chain.clear();
            if (!g.nodes[cur_exit.u].active || g.nodes[cur_exit.u].is_circular) return false;
            if (target_entry.u != UINT32_MAX) {
                if (cur_exit == target_entry) {
                    out_chain.push_back(cur_exit);
                    return true;
                }
                if (g.nodes[cur_exit.u].seq.size() > max_spacer_len) return false;
                for (const auto& m1 : g.outs(cur_exit)) {
                    if (!g.nodes[m1.u].active || g.nodes[m1.u].is_circular) continue;
                    if (m1.u == cur_exit.u || g.in_deg(m1) != 1) continue;
                    if (g.nodes[m1.u].seq.size() > max_spacer_len) continue;
                    if (m1 == target_entry) {
                        if (!out_chain.empty()) return false; // ambiguous
                        out_chain = {cur_exit, m1};
                        continue;
                    }
                    if (g.out_deg(m1) != 1) continue;
                    OrientNode m2 = g.outs(m1)[0];
                    if (m2 == target_entry && m2.u != cur_exit.u && m2.u != m1.u &&
                        g.nodes[m2.u].active && !g.nodes[m2.u].is_circular &&
                        g.in_deg(m2) == 1 && g.nodes[m2.u].seq.size() <= max_spacer_len) {
                        if (!out_chain.empty()) return false; // ambiguous
                        out_chain = {cur_exit, m1, m2};
                    }
                }
                return !out_chain.empty();
            }
            return false;
        };
        auto find_next_site = [&](OrientNode cur_exit, size_t& out_nxt, bool& out_flip) -> bool {
            auto it = by_entry.find(pkey(cur_exit));
            if (it != by_entry.end() && g.out_deg(cur_exit) >= 2 && g.in_deg(cur_exit) >= 2) {
                out_nxt = it->second.first;
                out_flip = it->second.second;
                return true;
            }
            // 允许 cur_exit 挂有额外侧枝 (out_deg >= 1) 并跨越最多 1 个短普通中间节点连出下一气泡
            if (g.out_deg(cur_exit) >= 1 && g.nodes[cur_exit.u].active && !g.nodes[cur_exit.u].is_circular &&
                g.nodes[cur_exit.u].seq.size() <= max_spacer_len) {
                size_t found_cnt = 0u;
                size_t cand_n = 0u;
                bool cand_f = false;
                for (const auto& mid : g.outs(cur_exit)) {
                    if (!g.nodes[mid.u].active || g.nodes[mid.u].is_circular) continue;
                    if (mid.u == cur_exit.u || g.in_deg(mid) != 1) continue;
                    if (g.nodes[mid.u].seq.size() > max_spacer_len) continue;
                    if (g.out_deg(mid) >= 2) {
                        auto it2 = by_entry.find(pkey(mid));
                        if (it2 != by_entry.end()) {
                            cand_n = it2->second.first;
                            cand_f = it2->second.second;
                            found_cnt++;
                            continue;
                        }
                    }
                    // 2-hop spacer: cur_exit (M1) -> mid -> m2 (M2, next bubble entry)
                    if (g.out_deg(mid) == 1) {
                        OrientNode m2 = g.outs(mid)[0];
                        if (g.nodes[m2.u].active && !g.nodes[m2.u].is_circular &&
                            m2.u != cur_exit.u && m2.u != mid.u &&
                            g.in_deg(m2) == 1 && g.out_deg(m2) >= 2 &&
                            g.nodes[m2.u].seq.size() <= max_spacer_len) {
                            auto it3 = by_entry.find(pkey(m2));
                            if (it3 != by_entry.end()) {
                                cand_n = it3->second.first;
                                cand_f = it3->second.second;
                                found_cnt++;
                            }
                        }
                    }
                }
                if (found_cnt == 1u) {
                    out_nxt = cand_n;
                    out_flip = cand_f;
                    return true;
                }
            }
            return false;
        };
        auto build_chain_from = [&](size_t start_si, bool start_flip) {
            std::vector<size_t> ch;
            size_t cur = start_si;
            bool cur_flip = start_flip;
            std::unordered_set<uint32_t> seen_shared;
            while (!site_used[cur]) {
                site_used[cur] = 1u;
                if (cur_flip) all_sites[cur] = flip_site(all_sites[cur]);
                ch.push_back(cur);
                OrientNode cur_exit = all_sites[cur].exit;
                size_t nxt = 0;
                bool nxt_flip = false;
                if (!find_next_site(cur_exit, nxt, nxt_flip)) break;
                if (site_used[nxt] || seen_shared.count(cur_exit.u)) break;
                seen_shared.insert(cur_exit.u);
                cur = nxt;
                cur_flip = nxt_flip;
            }
            if (ch.size() >= 2u) chains.push_back(std::move(ch));
        };
        for (size_t si = 0; si < all_sites.size(); ++si) {
            if (site_used[si]) continue;
            // Start from a true left endpoint (either s.entry has no predecessor, or s.exit.rc() has no predecessor)
            size_t dummy_n = 0;
            bool dummy_f = false;
            bool has_pred_f = by_exit.count(pkey(all_sites[si].entry)) > 0 || find_next_site(all_sites[si].entry.rc(), dummy_n, dummy_f);
            bool has_pred_r = by_exit.count(pkey(all_sites[si].exit.rc())) > 0 || find_next_site(all_sites[si].exit, dummy_n, dummy_f);
            if (!has_pred_f) build_chain_from(si, false);
            else if (!has_pred_r) build_chain_from(si, true);
        }
        for (size_t si = 0; si < all_sites.size(); ++si) {
            if (!site_used[si]) build_chain_from(si, false);
        }
        if (chains.empty()) return 0;

        // Map each branch node to (chain_idx, local_site_idx, allele_bit, site_dir)
        struct BranchRef {
            uint32_t cidx = 0;
            uint32_t sidx = 0;
            uint8_t allele = 0;
            uint8_t ori_dir = 0; // orientation of branch node along chain forward
        };
        std::unordered_map<uint32_t, BranchRef> bmap;
        for (size_t ci = 0; ci < chains.size(); ++ci) {
            double acc = 0.0;
            for (size_t li = 0; li < chains[ci].size(); ++li) {
                Site& st = all_sites[chains[ci][li]];
                st.pos_bp = acc;
                bmap[st.b[0].u] = {static_cast<uint32_t>(ci), static_cast<uint32_t>(li), 0u, st.b[0].dir};
                bmap[st.b[1].u] = {static_cast<uint32_t>(ci), static_cast<uint32_t>(li), 1u, st.b[1].dir};
                if (st.b_exit[0].u != st.b[0].u) {
                    bmap[st.b_exit[0].u] = {static_cast<uint32_t>(ci), static_cast<uint32_t>(li), 0u, st.b_exit[0].dir};
                }
                if (st.b_exit[1].u != st.b[1].u) {
                    bmap[st.b_exit[1].u] = {static_cast<uint32_t>(ci), static_cast<uint32_t>(li), 1u, st.b_exit[1].dir};
                }
                size_t mid_l = g.nodes[st.exit.u].seq.size();
                acc += static_cast<double>(st.span_bp + (mid_l > ol ? (mid_l - ol) : 0u));
                if (li + 1u < chains[ci].size()) {
                    std::vector<OrientNode> sc;
                    if (trace_shared_chain(st.exit, all_sites[chains[ci][li + 1u]].entry, sc)) {
                        for (size_t si = 1u; si < sc.size(); ++si) {
                            size_t sl = g.nodes[sc[si].u].seq.size();
                            acc += static_cast<double>(sl > ol ? (sl - ol) : 0u);
                        }
                    }
                }
            }
        }

        size_t total_phased_edges = 0;
        std::vector<uint8_t> shared_touched(g.nodes.size(), 0u);

        // 3. Solve and unroll each bubble chain independently
        for (size_t ci = 0; ci < chains.size(); ++ci) {
            const auto& ch = chains[ci];
            const size_t S = ch.size();
            auto lkey = [](size_t a, size_t b) noexcept -> uint64_t {
                return (static_cast<uint64_t>(a) << 32) | static_cast<uint64_t>(b);
            };
            std::unordered_map<uint64_t, LinkAcc> link_map;

            auto add_link = [&](size_t t1, uint8_t a1, size_t t2, uint8_t a2, double w) {
                if (t1 == t2 || w <= 0.0) return;
                if (t1 > t2) { std::swap(t1, t2); std::swap(a1, a2); }
                auto& acc = link_map[lkey(t1, t2)];
                acc.w[a1 & 1u][a2 & 1u] += w;
                acc.c[a1 & 1u][a2 & 1u] += 1u;
            };

            std::unordered_set<uint32_t> visited_pairs;
            std::unordered_set<uint32_t> visited_slots;
            std::unordered_set<uint32_t> visited_merged_pairs;

            for (size_t li = 0; li < S; ++li) {
                const Site& st = all_sites[ch[li]];
                for (int ab = 0; ab < 2; ++ab) {
                    const uint32_t arm_nodes[2] = {st.b[ab].u, st.b_exit[ab].u};
                    const int n_arm_nodes = (arm_nodes[1] != arm_nodes[0]) ? 2 : 1;
                    for (int ai = 0; ai < n_arm_nodes; ++ai) {
                    for (uint32_t slot : rps.slots_for_node(arm_nodes[ai])) {
                        // Consume clean merged pseudo-long read (mm==0, non-periodic) to bridge 180..260 bp shared nodes
                        if (rps.has_r2) {
                            const uint32_t mpid = slot >> 1;
                            if (rps.has_clean_merged_pair(mpid) && visited_merged_pairs.insert(mpid).second) {
                                const OrientNode* mp = rps.merged_path_data(mpid);
                                const size_t mlen = rps.merged_path_size(mpid);
                                std::vector<std::pair<size_t, uint8_t>> mhits;
                                for (size_t j = 0; j < mlen; ++j) {
                                    auto it = bmap.find(mp[j].u);
                                    if (it != bmap.end() && it->second.cidx == ci) {
                                        if (mhits.empty() || mhits.back().first != it->second.sidx ||
                                            mhits.back().second != it->second.allele) {
                                            mhits.emplace_back(it->second.sidx, it->second.allele);
                                        }
                                    }
                                }
                                for (size_t i1 = 0; i1 < mhits.size(); ++i1) {
                                    for (size_t i2 = i1 + 1; i2 < mhits.size(); ++i2) {
                                        add_link(mhits[i1].first, mhits[i1].second, mhits[i2].first, mhits[i2].second, 2.0);
                                    }
                                }
                            }
                        }
                        if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) continue;
                        if (visited_slots.insert(slot).second) {
                            // Single-read multi-site evidence strictly requires mm==0 to prevent 1-SNP substrain bleed
                            const OrientNode* p = rps.path_data(slot);
                            size_t plen = rps.path_size(slot);
                            std::vector<std::pair<size_t, uint8_t>> hits;
                            for (size_t j = 0; j < plen; ++j) {
                                auto it = bmap.find(p[j].u);
                                if (it != bmap.end() && it->second.cidx == ci) {
                                    // Deduplicate consecutive nodes belonging to the same 2-node arm
                                    if (hits.empty() || hits.back().first != it->second.sidx ||
                                        hits.back().second != it->second.allele) {
                                        hits.emplace_back(it->second.sidx, it->second.allele);
                                    }
                                }
                            }
                            for (size_t i1 = 0; i1 < hits.size(); ++i1) {
                                for (size_t i2 = i1 + 1; i2 < hits.size(); ++i2) {
                                    add_link(hits[i1].first, hits[i1].second, hits[i2].first, hits[i2].second, 2.0);
                                }
                            }
                        }
                        if (!rps.has_r2) continue;
                        uint32_t pid = slot >> 1;
                        if (rps.is_merged_periodic_pair(pid) || rps.has_clean_merged_pair(pid)) continue;
                        if (!visited_pairs.insert(pid).second) continue;
                        uint32_t s1 = pid << 1;
                        uint32_t s2 = s1 + 1u;
                        // Strictly require mm==0 on both mates to prevent 1-SNP substrain bleed (A1 -> A2)
                        if (!rps.is_unique(s1) || !rps.is_unique(s2) ||
                            rps.mappings[s1].mm > 0u || rps.mappings[s2].mm > 0u) continue;
                        const double q_pair = 1.0;
                        // Gather chain site hits on r1 and r2
                        std::vector<std::tuple<size_t, uint8_t, uint8_t>> h1, h2;
                        auto gather = [&](uint32_t sl, auto& out) {
                            const OrientNode* p = rps.path_data(sl);
                            size_t plen = rps.path_size(sl);
                            for (size_t j = 0; j < plen; ++j) {
                                auto it = bmap.find(p[j].u);
                                if (it != bmap.end() && it->second.cidx == ci) {
                                    uint8_t fwd = (p[j].dir == it->second.ori_dir) ? 1u : 0u;
                                    // Deduplicate consecutive nodes belonging to the same 2-node arm
                                    if (out.empty() || std::get<0>(out.back()) != it->second.sidx ||
                                        std::get<1>(out.back()) != it->second.allele) {
                                        out.emplace_back(it->second.sidx, it->second.allele, fwd);
                                    }
                                }
                            }
                        };
                        gather(s1, h1);
                        gather(s2, h2);
                        if (h1.empty() || h2.empty()) continue;

                        double w_scale = 1.0 / static_cast<double>(h1.size() * h2.size());
                        for (const auto& x1 : h1) {
                            for (const auto& x2 : h2) {
                                size_t t1 = std::get<0>(x1), t2 = std::get<0>(x2);
                                if (t1 == t2) continue;
                                uint8_t a1 = std::get<1>(x1), a2 = std::get<1>(x2);
                                uint8_t f1 = std::get<2>(x1), f2 = std::get<2>(x2);
                                // Require true inward FR orientation: left site fwd, right site rev
                                if (t1 < t2) {
                                    if (!(f1 == 1u && f2 == 0u)) continue;
                                } else {
                                    if (!(f2 == 1u && f1 == 0u)) continue;
                                }
                                size_t tL = std::min(t1, t2), tR = std::max(t1, t2);
                                double d_est = std::max(
                                    0.0,
                                    all_sites[ch[tR]].pos_bp -
                                        (all_sites[ch[tL]].pos_bp + static_cast<double>(all_sites[ch[tL]].span_bp))
                                );
                                if (d_est > rps.ins.p99 + 2.5 * rps.ins.sigma) continue;
                                double est_frag = std::clamp(
                                    d_est + 120.0,
                                    rps.ins.p01,
                                    rps.ins.p99 + 2.0 * rps.ins.sigma
                                );
                                double w = std::max(0.25, static_cast<double>(rps.ins.weight(est_frag))) * std::max(0.5, w_scale) * q_pair;
                                add_link(t1, a1, t2, a2, w);
                            }
                        }
                    }
                    }
                }
            }

            if (link_map.empty()) continue;
            // Build per-site neighbor list for fast DP & local flip refinement
            std::vector<std::vector<std::tuple<size_t, double, double, uint32_t, uint32_t>>> adj(S);
            for (const auto& kv : link_map) {
                size_t a = static_cast<size_t>(kv.first >> 32);
                size_t b = static_cast<size_t>(kv.first & 0xFFFFFFFFULL);
                double sw = kv.second.same_w(), cw = kv.second.cross_w();
                uint32_t sc = kv.second.same_c(), cc = kv.second.cross_c();
                adj[a].emplace_back(b, sw, cw, sc, cc);
                adj[b].emplace_back(a, sw, cw, sc, cc);
            }

            // Partition into connected components over high-confidence edges via BFS
            auto is_hi_conf = [](double sw, double cw, uint32_t sc, uint32_t cc) noexcept -> bool {
                uint32_t hi_c = std::max(sc, cc);
                uint32_t lo_c = std::min(sc, cc);
                (void)lo_c;
                double hi_w = std::max(sw, cw);
                double lo_w = std::min(sw, cw);
                return (hi_c >= 2u && hi_w >= 2.0 * lo_w) || (hi_w >= 2.0 && hi_w >= 3.0 * lo_w);
            };

            std::vector<int> phase(S, 0);
            std::vector<int> block_id(S, -1);
            std::vector<std::vector<size_t>> comp_nodes;
            std::vector<size_t> hi_deg(S, 0u);
            for (size_t t = 0; t < S; ++t) {
                for (const auto& nb : adj[t]) {
                    if (is_hi_conf(std::get<1>(nb), std::get<2>(nb), std::get<3>(nb), std::get<4>(nb))) {
                        hi_deg[t]++;
                    }
                }
            }

            for (size_t start = 0; start < S; ++start) {
                if (block_id[start] != -1) continue;
                int bid = static_cast<int>(comp_nodes.size());
                std::vector<size_t> nodes;
                std::queue<size_t> q;
                block_id[start] = bid;
                q.push(start);
                while (!q.empty()) {
                    size_t u = q.front();
                    q.pop();
                    nodes.push_back(u);
                    for (const auto& nb : adj[u]) {
                        size_t v = std::get<0>(nb);
                        if (block_id[v] != -1) continue;
                        if (!is_hi_conf(std::get<1>(nb), std::get<2>(nb), std::get<3>(nb), std::get<4>(nb))) continue;
                        block_id[v] = bid;
                        q.push(v);
                    }
                }
                std::sort(nodes.begin(), nodes.end());
                comp_nodes.push_back(std::move(nodes));
            }

            // Initialize phase inside each component via max-weight-priority BFS (MST-style)
            std::vector<uint8_t> assigned(S, 0u);
            for (size_t bi = 0; bi < comp_nodes.size(); ++bi) {
                const auto& nodes = comp_nodes[bi];
                if (nodes.empty()) continue;
                int bid = static_cast<int>(bi);
                if (nodes.size() == 1u) {
                    phase[nodes[0]] = 0;
                    assigned[nodes[0]] = 1u;
                    continue;
                }
                size_t root = nodes[0];
                for (size_t u : nodes) {
                    if (hi_deg[u] > hi_deg[root]) root = u;
                }
                phase[root] = 0;
                assigned[root] = 1u;
                struct PqItem {
                    double margin;
                    size_t node;
                    int prop_phase;
                    bool operator<(const PqItem& o) const noexcept { return margin < o.margin; }
                };
                std::priority_queue<PqItem> pq;
                auto push_neighbors = [&](size_t u) {
                    for (const auto& nb : adj[u]) {
                        size_t v = std::get<0>(nb);
                        if (block_id[v] != bid || assigned[v]) continue;
                        double ws = std::get<1>(nb), wc = std::get<2>(nb);
                        uint32_t cs = std::get<3>(nb), cc = std::get<4>(nb);
                        if (!is_hi_conf(ws, wc, cs, cc)) continue;
                        int p_v = (ws >= wc) ? phase[u] : (phase[u] ^ 1);
                        pq.push({std::fabs(ws - wc), v, p_v});
                    }
                };
                push_neighbors(root);
                while (!pq.empty()) {
                    PqItem it = pq.top();
                    pq.pop();
                    if (assigned[it.node]) continue;
                    assigned[it.node] = 1u;
                    phase[it.node] = it.prop_phase;
                    push_neighbors(it.node);
                }
            }

            // 3 rounds of single-site and suffix flip local search inside each component
            for (size_t bi = 0; bi < comp_nodes.size(); ++bi) {
                const auto& nodes = comp_nodes[bi];
                if (nodes.size() < 2u) continue;
                int bid = static_cast<int>(bi);
                for (int iter = 0; iter < 3; ++iter) {
                    bool changed = false;
                    // Single-site flip
                    for (size_t t : nodes) {
                        double gain = 0.0;
                        for (const auto& nb : adj[t]) {
                            size_t p = std::get<0>(nb);
                            if (block_id[p] != bid) continue;
                            double ws = std::get<1>(nb), wc = std::get<2>(nb);
                            bool cur_same = (phase[t] == phase[p]);
                            gain += cur_same ? (wc - ws) : (ws - wc);
                        }
                        if (gain > 1e-6) {
                            phase[t] ^= 1;
                            changed = true;
                        }
                    }
                    // Suffix flip across every ordered cut within this component
                    for (size_t idx = 0; idx + 1u < nodes.size(); ++idx) {
                        size_t cut = nodes[idx];
                        double gain = 0.0;
                        for (size_t iu = 0; iu <= idx; ++iu) {
                            size_t u = nodes[iu];
                            for (const auto& nb : adj[u]) {
                                size_t v = std::get<0>(nb);
                                if (v <= cut || block_id[v] != bid) continue;
                                double ws = std::get<1>(nb), wc = std::get<2>(nb);
                                bool cur_same = (phase[u] == phase[v]);
                                gain += cur_same ? (wc - ws) : (ws - wc);
                            }
                        }
                        if (gain > 1e-6) {
                            for (size_t iv = idx + 1u; iv < nodes.size(); ++iv) phase[nodes[iv]] ^= 1;
                            changed = true;
                        }
                    }
                    if (!changed) break;
                }
            }

            // 3b. 覆盖度-PE 联合概率跨接：当相邻 phase block 无法由 PE 跨越（> insert），
            // 但双侧各含 >=3 个气泡且呈现一致的丰度分离（比值 >=1.6x、相对偏差 <=0.35）时，
            // 通过覆盖度对数似然势能将同丰度方向对齐合并；丰度相近（<1.4x）时势能严格归零以保证 0 switch error。
            std::vector<uint8_t> cov_bridged_cut(S, 0u);
            if (allow_cov_bridge && comp_nodes.size() >= 2u) {
                struct BlockCovStat {
                    size_t n_sites = 0;
                    double mean_r = 1.0; // mean(log(cov_h0 / cov_h1))
                    double std_r = 0.0;
                    double ratio = 1.0;  // exp(|mean_r|)
                    bool valid = false;
                };
                auto compute_block_stat = [&](const std::vector<size_t>& nodes) -> BlockCovStat {
                    BlockCovStat bs;
                    bs.n_sites = nodes.size();
                    if (nodes.size() < 3u) return bs;
                    std::vector<double> logs;
                    logs.reserve(nodes.size());
                    for (size_t u : nodes) {
                        const Site& st = all_sites[ch[u]];
                        int pu = phase[u] & 1;
                        double c0 = std::max(0.1, st.cov[pu]);
                        double c1 = std::max(0.1, st.cov[1 - pu]);
                        logs.push_back(std::log(c0 / c1));
                    }
                    double sum = 0.0;
                    for (double x : logs) sum += x;
                    double mu = sum / static_cast<double>(logs.size());
                    double var = 0.0;
                    for (double x : logs) {
                        double d = x - mu;
                        var += d * d;
                    }
                    double sd = std::sqrt(var / static_cast<double>(logs.size()));
                    bs.mean_r = mu;
                    bs.std_r = sd;
                    bs.ratio = std::exp(std::fabs(mu));
                    // 丰度相近 (< 1.4x) 时严格不启用覆盖度跨接
                    if (bs.ratio < 1.6) return bs;
                    // 方差收敛约束
                    if (sd <= 0.35 * std::max(0.25, std::fabs(mu)) + 0.15) {
                        bs.valid = true;
                    }
                    return bs;
                };

                // 按链上最小位点下标排序各 phase block
                std::vector<size_t> b_order(comp_nodes.size());
                for (size_t bi = 0; bi < comp_nodes.size(); ++bi) b_order[bi] = bi;
                std::sort(b_order.begin(), b_order.end(), [&](size_t a, size_t b) {
                    return comp_nodes[a].front() < comp_nodes[b].front();
                });

                for (size_t oi = 0; oi + 1u < b_order.size(); ++oi) {
                    size_t bL = b_order[oi];
                    size_t bR = b_order[oi + 1u];
                    const auto& nL = comp_nodes[bL];
                    const auto& nR = comp_nodes[bR];
                    if (nL.back() + 1u != nR.front()) continue;
                    BlockCovStat sL = compute_block_stat(nL);
                    BlockCovStat sR = compute_block_stat(nR);
                    if (!sL.valid || !sR.valid) continue;
                    double r_hi = std::max(sL.ratio, sR.ratio);
                    double r_lo = std::min(sL.ratio, sR.ratio);
                    if (r_lo < 1.4) continue;
                    double rel_dev = std::fabs(sL.ratio - sR.ratio) / std::max(1e-6, r_hi);
                    if (rel_dev > 0.35) continue;

                    // 覆盖度对数似然势能：先验证显著性 |ll_same| >= 1.0 再执行翻转，避免低置信强翻
                    double ll_same = (sL.mean_r * sR.mean_r) / std::max(0.04, sL.std_r * sL.std_r + sR.std_r * sR.std_r + 0.04);
                    if (std::fabs(ll_same) < 1.0) continue;
                    if (ll_same < 0.0) {
                        for (size_t u : nR) phase[u] ^= 1;
                        sR.mean_r = -sR.mean_r;
                    }

                    // 合并 block_id 并记录该接缝由覆盖度-PE 联合势能放行
                    int target_bid = block_id[nL.front()];
                    int old_bid = block_id[nR.front()];
                    for (size_t u = 0; u < S; ++u) {
                        if (block_id[u] == old_bid) block_id[u] = target_bid;
                    }
                    cov_bridged_cut[nL.back()] = 1u;
                }
            }

            // 4. Unroll every verified adjacent cut (t, t+1) inside each phase block
            for (size_t t = 0; t + 1 < S; ++t) {
                if (block_id[t] != block_id[t + 1]) continue;
                const bool is_cov_bridge_cand = (cov_bridged_cut[t] != 0u);
                double w_h0 = 0.0, w_h1 = 0.0, w_x01 = 0.0, w_x10 = 0.0;
                uint32_t c_h0 = 0u, c_h1 = 0u, c_x01 = 0u, c_x10 = 0u;
                for (size_t u = 0; u <= t; ++u) {
                    if (block_id[u] != block_id[t]) continue;
                    for (const auto& nb : adj[u]) {
                        size_t v = std::get<0>(nb);
                        if (v <= t || block_id[v] != block_id[t]) continue;
                        auto it_lm = link_map.find(lkey(u, v));
                        if (it_lm == link_map.end()) continue;
                        const auto& acc = it_lm->second;
                        int pu = phase[u] & 1, pv = phase[v] & 1;
                        w_h0  += acc.w[pu][pv];
                        c_h0  += acc.c[pu][pv];
                        w_h1  += acc.w[1 - pu][1 - pv];
                        c_h1  += acc.c[1 - pu][1 - pv];
                        w_x01 += acc.w[pu][1 - pv];
                        c_x01 += acc.c[pu][1 - pv];
                        w_x10 += acc.w[1 - pu][pv];
                        c_x10 += acc.c[1 - pu][pv];
                    }
                }
                double agree = w_h0 + w_h1;
                double disagree = w_x01 + w_x10;
                uint32_t agree_c = c_h0 + c_h1;
                double min_bcov = std::min({
                    all_sites[ch[t]].cov[0], all_sites[ch[t]].cov[1],
                    all_sites[ch[t + 1]].cov[0], all_sites[ch[t + 1]].cov[1]
                });
                double min_req = std::max(3.0, 0.05 * min_bcov);

                const Site& sL = all_sites[ch[t]];
                const Site& sR = all_sites[ch[t + 1]];
                // 解除 M != sR.entry 与 in_deg/out_deg != 2 双硬拦截：追踪唯一共享序列链 M_0 -> ... -> M_r
                std::vector<OrientNode> shared_chain;
                if (!trace_shared_chain(sL.exit, sR.entry, shared_chain) || shared_chain.empty()) continue;
                bool chain_ok = true;
                std::unordered_set<uint32_t> chain_units;
                for (size_t si = 0u; si < shared_chain.size(); ++si) {
                    const OrientNode mn = shared_chain[si];
                    if (mn.u >= g.nodes.size() || !g.nodes[mn.u].active || g.nodes[mn.u].is_circular ||
                        shared_touched[mn.u] || !chain_units.insert(mn.u).second) {
                        chain_ok = false;
                        break;
                    }
                    if (si > 0u && !g.has_edge(shared_chain[si - 1u], mn)) {
                        chain_ok = false;
                        break;
                    }
                }
                if (!chain_ok) continue;
                const OrientNode M_head = shared_chain.front();
                const OrientNode M_tail = shared_chain.back();
                if (g.in_deg(M_head) < 2 || g.out_deg(M_tail) < 2) continue;

                // 无 PE 纯覆盖度跨接仅限纯无侧枝单枢纽接缝；跨中间节点或挂外部侧枝必须严格满足 PE 证据校验
                const bool is_cov_bridge = is_cov_bridge_cand &&
                    shared_chain.size() == 1u &&
                    g.in_deg(M_head) == 2 &&
                    g.out_deg(M_tail) == 2;
                if (!is_cov_bridge) {
                    if (agree_c < 3u || agree < min_req || agree < 5.0 * disagree) continue;
                    // Per-haplotype diagonal consistency check
                    if ((w_h0 + w_x01) > 0.0 && w_h0 < 3.0 * w_x01) continue;
                    if ((w_h1 + w_x10) > 0.0 && w_h1 < 2.0 * w_x10) continue;
                } else if (disagree > 0.0 && agree < 2.0 * disagree) {
                    // 覆盖度跨接接缝若存在反向 PE 冲突则拒绝
                    continue;
                }

                int pL = phase[t];
                int pR = phase[t + 1];
                // Coverage-inversion guard: if both sides show >=1.8x depth split and phasing flips high->low,
                // require strong independent evidence for BOTH haplotypes.
                double cL0 = sL.cov[pL], cL1 = sL.cov[1 - pL];
                double cR0 = sR.cov[pR], cR1 = sR.cov[1 - pR];
                double rL = std::max(cL0, cL1) / std::max(0.1, std::min(cL0, cL1));
                double rR = std::max(cR0, cR1) / std::max(0.1, std::min(cR0, cR1));
                if (rL >= 1.8 && rR >= 1.8 && ((cL0 > cL1) != (cR0 > cR1))) {
                    if (c_h0 < 3u || c_h1 < 3u) continue;
                }
                (void)c_x01;
                (void)c_x10;
                // Check external branches across the entire shared_chain (including M_head outgoing / M_tail incoming when len >= 2)
                bool has_mid_ext_branch = false;
                for (size_t si = 0u; si < shared_chain.size(); ++si) {
                    const OrientNode mn = shared_chain[si];
                    const int exp_in = (si == 0u) ? 2 : 1;
                    const int exp_out = (si + 1u == shared_chain.size()) ? 2 : 1;
                    if (g.in_deg(mn) > exp_in || g.out_deg(mn) > exp_out) {
                        if (si > 0u && si + 1u < shared_chain.size()) {
                            has_mid_ext_branch = true;
                        } else if (shared_chain.size() >= 2u && ((si == 0u && g.out_deg(mn) > 1) || (si + 1u == shared_chain.size() && g.in_deg(mn) > 1))) {
                            has_mid_ext_branch = true;
                        }
                    }
                }
                const bool has_any_ext_branch = has_mid_ext_branch || (g.in_deg(M_head) > 2 || g.out_deg(M_tail) > 2);
                const bool swap_owner = has_any_ext_branch && (sL.cov[1 - pL] > sL.cov[pL]);
                const int owner0 = swap_owner ? (1 - pL) : pL;
                const int owner0_r = swap_owner ? (1 - pR) : pR;
                // For 2-node left arms, disconnect/reconnect at b_exit which directly enters M_head
                OrientNode L0 = sL.b_exit[owner0];
                OrientNode L1 = sL.b_exit[1 - owner0];
                OrientNode R0 = sR.b[owner0_r];
                OrientNode R1 = sR.b[1 - owner0_r];
                if (chain_units.count(L0.u) || chain_units.count(L1.u) ||
                    chain_units.count(R0.u) || chain_units.count(R1.u)) continue;
                if (!g.has_edge(L0, M_head) || !g.has_edge(L1, M_head) ||
                    !g.has_edge(M_tail, R0) || !g.has_edge(M_tail, R1)) continue;

                double c_tot = std::max(1.0, sL.cov[0] + sL.cov[1]);
                double frac0 = std::clamp(sL.cov[owner0] / c_tot, 0.05, 0.95);
                double hap1_cov_est = std::max(0.5, sL.cov[1 - owner0]);

                // 仅断开属于当前双亚株气泡的两个臂 (L0,L1)->M_head 与 M_tail->(R0,R1)，完整保留外部侧枝边
                g.remove_edge(L0, M_head);
                g.remove_edge(L1, M_head);
                g.remove_edge(M_tail, R0);
                g.remove_edge(M_tail, R1);

                // 原链保留给 hap0（及任何额外外部入/出边），克隆新链 C_0 -> ... -> C_r 给 hap1
                std::vector<uint32_t> clone_ids;
                clone_ids.reserve(shared_chain.size());
                for (size_t si = 0u; si < shared_chain.size(); ++si) {
                    const OrientNode mn = shared_chain[si];
                    double m_cov = g.nodes[mn.u].cov;
                    std::string m_seq = g.orient_seq(mn);
                    const bool has_ext_in = (si == 0u) ? (g.in_deg(mn) > 0) : (g.in_deg(mn) > 1);
                    const bool has_ext_out = (si + 1u == shared_chain.size()) ? (g.out_deg(mn) > 0) : (g.out_deg(mn) > 1);
                    const bool has_ext = has_ext_in || has_ext_out;
                    double clone_cov = has_ext
                        ? std::min(m_cov * 0.95, hap1_cov_est)
                        : (m_cov * (1.0 - frac0));
                    g.nodes[mn.u].cov = has_ext
                        ? std::max(0.5, m_cov - clone_cov)
                        : (m_cov * frac0);
                    uint32_t cid = static_cast<uint32_t>(g.nodes.size());
                    Unitig clone;
                    clone.id = cid;
                    clone.seq = std::move(m_seq);
                    clone.cov = std::max(0.5, clone_cov);
                    clone.is_circular = false;
                    clone.active = true;
                    g.nodes.push_back(std::move(clone));
                    g.out_adj.emplace_back();
                    g.out_adj.emplace_back();
                    clone_ids.push_back(cid);
                    shared_touched[mn.u] = 1u;
                }

                g.add_edge(L0, M_head);
                g.add_edge(M_tail, R0);
                g.add_edge(L1, OrientNode{clone_ids.front(), 0});
                for (size_t si = 0u; si + 1u < clone_ids.size(); ++si) {
                    g.add_edge(OrientNode{clone_ids[si], 0}, OrientNode{clone_ids[si + 1u], 0});
                }
                g.add_edge(OrientNode{clone_ids.back(), 0}, R1);
                total_phased_edges++;
            }
        }
        return total_phased_edges;
    }
};

// ---------------------------------------------------------------------------
// 3. ExSpanderPathResolver: cooperative path-window FR + read-subpath solver
// ---------------------------------------------------------------------------
class ExSpanderPathResolver {
public:
    static inline uint64_t pkey(OrientNode n) noexcept {
        return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
    }

    struct Sub3Key {
        uint64_t a = 0, b = 0, c = 0;
        bool operator==(const Sub3Key& o) const noexcept { return a == o.a && b == o.b && c == o.c; }
    };
    struct Sub3Hash {
        size_t operator()(const Sub3Key& x) const noexcept {
            return static_cast<size_t>(splitmix64(x.a ^ splitmix64(x.b ^ splitmix64(x.c + 0x9E3779B97F4A7C15ULL))));
        }
    };
    struct Sub3Hash64 {
        uint64_t operator()(const Sub3Key& x) const noexcept {
            return splitmix64(x.a ^ splitmix64(x.b ^ splitmix64(x.c + 0x9E3779B97F4A7C15ULL)));
        }
    };
    struct PeEdgeKey {
        uint64_t a = 0, b = 0;
        bool operator==(const PeEdgeKey& o) const noexcept { return a == o.a && b == o.b; }
    };
    struct PeEdgeKeyHash64 {
        uint64_t operator()(const PeEdgeKey& x) const noexcept {
            return splitmix64(x.a ^ splitmix64(x.b + 0x9E3779B97F4A7C15ULL));
        }
    };
    static constexpr size_t SUBN_MAX_LEN = 12u;
    struct SubNFullKey {
        std::array<uint64_t, SUBN_MAX_LEN> nodes{};
        uint8_t len = 0;
        bool operator==(const SubNFullKey& o) const noexcept {
            if (len != o.len) return false;
            for (uint8_t i = 0; i < len; ++i) {
                if (nodes[i] != o.nodes[i]) return false;
            }
            return true;
        }
    };
    struct SubNFullKeyHash64 {
        uint64_t operator()(const SubNFullKey& x) const noexcept {
            uint64_t h = splitmix64(static_cast<uint64_t>(x.len) + 0x9E3779B97F4A7C15ULL);
            for (uint8_t i = 0; i < x.len; ++i) {
                h = splitmix64(h ^ splitmix64(x.nodes[i] + static_cast<uint64_t>(i) * 0xBF58476D1CE4E5B9ULL));
            }
            return h;
        }
    };
    struct SubNEntry {
        std::array<uint64_t, SUBN_MAX_LEN - 3u> suf{};
        uint8_t slen = 0; // total_len - 3 (1..9)
        uint32_t cnt = 0;
    };
    struct PeEdgeStats {
        static constexpr int NB = 64; // adaptive bin width covers up to p99 + 4*sigma
        uint32_t total = 0;
        std::array<uint32_t, NB> hist{};
        inline void add(double d, int bw) noexcept {
            int eff_bw = std::max(1, bw);
            int b = std::clamp(static_cast<int>(d / static_cast<double>(eff_bw)), 0, NB - 1);
            hist[static_cast<size_t>(b)]++;
            total++;
        }
        inline void merge_from(const PeEdgeStats& o) noexcept {
            total += o.total;
            for (int i = 0; i < NB; ++i) hist[static_cast<size_t>(i)] += o.hist[static_cast<size_t>(i)];
        }
    };

    static RepeatReport resolve(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const std::string& mode,
        int threads
    ) {
        (void)threads;
        RepeatReport rep;
        const bool is_meta = (mode == "metagenome" || mode == "meta");
        const double cov_lo = is_meta ? 0.45 : 0.30;
        const double cov_hi = is_meta ? 2.20 : 3.30;
        const size_t ol = static_cast<size_t>(g.overlap);
        const int pe_bw = std::max(
            32,
            static_cast<int>(std::ceil(
                (rps.ins.p99 + 4.0 * rps.ins.sigma + static_cast<double>(ol)) /
                static_cast<double>(PeEdgeStats::NB)
            ))
        );
        rep.insert_estimated = rps.ins.estimated;
        rep.insert_mean = rps.ins.mu;
        rep.insert_std = rps.ins.sigma;

        // Snapshot repeat diagnostics after copy-number classification (populated below)
        struct InitRepeatMeta {
            uint32_t u = 0;
            size_t length = 0;
            int in_deg = 0;
            int out_deg = 0;
        };
        std::vector<InitRepeatMeta> init_repeats;
        std::unordered_map<uint32_t, int> repeat_support_pairs;

        auto cov_compat = [&](double c1, double c2) noexcept -> bool {
            if (c1 <= 0.0 || c2 <= 0.0) return true;
            double r = c1 / c2;
            return r >= cov_lo && r <= cov_hi;
        };

        // 局部拷贝数估计 + 无向连通分量流守恒约束整数拷贝数规划
        std::vector<double> comp_base_cov(g.nodes.size(), 1.0);
        std::vector<double> copy_est(g.nodes.size(), 1.0);
        std::vector<int> int_copy(g.nodes.size(), 1);
        std::vector<uint8_t> is_multi_copy(g.nodes.size(), 0u);

        auto recompute_copy_and_multi = [&]() {
            const size_t N = g.nodes.size();
            comp_base_cov.assign(N, 1.0);
            copy_est.assign(N, 1.0);
            int_copy.assign(N, 1);
            is_multi_copy.assign(N, 0u);

            const size_t long_sc_len = static_cast<size_t>(std::max(1000.0, 2.0 * rps.ins.p99));

            auto weighted_median = [](std::vector<std::pair<double, double>>& cw) -> double {
                if (cw.empty()) return 1.0;
                std::sort(cw.begin(), cw.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
                double tot = 0.0;
                for (const auto& p : cw) tot += p.second;
                double acc = 0.0;
                for (const auto& p : cw) {
                    acc += p.second;
                    if (acc >= 0.5 * tot) return std::max(0.5, p.first);
                }
                return std::max(0.5, cw.back().first);
            };
            std::vector<std::pair<double, double>> global_cw;
            for (uint32_t u = 0; u < static_cast<uint32_t>(N); ++u) {
                if (!g.nodes[u].active || g.nodes[u].cov <= 0.0) continue;
                global_cw.emplace_back(g.nodes[u].cov, static_cast<double>(std::max<size_t>(1u, g.nodes[u].seq.size())));
            }
            const double global_base = weighted_median(global_cw);

            // 按无向邻接 BFS 划分连通分量，并在每个分量内求解流守恒约束的整数拷贝数规划
            std::vector<uint8_t> visited(N, 0u);
            std::vector<uint32_t> comp;
            std::queue<uint32_t> q;
            std::unordered_map<uint32_t, size_t> local_idx;

            struct FlowEdge {
                size_t u = 0;
                uint8_t u_dir = 0;
                size_t v = 0;
                uint8_t v_dir = 0;
                double f = 1.0;
                int fi = 1;
            };

            for (uint32_t start = 0; start < static_cast<uint32_t>(N); ++start) {
                if (!g.nodes[start].active || visited[start]) continue;
                comp.clear();
                visited[start] = 1u;
                q.push(start);
                while (!q.empty()) {
                    uint32_t u = q.front();
                    q.pop();
                    comp.push_back(u);
                    for (uint8_t d = 0; d < 2; ++d) {
                        for (const auto& nx : g.outs(OrientNode{u, d})) {
                            if (nx.u < N && g.nodes[nx.u].active && !visited[nx.u]) {
                                visited[nx.u] = 1u;
                                q.push(nx.u);
                            }
                        }
                    }
                }
                std::vector<std::pair<double, double>> long_cw, all_cw;
                for (uint32_t u : comp) {
                    if (g.nodes[u].cov <= 0.0) continue;
                    double w = static_cast<double>(std::max<size_t>(1u, g.nodes[u].seq.size()));
                    all_cw.emplace_back(g.nodes[u].cov, w);
                    OrientNode f{u, 0};
                    if (g.nodes[u].seq.size() >= 1000u && g.in_deg(f) <= 1 && g.out_deg(f) <= 1) {
                        long_cw.emplace_back(g.nodes[u].cov, w);
                    }
                }
                double c_base = !long_cw.empty()
                    ? weighted_median(long_cw)
                    : (!all_cw.empty() ? weighted_median(all_cw) : global_base);
                c_base = std::max(0.5, c_base);
                for (uint32_t u : comp) comp_base_cov[u] = c_base;

                const size_t nc = comp.size();
                bool has_branch_comp = false;
                for (uint32_t u : comp) {
                    OrientNode f{u, 0};
                    if (!g.nodes[u].is_circular && (g.in_deg(f) >= 2 || g.out_deg(f) >= 2)) {
                        has_branch_comp = true;
                        break;
                    }
                }

                // Fallback for trivial or giant components
                if (!has_branch_comp || nc <= 1u || nc > 4000u) {
                    for (uint32_t u : comp) {
                        double raw_m = std::clamp(g.nodes[u].cov / c_base, 0.25, 16.0);
                        bool is_lsc = (g.nodes[u].seq.size() >= long_sc_len && g.nodes[u].cov < 1.45 * c_base);
                        copy_est[u] = is_lsc ? 1.0 : raw_m;
                        int_copy[u] = is_lsc ? 1 : std::clamp(static_cast<int>(std::llround(raw_m)), 1, 16);
                    }
                    continue;
                }

                local_idx.clear();
                local_idx.reserve(nc * 2u);
                std::vector<double> m0(nc, 1.0), nw(nc, 1.0);
                std::vector<uint8_t> is_lsc(nc, 0u);
                double avg_w = 0.0;
                for (size_t i = 0; i < nc; ++i) {
                    uint32_t u = comp[i];
                    local_idx[u] = i;
                    double raw_m = std::clamp(g.nodes[u].cov / c_base, 0.5, 16.0);
                    double eff_len = std::max(1.0, static_cast<double>(g.nodes[u].seq.size()) - static_cast<double>(ol));
                    if (g.nodes[u].seq.size() >= long_sc_len && g.nodes[u].cov < 1.45 * c_base) {
                        is_lsc[i] = 1u;
                        m0[i] = 1.0;
                        nw[i] = 10.0 * std::sqrt(static_cast<double>(g.nodes[u].seq.size()));
                    } else {
                        m0[i] = raw_m;
                        nw[i] = std::sqrt(eff_len);
                    }
                    avg_w += nw[i];
                }
                avg_w = (nc > 0u) ? (avg_w / static_cast<double>(nc)) : 1.0;
                const double lam_bal = 4.0 * avg_w;

                // Collect canonical bidirected edges (dedup (a -> b) with (b.rc -> a.rc))
                std::vector<FlowEdge> edges;
                std::vector<std::vector<size_t>> in_e(nc), out_e(nc);
                for (size_t i = 0; i < nc; ++i) {
                    uint32_t u = comp[i];
                    for (uint8_t ud = 0; ud < 2; ++ud) {
                        OrientNode src{u, ud};
                        uint64_t ks = pkey(src);
                        for (const auto& dst : g.outs(src)) {
                            if (dst.u >= N || !g.nodes[dst.u].active) continue;
                            auto it = local_idx.find(dst.u);
                            if (it == local_idx.end()) continue;
                            uint64_t kr = pkey(dst.rc());
                            uint64_t kt = pkey(dst);
                            uint64_t ksr = pkey(src.rc());
                            // Keep canonical representative among {(src, dst), (dst.rc, src.rc)}
                            if (ks > kr || (ks == kr && kt > ksr)) continue;
                            size_t ei = edges.size();
                            size_t j = it->second;
                            FlowEdge fe;
                            fe.u = i;
                            fe.u_dir = ud;
                            fe.v = j;
                            fe.v_dir = dst.dir;
                            double init_f = std::max(0.5, std::min(m0[i], m0[j]));
                            if (g.out_deg(src) == 1) init_f = m0[i];
                            else if (g.in_deg(dst) == 1) init_f = m0[j];
                            fe.f = std::clamp(init_f, 0.25, 16.0);
                            edges.push_back(fe);
                            // On forward orientation (dir=0): src.dir==0 => out of i; src.dir==1 => in to i
                            if (ud == 0) out_e[i].push_back(ei);
                            else in_e[i].push_back(ei);
                            // dst enters j's tail if dst.dir==0 (in to j), or head if dst.dir==1 (out of j)
                            if (dst.dir == 0) in_e[j].push_back(ei);
                            else out_e[j].push_back(ei);
                        }
                    }
                }

                if (edges.empty()) {
                    for (size_t i = 0; i < nc; ++i) {
                        uint32_t u = comp[i];
                        copy_est[u] = m0[i];
                        int_copy[u] = is_lsc[i] ? 1 : std::clamp(static_cast<int>(std::llround(m0[i])), 1, 16);
                    }
                    continue;
                }

                std::vector<double> in_f(nc, 0.0), out_f(nc, 0.0);
                auto recompute_node_flows = [&]() {
                    std::fill(in_f.begin(), in_f.end(), 0.0);
                    std::fill(out_f.begin(), out_f.end(), 0.0);
                    for (size_t ei = 0; ei < edges.size(); ++ei) {
                        const auto& e = edges[ei];
                        if (e.u_dir == 0) out_f[e.u] += e.f; else in_f[e.u] += e.f;
                        if (e.v_dir == 0) in_f[e.v] += e.f; else out_f[e.v] += e.f;
                    }
                };
                auto is_internal = [&](size_t i) noexcept -> bool {
                    return !in_e[i].empty() && !out_e[i].empty();
                };

                // Stage 1: continuous coordinate descent minimizing weighted fidelity + balance penalty
                recompute_node_flows();
                for (int it = 0; it < 24; ++it) {
                    double max_delta = 0.0;
                    for (size_t ei = 0; ei < edges.size(); ++ei) {
                        auto& e = edges[ei];
                        double old_f = e.f;
                        // Remove old_f contribution from incident sums
                        if (e.u_dir == 0) out_f[e.u] -= old_f; else in_f[e.u] -= old_f;
                        if (e.v_dir == 0) in_f[e.v] -= old_f; else out_f[e.v] -= old_f;

                        double num = 0.0, den = 0.0;
                        auto add_node_term = [&](size_t ni, bool is_out_side) {
                            double cur_s = is_out_side ? out_f[ni] : in_f[ni];
                            double oth_s = is_out_side ? in_f[ni] : out_f[ni];
                            bool intern = is_internal(ni);
                            double w_side = intern ? (0.5 * nw[ni]) : nw[ni];
                            num += w_side * (m0[ni] - cur_s);
                            den += w_side;
                            if (intern) {
                                num += lam_bal * (oth_s - cur_s);
                                den += lam_bal;
                            }
                        };
                        if (e.u == e.v && e.u_dir == 0 && e.v_dir == 0) {
                            num += nw[e.u] * (m0[e.u] - 0.5 * (in_f[e.u] + out_f[e.u]));
                            den += nw[e.u];
                        } else if (e.u == e.v && e.u_dir == e.v_dir) {
                            // Hairpin/inverted self-loop contributes 2x to one side (in or out) of e.u
                            bool is_out_side = (e.u_dir == 0);
                            double cur_s = is_out_side ? out_f[e.u] : in_f[e.u];
                            double oth_s = is_out_side ? in_f[e.u] : out_f[e.u];
                            bool intern = is_internal(e.u);
                            double w_side = intern ? (0.5 * nw[e.u]) : nw[e.u];
                            num += 2.0 * w_side * (m0[e.u] - cur_s);
                            den += 4.0 * w_side;
                            if (intern) {
                                num += 2.0 * lam_bal * (oth_s - cur_s);
                                den += 4.0 * lam_bal;
                            }
                        } else {
                            add_node_term(e.u, e.u_dir == 0);
                            add_node_term(e.v, e.v_dir != 0);
                        }
                        double new_f = (den > 0.0) ? std::clamp(num / den, 0.0, 16.0) : old_f;
                        e.f = new_f;
                        if (e.u_dir == 0) out_f[e.u] += new_f; else in_f[e.u] += new_f;
                        if (e.v_dir == 0) in_f[e.v] += new_f; else out_f[e.v] += new_f;
                        max_delta = std::max(max_delta, std::fabs(new_f - old_f));
                    }
                    if (max_delta < 1e-3) break;
                }

                // Stage 2: integer rounding + discrete coordinate descent (allow 0 flow on weak bubble edges)
                std::vector<int> in_fi(nc, 0), out_fi(nc, 0);
                for (size_t ei = 0; ei < edges.size(); ++ei) {
                    auto& e = edges[ei];
                    e.fi = std::clamp(static_cast<int>(std::llround(e.f)), 0, 16);
                    if (e.u_dir == 0) out_fi[e.u] += e.fi; else in_fi[e.u] += e.fi;
                    if (e.v_dir == 0) in_fi[e.v] += e.fi; else out_fi[e.v] += e.fi;
                }
                auto node_cost = [&](size_t i, int inf, int outf) -> double {
                    double df = 0.0;
                    if (is_internal(i)) {
                        double fc = 0.5 * static_cast<double>(inf + outf);
                        double d1 = fc - m0[i];
                        double db = static_cast<double>(inf - outf);
                        df = nw[i] * d1 * d1 + lam_bal * db * db;
                    } else {
                        int s = in_e[i].empty() ? outf : inf;
                        double d1 = static_cast<double>(s) - m0[i];
                        df = nw[i] * d1 * d1;
                    }
                    return df;
                };
                for (int it = 0; it < 16; ++it) {
                    bool improved = false;
                    for (size_t ei = 0; ei < edges.size(); ++ei) {
                        auto& e = edges[ei];
                        double base_c = (e.u == e.v)
                            ? node_cost(e.u, in_fi[e.u], out_fi[e.u])
                            : (node_cost(e.u, in_fi[e.u], out_fi[e.u]) + node_cost(e.v, in_fi[e.v], out_fi[e.v]));
                        int best_step = 0;
                        double best_c = base_c - 1e-6;
                        for (int step : {-1, 1}) {
                            int nf = e.fi + step;
                            if (nf < 0 || nf > 16) continue;
                            int iu = in_fi[e.u] + ((e.u_dir == 0) ? 0 : step);
                            int ou = out_fi[e.u] + ((e.u_dir == 0) ? step : 0);
                            int iv = in_fi[e.v] + ((e.v_dir == 0) ? step : 0);
                            int ov = out_fi[e.v] + ((e.v_dir == 0) ? 0 : step);
                            if (e.u == e.v) {
                                int i_both = in_fi[e.u] + ((e.u_dir == 0) ? 0 : step) + ((e.v_dir == 0) ? step : 0);
                                int o_both = out_fi[e.u] + ((e.u_dir == 0) ? step : 0) + ((e.v_dir == 0) ? 0 : step);
                                double nc_val = node_cost(e.u, i_both, o_both);
                                if (nc_val < best_c) { best_c = nc_val; best_step = step; }
                            } else {
                                double nc_val = node_cost(e.u, iu, ou) + node_cost(e.v, iv, ov);
                                if (nc_val < best_c) { best_c = nc_val; best_step = step; }
                            }
                        }
                        if (best_step != 0) {
                            e.fi += best_step;
                            if (e.u_dir == 0) out_fi[e.u] += best_step; else in_fi[e.u] += best_step;
                            if (e.v_dir == 0) in_fi[e.v] += best_step; else out_fi[e.v] += best_step;
                            improved = true;
                        }
                    }
                    if (!improved) break;
                }

                for (size_t i = 0; i < nc; ++i) {
                    uint32_t u = comp[i];
                    double est_v = is_internal(i)
                        ? (0.5 * static_cast<double>(in_fi[i] + out_fi[i]))
                        : static_cast<double>(in_e[i].empty() ? out_fi[i] : in_fi[i]);
                    est_v = std::max(1.0, est_v);
                    if (is_lsc[i]) {
                        copy_est[u] = 1.0;
                        int_copy[u] = 1;
                    } else {
                        copy_est[u] = std::clamp(est_v, 0.25, 16.0);
                        int_copy[u] = std::clamp(static_cast<int>(std::llround(est_v)), 1, 16);
                    }
                }
            }

            // Multi-copy classification anchored by integer copy-number flow + long single-copy backbone guard
            for (uint32_t u = 0; u < static_cast<uint32_t>(N); ++u) {
                if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
                OrientNode f{u, 0};
                int id = g.in_deg(f);
                int od = g.out_deg(f);
                bool is_long_sc = (g.nodes[u].seq.size() >= long_sc_len &&
                                   g.nodes[u].cov < 1.45 * comp_base_cov[u]);
                if (is_long_sc) continue;
                bool cov_rep = (g.nodes[u].cov >= 1.65 * comp_base_cov[u] && (id >= 2 || od >= 2));
                bool flow_rep = (int_copy[u] >= 2 && g.nodes[u].cov >= 1.50 * comp_base_cov[u] && (id >= 2 || od >= 2));
                bool topo_rep = (id >= 2 && od >= 2);
                bool internal_multi_chord = false;
                if (!is_meta && id == 1 && od == 1 && g.nodes[u].seq.size() < long_sc_len &&
                    int_copy[u] >= 2 && g.nodes[u].cov >= 1.75 * comp_base_cov[u]) {
                    OrientNode pred = g.outs(OrientNode{u, 1})[0].rc();
                    OrientNode succ = g.outs(OrientNode{u, 0})[0];
                    if (g.out_deg(pred) >= 2 && g.in_deg(succ) >= 2) {
                        internal_multi_chord = true;
                    }
                }
                if (topo_rep || cov_rep || flow_rep || internal_multi_chord) {
                    is_multi_copy[u] = 1u;
                    if (topo_rep && int_copy[u] < 2) {
                        int_copy[u] = 2;
                    }
                }
            }
        };
        recompute_copy_and_multi();

        auto is_repeat_node = [&](uint32_t u) -> bool {
            return (u < is_multi_copy.size() && is_multi_copy[u] != 0u);
        };

        // Record initial classified repeat nodes and handle zero-repeat / single-end fast returns
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
            if (is_repeat_node(u)) {
                OrientNode f{u, 0};
                int id = g.in_deg(f);
                int od = g.out_deg(f);
                if (id >= 2 && od >= 2) {
                    init_repeats.push_back(InitRepeatMeta{u, g.nodes[u].seq.size(), id, od});
                }
            }
        }
        rep.n_repeat_nodes = static_cast<int>(init_repeats.size());
        bool has_any_branch = false;
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
            OrientNode f{u, 0};
            if (g.in_deg(f) >= 2 || g.out_deg(f) >= 2) { has_any_branch = true; break; }
        }
        if (rep.n_repeat_nodes == 0 && !has_any_branch) {
            rep.status = "FULLY_RESOLVABLE";
            return rep;
        }
        if (!rps.has_r2) {
            rep.n_unresolved_repeats = rep.n_repeat_nodes;
            rep.status = "IDENTIFIABILITY_LIMIT";
            for (const auto& ir : init_repeats) {
                RepeatNodeReport nd;
                nd.unitig_id = ir.u;
                nd.length = ir.length;
                nd.in_deg = ir.in_deg;
                nd.out_deg = ir.out_deg;
                nd.resolved = false;
                nd.reason = "single_end_no_pe";
                nd.supporting_pairs = 0;
                rep.nodes.push_back(std::move(nd));
            }
            return rep;
        }

        // Step 1: Build ReadSubpaths (3-node sub3 & variable-length subN [4..12]) & PeLinkIndex
        // Deduplicated per physical DNA fragment, OpenMP parallel thread-local flat Robin Hood maps
        std::unordered_map<Sub3Key, uint32_t, Sub3Hash> sub3;
        std::unordered_map<Sub3Key, std::vector<SubNEntry>, Sub3Hash> subn_by_prefix;
        std::unordered_map<uint64_t, std::unordered_map<uint64_t, PeEdgeStats>> pe_links;
        const size_t total_slots = rps.mappings.size();
        const double max_frag_cap = rps.ins.p99 + 3.5 * rps.ins.sigma;
        // Geometric identity: d_sum = d1 + d2 = F + ol - S_mid <= F + ol (for adjacent overlap ol = k - 1)
        const double max_dsum_cap = max_frag_cap + static_cast<double>(ol);
        const int n_step1_threads = (rps.n_pairs >= 2048u && threads > 1) ? threads : 1;

        auto node_path_span = [&](const OrientNode* p, size_t len) -> double {
            if (len == 0u) return 0.0;
            double s = static_cast<double>(g.nodes[p[0].u].seq.size());
            for (size_t j = 1u; j < len; ++j) {
                size_t lj = g.nodes[p[j].u].seq.size();
                s += static_cast<double>(lj > ol ? (lj - ol) : 0u);
            }
            return s;
        };
        auto slot_read_len = [&](size_t slot, const OrientNode* p, size_t len) -> double {
            const auto& m = rps.mappings[slot];
            double sp = node_path_span(p, len);
            return std::max(0.0, sp - static_cast<double>(m.start_off) - static_cast<double>(m.end_off));
        };
        auto dist_from_read_5p_to_idx_end = [&](size_t slot, size_t idx) -> double {
            const auto& m = rps.mappings[slot];
            const OrientNode* p = rps.path_data(slot);
            double d = static_cast<double>(g.nodes[p[0].u].seq.size()) - static_cast<double>(m.start_off);
            for (size_t j = 1u; j <= idx; ++j) {
                size_t lj = g.nodes[p[j].u].seq.size();
                d += static_cast<double>(lj > ol ? (lj - ol) : 0u);
            }
            return d;
        };
        auto is_tandem_loop_node = [&](OrientNode v) -> bool {
            if (g.has_edge(v, v)) return true;
            for (const auto& nx : g.outs(v)) {
                if (nx.u != v.u && nx.u < g.nodes.size() && g.nodes[nx.u].active &&
                    g.has_edge(nx, v) && g.in_deg(nx) == 1 && g.out_deg(nx) == 1) {
                    return true;
                }
            }
            return false;
        };

        struct Step1Local {
            FlatRobinHoodMap<Sub3Key, uint32_t, Sub3Hash64> l_sub3{256u, 0.72f};
            FlatRobinHoodMap<SubNFullKey, uint32_t, SubNFullKeyHash64> l_subn{128u, 0.72f};
            FlatRobinHoodMap<PeEdgeKey, PeEdgeStats, PeEdgeKeyHash64> l_pe{256u, 0.72f};
            int64_t l_mapped_pairs = 0;
        };
        std::vector<Step1Local> locals(static_cast<size_t>(n_step1_threads));

        auto emit_read_subpaths = [](
            Step1Local& loc,
            const OrientNode* seq_nodes,
            size_t n_nodes,
            std::vector<Sub3Key>& seen3,
            std::vector<SubNFullKey>& seenN
        ) {
            if (n_nodes >= 3u) {
                seen3.clear();
                for (size_t i = 0; i + 2u < n_nodes; ++i) {
                    Sub3Key fwd_k{pkey(seq_nodes[i]), pkey(seq_nodes[i + 1u]), pkey(seq_nodes[i + 2u])};
                    Sub3Key rev_k{pkey(seq_nodes[i + 2u].rc()), pkey(seq_nodes[i + 1u].rc()), pkey(seq_nodes[i].rc())};
                    Sub3Key canon_k = (fwd_k.a < rev_k.a || (fwd_k.a == rev_k.a && (fwd_k.b < rev_k.b || (fwd_k.b == rev_k.b && fwd_k.c < rev_k.c)))) ? fwd_k : rev_k;
                    bool dup = false;
                    for (const auto& prev_k : seen3) {
                        if (prev_k == canon_k) { dup = true; break; }
                    }
                    if (dup) continue;
                    seen3.push_back(canon_k);
                    loc.l_sub3.add_sat(fwd_k, 1u);
                    if (!(fwd_k == rev_k)) loc.l_sub3.add_sat(rev_k, 1u);
                }
            }
            if (n_nodes >= 4u) {
                seenN.clear();
                const size_t max_L = std::min<size_t>(SUBN_MAX_LEN, n_nodes);
                for (size_t L = 4u; L <= max_L; ++L) {
                    for (size_t i = 0; i + L <= n_nodes; ++i) {
                        SubNFullKey fwd_k{};
                        SubNFullKey rev_k{};
                        fwd_k.len = static_cast<uint8_t>(L);
                        rev_k.len = static_cast<uint8_t>(L);
                        for (size_t t = 0; t < L; ++t) {
                            fwd_k.nodes[t] = pkey(seq_nodes[i + t]);
                            rev_k.nodes[t] = pkey(seq_nodes[i + L - 1u - t].rc());
                        }
                        bool fwd_lt = false;
                        for (size_t t = 0; t < L; ++t) {
                            if (fwd_k.nodes[t] != rev_k.nodes[t]) { fwd_lt = (fwd_k.nodes[t] < rev_k.nodes[t]); break; }
                        }
                        const SubNFullKey& canon_k = fwd_lt ? fwd_k : rev_k;
                        bool dup = false;
                        for (const auto& prev_k : seenN) {
                            if (prev_k == canon_k) { dup = true; break; }
                        }
                        if (dup) continue;
                        seenN.push_back(canon_k);
                        loc.l_subn.add_sat(fwd_k, 1u);
                        if (!(fwd_k == rev_k)) loc.l_subn.add_sat(rev_k, 1u);
                    }
                }
            }
        };
        auto add_pe_local = [&](Step1Local& loc, OrientNode n1, OrientNode n2, double d_sum) {
            PeEdgeKey kf{pkey(n1), pkey(n2)};
            PeEdgeKey kr{pkey(n2.rc()), pkey(n1.rc())};
            if (PeEdgeStats* pf = loc.l_pe.find(kf)) {
                pf->add(d_sum, pe_bw);
            } else {
                PeEdgeStats st{};
                st.add(d_sum, pe_bw);
                loc.l_pe.set(kf, st);
            }
            if (!(kf == kr)) {
                if (PeEdgeStats* pr = loc.l_pe.find(kr)) {
                    pr->add(d_sum, pe_bw);
                } else {
                    PeEdgeStats st{};
                    st.add(d_sum, pe_bw);
                    loc.l_pe.set(kr, st);
                }
            }
        };

        if (!rps.has_r2) {
            Step1Local& loc = locals[0];
            std::vector<Sub3Key> seen3;
            std::vector<SubNFullKey> seenN;
            for (size_t s = 0; s < total_slots; ++s) {
                if (!rps.is_unique(s) || rps.mappings[s].mm > 0u || rps.is_merged_periodic(s)) continue;
                emit_read_subpaths(loc, rps.path_data(s), rps.path_size(s), seen3, seenN);
            }
        } else {
            #pragma omp parallel num_threads(n_step1_threads) if(n_step1_threads > 1)
            {
                int tid = (n_step1_threads > 1) ? omp_get_thread_num() : 0;
                Step1Local& loc = locals[static_cast<size_t>(tid)];
                std::vector<OrientNode> p2_fwd;
                std::vector<OrientNode> merged_q;
                std::vector<Sub3Key> seen3;
                std::vector<SubNFullKey> seenN;
                #pragma omp for schedule(static, 1024)
                for (size_t pi = 0; pi < rps.n_pairs; ++pi) {
                    const size_t s1 = pi << 1;
                    const size_t s2 = s1 + 1u;
                    const bool u1 = (s1 < total_slots && rps.is_unique(s1) && rps.mappings[s1].mm == 0u && rps.path_size(s1) > 0u);
                    const bool u2 = (s2 < total_slots && rps.is_unique(s2) && rps.mappings[s2].mm == 0u && rps.path_size(s2) > 0u);

                    // Lossless dual-view consumption:
                    // 1) Clean merged pseudo-long read spanning >= 3 nodes emits sub3/subN directly, and if it crosses
                    //    any repeat node while raw (s1, s2) anchor distinct single-copy flanks, also retains 1 PE link.
                    // 2) Merged paths with length <= 2 or unmapped/reverted merges seamlessly fall through to raw (s1, s2).
                    if (rps.has_clean_merged_pair(pi) && rps.merged_path_size(pi) >= 2u) {
                        const OrientNode* mp = rps.merged_path_data(pi);
                        const size_t mp_len = rps.merged_path_size(pi);
                        if (mp_len == 2u) {
                            if (mp[0].u != mp[1].u && !is_repeat_node(mp[0].u) && !is_repeat_node(mp[1].u)) {
                                const auto& rm = rps.merged_mappings[pi];
                                const double d1 = static_cast<double>(g.nodes[mp[0].u].seq.size()) - static_cast<double>(rm.start_off);
                                const double d2 = static_cast<double>(g.nodes[mp[1].u].seq.size()) - static_cast<double>(rm.end_off);
                                const double d_sum = d1 + d2;
                                if (d_sum >= 0.0 && d_sum <= max_dsum_cap) {
                                    loc.l_mapped_pairs++;
                                    add_pe_local(loc, mp[0], mp[1], d_sum);
                                }
                                continue;
                            }
                        } else {
                            emit_read_subpaths(loc, mp, mp_len, seen3, seenN);
                            bool mp_has_rep = false;
                            for (size_t j = 0; j < mp_len; ++j) {
                                if (is_repeat_node(mp[j].u)) { mp_has_rep = true; break; }
                            }
                            if (mp_has_rep && u1 && u2) {
                                const OrientNode* p1 = rps.path_data(s1);
                                const size_t m1_len = rps.path_size(s1);
                                const OrientNode* p2_raw = rps.path_data(s2);
                                const size_t m2_len = rps.path_size(s2);
                                p2_fwd.resize(m2_len);
                                for (size_t j = 0; j < m2_len; ++j) p2_fwd[j] = p2_raw[m2_len - 1u - j].rc();
                                size_t a_idx = m1_len - 1u;
                                for (size_t j = m1_len; j-- > 0u; ) {
                                    if (!is_repeat_node(p1[j].u)) { a_idx = j; break; }
                                }
                                size_t b_idx = 0u;
                                for (size_t j = 0u; j < m2_len; ++j) {
                                    if (!is_repeat_node(p2_fwd[j].u)) { b_idx = j; break; }
                                }
                                OrientNode n1 = p1[a_idx];
                                OrientNode n2 = p2_fwd[b_idx];
                                if (!is_repeat_node(n1.u) && !is_repeat_node(n2.u) && n1.u != n2.u) {
                                    loc.l_mapped_pairs++;
                                    const size_t k2 = m2_len - 1u - b_idx;
                                    const double d_sum = dist_from_read_5p_to_idx_end(s1, a_idx) +
                                                         dist_from_read_5p_to_idx_end(s2, k2);
                                    if (d_sum >= 0.0 && d_sum <= max_dsum_cap) {
                                        add_pe_local(loc, n1, n2, d_sum);
                                    }
                                }
                            } else if (mp[0].u != mp[mp_len - 1u].u) {
                                loc.l_mapped_pairs++;
                            }
                            continue;
                        }
                    }
                    const bool force_pe_only = rps.is_merged_periodic_pair(pi);
                    if (!u1 && !u2) continue;
                    if (u1 && !u2) {
                        if (!force_pe_only) {
                            emit_read_subpaths(loc, rps.path_data(s1), rps.path_size(s1), seen3, seenN);
                        }
                        continue;
                    }
                    if (!u1 && u2) {
                        if (!force_pe_only) {
                            emit_read_subpaths(loc, rps.path_data(s2), rps.path_size(s2), seen3, seenN);
                        }
                        continue;
                    }

                    const OrientNode* p1 = rps.path_data(s1);
                    const size_t m1_len = rps.path_size(s1);
                    const OrientNode* p2_raw = rps.path_data(s2);
                    const size_t m2_len = rps.path_size(s2);
                    p2_fwd.resize(m2_len);
                    for (size_t j = 0; j < m2_len; ++j) {
                        p2_fwd[j] = p2_raw[m2_len - 1u - j].rc();
                    }

                    const double r1_len = slot_read_len(s1, p1, m1_len);
                    const double r2_len = slot_read_len(s2, p2_raw, m2_len);
                    const double sum_rlen = r1_len + r2_len;

                    // Case 1: 严格校验物理重叠 (gap <= 0) 且不跨越串联环或重复节点分叉强拼分离读段
                    size_t best_ov = 0u;
                    size_t max_ov = std::min(m1_len, m2_len);
                    for (size_t ov = max_ov; ov >= 1u; --ov) {
                        bool ok_ov = true;
                        for (size_t t = 0; t < ov; ++t) {
                            if (p1[m1_len - ov + t] != p2_fwd[t]) { ok_ov = false; break; }
                        }
                        if (ok_ov) { best_ov = ov; break; }
                    }

                    bool can_merge_case1 = false;
                    if (best_ov >= 1u) {
                        const auto& mp1 = rps.mappings[s1];
                        const auto& mp2 = rps.mappings[s2];
                        double frag_est = 0.0;
                        if (best_ov == 1u && m1_len == 1u && m2_len == 1u) {
                            size_t L0 = g.nodes[p1[0].u].seq.size();
                            int64_t r2_end = static_cast<int64_t>(L0) - static_cast<int64_t>(mp2.start_off);
                            frag_est = static_cast<double>(r2_end - static_cast<int64_t>(mp1.start_off));
                        } else {
                            merged_q.clear();
                            merged_q.reserve(m1_len + m2_len - best_ov);
                            for (size_t j = 0; j < m1_len; ++j) merged_q.push_back(p1[j]);
                            for (size_t j = best_ov; j < m2_len; ++j) merged_q.push_back(p2_fwd[j]);
                            double total_q = node_path_span(merged_q.data(), merged_q.size());
                            frag_est = total_q - static_cast<double>(mp1.start_off) - static_cast<double>(mp2.start_off);
                        }
                        bool ov_has_loop_or_ambig_rep = false;
                        for (size_t t = 0; t < best_ov; ++t) {
                            OrientNode ovn = p1[m1_len - best_ov + t];
                            if (is_tandem_loop_node(ovn)) {
                                ov_has_loop_or_ambig_rep = true;
                                break;
                            }
                            if (is_repeat_node(ovn.u) && (g.out_deg(ovn) >= 2 || g.in_deg(ovn) >= 2) &&
                                (frag_est >= sum_rlen || (best_ov == 1u && m1_len == 1u && m2_len == 1u))) {
                                ov_has_loop_or_ambig_rep = true;
                                break;
                            }
                        }
                        if (!ov_has_loop_or_ambig_rep && frag_est >= 0.0 &&
                            frag_est <= sum_rlen && frag_est <= max_frag_cap) {
                            can_merge_case1 = true;
                        }
                    } else if (p1[m1_len - 1u] != p2_fwd[0] && g.has_edge(p1[m1_len - 1u], p2_fwd[0])) {
                        OrientNode n_last = p1[m1_len - 1u];
                        OrientNode n_next = p2_fwd[0];
                        double d_end1 = dist_from_read_5p_to_idx_end(s1, m1_len - 1u);
                        double d_end2 = dist_from_read_5p_to_idx_end(s2, m2_len - 1u);
                        double frag_est = d_end1 + d_end2 - static_cast<double>(ol);
                        double gap = frag_est - sum_rlen;
                        bool clean_edge = !is_repeat_node(n_last.u) && !is_repeat_node(n_next.u) &&
                                          g.out_deg(n_last) == 1 && g.in_deg(n_next) == 1;
                        if (clean_edge && frag_est >= 0.0 && gap <= 0.0 && frag_est <= max_frag_cap) {
                            can_merge_case1 = true;
                        }
                    }

                    if (!force_pe_only && can_merge_case1) {
                        if (p1[0].u != p2_fwd.back().u) loc.l_mapped_pairs++;
                        merged_q.clear();
                        merged_q.reserve(m1_len + m2_len - best_ov);
                        for (size_t j = 0; j < m1_len; ++j) merged_q.push_back(p1[j]);
                        for (size_t j = best_ov; j < m2_len; ++j) merged_q.push_back(p2_fwd[j]);
                        if (merged_q.size() >= 3u) {
                            emit_read_subpaths(loc, merged_q.data(), merged_q.size(), seen3, seenN);
                        }
                        if (merged_q.size() == 2u && merged_q[0].u != merged_q[1].u &&
                            !is_repeat_node(merged_q[0].u) && !is_repeat_node(merged_q[1].u)) {
                            double d1 = dist_from_read_5p_to_idx_end(s1, 0u);
                            double d2 = dist_from_read_5p_to_idx_end(s2, 0u);
                            double d_sum = d1 + d2;
                            if (d_sum >= 0.0 && d_sum <= max_dsum_cap) {
                                add_pe_local(loc, merged_q[0], merged_q[1], d_sum);
                            }
                        }
                        continue;
                    }

                    // Case 2: Physically separated read pair -> select inner-most non-repeat single-copy anchors
                    size_t a_idx = m1_len - 1u;
                    for (size_t j = m1_len; j-- > 0u; ) {
                        if (!is_repeat_node(p1[j].u)) { a_idx = j; break; }
                    }
                    size_t b_idx = 0u;
                    for (size_t j = 0u; j < m2_len; ++j) {
                        if (!is_repeat_node(p2_fwd[j].u)) { b_idx = j; break; }
                    }
                    OrientNode n1 = p1[a_idx];
                    OrientNode n2 = p2_fwd[b_idx];
                    if (n1.u != n2.u) {
                        loc.l_mapped_pairs++;
                        const size_t k2 = m2_len - 1u - b_idx;
                        double d1 = dist_from_read_5p_to_idx_end(s1, a_idx);
                        double d2 = dist_from_read_5p_to_idx_end(s2, k2);
                        double d_sum = d1 + d2;
                        if (d_sum >= 0.0 && d_sum <= max_dsum_cap) {
                            add_pe_local(loc, n1, n2, d_sum);
                        }
                    }
                    if (m1_len >= 3u) emit_read_subpaths(loc, p1, m1_len, seen3, seenN);
                    if (m2_len >= 3u) emit_read_subpaths(loc, p2_fwd.data(), m2_len, seen3, seenN);
                }
            }
        }

        // Deterministic thread-order reduction into global sub3 / subn_by_prefix / pe_links
        std::unordered_map<SubNFullKey, uint32_t, SubNFullKeyHash64> subn_global;
        for (int tid = 0; tid < n_step1_threads; ++tid) {
            const Step1Local& loc = locals[static_cast<size_t>(tid)];
            rep.n_mapped_pairs += static_cast<int>(loc.l_mapped_pairs);
            loc.l_sub3.for_each([&](const Sub3Key& k3, uint32_t cnt) {
                sub3[k3] += cnt;
            });
            loc.l_subn.for_each([&](const SubNFullKey& kn, uint32_t cnt) {
                subn_global[kn] += cnt;
            });
            loc.l_pe.for_each([&](const PeEdgeKey& kp, const PeEdgeStats& st) {
                pe_links[kp.a][kp.b].merge_from(st);
            });
        }
        // Index variable-length subpaths (len 4..12) by their 3-node prefix (p[i], p[i+1], p[i+2])
        for (const auto& kv : subn_global) {
            const SubNFullKey& kn = kv.first;
            if (kn.len < 4u) continue;
            Sub3Key pk{kn.nodes[0], kn.nodes[1], kn.nodes[2]};
            auto& vec = subn_by_prefix[pk];
            if (vec.size() >= 64u) continue;
            SubNEntry en;
            en.slen = static_cast<uint8_t>(kn.len - 3u);
            for (uint8_t i = 0; i < en.slen; ++i) en.suf[i] = kn.nodes[i + 3u];
            en.cnt = kv.second;
            vec.push_back(en);
        }

        // 轻量 1-跳/2-跳唯一配对局部重复展开（释放更长单拷贝锚点以跨越串联多重复）
        auto resolve_local_multi_repeats = [&](int rounds) {
            auto pe_pair_score = [&](OrientNode a, OrientNode b, double mid_dist, int& out_cnt) -> double {
                out_cnt = 0;
                auto it_a = pe_links.find(pkey(a));
                if (it_a == pe_links.end()) return 0.0;
                auto it_b = it_a->second.find(pkey(b));
                if (it_b == it_a->second.end()) return 0.0;
                const auto& pst = it_b->second;
                double sw = 0.0;
                for (int bin = 0; bin < PeEdgeStats::NB; ++bin) {
                    uint32_t cnt = pst.hist[static_cast<size_t>(bin)];
                    if (cnt == 0u) continue;
                    double est_span = (static_cast<double>(bin) + 0.5) * static_cast<double>(pe_bw) + mid_dist;
                    float w = rps.ins.weight(est_span);
                    if (w > 0.0f) {
                        sw += static_cast<double>(cnt) * static_cast<double>(w);
                        out_cnt += static_cast<int>(cnt);
                    }
                }
                return sw;
            };

            auto append_unitig = [&](const std::vector<OrientNode>& chain, double cov_alloc) -> uint32_t {
                std::string seq = g.orient_seq(chain[0]);
                for (size_t i = 1; i < chain.size(); ++i) {
                    if (g.nodes[chain[i].u].seq.size() >= ol) {
                        g.append_orient_seq(seq, chain[i], ol);
                    }
                }
                uint32_t nid = static_cast<uint32_t>(g.nodes.size());
                Unitig nu;
                nu.id = nid;
                nu.seq = std::move(seq);
                nu.cov = cov_alloc;
                nu.is_circular = false;
                nu.active = true;
                g.nodes.push_back(std::move(nu));
                g.out_adj.emplace_back();
                g.out_adj.emplace_back();
                is_multi_copy.push_back(0u);
                comp_base_cov.push_back(comp_base_cov[chain[0].u]);
                copy_est.push_back(1.0);
                int_copy.push_back(1);
                return nid;
            };

            for (int rd = 0; rd < rounds; ++rd) {
                bool changed = false;
                const uint32_t n_cur = static_cast<uint32_t>(g.nodes.size());
                std::vector<uint8_t> touched(n_cur, 0u);
                for (uint32_t r = 0; r < n_cur; ++r) {
                    if (!g.nodes[r].active || g.nodes[r].is_circular || touched[r]) continue;
                    OrientNode R{r, 0};
                    const int id_r = g.in_deg(R);
                    const int od_r = g.out_deg(R);
                    if (id_r < 2 || od_r < 2 || id_r != od_r || id_r > 6) continue;
                    if (int_copy[r] < id_r && id_r >= 3) continue;
                    const size_t d = static_cast<size_t>(id_r);
                    const size_t r_len = g.nodes[r].seq.size();
                    if (r_len > static_cast<size_t>(rps.ins.p99)) continue;
                    auto ins_r = g.ins(R);
                    auto outs_r = g.outs(R);
                    if (ins_r.size() != d || outs_r.size() != d) continue;

                    bool ok_nodes = true;
                    for (size_t i = 0; i < d && ok_nodes; ++i) {
                        uint32_t iu = ins_r[i].u, ou = outs_r[i].u;
                        if (iu == r || ou == r || touched[iu] || touched[ou]) ok_nodes = false;
                        if (is_multi_copy[iu] || is_multi_copy[ou]) ok_nodes = false;
                        for (size_t j = 0; j < d && ok_nodes; ++j) {
                            if (i != j && (ins_r[i].u == ins_r[j].u || outs_r[i].u == outs_r[j].u)) ok_nodes = false;
                            // Oriented port disjointness: allow inverted repeats A -> R -> U -> R.rc -> B (where U.rc is in ins and U is in outs)
                            if (ins_r[i] == outs_r[j]) ok_nodes = false;
                        }
                    }
                    if (!ok_nodes) continue;

                    double mid_d = static_cast<double>(r_len > ol ? r_len - ol : 0u) - static_cast<double>(ol);
                    std::vector<double> W(d * d, 0.0);
                    std::vector<int> C(d * d, 0);
                    for (size_t i = 0; i < d; ++i) {
                        for (size_t j = 0; j < d; ++j) {
                            int c_ij = 0;
                            double w_ij = pe_pair_score(ins_r[i], outs_r[j], mid_d, c_ij);
                            auto it3 = sub3.find(Sub3Key{pkey(ins_r[i]), pkey(R), pkey(outs_r[j])});
                            if (it3 != sub3.end()) {
                                w_ij += 3.0 * static_cast<double>(it3->second);
                                c_ij += static_cast<int>(it3->second);
                            }
                            W[i * d + j] = w_ij;
                            C[i * d + j] = c_ij;
                        }
                    }

                    // Require every row to have a unique dominant column forming a clean d -> d bijection
                    std::vector<size_t> assign(d, SIZE_MAX);
                    std::vector<uint8_t> col_used(d, 0u);
                    bool bijection_ok = true;
                    int sup_sum = 0;
                    for (size_t i = 0; i < d; ++i) {
                        size_t best_j = 0;
                        double best_w = -1.0, second_w = 0.0;
                        for (size_t j = 0; j < d; ++j) {
                            double w = W[i * d + j];
                            if (w > best_w) { second_w = best_w > 0.0 ? best_w : 0.0; best_w = w; best_j = j; }
                            else if (w > second_w) { second_w = w; }
                        }
                        if (C[i * d + best_j] < 4 || best_w < 3.0 * second_w || best_w <= 0.0 ||
                            col_used[best_j] ||
                            !cov_compat(g.nodes[ins_r[i].u].cov, g.nodes[outs_r[best_j].u].cov)) {
                            bijection_ok = false;
                            break;
                        }
                        // For d == 2 keep strict diagonal/cross ratio check as well
                        assign[i] = best_j;
                        col_used[best_j] = 1u;
                        sup_sum += C[i * d + best_j];
                    }
                    if (!bijection_ok) continue;
                    if (d == 2u) {
                        double diag_w = W[0] + W[3];
                        double cross_w = W[1] + W[2];
                        double chosen_w = (assign[0] == 0u) ? diag_w : cross_w;
                        double alt_w = (assign[0] == 0u) ? cross_w : diag_w;
                        if (chosen_w < 5.0 * alt_w) continue;
                    }

                    repeat_support_pairs[r] = std::max(repeat_support_pairs[r], sup_sum);
                    // Clone repeat copies BEFORE deactivate_node(r), which clears g.nodes[r].seq
                    std::vector<uint32_t> clone_ids;
                    clone_ids.reserve(d);
                    for (size_t i = 0; i < d; ++i) {
                        OrientNode oi = outs_r[assign[i]];
                        double cov_i = 0.5 * (g.nodes[ins_r[i].u].cov + g.nodes[oi.u].cov);
                        clone_ids.push_back(append_unitig({R}, cov_i));
                    }
                    for (size_t i = 0; i < d; ++i) {
                        g.remove_edge(ins_r[i], R);
                        g.remove_edge(R, outs_r[i]);
                    }
                    g.deactivate_node(r);
                    touched[r] = 1u;
                    for (size_t i = 0; i < d; ++i) {
                        OrientNode oi = outs_r[assign[i]];
                        OrientNode cn{clone_ids[i], 0};
                        g.add_edge(ins_r[i], cn);
                        g.add_edge(cn, oi);
                        touched[ins_r[i].u] = 1u;
                        touched[oi.u] = 1u;
                        // Project port-consistent PE & sub3 evidence onto cloned node so downstream decide_next is not blinded
                        auto it_s3 = sub3.find(Sub3Key{pkey(ins_r[i]), pkey(R), pkey(oi)});
                        if (it_s3 != sub3.end()) {
                            sub3[Sub3Key{pkey(ins_r[i]), pkey(cn), pkey(oi)}] += it_s3->second;
                            sub3[Sub3Key{pkey(oi.rc()), pkey(cn.rc()), pkey(ins_r[i].rc())}] += it_s3->second;
                        }
                        auto copy_pe_port = [&](OrientNode src_old, OrientNode src_new) {
                            auto it_p = pe_links.find(pkey(src_old));
                            if (it_p == pe_links.end()) return;
                            for (const auto& kv : it_p->second) {
                                pe_links[pkey(src_new)][kv.first].merge_from(kv.second);
                                pe_links[kv.first][pkey(src_new)].merge_from(kv.second);
                            }
                        };
                        copy_pe_port(R, cn);
                        copy_pe_port(R.rc(), cn.rc());
                    }
                    changed = true;
                }
                if (!changed) break;
                recompute_copy_and_multi();
            }
        };
        resolve_local_multi_repeats(2);

        // Joint maximum-likelihood tandem self-loop unrolling (A -> R^m -> B)
        // Combines exact FR insert-size density, Lander-Waterman coverage Poisson likelihood,
        // and 0-mm unique read-threading (sub3 / exact spanning reads) with LLR significance gating.
        auto resolve_tandem_self_loops = [&](int rounds) {
            if (!rps.has_r2) return;

            // Estimate empirical mean single-node read length from mapped reads
            double rl_sum = 0.0;
            size_t rl_cnt = 0u;
            const size_t rl_step = std::max<size_t>(1u, rps.mappings.size() / 4000u);
            for (size_t s = 0; s < rps.mappings.size() && rl_cnt < 2000u; s += rl_step) {
                if (!rps.is_unique(s)) continue;
                const auto& m = rps.mappings[s];
                if (m.path_len != 1u) continue;
                uint32_t u = rps.path_data(s)[0].u;
                if (u >= g.nodes.size() || !g.nodes[u].active) continue;
                size_t Lu = g.nodes[u].seq.size();
                if (Lu > static_cast<size_t>(m.start_off) + static_cast<size_t>(m.end_off)) {
                    double rlen = static_cast<double>(Lu - static_cast<size_t>(m.start_off) - static_cast<size_t>(m.end_off));
                    if (rlen >= 50.0 && rlen <= 1000.0) {
                        rl_sum += rlen;
                        rl_cnt++;
                    }
                }
            }
            const double avg_read_len = (rl_cnt >= 20u) ? std::clamp(rl_sum / static_cast<double>(rl_cnt), 50.0, 500.0) : 150.0;

            // Normalize empirical insert distribution to a proper probability density
            double ins_norm = 0.0;
            if (rps.ins.estimated) {
                for (int b = 0; b < InsertDist::NUM_BINS; ++b) {
                    ins_norm += static_cast<double>(rps.ins.prob[static_cast<size_t>(b)]);
                }
                ins_norm *= static_cast<double>(rps.ins.bin_w);
            }
            const double eff_sigma = std::max(25.0, rps.ins.sigma);
            constexpr double kInvSqrt2Pi = 0.39894228040143267794;
            const double bg_density = 1.0 / std::max(1000.0, rps.ins.max_span());
            constexpr double kBgMix = 1e-3;
            auto frag_log_pdf = [&](double frag) -> double {
                double p = 0.0;
                if (frag >= 0.0) {
                    if (rps.ins.estimated && ins_norm > 0.0 && frag < rps.ins.max_span()) {
                        int b = std::clamp(static_cast<int>(frag / static_cast<double>(rps.ins.bin_w)), 0, InsertDist::NUM_BINS - 1);
                        double pe = static_cast<double>(rps.ins.prob[static_cast<size_t>(b)]);
                        if (pe > 0.0) {
                            p = pe / ins_norm;
                        } else {
                            double z = (frag - rps.ins.mu) / eff_sigma;
                            p = (kInvSqrt2Pi / eff_sigma) * std::exp(-0.5 * z * z);
                        }
                    } else {
                        double z = (frag - rps.ins.mu) / eff_sigma;
                        p = (kInvSqrt2Pi / eff_sigma) * std::exp(-0.5 * z * z);
                    }
                }
                return std::log((1.0 - kBgMix) * p + kBgMix * bg_density);
            };

            auto dist_to_node_end = [&](size_t slot, OrientNode target, double& out_d) -> bool {
                const auto& m = rps.mappings[slot];
                const OrientNode* p = rps.path_data(slot);
                const size_t plen = static_cast<size_t>(m.path_len);
                for (size_t j = 0; j < plen; ++j) {
                    if (p[j] == target) {
                        uint32_t u0 = p[0].u;
                        if (u0 >= g.nodes.size() || !g.nodes[u0].active) return false;
                        double d = static_cast<double>(g.nodes[u0].seq.size()) - static_cast<double>(m.start_off);
                        for (size_t q = 1; q <= j; ++q) {
                            uint32_t uq = p[q].u;
                            if (uq >= g.nodes.size() || !g.nodes[uq].active) return false;
                            size_t lq = g.nodes[uq].seq.size();
                            d += static_cast<double>(lq > ol ? lq - ol : 0u);
                        }
                        if (d < 0.0) return false;
                        out_d = d;
                        return true;
                    }
                }
                return false;
            };

            auto append_copy_unitig = [&](OrientNode src, double cov_alloc) -> uint32_t {
                std::string seq = g.orient_seq(src);
                uint32_t nid = static_cast<uint32_t>(g.nodes.size());
                Unitig nu;
                nu.id = nid;
                nu.seq = std::move(seq);
                nu.cov = cov_alloc;
                nu.is_circular = false;
                nu.active = true;
                g.nodes.push_back(std::move(nu));
                g.out_adj.emplace_back();
                g.out_adj.emplace_back();
                is_multi_copy.push_back(0u);
                comp_base_cov.push_back(comp_base_cov[src.u]);
                copy_est.push_back(1.0);
                int_copy.push_back(1);
                return nid;
            };

            const int64_t max_tandem_step = static_cast<int64_t>(std::max(200.0, rps.ins.p99));
            const double tandem_back_win = rps.ins.p99 + 3.0 * eff_sigma;

            struct TandemPortReach {
                double dist_bp = 0.0;
            };
            auto build_tandem_ports = [&](
                OrientNode A,
                OrientNode B,
                uint32_t forbid1,
                uint32_t forbid2,
                std::unordered_map<uint64_t, TandemPortReach>& up_port,
                std::unordered_map<uint64_t, TandemPortReach>& dn_port,
                std::unordered_set<uint32_t>& up_scan_units,
                double& out_L_up,
                double& out_L_dn
            ) {
                up_port.clear();
                dn_port.clear();
                up_scan_units.clear();
                out_L_up = 0.0;
                out_L_dn = 0.0;
                auto forbidden = [&](uint32_t u) noexcept -> bool {
                    return u == forbid1 || u == forbid2;
                };
                // Upstream single-copy chain from A backwards
                {
                    OrientNode cur = A;
                    double dist = 0.0;
                    std::unordered_set<uint32_t> seen_u;
                    for (int hop = 0; hop < 24; ++hop) {
                        if (cur.u >= g.nodes.size() || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) break;
                        if (forbidden(cur.u) || cur.u == B.u || is_repeat_node(cur.u)) break;
                        if (!seen_u.insert(cur.u).second) break;
                        uint64_t ck = pkey(cur);
                        if (up_port.count(ck)) break;
                        up_port[ck] = TandemPortReach{dist};
                        up_scan_units.insert(cur.u);
                        double node_l = static_cast<double>(g.nodes[cur.u].seq.size());
                        if (hop == 0) {
                            out_L_up = std::min(tandem_back_win, node_l);
                        } else {
                            double step = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                            out_L_up = std::min(tandem_back_win, out_L_up + step);
                        }
                        if (dist >= tandem_back_win || g.in_deg(cur) != 1) break;
                        OrientNode pr = g.ins(cur)[0];
                        if (g.out_deg(pr) != 1 || pr.u >= g.nodes.size() || forbidden(pr.u) || pr.u == B.u ||
                            is_repeat_node(pr.u)) break;
                        double step_cur = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                        if (dist + step_cur > tandem_back_win) break;
                        dist += step_cur;
                        cur = pr;
                    }
                }
                // Downstream single-copy chain from B forwards
                {
                    OrientNode cur = B;
                    double dist = 0.0;
                    std::unordered_set<uint32_t> seen_u;
                    for (int hop = 0; hop < 24; ++hop) {
                        if (cur.u >= g.nodes.size() || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) break;
                        if (forbidden(cur.u) || cur.u == A.u || is_repeat_node(cur.u)) break;
                        if (!seen_u.insert(cur.u).second) break;
                        uint64_t ck = pkey(cur);
                        if (dn_port.count(ck)) break;
                        dn_port[ck] = TandemPortReach{dist};
                        double node_l = static_cast<double>(g.nodes[cur.u].seq.size());
                        if (hop == 0) {
                            out_L_dn = std::min(tandem_back_win, node_l);
                        } else {
                            double step = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                            out_L_dn = std::min(tandem_back_win, out_L_dn + step);
                        }
                        if (dist >= tandem_back_win || g.out_deg(cur) != 1) break;
                        OrientNode nx = g.outs(cur)[0];
                        if (g.in_deg(nx) != 1 || nx.u >= g.nodes.size() || forbidden(nx.u) || nx.u == A.u ||
                            is_repeat_node(nx.u)) break;
                        double step_cur = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                        if (dist + step_cur > tandem_back_win) break;
                        dist += step_cur;
                        cur = nx;
                    }
                }
            };

            auto map_slot_to_port = [&](
                size_t slot,
                const std::unordered_map<uint64_t, TandemPortReach>& port_map,
                bool use_rc,
                double& out_d
            ) -> bool {
                const auto& m = rps.mappings[slot];
                const OrientNode* p = rps.path_data(slot);
                const size_t plen = static_cast<size_t>(m.path_len);
                if (plen == 0u) return false;
                for (size_t j = plen; j-- > 0u; ) {
                    OrientNode key_n = use_rc ? p[j].rc() : p[j];
                    auto it = port_map.find(pkey(key_n));
                    if (it != port_map.end()) {
                        uint32_t u0 = p[0].u;
                        if (u0 >= g.nodes.size() || !g.nodes[u0].active) return false;
                        double d_to_j = static_cast<double>(g.nodes[u0].seq.size()) - static_cast<double>(m.start_off);
                        for (size_t q = 1u; q <= j; ++q) {
                            uint32_t uq = p[q].u;
                            if (uq >= g.nodes.size() || !g.nodes[uq].active) return false;
                            size_t lq = g.nodes[uq].seq.size();
                            d_to_j += static_cast<double>(lq > ol ? lq - ol : 0u);
                        }
                        if (d_to_j < 0.0) return false;
                        out_d = d_to_j + it->second.dist_bp;
                        return true;
                    }
                }
                return false;
            };

            // 截尾无偏条件对数似然：log P(d_sum | m, L_up, L_dn) = sum log f(d_sum + G_m) - N log Z(m, L_up, L_dn)
            auto truncated_ll_pe = [&](const std::vector<double>& ds, double G_m, double L_up, double L_dn) -> double {
                if (ds.empty()) return 0.0;
                double sum_lp = 0.0;
                for (double d_sum : ds) sum_lp += frag_log_pdf(d_sum + G_m);
                double lu = std::max(1.0, L_up);
                double ld = std::max(1.0, L_dn);
                double z_area = rps.ins.expected_pair_area(std::max(0.0, G_m), lu, ld);
                double z_bg = kBgMix * lu * ld * bg_density;
                double z_tot = std::max(1e-30, (1.0 - kBgMix) * z_area + z_bg);
                return sum_lp - static_cast<double>(ds.size()) * std::log(z_tot);
            };
            (void)dist_to_node_end;

            for (int rd = 0; rd < rounds; ++rd) {
                bool changed = false;
                const uint32_t n_cur = static_cast<uint32_t>(g.nodes.size());
                std::vector<uint8_t> touched(n_cur, 0u);
                for (uint32_t r = 0; r < n_cur; ++r) {
                    if (!g.nodes[r].active || g.nodes[r].is_circular || touched[r]) continue;
                    OrientNode Rn{r, 0};
                    if (g.in_deg(Rn) != 2 || g.out_deg(Rn) != 2) continue;
                    const bool has_self = g.has_edge(Rn, Rn);

                    if (has_self) {
                        auto ins_r = g.ins(Rn);
                        auto outs_r = g.outs(Rn);
                        OrientNode A{UINT32_MAX, 0}, B{UINT32_MAX, 0};
                        int non_self_in = 0, non_self_out = 0;
                        for (const auto& p : ins_r) {
                            if (p == Rn) continue;
                            A = p;
                            non_self_in++;
                        }
                        for (const auto& nx : outs_r) {
                            if (nx == Rn) continue;
                            B = nx;
                            non_self_out++;
                        }
                        if (non_self_in != 1 || non_self_out != 1) continue;
                        if (A.u == r || B.u == r || A.u == B.u) continue;
                        if (A.u >= n_cur || B.u >= n_cur || touched[A.u] || touched[B.u]) continue;
                        if (!g.nodes[A.u].active || !g.nodes[B.u].active) continue;
                        if (g.nodes[A.u].is_circular || g.nodes[B.u].is_circular) continue;

                        const int64_t step_R = static_cast<int64_t>(g.nodes[r].seq.size()) - static_cast<int64_t>(ol);
                        if (step_R < 1 || step_R >= max_tandem_step) continue;

                        // 伴生捷径边 A -> B 检测（如 s5 u=169 及 TEST 60）
                        const bool has_shortcut = g.has_edge(A, B);

                        // Flank baseline coverage (require compatible flanking copy-number)
                        double cA = g.nodes[A.u].cov;
                        double cB = g.nodes[B.u].cov;
                        if (cA > 0.0 && cB > 0.0 && !cov_compat(cA, cB)) continue;
                        double wA = static_cast<double>(std::max<size_t>(1u, g.nodes[A.u].seq.size()));
                        double wB = static_cast<double>(std::max<size_t>(1u, g.nodes[B.u].seq.size()));
                        double c_base = (cA > 0.0 && cB > 0.0)
                            ? ((cA * wA + cB * wB) / (wA + wB))
                            : comp_base_cov[r];
                        if (c_base <= 0.0) continue;

                        // Inspect 0-mm non-periodic unique reads spanning R (and A->B shortcut if present)
                        int m_obs_min = has_shortcut ? 0 : 1;
                        std::unordered_map<int, uint32_t> exact_span_cnt;
                        const OrientNode Rrc = Rn.rc();
                        const OrientNode Arc = A.rc();
                        const OrientNode Brc = B.rc();
                        for (uint32_t slot : rps.slots_for_node(r)) {
                            if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) continue;
                            const OrientNode* p = rps.path_data(slot);
                            const size_t plen = rps.path_size(slot);
                            int cur_run = 0;
                            int max_run = 0;
                            for (size_t j = 0; j < plen; ++j) {
                                if (p[j] == Rn || p[j] == Rrc) {
                                    cur_run++;
                                    if (cur_run > max_run) max_run = cur_run;
                                } else {
                                    cur_run = 0;
                                }
                            }
                            if (max_run > m_obs_min) m_obs_min = max_run;
                            if (plen >= 3u) {
                                for (size_t j = 0; j + 2u < plen; ++j) {
                                    bool fwd_match = (p[j] == A && p[j + 1u] == Rn);
                                    bool rev_match = (p[j] == Brc && p[j + 1u] == Rrc);
                                    if (!fwd_match && !rev_match) continue;
                                    OrientNode mid_n = fwd_match ? Rn : Rrc;
                                    OrientNode end_n = fwd_match ? B : Arc;
                                    size_t q = j + 1u;
                                    int k_run = 0;
                                    while (q < plen && p[q] == mid_n) {
                                        k_run++;
                                        q++;
                                    }
                                    if (q < plen && p[q] == end_n && k_run >= 1) {
                                        exact_span_cnt[k_run]++;
                                        if (k_run > m_obs_min) m_obs_min = k_run;
                                    }
                                }
                            }
                        }
                        if (has_shortcut) {
                            for (uint32_t slot : rps.slots_for_node(A.u)) {
                                if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) continue;
                                const OrientNode* p = rps.path_data(slot);
                                const size_t plen = rps.path_size(slot);
                                for (size_t j = 0; j + 1u < plen; ++j) {
                                    if ((p[j] == A && p[j + 1u] == B) || (p[j] == Brc && p[j + 1u] == Arc)) {
                                        exact_span_cnt[0]++;
                                        break;
                                    }
                                }
                            }
                        }

                        const double m_cov_ratio = (g.nodes[r].cov > 0.0) ? (g.nodes[r].cov / c_base) : 1.0;
                        int m_max = std::clamp(
                            static_cast<int>(std::ceil(std::max(2.0, m_cov_ratio * 2.0))),
                            4,
                            24
                        );
                        if (m_obs_min + 2 > m_max) m_max = std::min(32, m_obs_min + 2);
                        const int m_start = has_shortcut ? 0 : 1;

                        // 上下游单拷贝链回溯收集截尾无偏 FR d_sum 观测
                        std::unordered_map<uint64_t, TandemPortReach> up_port, dn_port;
                        std::unordered_set<uint32_t> up_scan_units;
                        double L_up = 0.0, L_dn = 0.0;
                        build_tandem_ports(A, B, r, UINT32_MAX, up_port, dn_port, up_scan_units, L_up, L_dn);

                        std::vector<double> d_sums;
                        std::unordered_set<uint32_t> seen_pairs;
                        const double max_d_hi = rps.ins.p99 + 3.5 * eff_sigma;
                        for (uint32_t su : up_scan_units) {
                            for (uint32_t slot : rps.slots_for_node(su)) {
                                uint32_t pid = slot >> 1;
                                if (!seen_pairs.insert(pid).second) continue;
                                size_t s1 = static_cast<size_t>(pid << 1);
                                size_t s2 = s1 + 1u;
                                if (!rps.is_unique(s1) || !rps.is_unique(s2)) continue;
                                if (rps.mappings[s1].mm > 0u || rps.mappings[s2].mm > 0u) continue;
                            if (rps.is_merged_periodic(s1) || rps.is_merged_periodic(s2)) continue;
                                if (rps.is_merged_periodic(s1) || rps.is_merged_periodic(s2)) continue;
                                double d1 = 0.0, d2 = 0.0;
                                bool ok_pair = false;
                                if (map_slot_to_port(s1, up_port, false, d1) && map_slot_to_port(s2, dn_port, true, d2)) {
                                    ok_pair = true;
                                } else if (map_slot_to_port(s2, up_port, false, d1) && map_slot_to_port(s1, dn_port, true, d2)) {
                                    ok_pair = true;
                                }
                                if (!ok_pair) continue;
                                double d_sum = d1 + d2;
                                if (d_sum < 0.0 || d_sum > max_d_hi) continue;
                                bool any_in_range = false;
                                for (int m = m_start; m <= m_max; ++m) {
                                    double frag = d_sum + static_cast<double>(m * step_R) - static_cast<double>(ol);
                                    if (rps.ins.in_range(frag)) {
                                        any_in_range = true;
                                        break;
                                    }
                                }
                                if (any_in_range) d_sums.push_back(d_sum);
                            }
                        }

                        // Gather exact single-direction 3-node read-threading counts
                        uint32_t sub3_self = 0u;
                        auto it_arr = sub3.find(Sub3Key{pkey(A), pkey(Rn), pkey(Rn)});
                        if (it_arr != sub3.end()) sub3_self += it_arr->second;
                        auto it_rrb = sub3.find(Sub3Key{pkey(Rn), pkey(Rn), pkey(B)});
                        if (it_rrb != sub3.end()) sub3_self += it_rrb->second;
                        uint32_t sub3_single = 0u;
                        auto it_arb = sub3.find(Sub3Key{pkey(A), pkey(Rn), pkey(B)});
                        if (it_arb != sub3.end()) sub3_single += it_arb->second;
                        uint32_t exact_zero = exact_span_cnt.count(0) ? exact_span_cnt[0] : 0u;
                        uint32_t exact_one = exact_span_cnt.count(1) ? exact_span_cnt[1] : 0u;
                        uint32_t exact_ge2 = 0u;
                        for (const auto& kv : exact_span_cnt) {
                            if (kv.first >= 2) exact_ge2 += kv.second;
                        }
                        uint32_t sup_m1 = std::max(sub3_single, exact_one);
                        uint32_t sup_m2p = std::max(sub3_self, exact_ge2);

                        // Determine exact_span dominance if direct spanning reads exist
                        int exact_best_m = -1;
                        uint32_t exact_best_cnt = 0u, exact_sec_cnt = 0u, exact_total = 0u;
                        for (const auto& kv : exact_span_cnt) {
                            exact_total += kv.second;
                            if (kv.second > exact_best_cnt) {
                                exact_sec_cnt = exact_best_cnt;
                                exact_best_cnt = kv.second;
                                exact_best_m = kv.first;
                            } else if (kv.second > exact_sec_cnt) {
                                exact_sec_cnt = kv.second;
                            }
                        }
                        const bool exact_span_ok = (exact_best_m >= m_start && exact_best_cnt >= 3u && exact_best_cnt >= 3u * exact_sec_cnt);
                        const size_t min_span_pairs = std::max<size_t>(
                            4u,
                            static_cast<size_t>(std::ceil(0.05 * c_base))
                        );
                        if (!exact_span_ok && d_sums.size() < min_span_pairs) continue;

                        // Evaluate joint log-likelihood across candidate copy numbers m in [m_start, m_max]
                        const double eff_read_factor = std::max(
                            0.5,
                            (static_cast<double>(step_R) + std::max(0.0, avg_read_len - static_cast<double>(g.k))) / avg_read_len
                        );
                        const double k_obs_R = std::max(0.0, g.nodes[r].cov * eff_read_factor);
                        constexpr double kSub3Err = 0.01;
                        const double log_hit = std::log(1.0 - kSub3Err);
                        const double log_err = std::log(kSub3Err);

                        std::vector<double> ll_total(static_cast<size_t>(m_max + 1), -1e30);
                        std::vector<double> ll_pe_vec(static_cast<size_t>(m_max + 1), 0.0);
                        std::vector<uint8_t> has_in_range(static_cast<size_t>(m_max + 1), 0u);
                        int best_m = m_start;
                        int sec_m = m_start;
                        double best_ll = -1e30;
                        double sec_ll = -1e30;
                        for (int m = m_start; m <= m_max; ++m) {
                            double G_m = static_cast<double>(m * step_R) - static_cast<double>(ol);
                            uint8_t any_ok = 0u;
                            for (double d_sum : d_sums) {
                                if (rps.ins.in_range(d_sum + G_m)) { any_ok = 1u; break; }
                            }
                            double ll_pe = truncated_ll_pe(d_sums, G_m, L_up, L_dn);
                            double lambda_m = std::max(
                                1e-3,
                                ((m == 0) ? 0.01 : static_cast<double>(m)) * c_base * eff_read_factor
                            );
                            double ll_cov = k_obs_R * std::log(lambda_m) - lambda_m;
                            double ll_s3 = 0.0;
                            if (m == 0) {
                                ll_s3 = static_cast<double>(exact_zero) * log_hit +
                                        static_cast<double>(sup_m1 + sup_m2p) * log_err;
                            } else if (m == 1) {
                                ll_s3 = static_cast<double>(sup_m1) * log_hit +
                                        static_cast<double>(sup_m2p + exact_zero) * log_err;
                            } else {
                                ll_s3 = static_cast<double>(sup_m2p) * log_hit +
                                        static_cast<double>(sup_m1 + exact_zero) * log_err;
                            }
                            double ll = ll_pe + ll_cov + ll_s3;
                            ll_pe_vec[static_cast<size_t>(m)] = ll_pe;
                            ll_total[static_cast<size_t>(m)] = ll;
                            has_in_range[static_cast<size_t>(m)] = any_ok;
                            if (ll > best_ll) {
                                sec_ll = best_ll;
                                sec_m = best_m;
                                best_ll = ll;
                                best_m = m;
                            } else if (ll > sec_ll) {
                                sec_ll = ll;
                                sec_m = m;
                            }
                        }

                        int chosen_m = -1;
                        if (exact_span_ok) {
                            if (exact_best_m >= m_obs_min) chosen_m = exact_best_m;
                        } else {
                            double delta_ll = best_ll - sec_ll;
                            if (delta_ll < 4.0) continue;
                            if (best_m < m_obs_min) continue;
                            if (!has_in_range[static_cast<size_t>(best_m)]) continue;
                            if (ll_pe_vec[static_cast<size_t>(best_m)] < ll_pe_vec[static_cast<size_t>(sec_m)] - 1.0) continue;
                            if (best_m == 1 && g.nodes[r].cov >= 1.65 * c_base) continue;
                            if (best_m == 0 && (!has_shortcut || g.nodes[r].cov >= 0.35 * c_base)) continue;
                            chosen_m = best_m;
                        }
                        if (chosen_m < m_start || chosen_m > m_max) continue;

                        int sup = static_cast<int>(d_sums.size() + exact_total);
                        repeat_support_pairs[r] = std::max(repeat_support_pairs[r], sup);
                        if (chosen_m == 0 && has_shortcut) {
                            // 最优为 m == 0 且显著胜出：删除 A->R/R->R/R->B 并保留直连 A->B
                            g.remove_edge(Rn, Rn);
                            g.remove_edge(A, Rn);
                            g.remove_edge(Rn, B);
                            g.deactivate_node(r);
                            touched[r] = 1u;
                            touched[A.u] = 1u;
                            touched[B.u] = 1u;
                            changed = true;
                            continue;
                        }

                        // Materialize chosen_m >= 1 sequential copies before deactivating r
                        std::vector<uint32_t> chain_ids;
                        chain_ids.reserve(static_cast<size_t>(chosen_m));
                        for (int ci = 0; ci < chosen_m; ++ci) {
                            chain_ids.push_back(append_copy_unitig(Rn, c_base));
                        }
                        g.remove_edge(Rn, Rn);
                        g.remove_edge(A, Rn);
                        g.remove_edge(Rn, B);
                        if (has_shortcut) g.remove_edge(A, B); // 展开出 chosen_m >= 1 后删除伴生假捷径边
                        g.deactivate_node(r);
                        touched[r] = 1u;
                        touched[A.u] = 1u;
                        touched[B.u] = 1u;
                        g.add_edge(A, OrientNode{chain_ids.front(), 0});
                        for (size_t ci = 0; ci + 1u < chain_ids.size(); ++ci) {
                            g.add_edge(OrientNode{chain_ids[ci], 0}, OrientNode{chain_ids[ci + 1u], 0});
                        }
                        g.add_edge(OrientNode{chain_ids.back(), 0}, B);
                        changed = true;
                        continue;
                    }

                    // 2-node tandem loop: A -> (R -> L)^m -> R -> B (Rn has no self-loop, Ln is a pure 1-in/1-out loop body)
                    auto outs_r = g.outs(Rn);
                    OrientNode Ln{UINT32_MAX, 0};
                    int loop_cand_cnt = 0;
                    for (const auto& nx : outs_r) {
                        if (nx.u == r || nx.u >= n_cur) continue;
                        if (!g.nodes[nx.u].active || g.nodes[nx.u].is_circular || touched[nx.u]) continue;
                        if (g.has_edge(nx, Rn) && g.in_deg(nx) == 1 && g.out_deg(nx) == 1) {
                            Ln = nx;
                            loop_cand_cnt++;
                        }
                    }
                    if (loop_cand_cnt != 1 || Ln.u == UINT32_MAX) continue;

                    auto ins_r = g.ins(Rn);
                    OrientNode A{UINT32_MAX, 0}, B{UINT32_MAX, 0};
                    int non_l_in = 0, non_l_out = 0;
                    for (const auto& p : ins_r) {
                        if (p == Ln) continue;
                        A = p;
                        non_l_in++;
                    }
                    for (const auto& nx : outs_r) {
                        if (nx == Ln) continue;
                        B = nx;
                        non_l_out++;
                    }
                    if (non_l_in != 1 || non_l_out != 1) continue;
                    if (A.u == r || A.u == Ln.u || B.u == r || B.u == Ln.u || A.u == B.u) continue;
                    if (A.u >= n_cur || B.u >= n_cur || touched[A.u] || touched[B.u]) continue;
                    if (!g.nodes[A.u].active || !g.nodes[B.u].active) continue;
                    if (g.nodes[A.u].is_circular || g.nodes[B.u].is_circular) continue;

                    const int64_t step_R = static_cast<int64_t>(g.nodes[r].seq.size()) - static_cast<int64_t>(ol);
                    const int64_t step_L = static_cast<int64_t>(g.nodes[Ln.u].seq.size()) - static_cast<int64_t>(ol);
                    const int64_t step_cycle = step_R + step_L;
                    if (step_R < 1 || step_L < 1 || step_cycle >= max_tandem_step) continue;

                    double cA = g.nodes[A.u].cov;
                    double cB = g.nodes[B.u].cov;
                    if (cA > 0.0 && cB > 0.0 && !cov_compat(cA, cB)) continue;
                    double wA = static_cast<double>(std::max<size_t>(1u, g.nodes[A.u].seq.size()));
                    double wB = static_cast<double>(std::max<size_t>(1u, g.nodes[B.u].seq.size()));
                    double c_base = (cA > 0.0 && cB > 0.0)
                        ? ((cA * wA + cB * wB) / (wA + wB))
                        : comp_base_cov[r];
                    if (c_base <= 0.0) continue;

                    // Scan 0-mm non-periodic unique reads through R and L for exact A -> (R -> L)^k -> R -> B counts & cycle lower bound
                    int m_obs_min = 1;
                    std::unordered_map<int, uint32_t> exact_span_cnt;
                    std::unordered_set<uint32_t> seen_r_slots;
                    const OrientNode Rrc = Rn.rc();
                    const OrientNode Lrc = Ln.rc();
                    const OrientNode Arc = A.rc();
                    const OrientNode Brc = B.rc();
                    auto scan_slot_2node = [&](uint32_t slot) {
                        if (!seen_r_slots.insert(slot).second) return;
                        if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) return;
                        const OrientNode* p = rps.path_data(slot);
                        const size_t plen = rps.path_size(slot);
                        int l_runs = 0;
                        for (size_t j = 0; j < plen; ++j) {
                            if (p[j] == Ln || p[j] == Lrc) l_runs++;
                        }
                        if (l_runs > m_obs_min) m_obs_min = l_runs;
                        if (plen >= 5u) {
                            for (size_t j = 0; j + 4u < plen; ++j) {
                                bool fwd_m = (p[j] == A && p[j + 1u] == Rn);
                                bool rev_m = (p[j] == Brc && p[j + 1u] == Rrc);
                                if (!fwd_m && !rev_m) continue;
                                OrientNode mid_r = fwd_m ? Rn : Rrc;
                                OrientNode mid_l = fwd_m ? Ln : Lrc;
                                OrientNode end_n = fwd_m ? B : Arc;
                                size_t q = j + 2u;
                                int k_cyc = 0;
                                while (q + 1u < plen && p[q] == mid_l && p[q + 1u] == mid_r) {
                                    k_cyc++;
                                    q += 2u;
                                }
                                if (k_cyc >= 1 && q < plen && p[q] == end_n) {
                                    exact_span_cnt[k_cyc]++;
                                    if (k_cyc > m_obs_min) m_obs_min = k_cyc;
                                }
                            }
                        }
                    };
                    for (uint32_t slot : rps.slots_for_node(r)) scan_slot_2node(slot);
                    for (uint32_t slot : rps.slots_for_node(Ln.u)) scan_slot_2node(slot);

                    const double m_cov_L = (g.nodes[Ln.u].cov > 0.0) ? (g.nodes[Ln.u].cov / c_base) : 1.0;
                    const double m_cov_R = (g.nodes[r].cov > 0.0) ? std::max(1.0, g.nodes[r].cov / c_base - 1.0) : 1.0;
                    int m_max = std::clamp(
                        static_cast<int>(std::ceil(std::max({2.0, m_cov_L * 2.0, m_cov_R * 2.0}))),
                        4,
                        24
                    );
                    if (m_obs_min + 2 > m_max) m_max = std::min(32, m_obs_min + 2);

                    // 上下游单拷贝链回溯收集截尾无偏 FR d_sum 观测
                    std::unordered_map<uint64_t, TandemPortReach> up_port, dn_port;
                    std::unordered_set<uint32_t> up_scan_units;
                    double L_up = 0.0, L_dn = 0.0;
                    build_tandem_ports(A, B, r, Ln.u, up_port, dn_port, up_scan_units, L_up, L_dn);

                    std::vector<double> d_sums;
                    std::unordered_set<uint32_t> seen_pairs;
                    const double max_d_hi = rps.ins.p99 + 3.5 * eff_sigma;
                    for (uint32_t su : up_scan_units) {
                        for (uint32_t slot : rps.slots_for_node(su)) {
                            uint32_t pid = slot >> 1;
                            if (!seen_pairs.insert(pid).second) continue;
                            size_t s1 = static_cast<size_t>(pid << 1);
                            size_t s2 = s1 + 1u;
                            if (!rps.is_unique(s1) || !rps.is_unique(s2)) continue;
                            if (rps.mappings[s1].mm > 0u || rps.mappings[s2].mm > 0u) continue;
                            if (rps.is_merged_periodic(s1) || rps.is_merged_periodic(s2)) continue;
                            double d1 = 0.0, d2 = 0.0;
                            bool ok_pair = false;
                            if (map_slot_to_port(s1, up_port, false, d1) && map_slot_to_port(s2, dn_port, true, d2)) {
                                ok_pair = true;
                            } else if (map_slot_to_port(s2, up_port, false, d1) && map_slot_to_port(s1, dn_port, true, d2)) {
                                ok_pair = true;
                            }
                            if (!ok_pair) continue;
                            double d_sum = d1 + d2;
                            if (d_sum < 0.0 || d_sum > max_d_hi) continue;
                            bool any_in_range = false;
                            for (int m = 1; m <= m_max; ++m) {
                                double frag = d_sum + static_cast<double>((m + 1) * step_R + m * step_L) - static_cast<double>(ol);
                                if (rps.ins.in_range(frag)) {
                                    any_in_range = true;
                                    break;
                                }
                            }
                            if (any_in_range) d_sums.push_back(d_sum);
                        }
                    }

                    int exact_best_m = 0;
                    uint32_t exact_best_cnt = 0u, exact_sec_cnt = 0u, exact_total = 0u;
                    for (const auto& kv : exact_span_cnt) {
                        exact_total += kv.second;
                        if (kv.second > exact_best_cnt) {
                            exact_sec_cnt = exact_best_cnt;
                            exact_best_cnt = kv.second;
                            exact_best_m = kv.first;
                        } else if (kv.second > exact_sec_cnt) {
                            exact_sec_cnt = kv.second;
                        }
                    }
                    const bool exact_span_ok = (exact_best_cnt >= 3u && exact_best_cnt >= 3u * exact_sec_cnt);
                    const size_t min_span_pairs = std::max<size_t>(
                        4u,
                        static_cast<size_t>(std::ceil(0.05 * c_base))
                    );
                    if (!exact_span_ok && d_sums.size() < min_span_pairs) continue;

                    // Dual-node Lander-Waterman Poisson coverage likelihood (R has m+1 copies, L has m copies)
                    const double eff_R = std::max(
                        0.5,
                        (static_cast<double>(step_R) + std::max(0.0, avg_read_len - static_cast<double>(g.k))) / avg_read_len
                    );
                    const double eff_L = std::max(
                        0.5,
                        (static_cast<double>(step_L) + std::max(0.0, avg_read_len - static_cast<double>(g.k))) / avg_read_len
                    );
                    const double k_obs_R = std::max(0.0, g.nodes[r].cov * eff_R);
                    const double k_obs_L = std::max(0.0, g.nodes[Ln.u].cov * eff_L);

                    std::vector<double> ll_total(static_cast<size_t>(m_max + 1), -1e30);
                    std::vector<double> ll_pe_vec(static_cast<size_t>(m_max + 1), 0.0);
                    std::vector<uint8_t> has_in_range(static_cast<size_t>(m_max + 1), 0u);
                    int best_m = 1;
                    int sec_m = 1;
                    double best_ll = -1e30;
                    double sec_ll = -1e30;
                    for (int m = 1; m <= m_max; ++m) {
                        double G_m = static_cast<double>((m + 1) * step_R + m * step_L) - static_cast<double>(ol);
                        uint8_t any_ok = 0u;
                        for (double d_sum : d_sums) {
                            if (rps.ins.in_range(d_sum + G_m)) { any_ok = 1u; break; }
                        }
                        double ll_pe = truncated_ll_pe(d_sums, G_m, L_up, L_dn);
                        double lam_R = std::max(1e-3, static_cast<double>(m + 1) * c_base * eff_R);
                        double lam_L = std::max(1e-3, static_cast<double>(m) * c_base * eff_L);
                        double ll_cov = (k_obs_R * std::log(lam_R) - lam_R) + (k_obs_L * std::log(lam_L) - lam_L);
                        double ll = ll_pe + ll_cov;
                        ll_pe_vec[static_cast<size_t>(m)] = ll_pe;
                        ll_total[static_cast<size_t>(m)] = ll;
                        has_in_range[static_cast<size_t>(m)] = any_ok;
                        if (ll > best_ll) {
                            sec_ll = best_ll;
                            sec_m = best_m;
                            best_ll = ll;
                            best_m = m;
                        } else if (ll > sec_ll) {
                            sec_ll = ll;
                            sec_m = m;
                        }
                    }

                    int chosen_m = 0;
                    if (exact_span_ok) {
                        if (exact_best_m >= m_obs_min) chosen_m = exact_best_m;
                    } else {
                        double delta_ll = best_ll - sec_ll;
                        if (delta_ll < 4.0) continue;
                        if (best_m < m_obs_min) continue;
                        if (!has_in_range[static_cast<size_t>(best_m)]) continue;
                        if (ll_pe_vec[static_cast<size_t>(best_m)] < ll_pe_vec[static_cast<size_t>(sec_m)] - 1.0) continue;
                        // Prevent collapsing an obviously multi-copy loop body L (m >= 2) down to m == 1
                        if (best_m == 1 && g.nodes[Ln.u].cov >= 1.65 * c_base) continue;
                        chosen_m = best_m;
                    }
                    if (chosen_m < 1 || chosen_m > m_max) continue;

                    // Safe materialization: clone m+1 copies of R and m copies of L BEFORE deactivating r and Ln.u
                    int sup = static_cast<int>(d_sums.size() + exact_total);
                    repeat_support_pairs[r] = std::max(repeat_support_pairs[r], sup);
                    std::vector<uint32_t> r_clones;
                    std::vector<uint32_t> l_clones;
                    r_clones.reserve(static_cast<size_t>(chosen_m + 1));
                    l_clones.reserve(static_cast<size_t>(chosen_m));
                    for (int ci = 0; ci <= chosen_m; ++ci) {
                        r_clones.push_back(append_copy_unitig(Rn, c_base));
                    }
                    for (int ci = 0; ci < chosen_m; ++ci) {
                        l_clones.push_back(append_copy_unitig(Ln, c_base));
                    }
                    g.remove_edge(A, Rn);
                    g.remove_edge(Rn, Ln);
                    g.remove_edge(Ln, Rn);
                    g.remove_edge(Rn, B);
                    g.deactivate_node(r);
                    g.deactivate_node(Ln.u);
                    touched[r] = 1u;
                    touched[Ln.u] = 1u;
                    touched[A.u] = 1u;
                    touched[B.u] = 1u;
                    g.add_edge(A, OrientNode{r_clones[0], 0});
                    for (int ci = 0; ci < chosen_m; ++ci) {
                        g.add_edge(OrientNode{r_clones[static_cast<size_t>(ci)], 0},
                                   OrientNode{l_clones[static_cast<size_t>(ci)], 0});
                        g.add_edge(OrientNode{l_clones[static_cast<size_t>(ci)], 0},
                                   OrientNode{r_clones[static_cast<size_t>(ci + 1)], 0});
                    }
                    g.add_edge(OrientNode{r_clones[static_cast<size_t>(chosen_m)], 0}, B);
                    changed = true;
                }
                if (!changed) break;
                recompute_copy_and_multi();
            }
        };

        // Bounded composite repeat subgraph joint ML resolver ({I_1..I_d} -> DAG(C) -> {O_1..O_d})
        auto resolve_composite_repeat_subgraphs = [&](int max_rounds) {
            if (!rps.has_r2) return;

            // Estimate empirical read length and normalized insert PDF for exact path-length likelihood
            double rl_sum = 0.0;
            size_t rl_cnt = 0u;
            const size_t rl_step = std::max<size_t>(1u, rps.mappings.size() / 4000u);
            for (size_t s = 0; s < rps.mappings.size() && rl_cnt < 2000u; s += rl_step) {
                if (!rps.is_unique(s)) continue;
                const auto& m = rps.mappings[s];
                if (m.path_len != 1u) continue;
                uint32_t u = rps.path_data(s)[0].u;
                if (u >= g.nodes.size() || !g.nodes[u].active) continue;
                size_t Lu = g.nodes[u].seq.size();
                if (Lu > static_cast<size_t>(m.start_off) + static_cast<size_t>(m.end_off)) {
                    double rlen = static_cast<double>(Lu - static_cast<size_t>(m.start_off) - static_cast<size_t>(m.end_off));
                    if (rlen >= 50.0 && rlen <= 1000.0) { rl_sum += rlen; rl_cnt++; }
                }
            }
            const double avg_read_len = (rl_cnt >= 20u) ? std::clamp(rl_sum / static_cast<double>(rl_cnt), 50.0, 500.0) : 150.0;

            double ins_norm = 0.0;
            if (rps.ins.estimated) {
                for (int b = 0; b < InsertDist::NUM_BINS; ++b) {
                    ins_norm += static_cast<double>(rps.ins.prob[static_cast<size_t>(b)]);
                }
                ins_norm *= static_cast<double>(rps.ins.bin_w);
            }
            const double eff_sigma = std::max(25.0, rps.ins.sigma);
            constexpr double kInvSqrt2Pi = 0.39894228040143267794;
            const double bg_density = 1.0 / std::max(1000.0, rps.ins.max_span());
            constexpr double kBgMix = 1e-3;
            auto frag_log_pdf = [&](double frag) -> double {
                double p = 0.0;
                if (frag >= 0.0) {
                    if (rps.ins.estimated && ins_norm > 0.0 && frag < rps.ins.max_span()) {
                        int b = std::clamp(static_cast<int>(frag / static_cast<double>(rps.ins.bin_w)), 0, InsertDist::NUM_BINS - 1);
                        double pe = static_cast<double>(rps.ins.prob[static_cast<size_t>(b)]);
                        if (pe > 0.0) {
                            p = pe / ins_norm;
                        } else {
                            double z = (frag - rps.ins.mu) / eff_sigma;
                            p = (kInvSqrt2Pi / eff_sigma) * std::exp(-0.5 * z * z);
                        }
                    } else {
                        double z = (frag - rps.ins.mu) / eff_sigma;
                        p = (kInvSqrt2Pi / eff_sigma) * std::exp(-0.5 * z * z);
                    }
                }
                return std::log((1.0 - kBgMix) * p + kBgMix * bg_density);
            };

            auto append_path_unitig = [&](const std::vector<OrientNode>& chain, double cov_alloc) -> uint32_t {
                std::string seq = g.orient_seq(chain[0]);
                for (size_t i = 1u; i < chain.size(); ++i) {
                    if (g.nodes[chain[i].u].seq.size() >= ol) {
                        g.append_orient_seq(seq, chain[i], ol);
                    }
                }
                uint32_t nid = static_cast<uint32_t>(g.nodes.size());
                Unitig nu;
                nu.id = nid;
                nu.seq = std::move(seq);
                nu.cov = cov_alloc;
                nu.is_circular = false;
                nu.active = true;
                g.nodes.push_back(std::move(nu));
                g.out_adj.emplace_back();
                g.out_adj.emplace_back();
                is_multi_copy.push_back(0u);
                comp_base_cov.push_back(comp_base_cov[chain[0].u]);
                copy_est.push_back(1.0);
                int_copy.push_back(1);
                return nid;
            };

            const size_t long_sc_len = static_cast<size_t>(std::max(1000.0, 2.0 * rps.ins.p99));
            const double comp_back_win = rps.ins.p99 + 3.0 * eff_sigma;

            for (int rd = 0; rd < max_rounds; ++rd) {
                bool changed = false;
                const uint32_t n_cur = static_cast<uint32_t>(g.nodes.size());
                std::vector<uint8_t> touched(n_cur, 0u);
                std::vector<uint8_t> visited_seed(n_cur, 0u);

                for (uint32_t seed_u = 0; seed_u < n_cur; ++seed_u) {
                    if (!g.nodes[seed_u].active || g.nodes[seed_u].is_circular || touched[seed_u]) continue;
                    if (!is_repeat_node(seed_u) || visited_seed[seed_u]) continue;
                    // 超长不可解节点直接作为外部只读边界，不作为局部子图种子
                    if (g.nodes[seed_u].seq.size() > static_cast<size_t>(rps.ins.p99) ||
                        g.nodes[seed_u].seq.size() >= long_sc_len) {
                        visited_seed[seed_u] = 1u;
                        continue;
                    }

                    // 1) 边界冻结局部发现：仅纳入短无环内部节点（2 <= |C_local| <= 8），
                    // 将超长/反链自折叠/已触碰/环节点冻结为外部只读边界端口
                    std::vector<OrientNode> C;
                    std::unordered_map<uint64_t, size_t> c_idx_map;
                    std::unordered_set<uint32_t> c_units;
                    std::queue<OrientNode> cq;

                    auto is_frozen_boundary = [&](OrientNode v) noexcept -> bool {
                        if (v.u >= n_cur || !g.nodes[v.u].active || g.nodes[v.u].is_circular || touched[v.u]) return true;
                        if (g.nodes[v.u].seq.size() > static_cast<size_t>(rps.ins.p99) ||
                            g.nodes[v.u].seq.size() >= long_sc_len) return true;
                        return false;
                    };

                    auto try_add_c = [&](OrientNode v) -> bool {
                        uint64_t vk = pkey(v);
                        if (c_idx_map.count(vk)) return true;
                        // 反链自折叠节点或冻结边界节点不再吞入 C，保留为外部只读边界
                        if (c_units.count(v.u) || is_frozen_boundary(v) || C.size() >= 8u) return false;
                        c_idx_map[vk] = C.size();
                        c_units.insert(v.u);
                        C.push_back(v);
                        cq.push(v);
                        return true;
                    };

                    auto is_short_sandwiched_relay = [&](OrientNode v) -> bool {
                        if (is_frozen_boundary(v) || is_repeat_node(v.u)) return false;
                        auto vin = g.ins(v);
                        auto vout = g.outs(v);
                        if (vin.empty() || vout.empty()) return false;
                        bool all_in_rep = true, all_out_rep = true;
                        for (const auto& p : vin) if (!is_repeat_node(p.u)) { all_in_rep = false; break; }
                        for (const auto& nx : vout) if (!is_repeat_node(nx.u)) { all_out_rep = false; break; }
                        return all_in_rep && all_out_rep;
                    };

                    try_add_c(OrientNode{seed_u, 0});
                    while (!cq.empty()) {
                        OrientNode cur = cq.front();
                        cq.pop();
                        if (C.size() >= 8u) break;
                        for (const auto& nx : g.outs(cur)) {
                            if (c_idx_map.count(pkey(nx))) continue;
                            if (nx.u < n_cur && !is_frozen_boundary(nx) &&
                                (is_repeat_node(nx.u) || is_short_sandwiched_relay(nx))) {
                                try_add_c(nx);
                            }
                        }
                        for (const auto& pr : g.ins(cur)) {
                            if (c_idx_map.count(pkey(pr))) continue;
                            if (pr.u < n_cur && !is_frozen_boundary(pr) &&
                                (is_repeat_node(pr.u) || is_short_sandwiched_relay(pr))) {
                                try_add_c(pr);
                            }
                        }
                    }

                    for (const auto& v : C) {
                        if (is_repeat_node(v.u)) visited_seed[v.u] = 1u;
                    }
                    if (C.size() < 2u || C.size() > 8u) continue;

                    // 2) Canonical orientation guard (avoid processing the same bidirected cluster twice)
                    uint64_t min_fwd = UINT64_MAX, min_rev = UINT64_MAX;
                    for (const auto& v : C) {
                        min_fwd = std::min(min_fwd, pkey(v));
                        min_rev = std::min(min_rev, pkey(v.rc()));
                    }
                    if (min_fwd > min_rev) {
                        for (auto& v : C) v = v.rc();
                        c_idx_map.clear();
                        for (size_t i = 0; i < C.size(); ++i) c_idx_map[pkey(C[i])] = i;
                    }

                    // 3) Strict DAG check via Kahn topological sort on G[C]
                    const size_t nc_sz = C.size();
                    std::vector<int> kahn_indeg(nc_sz, 0);
                    std::vector<std::vector<size_t>> c_adj(nc_sz);
                    bool bad_c_node = false;
                    for (size_t i = 0; i < nc_sz; ++i) {
                        if (g.in_deg(C[i]) == 0 || g.out_deg(C[i]) == 0) { bad_c_node = true; break; }
                        for (const auto& nx : g.outs(C[i])) {
                            auto it = c_idx_map.find(pkey(nx));
                            if (it != c_idx_map.end()) {
                                c_adj[i].push_back(it->second);
                                kahn_indeg[it->second]++;
                            }
                        }
                    }
                    if (bad_c_node) continue;

                    std::queue<size_t> tq;
                    for (size_t i = 0; i < nc_sz; ++i) {
                        if (kahn_indeg[i] == 0) tq.push(i);
                    }
                    std::vector<size_t> topo;
                    topo.reserve(nc_sz);
                    while (!tq.empty()) {
                        size_t u = tq.front();
                        tq.pop();
                        topo.push_back(u);
                        for (size_t v : c_adj[u]) {
                            if (--kahn_indeg[v] == 0) tq.push(v);
                        }
                    }
                    if (topo.size() != nc_sz) continue; // Internal cycle present -> skip!

                    // 4) Collect external input/output ports I and O and enforce purity + closure + zero inverted clamp
                    std::vector<OrientNode> I_ports, O_ports;
                    std::unordered_map<uint64_t, size_t> i_idx_map, o_idx_map;
                    std::unordered_set<uint32_t> i_units, o_units;
                    for (const auto& v : C) {
                        for (const auto& pr : g.ins(v)) {
                            uint64_t pk = pkey(pr);
                            if (c_idx_map.count(pk)) continue;
                            if (!i_idx_map.count(pk)) {
                                i_idx_map[pk] = I_ports.size();
                                I_ports.push_back(pr);
                                i_units.insert(pr.u);
                            }
                        }
                        for (const auto& nx : g.outs(v)) {
                            uint64_t nk = pkey(nx);
                            if (c_idx_map.count(nk)) continue;
                            if (!o_idx_map.count(nk)) {
                                o_idx_map[nk] = O_ports.size();
                                O_ports.push_back(nx);
                                o_units.insert(nx.u);
                            }
                        }
                    }
                    if (I_ports.size() < 2u || I_ports.size() > 6u || I_ports.size() != O_ports.size()) continue;
                    const size_t d = I_ports.size();

                    bool ports_ok = true;
                    // Distinct oriented ports & distinct unitig IDs within I and O;
                    // allow inverted-repeat spacer U where U.rc in I and U in O (forbid identical oriented port pi == po).
                    if (i_units.size() != d || o_units.size() != d) ports_ok = false;
                    for (const auto& pi_n : I_ports) {
                        if (c_units.count(pi_n.u)) { ports_ok = false; break; }
                        if (o_idx_map.count(pkey(pi_n))) { ports_ok = false; break; }
                    }
                    for (uint32_t u : o_units) {
                        if (c_units.count(u)) { ports_ok = false; break; }
                    }
                    // Every port must be active, non-circular, untouched, closed into C,
                    // and either single-copy OR a frozen ultra-long read-only boundary (> p99)
                    auto is_frozen_long_port = [&](uint32_t u) noexcept -> bool {
                        return g.nodes[u].seq.size() > static_cast<size_t>(rps.ins.p99) ||
                               g.nodes[u].seq.size() >= long_sc_len;
                    };
                    for (size_t i = 0; i < d && ports_ok; ++i) {
                        OrientNode pi_n = I_ports[i];
                        OrientNode po_n = O_ports[i];
                        if (pi_n.u >= n_cur || po_n.u >= n_cur || touched[pi_n.u] || touched[po_n.u]) { ports_ok = false; break; }
                        if (!g.nodes[pi_n.u].active || g.nodes[pi_n.u].is_circular) { ports_ok = false; break; }
                        if (!g.nodes[po_n.u].active || g.nodes[po_n.u].is_circular) { ports_ok = false; break; }
                        if (is_repeat_node(pi_n.u) && !is_frozen_long_port(pi_n.u)) { ports_ok = false; break; }
                        if (is_repeat_node(po_n.u) && !is_frozen_long_port(po_n.u)) { ports_ok = false; break; }
                        for (const auto& nx : g.outs(pi_n)) {
                            if (!c_idx_map.count(pkey(nx))) { ports_ok = false; break; }
                        }
                        for (const auto& pr : g.ins(po_n)) {
                            if (!c_idx_map.count(pkey(pr))) { ports_ok = false; break; }
                        }
                    }
                    if (!ports_ok) continue;

                    // 5) Bounded longest path net length (Kahn DP) < rps.ins.p99
                    std::vector<double> dp_len(nc_sz, 0.0);
                    double max_net_bp = 0.0;
                    for (size_t ti = 0; ti < nc_sz; ++ti) {
                        size_t u = topo[ti];
                        double step_u = static_cast<double>(g.nodes[C[u].u].seq.size() > ol ? (g.nodes[C[u].u].seq.size() - ol) : 1u);
                        double best_here = dp_len[u] + step_u;
                        if (best_here > max_net_bp) max_net_bp = best_here;
                        for (size_t v : c_adj[u]) {
                            if (best_here > dp_len[v]) dp_len[v] = best_here;
                        }
                    }
                    if (max_net_bp >= rps.ins.p99) continue;

                    // 6) Enumerate all simple directed internal paths P_{i,o} in G[C] (cap <= 32 per pair)
                    struct InnerPath {
                        std::vector<size_t> c_nodes;
                        double net_bp = 0.0;
                    };
                    std::vector<std::vector<std::vector<InnerPath>>> paths(
                        d, std::vector<std::vector<InnerPath>>(d)
                    );
                    bool path_overflow = false;
                    for (size_t ii = 0; ii < d && !path_overflow; ++ii) {
                        std::vector<size_t> cur_path;
                        std::function<void(size_t, double)> dfs = [&](size_t u_ci, double acc_net) {
                            if (path_overflow) return;
                            cur_path.push_back(u_ci);
                            double step_u = static_cast<double>(g.nodes[C[u_ci].u].seq.size() > ol ? (g.nodes[C[u_ci].u].seq.size() - ol) : 1u);
                            double new_net = acc_net + step_u;
                            for (const auto& nx : g.outs(C[u_ci])) {
                                uint64_t nk = pkey(nx);
                                auto it_o = o_idx_map.find(nk);
                                if (it_o != o_idx_map.end()) {
                                    auto& plist = paths[ii][it_o->second];
                                    if (plist.size() >= 32u) { path_overflow = true; cur_path.pop_back(); return; }
                                    plist.push_back(InnerPath{cur_path, new_net});
                                } else {
                                    auto it_c = c_idx_map.find(nk);
                                    if (it_c != c_idx_map.end()) {
                                        dfs(it_c->second, new_net);
                                    }
                                }
                            }
                            cur_path.pop_back();
                        };
                        for (const auto& nx : g.outs(I_ports[ii])) {
                            auto it_c = c_idx_map.find(pkey(nx));
                            if (it_c != c_idx_map.end()) dfs(it_c->second, 0.0);
                        }
                    }
                    if (path_overflow) continue;

                    // Build upstream unbranched single-copy chains from I_ports and downstream chains from O_ports
                    struct PortReach {
                        size_t port_idx = 0;
                        double dist_bp = 0.0; // distance from end of this node to end of I_port (or start of O_port to start of this node)
                    };
                    std::unordered_map<uint64_t, PortReach> up_port;
                    std::unordered_map<uint64_t, PortReach> dn_port;
                    std::unordered_set<uint32_t> up_scan_units;

                    for (size_t ii = 0; ii < d; ++ii) {
                        OrientNode cur = I_ports[ii];
                        double dist = 0.0;
                        std::unordered_set<uint32_t> seen_u;
                        for (int hop = 0; hop < 24; ++hop) {
                            if (cur.u >= n_cur || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) break;
                            if (!seen_u.insert(cur.u).second) break;
                            // 冻结的超长边界节点仅作为自身端点接收读段，不再向其上游回溯
                            const bool cur_rep = is_repeat_node(cur.u);
                            if (cur_rep && hop > 0) break;
                            uint64_t ck = pkey(cur);
                            if (up_port.count(ck)) break;
                            up_port[ck] = PortReach{ii, dist};
                            up_scan_units.insert(cur.u);
                            if (cur_rep || g.in_deg(cur) != 1) break;
                            OrientNode pr = g.ins(cur)[0];
                            if (g.out_deg(pr) != 1 || pr.u >= n_cur || is_repeat_node(pr.u) ||
                                c_units.count(pr.u) || o_units.count(pr.u)) break;
                            double step = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                            if (dist + step > comp_back_win) break;
                            dist += step;
                            cur = pr;
                        }
                    }
                    for (size_t oi = 0; oi < d; ++oi) {
                        OrientNode cur = O_ports[oi];
                        double dist = 0.0;
                        std::unordered_set<uint32_t> seen_u;
                        for (int hop = 0; hop < 24; ++hop) {
                            if (cur.u >= n_cur || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) break;
                            if (!seen_u.insert(cur.u).second) break;
                            const bool cur_rep = is_repeat_node(cur.u);
                            if (cur_rep && hop > 0) break;
                            uint64_t ck = pkey(cur);
                            if (dn_port.count(ck)) break;
                            dn_port[ck] = PortReach{oi, dist};
                            if (cur_rep || g.out_deg(cur) != 1) break;
                            OrientNode nx = g.outs(cur)[0];
                            if (g.in_deg(nx) != 1 || nx.u >= n_cur || is_repeat_node(nx.u) ||
                                c_units.count(nx.u) || i_units.count(nx.u)) break;
                            double step = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                            if (dist + step > comp_back_win) break;
                            dist += step;
                            cur = nx;
                        }
                    }

                    // Dual-layer evidence collection deduplicated globally by physical fragment pid = slot >> 1
                    struct PairObs {
                        std::vector<uint32_t> exact_cnt; // per internal path index
                        std::vector<double> d_sums;      // cross-cluster FR pairs not counted in Layer 1
                    };
                    std::vector<std::vector<PairObs>> obs(d, std::vector<PairObs>(d));
                    for (size_t ii = 0; ii < d; ++ii) {
                        for (size_t oi = 0; oi < d; ++oi) {
                            obs[ii][oi].exact_cnt.assign(paths[ii][oi].size(), 0u);
                        }
                    }

                    // Layer 1: full-spanning 0-mm unique single reads containing exact I[i] -> p_1..p_t -> O[o]
                    std::unordered_set<uint32_t> l1_pids;
                    std::unordered_set<uint32_t> seen_l1_slots;
                    std::vector<OrientNode> tmp_seq;
                    auto scan_l1_slot = [&](uint32_t slot) {
                        if (!seen_l1_slots.insert(slot).second) return;
                        if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) return;
                        const size_t plen = rps.path_size(slot);
                        if (plen < 4u) return;
                        const OrientNode* p_raw = rps.path_data(slot);
                        auto check_dir = [&](bool rev) -> bool {
                            tmp_seq.resize(plen);
                            for (size_t k_i = 0; k_i < plen; ++k_i) {
                                tmp_seq[k_i] = rev ? p_raw[plen - 1u - k_i].rc() : p_raw[k_i];
                            }
                            for (size_t a = 0; a + 3u < plen; ++a) {
                                auto it_i = i_idx_map.find(pkey(tmp_seq[a]));
                                if (it_i == i_idx_map.end()) continue;
                                size_t ii = it_i->second;
                                for (size_t b = a + 2u; b < plen; ++b) {
                                    auto it_o = o_idx_map.find(pkey(tmp_seq[b]));
                                    if (it_o == o_idx_map.end()) continue;
                                    size_t oi = it_o->second;
                                    const auto& plist = paths[ii][oi];
                                    const size_t mid_len = b - a - 1u;
                                    for (size_t pi_idx = 0; pi_idx < plist.size(); ++pi_idx) {
                                        if (plist[pi_idx].c_nodes.size() != mid_len) continue;
                                        bool ok_m = true;
                                        for (size_t t = 0; t < mid_len; ++t) {
                                            if (tmp_seq[a + 1u + t] != C[plist[pi_idx].c_nodes[t]]) { ok_m = false; break; }
                                        }
                                        if (ok_m) {
                                            uint32_t pid = slot >> 1;
                                            if (l1_pids.insert(pid).second) {
                                                obs[ii][oi].exact_cnt[pi_idx]++;
                                            }
                                            return true;
                                        }
                                    }
                                }
                            }
                            return false;
                        };
                        if (!check_dir(false)) check_dir(true);
                    };
                    for (size_t ii = 0; ii < d; ++ii) {
                        for (uint32_t sl : rps.slots_for_node(I_ports[ii].u)) scan_l1_slot(sl);
                    }
                    for (const auto& cv : C) {
                        for (uint32_t sl : rps.slots_for_node(cv.u)) scan_l1_slot(sl);
                    }

                    // Layer 2: cross-cluster FR pairs for pids not already counted in Layer 1
                    auto map_slot_to_up = [&](size_t slot, size_t& out_ii, double& out_d1) -> bool {
                        const auto& m = rps.mappings[slot];
                        const OrientNode* p = rps.path_data(slot);
                        const size_t plen = static_cast<size_t>(m.path_len);
                        if (plen == 0u) return false;
                        // Pick inner-most (right-most) node on upstream chain
                        for (size_t j = plen; j-- > 0u; ) {
                            auto it = up_port.find(pkey(p[j]));
                            if (it != up_port.end()) {
                                double d_to_j = static_cast<double>(g.nodes[p[0].u].seq.size()) - static_cast<double>(m.start_off);
                                for (size_t q = 1u; q <= j; ++q) {
                                    size_t lq = g.nodes[p[q].u].seq.size();
                                    d_to_j += static_cast<double>(lq > ol ? (lq - ol) : 0u);
                                }
                                if (d_to_j < 0.0) return false;
                                out_ii = it->second.port_idx;
                                out_d1 = d_to_j + it->second.dist_bp;
                                return true;
                            }
                        }
                        return false;
                    };
                    auto map_slot_to_dn = [&](size_t slot, size_t& out_oi, double& out_d2) -> bool {
                        const auto& m = rps.mappings[slot];
                        const OrientNode* p = rps.path_data(slot);
                        const size_t plen = static_cast<size_t>(m.path_len);
                        if (plen == 0u) return false;
                        // R2 enters O_port in reverse orientation: p[j].rc() lies on dn_port chain
                        for (size_t j = plen; j-- > 0u; ) {
                            auto it = dn_port.find(pkey(p[j].rc()));
                            if (it != dn_port.end()) {
                                double d_to_j = static_cast<double>(g.nodes[p[0].u].seq.size()) - static_cast<double>(m.start_off);
                                for (size_t q = 1u; q <= j; ++q) {
                                    size_t lq = g.nodes[p[q].u].seq.size();
                                    d_to_j += static_cast<double>(lq > ol ? (lq - ol) : 0u);
                                }
                                if (d_to_j < 0.0) return false;
                                out_oi = it->second.port_idx;
                                out_d2 = d_to_j + it->second.dist_bp;
                                return true;
                            }
                        }
                        return false;
                    };

                    std::unordered_set<uint32_t> seen_l2_pids;
                    const double max_d_hi = rps.ins.p99 + 3.5 * eff_sigma;
                    for (uint32_t su : up_scan_units) {
                        for (uint32_t sl : rps.slots_for_node(su)) {
                            uint32_t pid = sl >> 1;
                            if (l1_pids.count(pid) || !seen_l2_pids.insert(pid).second) continue;
                            size_t s1 = static_cast<size_t>(pid << 1);
                            size_t s2 = s1 + 1u;
                            if (!rps.is_unique(s1) || !rps.is_unique(s2)) continue;
                            if (rps.mappings[s1].mm > 0u || rps.mappings[s2].mm > 0u) continue;
                            if (rps.is_merged_periodic(s1) || rps.is_merged_periodic(s2)) continue;
                            size_t ii = 0, oi = 0;
                            double d1 = 0.0, d2 = 0.0;
                            bool ok_p = false;
                            if (map_slot_to_up(s1, ii, d1) && map_slot_to_dn(s2, oi, d2)) {
                                ok_p = true;
                            } else if (map_slot_to_up(s2, ii, d1) && map_slot_to_dn(s1, oi, d2)) {
                                ok_p = true;
                            }
                            if (!ok_p) continue;
                            double d_sum = d1 + d2;
                            if (d_sum < 0.0 || d_sum > max_d_hi) continue;
                            bool any_ok = false;
                            for (const auto& ip : paths[ii][oi]) {
                                double frag = d_sum + ip.net_bp - static_cast<double>(ol);
                                if (rps.ins.in_range(frag)) { any_ok = true; break; }
                            }
                            if (any_ok) obs[ii][oi].d_sums.push_back(d_sum);
                        }
                    }

                    // 7) Internal path uniqueness test for each (i, o) pair (blocks equal-length internal bubbles!)
                    constexpr double kPathErr = 0.01;
                    const double log_hit = std::log(1.0 - kPathErr);
                    const double log_err = std::log(kPathErr);
                    const double eq_len_tol = std::max(15.0, 0.5 * eff_sigma);

                    std::vector<std::vector<size_t>> best_p(d, std::vector<size_t>(d, SIZE_MAX));
                    std::vector<std::vector<uint8_t>> inner_ambig(d, std::vector<uint8_t>(d, 1u));
                    std::vector<std::vector<double>> pair_ll_hit(d, std::vector<double>(d, 0.0));
                    std::vector<std::vector<double>> pair_ll_bg(d, std::vector<double>(d, 0.0));
                    std::vector<std::vector<uint32_t>> n_sup(d, std::vector<uint32_t>(d, 0u));

                    for (size_t ii = 0; ii < d; ++ii) {
                        for (size_t oi = 0; oi < d; ++oi) {
                            const auto& plist = paths[ii][oi];
                            const auto& ob = obs[ii][oi];
                            uint32_t tot_exact = 0u;
                            for (uint32_t c : ob.exact_cnt) tot_exact += c;
                            n_sup[ii][oi] = tot_exact + static_cast<uint32_t>(ob.d_sums.size());
                            // Background error log-likelihood when (ii, oi) is NOT paired in permutation
                            pair_ll_bg[ii][oi] = static_cast<double>(tot_exact) * log_err +
                                                 static_cast<double>(ob.d_sums.size()) * std::log(kPathErr * bg_density);
                            if (plist.empty()) continue;

                            if (plist.size() == 1u) {
                                best_p[ii][oi] = 0u;
                                inner_ambig[ii][oi] = 0u;
                                double ll_h = static_cast<double>(ob.exact_cnt[0]) * log_hit;
                                for (double ds : ob.d_sums) {
                                    ll_h += frag_log_pdf(ds + plist[0].net_bp - static_cast<double>(ol));
                                }
                                pair_ll_hit[ii][oi] = ll_h;
                            } else {
                                size_t b_idx = 0u, s_idx = 0u;
                                double b_ll = -1e30, s_ll = -1e30;
                                for (size_t pi_idx = 0; pi_idx < plist.size(); ++pi_idx) {
                                    uint32_t ex_hit = ob.exact_cnt[pi_idx];
                                    uint32_t ex_oth = tot_exact - ex_hit;
                                    double ll_p = static_cast<double>(ex_hit) * log_hit +
                                                  static_cast<double>(ex_oth) * log_err;
                                    for (double ds : ob.d_sums) {
                                        ll_p += frag_log_pdf(ds + plist[pi_idx].net_bp - static_cast<double>(ol));
                                    }
                                    if (ll_p > b_ll) {
                                        s_ll = b_ll;
                                        s_idx = b_idx;
                                        b_ll = ll_p;
                                        b_idx = pi_idx;
                                    } else if (ll_p > s_ll) {
                                        s_ll = ll_p;
                                        s_idx = pi_idx;
                                    }
                                }
                                best_p[ii][oi] = b_idx;
                                pair_ll_hit[ii][oi] = b_ll;
                                bool has_eq_len_rival = false;
                                uint32_t ex_best = ob.exact_cnt[b_idx];
                                uint32_t ex_sec_rival = 0u;
                                for (size_t pi_idx = 0; pi_idx < plist.size(); ++pi_idx) {
                                    if (pi_idx == b_idx) continue;
                                    if (std::fabs(plist[pi_idx].net_bp - plist[b_idx].net_bp) < eq_len_tol) {
                                        has_eq_len_rival = true;
                                        if (ob.exact_cnt[pi_idx] > ex_sec_rival) ex_sec_rival = ob.exact_cnt[pi_idx];
                                    }
                                }
                                (void)s_idx;
                                bool unique_ok = ((b_ll - s_ll) >= 4.6);
                                if (has_eq_len_rival) {
                                    if (ex_best < 3u || ex_best < 3u * ex_sec_rival) unique_ok = false;
                                }
                                inner_ambig[ii][oi] = unique_ok ? 0u : 1u;
                            }
                        }
                    }

                    // Precompute effective Lander-Waterman observation factors for each node v in C
                    std::vector<double> eff_c(nc_sz, 0.5);
                    std::vector<double> k_obs_c(nc_sz, 0.0);
                    double c_port_mean = 0.0;
                    for (size_t ii = 0; ii < d; ++ii) c_port_mean += 0.5 * (g.nodes[I_ports[ii].u].cov + g.nodes[O_ports[ii].u].cov);
                    c_port_mean = std::max(0.5, c_port_mean / static_cast<double>(d));
                    for (size_t ci_n = 0; ci_n < nc_sz; ++ci_n) {
                        double step_v = static_cast<double>(g.nodes[C[ci_n].u].seq.size() > ol ? (g.nodes[C[ci_n].u].seq.size() - ol) : 1u);
                        eff_c[ci_n] = std::max(0.5, (step_v + std::max(0.0, avg_read_len - static_cast<double>(g.k))) / avg_read_len);
                        k_obs_c[ci_n] = std::max(0.0, g.nodes[C[ci_n].u].cov * eff_c[ci_n]);
                    }

                    // 8) Exact joint permutation maximum likelihood over all d! <= 720 bijections
                    std::vector<size_t> perm(d);
                    for (size_t i = 0; i < d; ++i) perm[i] = i;

                    std::vector<size_t> best_perm;
                    double best_ll = -1e30, sec_ll = -1e30;
                    double best_ll_read = -1e30, sec_ll_read = -1e30;
                    int valid_perms = 0;
                    std::vector<int> node_use_cnt(nc_sz, 0);
                    std::vector<double> node_exp_cov(nc_sz, 0.0);

                    do {
                        bool perm_ok = true;
                        std::fill(node_use_cnt.begin(), node_use_cnt.end(), 0);
                        std::fill(node_exp_cov.begin(), node_exp_cov.end(), 0.0);
                        for (size_t ii = 0; ii < d; ++ii) {
                            size_t oi = perm[ii];
                            if (best_p[ii][oi] == SIZE_MAX) { perm_ok = false; break; }
                            if (!cov_compat(g.nodes[I_ports[ii].u].cov, g.nodes[O_ports[oi].u].cov)) { perm_ok = false; break; }
                            double port_cov = 0.5 * (g.nodes[I_ports[ii].u].cov + g.nodes[O_ports[oi].u].cov);
                            const auto& ip = paths[ii][oi][best_p[ii][oi]];
                            for (size_t c_node : ip.c_nodes) {
                                node_use_cnt[c_node]++;
                                node_exp_cov[c_node] += (port_cov > 0.0 ? port_cov : c_port_mean);
                            }
                        }
                        if (!perm_ok) continue;
                        // Zero-node-loss guard: every node in C must be covered at least once
                        for (size_t ci_n = 0; ci_n < nc_sz; ++ci_n) {
                            if (node_use_cnt[ci_n] < 1) { perm_ok = false; break; }
                        }
                        if (!perm_ok) continue;

                        double ll_read = 0.0;
                        for (size_t ii = 0; ii < d; ++ii) {
                            for (size_t oi = 0; oi < d; ++oi) {
                                ll_read += (oi == perm[ii]) ? pair_ll_hit[ii][oi] : pair_ll_bg[ii][oi];
                            }
                        }
                        double ll_cov = 0.0;
                        for (size_t ci_n = 0; ci_n < nc_sz; ++ci_n) {
                            double lam = std::max(1e-3, node_exp_cov[ci_n] * eff_c[ci_n]);
                            ll_cov += k_obs_c[ci_n] * std::log(lam) - lam;
                        }
                        double ll_tot = ll_read + ll_cov;
                        valid_perms++;
                        if (ll_tot > best_ll) {
                            sec_ll = best_ll;
                            best_ll = ll_tot;
                            best_ll_read = ll_read;
                            best_perm = perm;
                        } else if (ll_tot > sec_ll) {
                            sec_ll = ll_tot;
                        }
                        if (ll_read > sec_ll_read && perm != best_perm) {
                            sec_ll_read = ll_read;
                        }
                    } while (std::next_permutation(perm.begin(), perm.end()));

                    if (valid_perms == 0 || best_perm.empty()) continue;

                    // 9) Quadruple anti-chimera gating
                    // Gate 1: Global permutation significance (when >= 2 valid permutations exist)
                    if (valid_perms >= 2) {
                        double req_delta = std::max(6.0, 3.0 * static_cast<double>(d));
                        if ((best_ll - sec_ll) < req_delta) continue;
                        if ((best_ll_read - sec_ll_read) < 6.0) continue;
                    }

                    // Gate 2 & 3: Per-edge unambiguous internal path, minimum support, and row/column dominance
                    bool edges_ok = true;
                    std::fill(node_use_cnt.begin(), node_use_cnt.end(), 0);
                    std::fill(node_exp_cov.begin(), node_exp_cov.end(), 0.0);
                    int tot_sup_sum = 0;
                    for (size_t ii = 0; ii < d && edges_ok; ++ii) {
                        size_t oi = best_perm[ii];
                        if (inner_ambig[ii][oi] != 0u) { edges_ok = false; break; }
                        double port_cov = 0.5 * (g.nodes[I_ports[ii].u].cov + g.nodes[O_ports[oi].u].cov);
                        uint32_t min_edge_sup = std::max<uint32_t>(3u, static_cast<uint32_t>(std::ceil(0.05 * port_cov)));
                        uint32_t sup_sel = n_sup[ii][oi];
                        if (sup_sel < min_edge_sup) { edges_ok = false; break; }
                        double ll_sel_adv = pair_ll_hit[ii][oi] - pair_ll_bg[ii][oi];
                        // Row dominance: vs every other reachable output column
                        for (size_t oj = 0; oj < d; ++oj) {
                            if (oj == oi) continue;
                            if (sup_sel < 3u * n_sup[ii][oj]) { edges_ok = false; break; }
                            double ll_alt_adv = pair_ll_hit[ii][oj] - pair_ll_bg[ii][oj];
                            if ((ll_sel_adv - ll_alt_adv) < 4.6) { edges_ok = false; break; }
                        }
                        if (!edges_ok) break;
                        // Column dominance: vs every other reachable input row
                        for (size_t ij = 0; ij < d; ++ij) {
                            if (ij == ii) continue;
                            if (sup_sel < 3u * n_sup[ij][oi]) { edges_ok = false; break; }
                            double ll_alt_adv = pair_ll_hit[ij][oi] - pair_ll_bg[ij][oi];
                            if ((ll_sel_adv - ll_alt_adv) < 4.6) { edges_ok = false; break; }
                        }
                        tot_sup_sum += static_cast<int>(sup_sel);
                        const auto& ip = paths[ii][oi][best_p[ii][oi]];
                        for (size_t c_node : ip.c_nodes) {
                            node_use_cnt[c_node]++;
                            node_exp_cov[c_node] += (port_cov > 0.0 ? port_cov : c_port_mean);
                        }
                    }
                    if (!edges_ok) continue;

                    // Gate 4: Do not collapse abnormally high-copy nodes (e.g. 3x+ repeat forced into 1x)
                    bool copy_collapse_bad = false;
                    for (size_t ci_n = 0; ci_n < nc_sz; ++ci_n) {
                        double obs_cov = g.nodes[C[ci_n].u].cov;
                        double exp_cov = node_exp_cov[ci_n];
                        if (obs_cov > 0.0 && exp_cov > 0.0 && obs_cov >= 1.75 * exp_cov &&
                            int_copy[C[ci_n].u] > node_use_cnt[ci_n]) {
                            copy_collapse_bad = true;
                            break;
                        }
                    }
                    if (copy_collapse_bad) continue;

                    // 10) Safe materialization: create all d cloned path unitigs BEFORE deactivating C
                    std::vector<uint32_t> clone_ids;
                    clone_ids.reserve(d);
                    for (size_t ii = 0; ii < d; ++ii) {
                        size_t oi = best_perm[ii];
                        const auto& ip = paths[ii][oi][best_p[ii][oi]];
                        std::vector<OrientNode> seq_chain;
                        seq_chain.reserve(ip.c_nodes.size());
                        for (size_t c_node : ip.c_nodes) seq_chain.push_back(C[c_node]);
                        double port_cov = 0.5 * (g.nodes[I_ports[ii].u].cov + g.nodes[O_ports[oi].u].cov);
                        clone_ids.push_back(append_path_unitig(seq_chain, port_cov));
                    }
                    for (const auto& v : C) {
                        repeat_support_pairs[v.u] = std::max(repeat_support_pairs[v.u], tot_sup_sum);
                        g.deactivate_node(v.u);
                        touched[v.u] = 1u;
                    }
                    for (size_t ii = 0; ii < d; ++ii) {
                        size_t oi = best_perm[ii];
                        g.add_edge(I_ports[ii], OrientNode{clone_ids[ii], 0});
                        g.add_edge(OrientNode{clone_ids[ii], 0}, O_ports[oi]);
                        touched[I_ports[ii].u] = 1u;
                        touched[O_ports[oi].u] = 1u;
                    }
                    changed = true;
                }
                if (!changed) break;
                recompute_copy_and_multi();
            }
        };

        resolve_tandem_self_loops(2);
        resolve_local_multi_repeats(2);
        resolve_composite_repeat_subgraphs(2);
        resolve_tandem_self_loops(2);
        resolve_local_multi_repeats(1);

        const double max_back_win = rps.ins.p99 + 3.0 * rps.ins.sigma;
        const double max_fwd_win = rps.ins.p99 + 2.5 * rps.ins.sigma;

        // Decision oracle at a branching node curr given path history P and cumulative end positions
        auto decide_next = [&](const std::vector<OrientNode>& P, const std::vector<double>& end_pos, int& out_cross_ev) -> OrientNode {
            out_cross_ev = 0;
            OrientNode curr = P.back();
            const auto& cands = g.outs(curr);
            if (cands.empty()) return OrientNode{UINT32_MAX, 0};
            if (cands.size() == 1u) return cands[0];

            // Gather tail window W(P) up to 64 unique oriented nodes (keeping nearest occurrence to curr)
            struct TailItem {
                OrientNode nd;
                double dist_from_curr = 0.0;
                double uniq_lh = 0.0;
                bool is_curr = false;
            };
            const bool curr_is_rep = is_repeat_node(curr.u);
            std::vector<TailItem> W;
            std::unordered_set<uint64_t> seen_w;
            double cur_end = end_pos.back();
            double anchor_cov = 0.0;
            for (int i = static_cast<int>(P.size()) - 1; i >= 0 && W.size() < 64u; --i) {
                double dist_from_curr = cur_end - end_pos[static_cast<size_t>(i)];
                if (i < static_cast<int>(P.size()) - 1 && dist_from_curr > max_back_win) break;
                uint64_t wk = pkey(P[static_cast<size_t>(i)]);
                if (!seen_w.insert(wk).second) continue;
                const bool is_cur_n = (i == static_cast<int>(P.size()) - 1);
                const size_t n_len = g.nodes[P[static_cast<size_t>(i)].u].seq.size();
                // 仅当紧邻下游节点 P[i+1] 同样参与积分（未被 curr_is_rep 跳过）时扣除 ol 重叠，消除重复前缘真空带
                const bool next_participates = !is_cur_n &&
                    !(curr_is_rep && is_repeat_node(P[static_cast<size_t>(i + 1)].u));
                const double uniq_lh = next_participates
                    ? static_cast<double>(n_len > ol ? (n_len - ol) : 0u)
                    : static_cast<double>(n_len);
                W.push_back(TailItem{P[static_cast<size_t>(i)], dist_from_curr, uniq_lh, is_cur_n});
                if (anchor_cov <= 0.0 && !is_repeat_node(P[static_cast<size_t>(i)].u)) {
                    anchor_cov = g.nodes[P[static_cast<size_t>(i)].u].cov;
                }
            }
            if (anchor_cov <= 0.0) anchor_cov = g.nodes[curr.u].cov;

            // Min-heap Dijkstra forward reachability up to 24 hops / 256 nodes / 512 pops
            // stores sum_{curr < u < t} (len(u) - ol), so true_mid(h, t) = dist_from_curr(h) + reach[ci][t] - ol
            const size_t nc = cands.size();
            std::vector<std::unordered_map<uint64_t, double>> reach(nc);
            std::unordered_map<uint64_t, int> node_branch_cnt;
            struct DjkItem {
                double mid_d;
                int dep;
                OrientNode nd;
                bool operator>(const DjkItem& o) const noexcept { return mid_d > o.mid_d; }
            };
            for (size_t ci = 0; ci < nc; ++ci) {
                OrientNode c = cands[ci];
                if (!g.nodes[c.u].active || g.nodes[c.u].is_circular) continue;
                std::priority_queue<DjkItem, std::vector<DjkItem>, std::greater<DjkItem>> pq;
                pq.push({0.0, 0, c});
                reach[ci][pkey(c)] = 0.0;
                size_t popped = 0u;
                while (!pq.empty() && reach[ci].size() < 256u && popped < 512u) {
                    DjkItem item = pq.top();
                    pq.pop();
                    uint64_t cur_k = pkey(item.nd);
                    auto it_best = reach[ci].find(cur_k);
                    if (it_best != reach[ci].end() && item.mid_d > it_best->second + 1e-6) continue;
                    popped++;
                    if (item.dep >= 24) continue;
                    double nd_step = static_cast<double>(g.nodes[item.nd.u].seq.size() > ol ? g.nodes[item.nd.u].seq.size() - ol : 1u);
                    double next_mid = item.mid_d + nd_step;
                    if (next_mid - static_cast<double>(ol) > max_fwd_win) continue;
                    for (const auto& nx : g.outs(item.nd)) {
                        if (!g.nodes[nx.u].active || g.nodes[nx.u].is_circular) continue;
                        uint64_t nk = pkey(nx);
                        auto it_n = reach[ci].find(nk);
                        if (it_n == reach[ci].end() || next_mid < it_n->second) {
                            if (it_n == reach[ci].end() && reach[ci].size() >= 256u) continue;
                            reach[ci][nk] = next_mid;
                            pq.push({next_mid, item.dep + 1, nx});
                        }
                    }
                }
                for (const auto& kv : reach[ci]) node_branch_cnt[kv.first]++;
            }

            // First-principles evidence & exact expected pair capture area (via 1D interval union)
            std::vector<int> sub3_cnt(nc, 0);
            std::vector<int> subn_cnt(nc, 0);
            std::vector<int> pe_cnt(nc, 0);
            std::vector<double> pe_w(nc, 0.0);
            std::vector<double> area(nc, 0.0);
            std::vector<double> cand_covs(nc, 0.0);
            std::vector<uint8_t> cov_conflict(nc, 0u);
            std::vector<double> cov_penalty(nc, 1.0);
            std::vector<std::pair<double, double>> ivals;

            // 多跳前缀一致性查询 subN (len 4..12)：仅在紧邻前驱也是重复节点（sub3 陷入嵌套重复盲区）时启用
            bool use_subn = false;
            if (P.size() >= 3u && is_repeat_node(P[P.size() - 2u].u) && !subn_by_prefix.empty()) {
                const size_t j_min = (P.size() >= (SUBN_MAX_LEN - 1u)) ? (P.size() - (SUBN_MAX_LEN - 1u)) : 0u;
                const size_t j_max = P.size() - 3u;
                // 从近到远查找首个非重复锚点且支持 >= 2 的层；不以 1 票噪音覆盖高支持 sub3
                for (size_t j = j_max + 1u; j-- > j_min; ) {
                    if (is_repeat_node(P[j].u)) continue;
                    const uint8_t req_slen = static_cast<uint8_t>((P.size() - j) - 2u); // suffix = P[j+3..end] + c
                    if (req_slen == 0u || req_slen > (SUBN_MAX_LEN - 3u)) continue;
                    Sub3Key pk{pkey(P[j]), pkey(P[j + 1u]), pkey(P[j + 2u])};
                    auto it_n = subn_by_prefix.find(pk);
                    if (it_n == subn_by_prefix.end()) continue;
                    std::vector<int> level_cnt(nc, 0);
                    int level_max = 0;
                    for (size_t ci = 0; ci < nc; ++ci) {
                        uint64_t ck = pkey(cands[ci]);
                        int sum_c = 0;
                        for (const auto& en : it_n->second) {
                            if (en.slen != req_slen) continue;
                            bool ok_m = true;
                            for (uint8_t t = 0u; t + 1u < req_slen; ++t) {
                                if (en.suf[t] != pkey(P[j + 3u + t])) { ok_m = false; break; }
                            }
                            if (ok_m && en.suf[req_slen - 1u] == ck) sum_c += static_cast<int>(en.cnt);
                        }
                        level_cnt[ci] = sum_c;
                        if (sum_c > level_max) level_max = sum_c;
                    }
                    if (level_max >= 2) {
                        subn_cnt = std::move(level_cnt);
                        use_subn = true;
                        break;
                    }
                }
            }

            for (size_t ci = 0; ci < nc; ++ci) {
                OrientNode c = cands[ci];
                if (!g.nodes[c.u].active || g.nodes[c.u].is_circular) continue;
                cand_covs[ci] = g.nodes[c.u].cov;

                if (!is_repeat_node(c.u) && anchor_cov > 0.0 && g.nodes[c.u].cov > 0.0) {
                    double cov_r = std::max(anchor_cov / g.nodes[c.u].cov, g.nodes[c.u].cov / anchor_cov);
                    if (cov_r > 4.0) {
                        cov_conflict[ci] = 1u;
                        cov_penalty[ci] = 0.02;
                    } else if (!cov_compat(anchor_cov, g.nodes[c.u].cov)) {
                        cov_penalty[ci] = 0.1;
                    }
                }

                // Exact read-subpath threading: prefer multi-hop subN without double-counting sub3
                if (use_subn) {
                    sub3_cnt[ci] = subn_cnt[ci];
                } else if (P.size() >= 2u) {
                    auto it3 = sub3.find(Sub3Key{pkey(P[P.size() - 2u]), pkey(curr), pkey(c)});
                    if (it3 != sub3.end()) {
                        sub3_cnt[ci] = static_cast<int>(it3->second);
                    }
                }

                // Cooperative PE counts + exact expected pair capture area over W(P) x discriminative reach[ci]
                for (const auto& hw : W) {
                    // 仅当 curr 为重复节点时排除重复上游锚点；!curr_is_rep 时允许当前唯一节点自身参与
                    if (curr_is_rep && is_repeat_node(hw.nd.u)) continue;
                    const double l_h = hw.uniq_lh;
                    if (l_h <= 0.0) continue;
                    uint64_t hk = pkey(hw.nd);
                    auto it_l = pe_links.find(hk);

                    ivals.clear();
                    for (const auto& rv : reach[ci]) {
                        uint64_t tk = rv.first;
                        // 取消无条件 tk == pkey(c) 捷径豁免：任何出现在 >= 2 个分支 reach 中的共享节点
                        // （含直连捷径 B 同时位于绕环 R->B 下游、及连续气泡链共享枢纽 M）一律禁止独吞投票
                        if (node_branch_cnt[tk] >= 2) continue;
                        uint32_t tu = static_cast<uint32_t>(tk >> 1);
                        // curr 为重复节点时排除重复下游；!curr_is_rep 时允许非重复或直连气泡主干节点
                        if (curr_is_rep ? is_repeat_node(tu) : (is_repeat_node(tu) && tk != pkey(c))) continue;
                        double mid_dist = hw.dist_from_curr + rv.second - static_cast<double>(ol);
                        // 独有前缀区间 [d_right_uniq, d_right_uniq + l_h] 到下游 t 的精确间隙：
                        // 非 curr 节点因右端内缩 ol，+ol 与 -ol 抵消 => g_uniq = dist_from_curr + rv.second
                        double g_uniq = hw.is_curr ? mid_dist : (hw.dist_from_curr + rv.second);

                        if (g_uniq <= max_fwd_win) {
                            double g_lo = std::max(0.0, g_uniq);
                            double l_t = static_cast<double>(g.nodes[tu].seq.size());
                            if (g_uniq < 0.0) {
                                l_t = std::max(0.0, l_t + g_uniq);
                            }
                            if (l_t > 0.0) {
                                ivals.emplace_back(g_lo, g_lo + l_t);
                            }
                        }

                        if (it_l == pe_links.end()) continue;
                        auto it_t = it_l->second.find(tk);
                        if (it_t == it_l->second.end()) continue;
                        const auto& pst = it_t->second;
                        double pair_w = 0.0;
                        int pair_in = 0;
                        for (int b = 0; b < PeEdgeStats::NB; ++b) {
                            uint32_t cnt = pst.hist[static_cast<size_t>(b)];
                            if (cnt == 0u) continue;
                            double est_span = (static_cast<double>(b) + 0.5) * static_cast<double>(pe_bw) + mid_dist;
                            float w = rps.ins.weight(est_span);
                            if (w > 0.0f) {
                                pair_w += static_cast<double>(cnt) * static_cast<double>(w);
                                pair_in += static_cast<int>(cnt);
                            }
                        }
                        if (pair_in > 0) {
                            pe_w[ci] += pair_w;
                            pe_cnt[ci] += pair_in;
                        }
                    }

                    // 1D interval union prevents parallel downstream branches from inflating expected capture area
                    if (!ivals.empty()) {
                        std::sort(ivals.begin(), ivals.end());
                        double u_lo = ivals[0].first;
                        double u_hi = ivals[0].second;
                        for (size_t k_iv = 1u; k_iv < ivals.size(); ++k_iv) {
                            if (ivals[k_iv].first <= u_hi) {
                                if (ivals[k_iv].second > u_hi) u_hi = ivals[k_iv].second;
                            } else {
                                if (u_hi > u_lo) area[ci] += rps.ins.expected_pair_area(u_lo, l_h, u_hi - u_lo);
                                u_lo = ivals[k_iv].first;
                                u_hi = ivals[k_iv].second;
                            }
                        }
                        if (u_hi > u_lo) area[ci] += rps.ins.expected_pair_area(u_lo, l_h, u_hi - u_lo);
                    }
                }
            }
            (void)curr_is_rep;

            // Pairwise-relative (IIA-compliant) PE evidence & shared-target conditional distance LLR:
            // Introducing a third side-branch k must never blind branch i against branch j on targets tk in reach[i] \ reach[j].
            bool has_shared_reach = false;
            for (const auto& kv : node_branch_cnt) {
                if (kv.second >= 2) { has_shared_reach = true; break; }
            }
            const double min_dist_sep = std::max(15.0, 0.5 * std::max(10.0, rps.ins.sigma));
            auto eval_branch_subset = [&](size_t ci, auto&& allow_tk, int& out_cnt, double& out_w, double& out_area) {
                out_cnt = 0;
                out_w = 0.0;
                out_area = 0.0;
                OrientNode c = cands[ci];
                for (const auto& hw : W) {
                    if (curr_is_rep && is_repeat_node(hw.nd.u)) continue;
                    const double l_h = hw.uniq_lh;
                    if (l_h <= 0.0) continue;
                    auto it_l = pe_links.find(pkey(hw.nd));
                    ivals.clear();
                    for (const auto& rv : reach[ci]) {
                        const uint64_t tk = rv.first;
                        if (!allow_tk(tk, rv.second)) continue;
                        const uint32_t tu = static_cast<uint32_t>(tk >> 1);
                        if (curr_is_rep ? is_repeat_node(tu) : (is_repeat_node(tu) && tk != pkey(c))) continue;
                        const double mid_d = hw.dist_from_curr + rv.second - static_cast<double>(ol);
                        const double g_uniq = hw.is_curr ? mid_d : (hw.dist_from_curr + rv.second);
                        if (g_uniq <= max_fwd_win) {
                            double g_lo = std::max(0.0, g_uniq);
                            double l_t = static_cast<double>(g.nodes[tu].seq.size());
                            if (g_uniq < 0.0) l_t = std::max(0.0, l_t + g_uniq);
                            if (l_t > 0.0) ivals.emplace_back(g_lo, g_lo + l_t);
                        }
                        if (it_l == pe_links.end()) continue;
                        auto it_t = it_l->second.find(tk);
                        if (it_t == it_l->second.end()) continue;
                        const auto& pst = it_t->second;
                        for (int b = 0; b < PeEdgeStats::NB; ++b) {
                            const uint32_t cnt = pst.hist[static_cast<size_t>(b)];
                            if (cnt == 0u) continue;
                            const double est_span = (static_cast<double>(b) + 0.5) * static_cast<double>(pe_bw) + mid_d;
                            const float w = rps.ins.weight(est_span);
                            if (w > 0.0f) {
                                out_w += static_cast<double>(cnt) * static_cast<double>(w);
                                out_cnt += static_cast<int>(cnt);
                            }
                        }
                    }
                    if (!ivals.empty()) {
                        std::sort(ivals.begin(), ivals.end());
                        double u_lo = ivals[0].first, u_hi = ivals[0].second;
                        for (size_t k_iv = 1u; k_iv < ivals.size(); ++k_iv) {
                            if (ivals[k_iv].first <= u_hi) {
                                if (ivals[k_iv].second > u_hi) u_hi = ivals[k_iv].second;
                            } else {
                                if (u_hi > u_lo) out_area += rps.ins.expected_pair_area(u_lo, l_h, u_hi - u_lo);
                                u_lo = ivals[k_iv].first;
                                u_hi = ivals[k_iv].second;
                            }
                        }
                        if (u_hi > u_lo) out_area += rps.ins.expected_pair_area(u_lo, l_h, u_hi - u_lo);
                    }
                }
            };

            std::vector<int> tot_ev(nc, 0);
            std::vector<int> eff_tot_ev(nc, 0);
            for (size_t ci = 0; ci < nc; ++ci) {
                tot_ev[ci] = pe_cnt[ci] + sub3_cnt[ci];
                if (!has_shared_reach) {
                    eff_tot_ev[ci] = tot_ev[ci];
                } else {
                    int all_disc_pe = 0;
                    double dummy_w = 0.0, dummy_a = 0.0;
                    eval_branch_subset(ci, [&](uint64_t tk, double d_ci) -> bool {
                        if (node_branch_cnt[tk] < 2) return true;
                        for (size_t oj = 0; oj < nc; ++oj) {
                            if (oj == ci) continue;
                            auto it_o = reach[oj].find(tk);
                            if (it_o == reach[oj].end() || std::fabs(d_ci - it_o->second) >= min_dist_sep) {
                                return true;
                            }
                        }
                        return false;
                    }, all_disc_pe, dummy_w, dummy_a);
                    eff_tot_ev[ci] = all_disc_pe + sub3_cnt[ci];
                }
            }

            const double eff_frac = std::clamp(
                (rps.ins.mu - static_cast<double>(g.nodes[curr.u].seq.size())) / std::max(1.0, rps.ins.mu),
                0.15,
                1.0
            );
            const double mu_safe = std::max(1.0, rps.ins.mu);

            auto pairwise_beats = [&](size_t i, size_t j) -> bool {
                if (eff_tot_ev[j] == 0) return true;
                if (cov_conflict[j]) return true;

                int ni = pe_cnt[i], nj = pe_cnt[j];
                double wi = pe_w[i], wj = pe_w[j];
                double Ai_raw = area[i], Aj_raw = area[j];
                int shi = 0, shj = 0;
                double sh_wi = 0.0, sh_wj = 0.0;
                double sh_Ai = 0.0, sh_Aj = 0.0;
                double s_llr = 0.0;

                if (has_shared_reach) {
                    // Relative exclusive targets between i and j (ignores irrelevant third branches k)
                    eval_branch_subset(i, [&](uint64_t tk, double) {
                        return reach[j].find(tk) == reach[j].end();
                    }, ni, wi, Ai_raw);
                    eval_branch_subset(j, [&](uint64_t tk, double) {
                        return reach[i].find(tk) == reach[i].end();
                    }, nj, wj, Aj_raw);

                    if (rps.ins.estimated) {
                        eval_branch_subset(i, [&](uint64_t tk, double d_i) {
                            auto it_j = reach[j].find(tk);
                            return it_j != reach[j].end() && std::fabs(d_i - it_j->second) >= min_dist_sep;
                        }, shi, sh_wi, sh_Ai);
                        eval_branch_subset(j, [&](uint64_t tk, double d_j) {
                            auto it_i = reach[i].find(tk);
                            return it_i != reach[i].end() && std::fabs(d_j - it_i->second) >= min_dist_sep;
                        }, shj, sh_wj, sh_Aj);

                        constexpr double EPS_BG = 0.02;
                        for (const auto& hw : W) {
                            if (curr_is_rep && is_repeat_node(hw.nd.u)) continue;
                            auto it_l = pe_links.find(pkey(hw.nd));
                            if (it_l == pe_links.end()) continue;
                            for (const auto& rv_i : reach[i]) {
                                const uint64_t tk = rv_i.first;
                                auto it_rj = reach[j].find(tk);
                                if (it_rj == reach[j].end()) continue;
                                if (std::fabs(rv_i.second - it_rj->second) < min_dist_sep) continue;
                                const uint32_t tu = static_cast<uint32_t>(tk >> 1);
                                if (curr_is_rep && is_repeat_node(tu)) continue;
                                auto it_t = it_l->second.find(tk);
                                if (it_t == it_l->second.end()) continue;
                                const auto& pst = it_t->second;
                                const double Di = hw.dist_from_curr + rv_i.second - static_cast<double>(ol);
                                const double Dj = hw.dist_from_curr + it_rj->second - static_cast<double>(ol);
                                double Zi = 0.0, Zj = 0.0;
                                for (int b = 0; b < PeEdgeStats::NB; ++b) {
                                    const double xb = (static_cast<double>(b) + 0.5) * static_cast<double>(pe_bw);
                                    Zi += (1.0 - EPS_BG) * static_cast<double>(rps.ins.weight(xb + Di)) + EPS_BG * 0.05;
                                    Zj += (1.0 - EPS_BG) * static_cast<double>(rps.ins.weight(xb + Dj)) + EPS_BG * 0.05;
                                }
                                if (Zi <= 0.0 || Zj <= 0.0) continue;
                                for (int b = 0; b < PeEdgeStats::NB; ++b) {
                                    const uint32_t cnt = pst.hist[static_cast<size_t>(b)];
                                    if (cnt == 0u) continue;
                                    const double xb = (static_cast<double>(b) + 0.5) * static_cast<double>(pe_bw);
                                    const double qi = ((1.0 - EPS_BG) * static_cast<double>(rps.ins.weight(xb + Di)) + EPS_BG * 0.05) / Zi;
                                    const double qj = ((1.0 - EPS_BG) * static_cast<double>(rps.ins.weight(xb + Dj)) + EPS_BG * 0.05) / Zj;
                                    s_llr += static_cast<double>(cnt) * std::log(std::max(qi, 1e-9) / std::max(qj, 1e-9));
                                }
                            }
                        }
                    }
                }

                const int si = sub3_cnt[i], sj = sub3_cnt[j];
                const int pair_ev_i = ni + si + shi;
                const bool high_depth_i = (pair_ev_i >= 12);
                const double req_ratio = high_depth_i ? 1.8 : 3.0;
                const double req_llr = high_depth_i ? 4.5 : 3.0;

                if ((ni + si) == 0) {
                    if (shi <= 0 || s_llr < req_llr) return false;
                    if (sh_wi * cov_penalty[i] < req_ratio * sh_wj * cov_penalty[j]) return false;
                    const double rate_i = (sh_wi / std::max(1.0, sh_Ai)) * cov_penalty[i];
                    const double excl_rate_j = (
                        wj / std::max(1.0, Aj_raw) +
                        3.0 * static_cast<double>(sj) / mu_safe
                    ) * cov_penalty[j];
                    return rate_i >= req_ratio * excl_rate_j;
                }
                if ((nj + sj) == 0 && shj > 0) {
                    if (s_llr <= -req_llr) return false;
                }

                const int N_pe = ni + nj;
                const int N_s = si + sj;
                const double Ai = std::max(1.0, Ai_raw);
                const double Aj = std::max(1.0, Aj_raw);

                double llr_pe = 0.0;
                double r_i = 0.0, r_j = 0.0;
                if (N_pe > 0) {
                    const double p0 = std::clamp(Ai / (Ai + Aj), 1e-12, 1.0 - 1e-12);
                    const double phat = static_cast<double>(ni) / static_cast<double>(N_pe);
                    double raw_llr = 0.0;
                    if (ni > 0) raw_llr += static_cast<double>(ni) * std::log(std::max(phat, 1e-12) / p0);
                    if (nj > 0) raw_llr += static_cast<double>(nj) * std::log(std::max(1.0 - phat, 1e-12) / (1.0 - p0));
                    llr_pe = (phat > p0) ? raw_llr : -raw_llr;
                    r_i = static_cast<double>(ni) / Ai;
                    r_j = static_cast<double>(nj) / Aj;
                }

                double llr_s3 = 0.0;
                if (N_s > 0) {
                    const double phat_s = static_cast<double>(si) / static_cast<double>(N_s);
                    double raw_s = 0.0;
                    if (si > 0) raw_s += static_cast<double>(si) * std::log(2.0 * std::max(phat_s, 1e-12));
                    if (sj > 0) raw_s += static_cast<double>(sj) * std::log(2.0 * std::max(1.0 - phat_s, 1e-12));
                    llr_s3 = (si > sj) ? raw_s : -raw_s;
                }

                const double llr_tot = llr_pe + llr_s3 + s_llr;
                double eff_rate_i = 0.0, eff_rate_j = 0.0;
                if (N_pe == 0 && N_s > 0) {
                    eff_rate_i = static_cast<double>(si) * cov_penalty[i];
                    eff_rate_j = static_cast<double>(sj) * cov_penalty[j];
                } else {
                    eff_rate_i = (wi / Ai + 3.0 * static_cast<double>(si) / mu_safe) * cov_penalty[i];
                    eff_rate_j = (wj / Aj + 3.0 * static_cast<double>(sj) / mu_safe) * cov_penalty[j];
                }

                if (eff_rate_i <= eff_rate_j) return false;
                if (eff_rate_i < req_ratio * eff_rate_j) return false;
                if (llr_tot < req_llr) return false;
                if (N_pe > 0 && N_s == 0) {
                    // Guard against tail-weight distortion flipping an unfavorable integer rate ratio
                    if (r_i * cov_penalty[i] < req_ratio * r_j * cov_penalty[j]) return false;
                }
                return true;
            };

            size_t winner = SIZE_MAX;
            int winner_cnt = 0;
            for (size_t i = 0; i < nc; ++i) {
                if (cov_conflict[i] || eff_tot_ev[i] <= 0) continue;
                double local_cov = std::min(anchor_cov, cand_covs[i] > 0.0 ? cand_covs[i] : anchor_cov);
                double min_sup = std::clamp(0.05 * local_cov * eff_frac, 3.0, 12.0);
                int req_ev = std::max(2, static_cast<int>(std::ceil(min_sup)));
                if (eff_tot_ev[i] < req_ev) continue;

                bool beats_all = true;
                for (size_t j = 0; j < nc; ++j) {
                    if (j == i) continue;
                    if (!pairwise_beats(i, j)) { beats_all = false; break; }
                }
                if (beats_all) {
                    winner = i;
                    winner_cnt++;
                }
            }
            if (winner_cnt != 1 || winner == SIZE_MAX) return OrientNode{UINT32_MAX, 0};

            out_cross_ev = eff_tot_ev[winner];
            if (curr_is_rep) {
                int& sp_slot = repeat_support_pairs[curr.u];
                if (out_cross_ev > sp_slot) sp_slot = out_cross_ev;
            }
            return cands[winner];
        };

        auto is_anchor_seed = [&](uint32_t u) -> bool {
            if (!g.nodes[u].active || g.nodes[u].is_circular) return false;
            if (g.nodes[u].seq.size() < static_cast<size_t>(std::max(g.k + 20, 180))) return false;
            if (u < is_multi_copy.size() && is_multi_copy[u]) return false;
            return !is_repeat_node(u);
        };

        // Step 2: Bidirectional path extension from anchor seeds (sorted longest first)
        std::vector<uint32_t> seeds;
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (is_anchor_seed(u)) seeds.push_back(u);
        }
        std::sort(seeds.begin(), seeds.end(), [&](uint32_t a, uint32_t b) {
            return g.nodes[a].seq.size() > g.nodes[b].seq.size();
        });

        struct PathRec {
            std::vector<OrientNode> nodes;
            bool is_circular = false;
        };

        auto extend_dir = [&](OrientNode start, bool& hit_circ) -> std::vector<OrientNode> {
            hit_circ = false;
            std::vector<OrientNode> P = {start};
            std::vector<double> end_pos = {static_cast<double>(g.nodes[start.u].seq.size())};
            std::unordered_map<uint64_t, int> visit_cnt;
            visit_cnt[pkey(start)] = 1;
            const size_t max_steps = std::max<size_t>(200u, g.nodes.size() * 2u);

            while (P.size() < max_steps) {
                OrientNode curr = P.back();
                int od = g.out_deg(curr);
                if (od == 0) break;
                OrientNode nxt{UINT32_MAX, 0};
                if (od == 1) {
                    nxt = g.outs(curr)[0];
                    // Do not blindly step into a non-repeat convergence node (whose rc is a branch point)
                    if (g.in_deg(nxt) >= 2 && !is_repeat_node(nxt.u)) {
                        std::vector<OrientNode> chain = {nxt};
                        std::unordered_set<uint64_t> seen_chain;
                        seen_chain.insert(pkey(nxt));
                        double acc_bp = static_cast<double>(g.nodes[nxt.u].seq.size());
                        OrientNode cur_c = nxt;
                        while (chain.size() < 24u && acc_bp < max_back_win) {
                            if (g.out_deg(cur_c) != 1) break;
                            OrientNode dn = g.outs(cur_c)[0];
                            if (!g.nodes[dn.u].active || g.nodes[dn.u].is_circular) break;
                            if (!seen_chain.insert(pkey(dn)).second) break;
                            double step_c = static_cast<double>(g.nodes[dn.u].seq.size() > ol ? g.nodes[dn.u].seq.size() - ol : 1u);
                            if (acc_bp + step_c > max_back_win) break;
                            acc_bp += step_c;
                            chain.push_back(dn);
                            cur_c = dn;
                        }
                        std::vector<OrientNode> rev_p;
                        std::vector<double> rev_e;
                        rev_p.reserve(chain.size());
                        rev_e.reserve(chain.size());
                        double run_e = 0.0;
                        for (int ci = static_cast<int>(chain.size()) - 1; ci >= 0; --ci) {
                            OrientNode rn = chain[static_cast<size_t>(ci)].rc();
                            double st = rev_p.empty()
                                ? static_cast<double>(g.nodes[rn.u].seq.size())
                                : static_cast<double>(g.nodes[rn.u].seq.size() > ol ? g.nodes[rn.u].seq.size() - ol : 1u);
                            run_e += st;
                            rev_p.push_back(rn);
                            rev_e.push_back(run_e);
                        }
                        int rcev = 0;
                        OrientNode r_nxt = decide_next(rev_p, rev_e, rcev);
                        if (r_nxt != curr.rc()) {
                            while (P.size() > 1u && is_repeat_node(P.back().u)) {
                                P.pop_back();
                                end_pos.pop_back();
                            }
                            break;
                        }
                    }
                } else {
                    int cev = 0;
                    nxt = decide_next(P, end_pos, cev);
                    if (nxt.u == UINT32_MAX) {
                        // Trim trailing unresolved repeat/shared nodes so duplications do not bloat output
                        while (P.size() > 1u && is_repeat_node(P.back().u)) {
                            P.pop_back();
                            end_pos.pop_back();
                        }
                        break;
                    }
                }
                if (nxt == start && P.size() >= 2u) {
                    hit_circ = true;
                    break;
                }
                uint64_t nk = pkey(nxt);
                int vc = visit_cnt[nk];
                // Allow directed inverted repeats (R and rc(R)) freely; cap tandem self-loops at < 4 copies
                // Drive repeat visit budget from the solved integer copy-number flow
                int r_cap = (nxt.u < int_copy.size()) ? std::max(2, int_copy[nxt.u] + 1) : 4;
                int max_v = (nxt == curr) ? std::max(3, r_cap) : (is_repeat_node(nxt.u) ? r_cap : 2);
                if (vc >= max_v) {
                    while (P.size() > 1u && is_repeat_node(P.back().u)) {
                        P.pop_back();
                        end_pos.pop_back();
                    }
                    break;
                }
                double step = static_cast<double>(g.nodes[nxt.u].seq.size() > ol ? g.nodes[nxt.u].seq.size() - ol : 1u);
                P.push_back(nxt);
                end_pos.push_back(end_pos.back() + step);
                visit_cnt[nk] = vc + 1;
            }
            return P;
        };

        // Reverse symmetry verification across every resolved branching transition
        auto verify_reverse_symmetry = [&](const std::vector<OrientNode>& P, bool is_circ) -> std::vector<OrientNode> {
            if (P.size() < 3u) return P;
            std::vector<OrientNode> verified;
            verified.reserve(P.size());
            verified.push_back(P[0]);

            for (size_t i = 1; i < P.size(); ++i) {
                OrientNode prev = P[i - 1];
                OrientNode cur = P[i];
                if (g.out_deg(prev) >= 2) {
                    // Build reverse tail window ending at cur.rc() from up to 64 suffix nodes (matching forward W=64)
                    double acc_bp = 0.0;
                    std::vector<size_t> suf_idx;
                    const size_t max_win_nodes = is_circ ? std::min<size_t>(P.size(), 64u) : std::min<size_t>(P.size() - i, 64u);
                    for (size_t step_cnt = 0; step_cnt < max_win_nodes; ++step_cnt) {
                        size_t j = is_circ ? ((i + step_cnt) % P.size()) : (i + step_cnt);
                        if (step_cnt > 0u && j == i) break;
                        double step = (step_cnt == 0u)
                            ? static_cast<double>(g.nodes[P[j].u].seq.size())
                            : static_cast<double>(g.nodes[P[j].u].seq.size() > ol ? g.nodes[P[j].u].seq.size() - ol : 1u);
                        if (step_cnt > 0u && acc_bp + step > max_back_win) break;
                        acc_bp += step;
                        suf_idx.push_back(j);
                    }
                    std::vector<OrientNode> ext_nodes;
                    if (!is_circ && !suf_idx.empty() && acc_bp < max_back_win) {
                        // 对称外扩：当 P[i..] 不足 max_back_win 时，沿唯一单拷贝出边链外扩（严禁跨越分支）
                        std::unordered_set<uint32_t> seen_ext;
                        for (size_t si : suf_idx) seen_ext.insert(P[si].u);
                        OrientNode cur_tail = P[suf_idx.back()];
                        while (suf_idx.size() + ext_nodes.size() < 64u && acc_bp < max_back_win) {
                            if (g.out_deg(cur_tail) != 1) break;
                            OrientNode dn = g.outs(cur_tail)[0];
                            if (dn.u >= g.nodes.size() || !g.nodes[dn.u].active || g.nodes[dn.u].is_circular) break;
                            if (is_repeat_node(dn.u) || g.in_deg(dn) != 1) break;
                            if (!seen_ext.insert(dn.u).second) break;
                            double step = static_cast<double>(g.nodes[dn.u].seq.size() > ol ? (g.nodes[dn.u].seq.size() - ol) : 1u);
                            if (acc_bp + step > max_back_win) break;
                            acc_bp += step;
                            ext_nodes.push_back(dn);
                            cur_tail = dn;
                        }
                    }
                    std::vector<OrientNode> rev_p;
                    std::vector<double> rev_e;
                    rev_p.reserve(ext_nodes.size() + suf_idx.size() + 1u);
                    rev_e.reserve(ext_nodes.size() + suf_idx.size() + 1u);
                    double run_e = 0.0;
                    for (int k_i = static_cast<int>(ext_nodes.size()) - 1; k_i >= 0; --k_i) {
                        OrientNode rn = ext_nodes[static_cast<size_t>(k_i)].rc();
                        double st = rev_p.empty()
                            ? static_cast<double>(g.nodes[rn.u].seq.size())
                            : static_cast<double>(g.nodes[rn.u].seq.size() > ol ? g.nodes[rn.u].seq.size() - ol : 1u);
                        run_e += st;
                        rev_p.push_back(rn);
                        rev_e.push_back(run_e);
                    }
                    for (int k_i = static_cast<int>(suf_idx.size()) - 1; k_i >= 0; --k_i) {
                        OrientNode rn = P[suf_idx[static_cast<size_t>(k_i)]].rc();
                        double st = rev_p.empty()
                            ? static_cast<double>(g.nodes[rn.u].seq.size())
                            : static_cast<double>(g.nodes[rn.u].seq.size() > ol ? g.nodes[rn.u].seq.size() - ol : 1u);
                        run_e += st;
                        rev_p.push_back(rn);
                        rev_e.push_back(run_e);
                    }

                    bool ok = true;
                    if (g.out_deg(cur.rc()) >= 2) {
                        int rcev = 0;
                        OrientNode r_nxt = decide_next(rev_p, rev_e, rcev);
                        if (r_nxt != prev.rc()) {
                            bool short_deadend_ok = false;
                            if (!is_circ && r_nxt.u == UINT32_MAX && acc_bp < 0.6 * rps.ins.mu && i >= 2u) {
                                auto it3 = sub3.find(Sub3Key{pkey(P[i - 2u]), pkey(prev), pkey(cur)});
                                if (it3 != sub3.end() && it3->second >= 2u) short_deadend_ok = true;
                            }
                            if (!short_deadend_ok) ok = false;
                        }
                    } else if (i >= 2 && is_repeat_node(prev.u) && g.out_deg(prev.rc()) >= 2) {
                        OrientNode back_n = prev.rc();
                        double st = static_cast<double>(g.nodes[back_n.u].seq.size() > ol ? g.nodes[back_n.u].seq.size() - ol : 1u);
                        rev_p.push_back(back_n);
                        rev_e.push_back(run_e + st);
                        int rcev = 0;
                        OrientNode r_nxt = decide_next(rev_p, rev_e, rcev);
                        if (r_nxt != P[i - 2].rc()) {
                            bool short_sub3_ok = false;
                            if (r_nxt.u == UINT32_MAX && g.nodes[prev.u].seq.size() <= 200u) {
                                auto it3 = sub3.find(Sub3Key{pkey(P[i - 2]), pkey(prev), pkey(cur)});
                                if (it3 != sub3.end() && it3->second >= 2u) short_sub3_ok = true;
                            }
                            if (!short_sub3_ok) ok = false;
                        }
                    }
                    if (!ok) {
                        while (verified.size() > 1u && is_repeat_node(verified.back().u)) verified.pop_back();
                        break;
                    }
                }
                verified.push_back(cur);
            }
            (void)is_circ;
            return verified;
        };

        auto rev_nodes = [](const std::vector<OrientNode>& v) -> std::vector<OrientNode> {
            std::vector<OrientNode> r;
            r.reserve(v.size());
            for (int i = static_cast<int>(v.size()) - 1; i >= 0; --i) {
                r.push_back(v[static_cast<size_t>(i)].rc());
            }
            return r;
        };

        std::vector<PathRec> all_paths;
        std::vector<uint8_t> anchor_covered(g.nodes.size(), 0u);
        for (uint32_t su : seeds) {
            if (anchor_covered[su]) continue;
            bool circ_f = false, circ_b = false;
            auto fwd = extend_dir(OrientNode{su, 0}, circ_f);
            if (circ_f) {
                auto vf = verify_reverse_symmetry(fwd, true);
                if (vf.size() == fwd.size()) {
                    for (const auto& n : vf) if (is_anchor_seed(n.u)) anchor_covered[n.u] = 1u;
                    all_paths.push_back({std::move(vf), true});
                    continue;
                }
            }
            auto bwd = extend_dir(OrientNode{su, 1}, circ_b);
            auto vf_fwd = verify_reverse_symmetry(fwd, false);
            auto vf_bwd = verify_reverse_symmetry(bwd, false);

            std::vector<OrientNode> full;
            full.reserve(vf_bwd.size() + vf_fwd.size());
            for (int i = static_cast<int>(vf_bwd.size()) - 1; i >= 1; --i) {
                full.push_back(vf_bwd[static_cast<size_t>(i)].rc());
            }
            for (const auto& n : vf_fwd) full.push_back(n);

            // 短种子背靠背焊接前执行跨种子双向对称性复核，防伪单拷贝或短种子串联左翼与右翼
            bool seed_weld_ok = true;
            if (vf_bwd.size() > 1u && vf_fwd.size() > 1u &&
                g.nodes[su].seq.size() < static_cast<size_t>(max_back_win)) {
                const size_t su_idx = vf_bwd.size() - 1u;
                size_t left_i = su_idx;
                double l_bp = 0.0;
                while (left_i > 0u && l_bp < 2.0 * max_back_win && (su_idx - left_i) < 64u) {
                    --left_i;
                    size_t nl = g.nodes[full[left_i].u].seq.size();
                    l_bp += static_cast<double>(nl > ol ? (nl - ol) : 1u);
                }
                size_t right_j = su_idx + 1u;
                double r_bp = 0.0;
                while (right_j < full.size() && r_bp < 2.0 * max_back_win && (right_j - (su_idx + 1u)) < 64u) {
                    size_t nl = g.nodes[full[right_j].u].seq.size();
                    r_bp += static_cast<double>(nl > ol ? (nl - ol) : 1u);
                    ++right_j;
                }
                std::vector<OrientNode> seed_win(
                    full.begin() + static_cast<ptrdiff_t>(left_i),
                    full.begin() + static_cast<ptrdiff_t>(right_j)
                );
                if (verify_reverse_symmetry(seed_win, false).size() != seed_win.size() ||
                    verify_reverse_symmetry(rev_nodes(seed_win), false).size() != seed_win.size()) {
                    seed_weld_ok = false;
                }
            }

            if (seed_weld_ok) {
                for (const auto& n : full) if (is_anchor_seed(n.u)) anchor_covered[n.u] = 1u;
                all_paths.push_back({std::move(full), false});
            } else {
                auto bwd_oriented = rev_nodes(vf_bwd);
                for (const auto& n : vf_fwd) if (is_anchor_seed(n.u)) anchor_covered[n.u] = 1u;
                for (const auto& n : bwd_oriented) if (is_anchor_seed(n.u)) anchor_covered[n.u] = 1u;
                all_paths.push_back({std::move(vf_fwd), false});
                all_paths.push_back({std::move(bwd_oriented), false});
            }
        }

        // Stage A: 仅允许在非 is_multi_copy 真单拷贝节点上执行互为唯一最优重叠合并，并复核接缝对称性
        auto is_true_single_copy = [&](uint32_t u) -> bool {
            if (u >= g.nodes.size() || !g.nodes[u].active) return false;
            if (u < is_multi_copy.size() && is_multi_copy[u]) return false;
            return !is_repeat_node(u);
        };
        auto can_merge_seq = [&](const std::vector<OrientNode>& a, const std::vector<OrientNode>& b, size_t lov) -> bool {
            // 严禁 is_multi_copy 节点充当合并锚点：重叠区至少包含 1 个真单拷贝节点
            bool has_single_ov = false;
            for (size_t t = 0; t < lov; ++t) {
                if (is_true_single_copy(b[t].u)) { has_single_ov = true; break; }
            }
            if (!has_single_ov) return false;
            // 接缝双向对称复核：截取重叠区两侧各 2*max_back_win 局部窗口，复用 verify_reverse_symmetry 正反向检验
            double ov_span = static_cast<double>(g.nodes[b[0].u].seq.size());
            for (size_t t = 1u; t < lov; ++t) {
                size_t tl = g.nodes[b[t].u].seq.size();
                ov_span += static_cast<double>(tl > ol ? (tl - ol) : 0u);
            }
            if (ov_span < max_back_win) {
                const size_t ov_start = a.size() - lov;
                size_t left_i = ov_start;
                double l_bp = 0.0;
                while (left_i > 0u && l_bp < 2.0 * max_back_win && (ov_start - left_i) < 64u) {
                    --left_i;
                    size_t nl = g.nodes[a[left_i].u].seq.size();
                    l_bp += static_cast<double>(nl > ol ? (nl - ol) : 1u);
                }
                size_t right_j = lov;
                double r_bp = 0.0;
                while (right_j < b.size() && r_bp < 2.0 * max_back_win && (right_j - lov) < 64u) {
                    size_t nl = g.nodes[b[right_j].u].seq.size();
                    r_bp += static_cast<double>(nl > ol ? (nl - ol) : 1u);
                    ++right_j;
                }
                std::vector<OrientNode> seam_win(a.begin() + static_cast<ptrdiff_t>(left_i), a.end());
                seam_win.insert(
                    seam_win.end(),
                    b.begin() + static_cast<ptrdiff_t>(lov),
                    b.begin() + static_cast<ptrdiff_t>(right_j)
                );
                if (verify_reverse_symmetry(seam_win, false).size() != seam_win.size()) return false;
                auto seam_rev = rev_nodes(seam_win);
                if (verify_reverse_symmetry(seam_rev, false).size() != seam_rev.size()) return false;
            }
            std::unordered_map<uint32_t, int> nr_cnt;
            std::unordered_map<uint64_t, int> rep_cnt;
            auto count_node = [&](OrientNode nd) -> bool {
                if (!is_repeat_node(nd.u)) {
                    if (++nr_cnt[nd.u] >= 2) return false;
                } else {
                    int r_cap = (nd.u < int_copy.size()) ? std::max(3, int_copy[nd.u] + 1) : 4;
                    if (++rep_cnt[pkey(nd)] > r_cap) return false;
                }
                return true;
            };
            for (const auto& nd : a) if (!count_node(nd)) return false;
            for (size_t t = lov; t < b.size(); ++t) if (!count_node(b[t])) return false;
            return true;
        };

        auto find_best_ov = [&](const std::vector<OrientNode>& A, const std::vector<OrientNode>& B, size_t& out_ov, bool& out_rev) -> bool {
            out_ov = 0;
            out_rev = false;
            auto B_rev = rev_nodes(B);
            auto try_dir = [&](const std::vector<OrientNode>& cand, bool is_r) {
                size_t max_ov = std::min(A.size(), cand.size());
                for (size_t lov = max_ov; lov >= 1u; --lov) {
                    if (lov <= out_ov) break;
                    bool match = true;
                    for (size_t t = 0; t < lov; ++t) {
                        if (A[A.size() - lov + t] != cand[t]) { match = false; break; }
                    }
                    if (match && can_merge_seq(A, cand, lov)) {
                        out_ov = lov;
                        out_rev = is_r;
                        break;
                    }
                }
            };
            try_dir(B, false);
            try_dir(B_rev, true);
            return out_ov > 0u;
        };

        for (int round = 0; round < 16; ++round) {
            const size_t np = all_paths.size();
            // 计算每条活跃路径右端唯一最优后继 (reciprocal unique overlap)
            std::vector<size_t> best_next(np, SIZE_MAX);
            std::vector<size_t> best_next_ov(np, 0u);
            std::vector<bool> best_next_rev(np, false);
            std::vector<int> best_next_cnt(np, 0);
            for (size_t i = 0; i < np; ++i) {
                if (all_paths[i].nodes.empty() || all_paths[i].is_circular) continue;
                for (size_t j = 0; j < np; ++j) {
                    if (i == j || all_paths[j].nodes.empty() || all_paths[j].is_circular) continue;
                    size_t ov = 0;
                    bool is_r = false;
                    if (!find_best_ov(all_paths[i].nodes, all_paths[j].nodes, ov, is_r)) continue;
                    if (ov > best_next_ov[i]) {
                        best_next_ov[i] = ov;
                        best_next[i] = j;
                        best_next_rev[i] = is_r;
                        best_next_cnt[i] = 1;
                    } else if (ov == best_next_ov[i]) {
                        best_next_cnt[i]++;
                    }
                }
            }
            bool merged_any = false;
            std::vector<uint8_t> used_round(np, 0u);
            for (size_t i = 0; i < np; ++i) {
                if (used_round[i] || all_paths[i].nodes.empty() || all_paths[i].is_circular) continue;
                size_t j = best_next[i];
                if (j == SIZE_MAX || best_next_cnt[i] != 1 || used_round[j]) continue;
                if (all_paths[j].nodes.empty() || all_paths[j].is_circular) continue;
                // 互为唯一最优校验：检查 j 的反向左端是否也唯一最优指向 i
                auto j_oriented = best_next_rev[i] ? rev_nodes(all_paths[j].nodes) : all_paths[j].nodes;
                auto j_rc = rev_nodes(j_oriented);
                size_t rev_best_idx = SIZE_MAX;
                size_t rev_best_ov = 0;
                int rev_best_cnt = 0;
                for (size_t k_p = 0; k_p < np; ++k_p) {
                    if (k_p == j || all_paths[k_p].nodes.empty() || all_paths[k_p].is_circular) continue;
                    size_t ov = 0;
                    bool ir = false;
                    if (!find_best_ov(j_rc, all_paths[k_p].nodes, ov, ir)) continue;
                    if (ov > rev_best_ov) {
                        rev_best_ov = ov;
                        rev_best_idx = k_p;
                        rev_best_cnt = 1;
                    } else if (ov == rev_best_ov) {
                        rev_best_cnt++;
                    }
                }
                if (rev_best_idx != i || rev_best_cnt != 1) continue;
                all_paths[i].nodes.insert(
                    all_paths[i].nodes.end(),
                    j_oriented.begin() + static_cast<ptrdiff_t>(best_next_ov[i]),
                    j_oriented.end()
                );
                all_paths[j].nodes.clear();
                used_round[i] = 1u;
                used_round[j] = 1u;
                merged_any = true;
            }
            if (!merged_any) break;
        }
        // Detect paths closed into a circle after stitching
        for (auto& pr : all_paths) {
            if (!pr.is_circular && pr.nodes.size() >= 3u && pr.nodes.front() == pr.nodes.back()) {
                bool has_nr = false;
                for (size_t t = 0; t + 1 < pr.nodes.size(); ++t) {
                    if (!is_repeat_node(pr.nodes[t].u)) { has_nr = true; break; }
                }
                if (has_nr) {
                    pr.nodes.pop_back();
                    pr.is_circular = true;
                }
            }
        }

        // Stage B: 多节点主干按序列跨度 path_bp 严格优先，仅将孤立单节点 (size==1) 置于多节点路径之后，
        // 杜绝短跨重复次级支路抢先占用 emitted_unique 腰斩局部展开后的百万碱基级连续主干
        auto path_bp = [&](const PathRec& pr) -> size_t {
            if (pr.nodes.empty()) return 0u;
            size_t len = g.nodes[pr.nodes[0].u].seq.size();
            for (size_t i = 1; i < pr.nodes.size(); ++i) {
                size_t nl = g.nodes[pr.nodes[i].u].seq.size();
                if (nl > ol) len += nl - ol;
            }
            return len;
        };
        auto crosses_repeat = [&](const PathRec& pr) -> bool {
            if (pr.nodes.size() < 3u) return false;
            for (size_t i = 1u; i + 1u < pr.nodes.size(); ++i) {
                if (is_repeat_node(pr.nodes[i].u)) return true;
            }
            return false;
        };
        std::sort(all_paths.begin(), all_paths.end(), [&](const PathRec& a, const PathRec& b) {
            if (a.is_circular != b.is_circular) return a.is_circular;
            const bool ma = (a.nodes.size() >= 2u);
            const bool mb = (b.nodes.size() >= 2u);
            if (ma != mb) return ma;
            const size_t la = path_bp(a), lb = path_bp(b);
            if (la != lb) return la > lb;
            const bool ca = crosses_repeat(a);
            const bool cb = crosses_repeat(b);
            if (ca != cb) return ca;
            return a.nodes.size() > b.nodes.size();
        });

        std::vector<uint8_t> emitted_unique(g.nodes.size(), 0u);
        std::vector<PathRec> dedup_paths;
        dedup_paths.reserve(all_paths.size());
        for (auto& pr : all_paths) {
            if (pr.nodes.empty()) continue;
            if (pr.is_circular) {
                bool conflict = false;
                bool has_nr = false;
                for (const auto& nd : pr.nodes) {
                    if (!is_repeat_node(nd.u)) {
                        has_nr = true;
                        if (emitted_unique[nd.u]) { conflict = true; break; }
                    }
                }
                if (has_nr && !conflict) {
                    for (const auto& nd : pr.nodes) {
                        if (!is_repeat_node(nd.u)) emitted_unique[nd.u] = 1u;
                    }
                    dedup_paths.push_back(std::move(pr));
                    continue;
                }
                pr.is_circular = false;
            }
            // Split path at already-owned non-repeat nodes; emit remaining maximal sub-segments
            size_t n = pr.nodes.size();
            size_t s = 0;
            while (s < n) {
                while (s < n && !is_repeat_node(pr.nodes[s].u) && emitted_unique[pr.nodes[s].u]) s++;
                size_t e = s;
                while (e < n && (is_repeat_node(pr.nodes[e].u) || !emitted_unique[pr.nodes[e].u])) e++;
                // Trim leading/trailing repeat nodes from conflict-split segments
                size_t ts = s, te = e;
                while (ts < te && is_repeat_node(pr.nodes[ts].u)) ts++;
                while (te > ts && is_repeat_node(pr.nodes[te - 1].u)) te--;
                bool has_new_nr = false;
                for (size_t t = ts; t < te; ++t) {
                    if (!is_repeat_node(pr.nodes[t].u) && !emitted_unique[pr.nodes[t].u]) {
                        has_new_nr = true;
                        break;
                    }
                }
                if (has_new_nr) {
                    std::vector<OrientNode> seg(
                        pr.nodes.begin() + static_cast<ptrdiff_t>(ts),
                        pr.nodes.begin() + static_cast<ptrdiff_t>(te)
                    );
                    for (const auto& nd : seg) {
                        if (!is_repeat_node(nd.u)) emitted_unique[nd.u] = 1u;
                    }
                    dedup_paths.push_back({std::move(seg), false});
                }
                s = e;
            }
        }

        // Track repeat resolution stats & node coverage
        std::vector<uint8_t> node_in_path(g.nodes.size(), 0u);
        std::unordered_set<uint32_t> resolved_repeat_nodes;
        for (const auto& pr : dedup_paths) {
            for (size_t i = 0; i < pr.nodes.size(); ++i) {
                uint32_t u = pr.nodes[i].u;
                node_in_path[u] = 1u;
                if (is_repeat_node(u) && i > 0 && i + 1 < pr.nodes.size()) {
                    resolved_repeat_nodes.insert(u);
                }
            }
        }

        // Populate per-repeat diagnostics and total spanning support pairs
        int total_span_pairs = 0;
        int n_res_init = 0;
        rep.nodes.clear();
        rep.nodes.reserve(init_repeats.size());
        for (const auto& ir : init_repeats) {
            bool is_res = (resolved_repeat_nodes.count(ir.u) > 0u) || (ir.u < g.nodes.size() && !g.nodes[ir.u].active);
            if (is_res) n_res_init++;
            int sup = 0;
            auto it_sp = repeat_support_pairs.find(ir.u);
            if (it_sp != repeat_support_pairs.end()) {
                sup = it_sp->second;
            } else if (is_res) {
                // Only fall back to dominant single-path 3-node read threading on resolved repeats;
                // never report conflicting bidirectional sub3 traffic as single-path support on unresolved nodes.
                uint32_t best_sub3 = 0u;
                for (const auto& kv : sub3) {
                    if (static_cast<uint32_t>(kv.first.b >> 1) == ir.u && kv.second > best_sub3) {
                        best_sub3 = kv.second;
                    }
                }
                sup = static_cast<int>(best_sub3);
            }
            total_span_pairs += sup;
            RepeatNodeReport nd;
            nd.unitig_id = ir.u;
            nd.length = ir.length;
            nd.in_deg = ir.in_deg;
            nd.out_deg = ir.out_deg;
            nd.resolved = is_res;
            if (is_res) {
                nd.reason = "resolved_by_pe_or_subpath";
            } else if (ir.length > static_cast<size_t>(rps.ins.p99)) {
                nd.reason = "repeat_exceeds_insert_p99";
            } else {
                nd.reason = "insufficient_unique_support";
            }
            nd.supporting_pairs = sup;
            rep.nodes.push_back(std::move(nd));
        }
        rep.n_resolved_repeats = n_res_init;
        rep.n_spanning_pairs = total_span_pairs;

        // Preserve any active nodes not covered by any emitted path
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active) continue;
            if (!node_in_path[u]) {
                dedup_paths.push_back({{OrientNode{u, 0}}, g.nodes[u].is_circular});
            }
        }
        all_paths.swap(dedup_paths);

        // Deduplicate subpaths strictly contained inside longer paths
        auto materialize = [&](const PathRec& pr) -> Unitig {
            Unitig u;
            if (pr.nodes.empty()) return u;
            size_t total_len = g.nodes[pr.nodes[0].u].seq.size();
            double wsum = 0.0, cwsum = 0.0;
            for (size_t i = 0; i < pr.nodes.size(); ++i) {
                const auto& nd = g.nodes[pr.nodes[i].u];
                double w = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nd.seq.size()) - static_cast<ptrdiff_t>(ol)));
                wsum += w;
                cwsum += nd.cov * w;
                if (i > 0 && nd.seq.size() > ol) total_len += nd.seq.size() - ol;
            }
            u.seq.reserve(total_len);
            g.append_orient_seq(u.seq, pr.nodes[0], 0u);
            for (size_t i = 1; i < pr.nodes.size(); ++i) {
                if (g.nodes[pr.nodes[i].u].seq.size() >= ol) {
                    g.append_orient_seq(u.seq, pr.nodes[i], ol);
                }
            }
            if (pr.is_circular && pr.nodes.size() >= 2u && u.seq.size() > ol) {
                // Trim closing overlap back to start
                u.seq.resize(u.seq.size() - ol);
            }
            u.cov = (wsum > 0.0) ? (cwsum / wsum) : g.nodes[pr.nodes[0].u].cov;
            u.is_circular = pr.is_circular && u.seq.size() >= 500u;
            u.active = true;
            return u;
        };

        std::vector<Unitig> out_unitigs;
        out_unitigs.reserve(all_paths.size());
        for (size_t i = 0; i < all_paths.size(); ++i) {
            if (all_paths[i].nodes.empty()) continue;
            Unitig u = materialize(all_paths[i]);
            if (!u.seq.empty()) {
                u.id = static_cast<uint32_t>(out_unitigs.size());
                out_unitigs.push_back(std::move(u));
            }
        }

        // Write resolved unitigs back to graph as clean components
        g.nodes = std::move(out_unitigs);
        g.out_adj.assign(g.nodes.size() * 2u, {});

        rep.n_unresolved_repeats = std::max(0, rep.n_repeat_nodes - rep.n_resolved_repeats);
        rep.status = (rep.n_unresolved_repeats == 0) ? "FULLY_RESOLVABLE" : "IDENTIFIABILITY_LIMIT";
        return rep;
    }
};

// ---------------------------------------------------------------------------
// 4. Post-assembly unified ov >= 0 (including 0 bp blunt) dual-evidence ML circularizer
// ---------------------------------------------------------------------------
inline size_t verify_and_close_circular_contigs(
    std::vector<Unitig>& unitigs,
    int k,
    const ReadPairPool* pool,
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const InsertDist& ins
) {
    if (unitigs.empty()) return 0;
    const bool use_pool = (pool != nullptr && pool->loaded && pool->has_r2 && pool->pair_count() > 0);
    const bool has_r2 = use_pool || (!fq2.empty() && fq2 != "-");
    if (!has_r2) return 0;

    static constexpr size_t NO_JSLOT = std::numeric_limits<size_t>::max();
    static constexpr uint32_t DUP_MARK = UINT32_MAX;
    struct CandCirc {
        size_t uidx = 0;
        size_t ovlp = 0;       // >= 15 for long self-overlap path; 0 for Stage 2 ML over [0, 14]
        size_t trim_head = 0;  // 0..15 bp terminal glitch trimmed before circular overlap
        size_t trim_tail = 0;  // 0..15 bp terminal glitch trimmed before circular overlap
        size_t jslot = NO_JSLOT;
        bool ov_shared_other = false;
        std::string head_win;
        std::string tail_win;
        std::string jseq;
        size_t j_break = 0;
    };
    std::vector<CandCirc> cands;
    size_t long_ov_cnt = 0u;
    size_t short_cand_cnt = 0u;
    const size_t min_long_ov = 15u;
    const size_t max_trim_cap = 15u;
    const size_t max_ov_cap = 3000u;
    const size_t win_len = std::clamp<size_t>(
        static_cast<size_t>(std::ceil(ins.p99 + 2.5 * ins.sigma)), 1200u, 8000u
    );
    const int64_t max_circ_span = std::max<int64_t>(
        2000, static_cast<int64_t>(std::ceil(ins.p99 + 4.0 * ins.sigma))
    );
    (void)k;

    for (size_t i = 0; i < unitigs.size(); ++i) {
        const auto& u = unitigs[i];
        if (!u.active || u.is_circular || u.seq.size() < 1000u) continue;
        size_t max_ov = std::min(max_ov_cap, u.seq.size() / 4u);
        size_t long_ov = 0u;
        size_t trim_h = 0u;
        size_t trim_t = 0u;
        if (max_ov >= min_long_ov) {
            // Exact suffix-prefix match first (no trim)
            for (size_t ov = max_ov; ov >= min_long_ov; --ov) {
                if (std::memcmp(u.seq.data() + (u.seq.size() - ov), u.seq.data(), ov) == 0) {
                    long_ov = ov;
                    break;
                }
            }
            // Fallback: banded edit distance <= 1 (mismatch or single indel)
            if (long_ov == 0u) {
                std::vector<int> dp_prev, dp_curr;
                std::string_view sv(u.seq);
                for (size_t ov = max_ov; ov >= min_long_ov; --ov) {
                    int ed = banded_edit_distance(
                        sv.substr(sv.size() - ov, ov),
                        sv.substr(0u, ov),
                        1,
                        dp_prev,
                        dp_curr
                    );
                    if (ed <= 1) { long_ov = ov; break; }
                }
            }
            // 末端微毛刺 (<= 15 bp) 裁剪后探测 >= 15 bp 精确首尾重叠（如 TEST 62）
            if (long_ov == 0u) {
                size_t best_ov_t = 0u;
                size_t best_th = 0u, best_tt = 0u;
                for (size_t t_sum = 1u; t_sum <= max_trim_cap && best_ov_t == 0u; ++t_sum) {
                    for (size_t th = 0u; th <= t_sum; ++th) {
                        size_t tt = t_sum - th;
                        if (u.seq.size() <= th + tt + min_long_ov * 2u) continue;
                        size_t core_len = u.seq.size() - th - tt;
                        size_t mo = std::min(max_ov_cap, core_len / 4u);
                        const char* core = u.seq.data() + th;
                        for (size_t ov = mo; ov >= min_long_ov; --ov) {
                            if (ov <= best_ov_t) break;
                            if (std::memcmp(core + (core_len - ov), core, ov) == 0) {
                                best_ov_t = ov;
                                best_th = th;
                                best_tt = tt;
                                break;
                            }
                        }
                    }
                }
                if (best_ov_t >= min_long_ov) {
                    long_ov = best_ov_t;
                    trim_h = best_th;
                    trim_t = best_tt;
                }
            }
        }
        const size_t core_len = u.seq.size() - trim_h - trim_t;
        size_t half_len = core_len / 2u;
        size_t ovlp_clamped = std::min(long_ov, half_len);
        size_t w = std::min(half_len, std::max(win_len, ovlp_clamped + win_len));
        if (w <= ovlp_clamped) continue;
        std::string head_win = u.seq.substr(trim_h, w);
        std::string tail_win = u.seq.substr(trim_h + core_len - w, w);
        std::string jseq;
        size_t j_break = 0u;
        size_t jslot = NO_JSLOT;
        if (long_ov >= min_long_ov) {
            jseq = tail_win + head_win.substr(ovlp_clamped);
            j_break = tail_win.size();
            long_ov_cnt++;
        } else {
            jslot = short_cand_cnt++;
        }
        cands.push_back({i, long_ov, trim_h, trim_t, jslot, false, std::move(head_win), std::move(tail_win), std::move(jseq), j_break});
    }
    if (cands.empty()) return 0;

    std::vector<uint32_t> cand_of_uidx(unitigs.size(), DUP_MARK);
    for (size_t ci = 0; ci < cands.size(); ++ci) cand_of_uidx[cands[ci].uidx] = static_cast<uint32_t>(ci);

    // Detect whether a >=25 bp terminal self-overlap is also present in any other active contig
    // (e.g. a chromosomal segment flanked by two copies of a shared repeat such as IS elements).
    constexpr int CK = 25;
    KmerCodec<uint64_t> codec(CK);
    if (long_ov_cnt > 0u && unitigs.size() > 1u) {
        FlatRobinHoodMap<uint64_t, uint32_t> ov_kmer_owner(4096, 0.72f);
        for (size_t ci = 0; ci < cands.size(); ++ci) {
            const auto& cc = cands[ci];
            if (cc.ovlp < static_cast<size_t>(CK)) continue;
            const std::string& s = cc.head_win;
            size_t lim = std::min(cc.ovlp, s.size());
            size_t max_p = lim - static_cast<size_t>(CK);
            size_t step = std::max<size_t>(1u, max_p / 8u);
            for (size_t p = 0; p <= max_p; p += step) {
                uint64_t km = 0;
                if (!codec.encode(s, p, km)) continue;
                uint64_t rc = codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                const uint32_t* prev = ov_kmer_owner.find(ck);
                if (!prev) {
                    ov_kmer_owner.set(ck, static_cast<uint32_t>(ci));
                } else if (*prev != static_cast<uint32_t>(ci)) {
                    cands[*prev].ov_shared_other = true;
                    cands[ci].ov_shared_other = true;
                }
            }
        }
        if (ov_kmer_owner.size() > 0u) {
            for (size_t ui = 0; ui < unitigs.size(); ++ui) {
                const auto& u = unitigs[ui];
                if (!u.active || u.seq.size() < static_cast<size_t>(CK)) continue;
                uint32_t self_ci = cand_of_uidx[ui];
                uint64_t curr = 0;
                int valid = 0;
                for (size_t i = 0; i < u.seq.size(); ++i) {
                    uint8_t b = char_to_2bit(u.seq[i]);
                    if (b == 0xFF) { curr = 0; valid = 0; continue; }
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid >= CK) {
                        uint64_t rc = codec.rev_comp(curr);
                        uint64_t ck = (curr < rc) ? curr : rc;
                        const uint32_t* owner = ov_kmer_owner.find(ck);
                        if (owner && *owner != self_ci) {
                            cands[*owner].ov_shared_other = true;
                        }
                    }
                }
            }
        }
    }

    // Build DUP_MARK-guarded 25-mer index over candidate head/tail windows (genome-wide repeat masking)
    struct WinLoc { uint32_t cidx; uint32_t pos; uint8_t is_tail; uint8_t is_rc; };
    FlatRobinHoodMap<uint64_t, WinLoc> widx(4096, 0.72f);
    widx.reserve(std::min<size_t>(cands.size() * 2500u, 2000000u));

    auto index_win = [&](uint32_t ci, const std::string& w, uint8_t is_tail, size_t start_off, size_t max_len) {
        size_t lim = std::min(w.size(), max_len);
        if (start_off >= lim) return;
        uint64_t curr = 0, rc = 0;
        int valid = 0;
        for (size_t i = start_off; i < lim; ++i) {
            uint8_t b = char_to_2bit(w[i]);
            if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
            if (valid < CK) {
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid < CK) continue;
                rc = codec.rev_comp(curr);
            } else {
                codec.shift_left_pair(curr, rc, b);
            }
            uint64_t ck = (curr < rc) ? curr : rc;
            uint8_t irc = (curr < rc) ? 0u : 1u;
            uint32_t p = static_cast<uint32_t>(i + 1u - static_cast<size_t>(CK));
            WinLoc* existing = widx.find(ck);
            if (!existing) {
                widx.set(ck, WinLoc{ci, p, is_tail, irc});
            } else if (existing->cidx != ci || existing->is_tail != is_tail) {
                existing->cidx = DUP_MARK;
            } else if (existing->pos != p) {
                existing->cidx = DUP_MARK;
            }
        }
    };
    for (size_t ci = 0; ci < cands.size(); ++ci) {
        const size_t ov = cands[ci].ovlp;
        size_t tail_non_ov = (cands[ci].tail_win.size() > ov)
            ? (cands[ci].tail_win.size() - ov)
            : 0u;
        size_t head_start = (ov >= min_long_ov && cands[ci].ov_shared_other)
            ? std::min(ov, cands[ci].head_win.size())
            : 0u;
        index_win(static_cast<uint32_t>(ci), cands[ci].head_win, 0u, head_start, cands[ci].head_win.size());
        index_win(static_cast<uint32_t>(ci), cands[ci].tail_win, 1u, 0u, tail_non_ov);
    }

    // Build DUP_MARK-guarded junction 25-mer seed index ONLY for long_ov >= 15 candidates
    struct JLoc { uint32_t cidx; uint32_t pos; uint8_t is_rc; };
    FlatRobinHoodMap<uint64_t, JLoc> jidx(2048, 0.72f);
    if (long_ov_cnt > 0u) {
        jidx.reserve(std::min<size_t>(long_ov_cnt * 650u, 1000000u));
        for (size_t ci = 0; ci < cands.size(); ++ci) {
            const auto& cc = cands[ci];
            if (cc.ovlp < min_long_ov) continue;
            size_t j_lo = (cc.j_break > 300u) ? (cc.j_break - 300u) : 0u;
            size_t j_hi = std::min(cc.jseq.size(), cc.j_break + 300u);
            uint64_t curr = 0, rc = 0;
            int valid = 0;
            for (size_t i = j_lo; i < j_hi; ++i) {
                uint8_t b = char_to_2bit(cc.jseq[i]);
                if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
                if (valid < CK) {
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid < CK) continue;
                    rc = codec.rev_comp(curr);
                } else {
                    codec.shift_left_pair(curr, rc, b);
                }
                uint64_t ck = (curr < rc) ? curr : rc;
                uint8_t irc = (curr < rc) ? 0u : 1u;
                uint32_t p = static_cast<uint32_t>(i + 1u - static_cast<size_t>(CK));
                JLoc* existing = jidx.find(ck);
                if (!existing) {
                    jidx.set(ck, JLoc{static_cast<uint32_t>(ci), p, irc});
                } else if (existing->cidx != static_cast<uint32_t>(ci) || existing->pos != p) {
                    existing->cidx = DUP_MARK;
                }
            }
        }
    }

    // 全基因组重复 25-mer 掩蔽：其他 contig 任意位置、及本 contig 非头尾内部区域的共享 25-mer 均标记 DUP_MARK
    for (size_t ui = 0; ui < unitigs.size(); ++ui) {
        const auto& u = unitigs[ui];
        if (!u.active || u.seq.size() < static_cast<size_t>(CK)) continue;
        const uint32_t self_ci = cand_of_uidx[ui];
        const size_t sk_u = static_cast<size_t>(CK);
        auto scan_mask = [&](size_t off, size_t len, bool mask_self_w, bool mask_self_j) {
            if (len < sk_u) return;
            uint64_t curr = 0, rc = 0;
            int valid = 0;
            for (size_t i = 0; i < len; ++i) {
                uint8_t b = char_to_2bit(u.seq[off + i]);
                if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
                if (valid < CK) {
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid < CK) continue;
                    rc = codec.rev_comp(curr);
                } else {
                    codec.shift_left_pair(curr, rc, b);
                }
                uint64_t ck = (curr < rc) ? curr : rc;
                if (WinLoc* wp = widx.find(ck)) {
                    if (wp->cidx != DUP_MARK && (wp->cidx != self_ci || mask_self_w)) {
                        wp->cidx = DUP_MARK;
                    }
                }
                if (long_ov_cnt > 0u) {
                    if (JLoc* jp = jidx.find(ck)) {
                        if (jp->cidx != DUP_MARK && (jp->cidx != self_ci || mask_self_j)) {
                            jp->cidx = DUP_MARK;
                        }
                    }
                }
            }
        };
        if (self_ci == DUP_MARK) {
            scan_mask(0u, u.seq.size(), true, true);
        } else {
            const auto& cc = cands[self_ci];
            const size_t core_len = u.seq.size() - cc.trim_head - cc.trim_tail;
            const size_t hw = cc.head_win.size();
            const size_t tw = cc.tail_win.size();
            // 扫描 head_win 与 tail_win 之外的严格内部区域
            if (core_len > hw + tw) {
                size_t int_st = cc.trim_head + hw;
                size_t int_en = cc.trim_head + core_len - tw;
                if (int_en > int_st) scan_mask(int_st, int_en - int_st, true, true);
            }
            // 对 head_win/tail_win 仅掩蔽与其它 contig 共享的 25-mer（不误掩自身窗口唯一 k-mer）
            scan_mask(cc.trim_head, hw, false, false);
            scan_mask(cc.trim_head + core_len - tw, tw, false, false);
        }
    }

    auto verify_win_mm = [&](std::string_view sv, const WinLoc& loc, bool fwd, int64_t r_st) -> bool {
        const auto& cc = cands[loc.cidx];
        const std::string& w = (loc.is_tail != 0u) ? cc.tail_win : cc.head_win;
        const int64_t ov_lo = std::max<int64_t>(0, r_st);
        const int64_t ov_hi = std::min<int64_t>(static_cast<int64_t>(w.size()), r_st + static_cast<int64_t>(sv.size()));
        if (ov_hi - ov_lo < static_cast<int64_t>(CK)) return false;
        const int max_mm = std::max(1, static_cast<int>((ov_hi - ov_lo) / 50));
        int mm = 0;
        for (int64_t wp = ov_lo; wp < ov_hi; ++wp) {
            size_t si = static_cast<size_t>(wp - r_st);
            char rb = fwd ? sv[si] : BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - si]);
            if (rb != w[static_cast<size_t>(wp)] && ++mm > max_mm) return false;
        }
        return true;
    };

    struct ProbeWHit { WinLoc loc{}; bool fwd = false; int64_t r_st = 0; uint8_t hits = 0; };
    struct ProbeJHit { uint32_t cidx = 0; uint32_t pos = 0; uint16_t r_pos = 0; uint8_t is_rc = 0; uint8_t r_rc = 0; };

    auto map_win_from_hits = [&](std::string_view sv, const std::array<ProbeWHit, 2>& slots, size_t n_slots,
                                 WinLoc& out_loc, bool& out_fwd, int64_t& out_r_start, int64_t& out_r_end) -> bool {
        if (n_slots == 0u) return false;
        size_t order[2] = {0u, 1u};
        if (n_slots == 2u && slots[1].hits > slots[0].hits) { order[0] = 1u; order[1] = 0u; }
        for (size_t k_o = 0u; k_o < n_slots; ++k_o) {
            const auto& sl = slots[order[k_o]];
            if (sl.hits < 2u || sl.loc.cidx == DUP_MARK) continue;
            if (!verify_win_mm(sv, sl.loc, sl.fwd, sl.r_st)) continue;
            out_loc = sl.loc;
            out_fwd = sl.fwd;
            out_r_start = sl.r_st;
            out_r_end = sl.r_st + static_cast<int64_t>(sv.size());
            return true;
        }
        return false;
    };

    // Track up to 2 candidate (cidx, is_tail, fwd) windows so boundary-straddling reads pick the stronger side
    auto map_win = [&](std::string_view sv, WinLoc& out_loc, bool& out_fwd, int64_t& out_r_start, int64_t& out_r_end) -> bool {
        if (sv.size() < static_cast<size_t>(CK)) return false;
        std::array<ProbeWHit, 2> slots{};
        size_t n_slots = 0u;
        for (size_t p = 0; p + static_cast<size_t>(CK) <= sv.size(); p += 10u) {
            uint64_t km = 0;
            if (!codec.encode(sv, p, km)) continue;
            uint64_t rc = codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_rc = (km < rc) ? 0u : 1u;
            const WinLoc* wl = widx.find(ck);
            if (!wl || wl->cidx == DUP_MARK) continue;
            bool fwd = (r_rc == wl->is_rc);
            bool matched = false;
            for (size_t si = 0u; si < n_slots; ++si) {
                if (slots[si].loc.cidx == wl->cidx &&
                    slots[si].loc.is_tail == wl->is_tail &&
                    slots[si].fwd == fwd) {
                    if (slots[si].hits < 255u) slots[si].hits++;
                    matched = true;
                    break;
                }
            }
            if (!matched && n_slots < 2u) {
                int64_t r_st = fwd
                    ? (static_cast<int64_t>(wl->pos) - static_cast<int64_t>(p))
                    : (static_cast<int64_t>(wl->pos + static_cast<uint32_t>(CK) + p) - static_cast<int64_t>(sv.size()));
                slots[n_slots++] = ProbeWHit{*wl, fwd, r_st, 1u};
            }
        }
        return map_win_from_hits(sv, slots, n_slots, out_loc, out_fwd, out_r_start, out_r_end);
    };

    const int n_threads = std::max(1, threads);
    std::vector<std::vector<std::vector<int64_t>>> t_spans(static_cast<size_t>(n_threads), std::vector<std::vector<int64_t>>(cands.size()));
    std::vector<std::vector<std::vector<int64_t>>> t_uniq_spans(static_cast<size_t>(n_threads), std::vector<std::vector<int64_t>>(cands.size()));
    std::vector<std::vector<size_t>> t_direct(static_cast<size_t>(n_threads), std::vector<size_t>(cands.size(), 0u));
    std::vector<std::vector<size_t>> t_full_span(static_cast<size_t>(n_threads), std::vector<size_t>(cands.size(), 0u));
    std::vector<std::vector<size_t>> t_ext_fork(static_cast<size_t>(n_threads), std::vector<size_t>(cands.size(), 0u));
    // 确定性离断口距离优先保留候选 junction reads（消除线程先到先得硬截断偏置）
    static constexpr size_t MAX_JREADS_PER_CONTIG = 2000u;
    struct JReadCand {
        int32_t dist_to_end = 0;
        uint32_t order_key = 0;
        std::string seq;
    };
    std::vector<std::vector<std::vector<JReadCand>>> t_jreads;
    if (short_cand_cnt > 0u) {
        t_jreads.assign(static_cast<size_t>(n_threads), std::vector<std::vector<JReadCand>>(short_cand_cnt));
    }

    auto maybe_collect_jread = [&](std::string_view sv, const WinLoc& loc, bool fwd, int64_t r_st, int64_t r_en, int tid, uint32_t order_key) {
        if (sv.size() < 50u || loc.cidx == DUP_MARK) return;
        const auto& cc = cands[loc.cidx];
        if (cc.jslot == NO_JSLOT) return;
        auto& buf = t_jreads[static_cast<size_t>(tid)][cc.jslot];
        const int64_t tw = static_cast<int64_t>(cc.tail_win.size());
        const int64_t slen = static_cast<int64_t>(sv.size());
        bool overhang_tail = (loc.is_tail != 0u && r_en > tw + 20 && r_st >= tw - 300 - slen);
        bool overhang_head = (loc.is_tail == 0u && r_st < -20 && r_en <= 300 + slen);
        if (!overhang_tail && !overhang_head) return;
        int32_t d_end = overhang_tail
            ? static_cast<int32_t>(std::max<int64_t>(0, tw - r_st))
            : static_cast<int32_t>(std::max<int64_t>(0, r_en));
        if (buf.size() >= MAX_JREADS_PER_CONTIG) {
            // 仅替换最远端候选，确保跨线程无偏
            size_t worst_i = 0u;
            for (size_t i = 1u; i < buf.size(); ++i) {
                if (buf[i].dist_to_end > buf[worst_i].dist_to_end ||
                    (buf[i].dist_to_end == buf[worst_i].dist_to_end && buf[i].order_key > buf[worst_i].order_key)) {
                    worst_i = i;
                }
            }
            if (d_end > buf[worst_i].dist_to_end ||
                (d_end == buf[worst_i].dist_to_end && order_key >= buf[worst_i].order_key)) {
                return;
            }
            buf[worst_i] = JReadCand{d_end, order_key, fwd ? std::string(sv) : rev_comp_str(sv)};
            return;
        }
        buf.push_back(JReadCand{d_end, order_key, fwd ? std::string(sv) : rev_comp_str(sv)});
    };

    auto verify_one_jhit = [&](std::string_view sv, uint32_t ci, uint32_t j_pos, size_t r_pos, uint8_t is_rc, uint8_t r_rc, int tid) -> bool {
        if (ci == DUP_MARK || ci >= cands.size()) return false;
        const auto& cc = cands[ci];
        const size_t jb = cc.j_break;
        bool fwd = (r_rc == is_rc);
        int64_t r_st = fwd
            ? (static_cast<int64_t>(j_pos) - static_cast<int64_t>(r_pos))
            : (static_cast<int64_t>(j_pos + static_cast<uint32_t>(CK) + static_cast<uint32_t>(r_pos)) - static_cast<int64_t>(sv.size()));
        if (r_st < 0) return false;
        size_t ur_st = static_cast<size_t>(r_st);
        size_t ur_en = ur_st + sv.size();
        if (ur_en > cc.jseq.size()) return false;
        if (ur_st + 20u > jb || ur_en < jb + 20u) {
            if (cc.ovlp >= min_long_ov && ur_st + 20u <= jb && ur_en >= jb - cc.ovlp + 20u) {
                int mm_ext = 0;
                if (fwd) {
                    for (size_t i = 0; i < sv.size(); ++i) {
                        if (sv[i] != cc.jseq[ur_st + i]) mm_ext++;
                    }
                } else {
                    for (size_t i = 0; i < sv.size(); ++i) {
                        if (BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - i]) != cc.jseq[ur_st + i]) mm_ext++;
                    }
                }
                if (mm_ext >= 6) {
                    t_ext_fork[static_cast<size_t>(tid)][ci]++;
                    return true;
                }
            }
            return false;
        }
        int mm = 0;
        if (fwd) {
            for (size_t i = 0; i < sv.size(); ++i) {
                if (sv[i] != cc.jseq[ur_st + i]) mm++;
            }
        } else {
            for (size_t i = 0; i < sv.size(); ++i) {
                if (BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - i]) != cc.jseq[ur_st + i]) mm++;
            }
        }
        if (mm <= 1) {
            t_direct[static_cast<size_t>(tid)][ci]++;
            if (ur_st + cc.ovlp + 20u <= jb) {
                t_full_span[static_cast<size_t>(tid)][ci]++;
            }
            return true;
        } else if (mm >= 6 && cc.ovlp >= min_long_ov) {
            t_ext_fork[static_cast<size_t>(tid)][ci]++;
            return true;
        }
        return false;
    };

    auto check_direct_span_from_hits = [&](std::string_view sv, const std::array<ProbeJHit, 4>& jhits, size_t n_jh, int tid) {
        if (long_ov_cnt == 0u || n_jh == 0u || sv.size() < 40u) return;
        std::array<uint32_t, 4> seen_ci{};
        size_t seen_n = 0u;
        for (size_t hi = 0u; hi < n_jh; ++hi) {
            const auto& jh = jhits[hi];
            bool dup = false;
            for (size_t k_s = 0u; k_s < seen_n; ++k_s) {
                if (seen_ci[k_s] == jh.cidx) { dup = true; break; }
            }
            if (dup) continue;
            if (verify_one_jhit(sv, jh.cidx, jh.pos, static_cast<size_t>(jh.r_pos), jh.is_rc, jh.r_rc, tid)) {
                if (seen_n < seen_ci.size()) seen_ci[seen_n++] = jh.cidx;
            }
        }
    };

    auto check_direct_span = [&](std::string_view sv, int tid) {
        if (long_ov_cnt == 0u || sv.size() < 40u || sv.size() < static_cast<size_t>(CK)) return;
        std::array<uint32_t, 4> seen_ci{};
        size_t seen_n = 0;
        for (size_t p = 0; p + static_cast<size_t>(CK) <= sv.size(); p += 15u) {
            uint64_t km = 0;
            if (!codec.encode(sv, p, km)) continue;
            uint64_t rc = codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_rc = (km < rc) ? 0u : 1u;
            const JLoc* jl = jidx.find(ck);
            if (!jl || jl->cidx == DUP_MARK) continue;
            uint32_t ci = jl->cidx;
            bool dup = false;
            for (size_t k_s = 0; k_s < seen_n; ++k_s) {
                if (seen_ci[k_s] == ci) { dup = true; break; }
            }
            if (dup) continue;
            if (verify_one_jhit(sv, ci, jl->pos, p, jl->is_rc, r_rc, tid)) {
                if (seen_n < seen_ci.size()) seen_ci[seen_n++] = ci;
            }
        }
    };

    auto record_circ_pair_span = [&](std::string_view s1, const WinLoc& l1, bool f1, int64_t st1, int64_t en1,
                                     std::string_view s2, const WinLoc& l2, bool f2, int64_t st2, int64_t en2, int tid) {
        if (l1.cidx != l2.cidx || l1.is_tail == l2.is_tail || l1.cidx == DUP_MARK) return;
        auto matches_unique_flank = [&](std::string_view sv, bool is_tail, bool fwd, int64_t r_st, const CandCirc& cand) -> bool {
            const std::string& w = is_tail ? cand.tail_win : cand.head_win;
            const int64_t uniq_lo = is_tail ? 0 : static_cast<int64_t>(cand.ovlp);
            const int64_t uniq_hi = is_tail ? (static_cast<int64_t>(w.size()) - static_cast<int64_t>(cand.ovlp)) : static_cast<int64_t>(w.size());
            const int64_t ov_lo = std::max(r_st, uniq_lo);
            const int64_t ov_hi = std::min(r_st + static_cast<int64_t>(sv.size()), uniq_hi);
            if (ov_hi - ov_lo < 25) return false;
            int mm = 0;
            for (int64_t wp = ov_lo; wp < ov_hi; ++wp) {
                size_t si = static_cast<size_t>(wp - r_st);
                char cb = fwd ? sv[si] : BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - si]);
                if (cb != w[static_cast<size_t>(wp)] && ++mm > 1) return false;
            }
            return true;
        };
        const auto& cc = cands[l1.cidx];
        if (l1.is_tail && f1 && !l2.is_tail && !f2) {
            int64_t span = (static_cast<int64_t>(cc.tail_win.size()) - st1) + en2 - static_cast<int64_t>(cc.ovlp);
            if (span >= 50 && span <= max_circ_span) {
                t_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
                if (cc.ovlp < min_long_ov ||
                    (matches_unique_flank(s1, true, f1, st1, cc) && matches_unique_flank(s2, false, f2, st2, cc))) {
                    t_uniq_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
                }
            }
        } else if (l2.is_tail && f2 && !l1.is_tail && !f1) {
            int64_t span = (static_cast<int64_t>(cc.tail_win.size()) - st2) + en1 - static_cast<int64_t>(cc.ovlp);
            if (span >= 50 && span <= max_circ_span) {
                t_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
                if (cc.ovlp < min_long_ov ||
                    (matches_unique_flank(s2, true, f2, st2, cc) && matches_unique_flank(s1, false, f1, st1, cc))) {
                    t_uniq_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
                }
            }
        }
    };

    auto handle_pair = [&](std::string_view s1, std::string_view s2, int tid, uint32_t order_key) {
        check_direct_span(s1, tid);
        check_direct_span(s2, tid);
        WinLoc l1{}, l2{};
        bool f1 = true, f2 = true;
        int64_t st1 = 0, en1 = 0, st2 = 0, en2 = 0;
        bool ok1 = map_win(s1, l1, f1, st1, en1);
        bool ok2 = map_win(s2, l2, f2, st2, en2);
        if (ok1 && short_cand_cnt > 0u) maybe_collect_jread(s1, l1, f1, st1, en1, tid, order_key << 1);
        if (ok2 && short_cand_cnt > 0u) maybe_collect_jread(s2, l2, f2, st2, en2, tid, (order_key << 1) | 1u);
        if (!ok1 || !ok2) return;
        record_circ_pair_span(s1, l1, f1, st1, en1, s2, l2, f2, st2, en2, tid);
    };

    if (use_pool) {
        const size_t np = pool->pair_count();
        // 2-bit 探针结果透传：收集 jhits 与 whits，解码后直接做碱基校验，不再重查 widx/jidx
        auto probe_circ_slot = [&](size_t slot, std::array<ProbeJHit, 4>& jhits, size_t& n_jh,
                                   std::array<ProbeWHit, 2>& whits, size_t& n_wh, bool& has_w_ok) {
            n_jh = 0u;
            n_wh = 0u;
            has_w_ok = false;
            const size_t rlen = pool->seq_len(slot);
            if (rlen < static_cast<size_t>(CK)) return;
            const uint64_t* n_lo = nullptr;
            const uint64_t* n_hi = nullptr;
            pool->slot_n_range(slot, n_lo, n_hi);
            if (long_ov_cnt > 0u && rlen >= 40u) {
                for (size_t p = 0u; p + static_cast<size_t>(CK) <= rlen && n_jh < jhits.size(); p += 15u) {
                    uint64_t km = 0;
                    if (!pool->encode_kmer_2bit(slot, p, CK, n_lo, n_hi, km)) continue;
                    uint64_t rc = codec.rev_comp(km);
                    uint64_t ck = (km < rc) ? km : rc;
                    uint8_t r_rc = (km < rc) ? 0u : 1u;
                    const JLoc* jl = jidx.find(ck);
                    if (!jl || jl->cidx == DUP_MARK) continue;
                    bool dup = false;
                    for (size_t k_s = 0u; k_s < n_jh; ++k_s) {
                        if (jhits[k_s].cidx == jl->cidx && jhits[k_s].pos == jl->pos) { dup = true; break; }
                    }
                    if (!dup) {
                        jhits[n_jh++] = ProbeJHit{jl->cidx, jl->pos, static_cast<uint16_t>(p), jl->is_rc, r_rc};
                    }
                }
            }
            for (size_t p = 0u; p + static_cast<size_t>(CK) <= rlen; p += 10u) {
                uint64_t km = 0;
                if (!pool->encode_kmer_2bit(slot, p, CK, n_lo, n_hi, km)) continue;
                uint64_t rc = codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                uint8_t r_rc = (km < rc) ? 0u : 1u;
                const WinLoc* wl = widx.find(ck);
                if (!wl || wl->cidx == DUP_MARK) continue;
                bool fwd = (r_rc == wl->is_rc);
                bool matched = false;
                for (size_t si = 0u; si < n_wh; ++si) {
                    if (whits[si].loc.cidx == wl->cidx &&
                        whits[si].loc.is_tail == wl->is_tail &&
                        whits[si].fwd == fwd) {
                        if (whits[si].hits < 255u) whits[si].hits++;
                        if (whits[si].hits >= 2u) has_w_ok = true;
                        matched = true;
                        break;
                    }
                }
                if (!matched && n_wh < 2u) {
                    int64_t r_st = fwd
                        ? (static_cast<int64_t>(wl->pos) - static_cast<int64_t>(p))
                        : (static_cast<int64_t>(wl->pos + static_cast<uint32_t>(CK) + p) - static_cast<int64_t>(rlen));
                    whits[n_wh++] = ProbeWHit{*wl, fwd, r_st, 1u};
                }
            }
        };

        #pragma omp parallel num_threads(n_threads)
        {
            int tid = omp_get_thread_num();
            std::string b1, b2;
            #pragma omp for schedule(static, 1024)
            for (size_t i = 0; i < np; ++i) {
                const size_t s1 = pool->r1_slot(i);
                const size_t s2 = pool->r2_slot(i);
                std::array<ProbeJHit, 4> jh1{}, jh2{};
                std::array<ProbeWHit, 2> wh1{}, wh2{};
                size_t nj1 = 0u, nj2 = 0u, nw1 = 0u, nw2 = 0u;
                bool w1 = false, w2 = false;
                probe_circ_slot(s1, jh1, nj1, wh1, nw1, w1);
                probe_circ_slot(s2, jh2, nj2, wh2, nw2, w2);
                const bool need_pair = (w1 && w2);
                const bool need_s1 = need_pair || (nj1 > 0u) || (w1 && short_cand_cnt > 0u);
                const bool need_s2 = need_pair || (nj2 > 0u) || (w2 && short_cand_cnt > 0u);
                if (!need_s1 && !need_s2) continue;
                uint32_t ok_key = static_cast<uint32_t>(i & 0x7FFFFFFFULL);
                if (need_s1) {
                    pool->decode_slot_into(s1, b1);
                    if (nj1 > 0u) check_direct_span_from_hits(b1, jh1, nj1, tid);
                }
                if (need_s2) {
                    pool->decode_slot_into(s2, b2);
                    if (nj2 > 0u) check_direct_span_from_hits(b2, jh2, nj2, tid);
                }
                WinLoc l1{}, l2{};
                bool f1 = true, f2 = true;
                int64_t st1 = 0, en1 = 0, st2 = 0, en2 = 0;
                bool ok1 = w1 && map_win_from_hits(b1, wh1, nw1, l1, f1, st1, en1);
                bool ok2 = w2 && map_win_from_hits(b2, wh2, nw2, l2, f2, st2, en2);
                if (ok1 && short_cand_cnt > 0u) maybe_collect_jread(b1, l1, f1, st1, en1, tid, ok_key << 1);
                if (ok2 && short_cand_cnt > 0u) maybe_collect_jread(b2, l2, f2, st2, en2, tid, (ok_key << 1) | 1u);
                if (ok1 && ok2) record_circ_pair_span(b1, l1, f1, st1, en1, b2, l2, f2, st2, en2, tid);
            }
        }
    } else {
        FastqFileReader r1(fq1), r2(fq2);
        std::string s1, s2;
        size_t cnt = 0;
        while (r1.is_open() && r2.is_open()) {
            if (max_pairs > 0 && cnt >= max_pairs) break;
            if (!r1.next_seq(s1) || !r2.next_seq(s2)) break;
            handle_pair(s1, s2, 0, static_cast<uint32_t>(cnt & 0x7FFFFFFFULL));
            cnt++;
        }
    }

    // Stage 2 helper: count candidate forward junction reads spanning j_break with >=25 bp flanks and mm <= 1
    auto count_ml_direct_reads = [&](
        const std::string& jseq,
        size_t j_break,
        const std::vector<std::string>& jreads
    ) -> uint64_t {
        if (jreads.empty() || jseq.size() < 50u) return 0u;
        size_t j_lo = (j_break > 300u) ? (j_break - 300u) : 0u;
        size_t j_hi = std::min(jseq.size(), j_break + 300u);
        FlatRobinHoodMap<uint64_t, uint32_t> local_idx(1024, 0.72f);
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = j_lo; i < j_hi; ++i) {
            uint8_t b = char_to_2bit(jseq[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= CK) {
                uint32_t pos = static_cast<uint32_t>(i + 1u - static_cast<size_t>(CK));
                if (!local_idx.find(curr)) local_idx.set(curr, pos);
            }
        }
        uint64_t direct = 0u;
        for (const auto& jr : jreads) {
            if (jr.size() < 50u || jr.size() < static_cast<size_t>(CK)) continue;
            bool matched = false;
            std::array<int64_t, 4> tried{};
            size_t tried_n = 0u;
            for (size_t p = 0; p + static_cast<size_t>(CK) <= jr.size(); p += 15u) {
                uint64_t km = 0;
                if (!codec.encode(jr, p, km)) continue;
                const uint32_t* pos_ptr = local_idx.find(km);
                if (!pos_ptr) continue;
                int64_t r_st = static_cast<int64_t>(*pos_ptr) - static_cast<int64_t>(p);
                if (r_st < 0) continue;
                bool dup = false;
                for (size_t ti = 0u; ti < tried_n; ++ti) {
                    if (tried[ti] == r_st) { dup = true; break; }
                }
                if (dup) continue;
                if (tried_n < tried.size()) tried[tried_n++] = r_st;
                size_t ur_st = static_cast<size_t>(r_st);
                size_t ur_en = ur_st + jr.size();
                if (ur_en > jseq.size()) continue;
                if (ur_st + 25u > j_break || ur_en < j_break + 25u) continue;
                int mm = 0;
                for (size_t i = 0; i < jr.size(); ++i) {
                    if (jr[i] != jseq[ur_st + i] && ++mm > 1) break;
                }
                if (mm <= 1) {
                    matched = true;
                    break;
                }
            }
            if (matched) direct++;
        }
        return direct;
    };

    auto apply_circ_trim = [](Unitig& u, const CandCirc& cc, size_t ov_use) {
        size_t keep_len = (u.seq.size() > cc.trim_head + cc.trim_tail + ov_use)
            ? (u.seq.size() - cc.trim_head - cc.trim_tail - ov_use)
            : 0u;
        if (keep_len > 0u) {
            if (cc.trim_head > 0u) {
                u.seq = u.seq.substr(cc.trim_head, keep_len);
            } else {
                u.seq.resize(keep_len);
            }
        }
        u.is_circular = true;
    };

    size_t closed = 0;
    for (size_t ci = 0; ci < cands.size(); ++ci) {
        const auto& cc = cands[ci];
        std::vector<int64_t> all;
        size_t direct_span = 0u;
        size_t ext_fork = 0u;
        for (int t = 0; t < n_threads; ++t) {
            ext_fork += t_ext_fork[static_cast<size_t>(t)][ci];
        }
        const bool strict_repeat_guard = (cc.ovlp >= min_long_ov) && (cc.ov_shared_other || ext_fork >= 3u);
        for (int t = 0; t < n_threads; ++t) {
            const auto& v = strict_repeat_guard
                ? t_uniq_spans[static_cast<size_t>(t)][ci]
                : t_spans[static_cast<size_t>(t)][ci];
            all.insert(all.end(), v.begin(), v.end());
            direct_span += strict_repeat_guard
                ? t_full_span[static_cast<size_t>(t)][ci]
                : t_direct[static_cast<size_t>(t)][ci];
        }
        auto& u = unitigs[cc.uidx];
        size_t min_req = std::clamp(static_cast<size_t>(std::floor(0.05 * u.cov)), size_t(5), size_t(50));
        if (all.size() < min_req) {
            // 高深兜底分支补回 med 插入尺寸范围校验
            if (cc.ovlp >= min_long_ov && direct_span >= 5u && all.size() >= 3u) {
                std::sort(all.begin(), all.end());
                double med_fb = static_cast<double>(all[all.size() / 2u]);
                if (med_fb >= ins.p01 - ins.sigma && med_fb <= ins.p99 + ins.sigma) {
                    apply_circ_trim(u, cc, cc.ovlp);
                    closed++;
                }
            }
            continue;
        }
        std::sort(all.begin(), all.end());
        double med = static_cast<double>(all[all.size() / 2]);

        if (cc.ovlp >= min_long_ov) {
            bool pe_ok = (med >= ins.p01 - ins.sigma && med <= ins.p99 + ins.sigma);
            bool close_ok = (cc.ovlp >= 60u) ? (pe_ok || direct_span >= 5u) : (pe_ok && direct_span >= 3u);
            if (close_ok) {
                apply_circ_trim(u, cc, cc.ovlp);
                closed++;
            }
            continue;
        }

        // Stage 2: outward FR pre-filter (raw_span without ov subtraction), then ML over compatible ov in [0, 14]
        if (med < ins.p01 - ins.sigma || med > ins.p99 + ins.sigma + 20.0) continue;
        std::vector<JReadCand> merged_jr;
        if (cc.jslot != NO_JSLOT) {
            for (int t = 0; t < n_threads; ++t) {
                auto& src = t_jreads[static_cast<size_t>(t)][cc.jslot];
                for (auto& jr : src) merged_jr.push_back(std::move(jr));
            }
            std::sort(merged_jr.begin(), merged_jr.end(), [](const JReadCand& a, const JReadCand& b) {
                if (a.dist_to_end != b.dist_to_end) return a.dist_to_end < b.dist_to_end;
                return a.order_key < b.order_key;
            });
            if (merged_jr.size() > MAX_JREADS_PER_CONTIG) merged_jr.resize(MAX_JREADS_PER_CONTIG);
        }
        if (merged_jr.size() < 5u) continue;
        std::vector<std::string> jreads;
        jreads.reserve(merged_jr.size());
        for (auto& jr : merged_jr) jreads.push_back(std::move(jr.seq));

        size_t best_ov = 0u;
        uint64_t best_direct = 0u;
        uint64_t second_direct = 0u;
        const size_t max_short_ov = std::min<size_t>(14u, u.seq.size() / 4u);
        for (size_t ov = 0u; ov <= max_short_ov; ++ov) {
            if (ov > 0u && std::memcmp(u.seq.data() + (u.seq.size() - ov), u.seq.data(), ov) != 0) {
                continue;
            }
            std::string jseq = (ov == 0u) ? (cc.tail_win + cc.head_win) : (cc.tail_win + cc.head_win.substr(ov));
            uint64_t d = count_ml_direct_reads(jseq, cc.tail_win.size(), jreads);
            if (d > best_direct) {
                second_direct = best_direct;
                best_direct = d;
                best_ov = ov;
            } else if (d > second_direct) {
                second_direct = d;
            }
        }
        double med_adj = med - static_cast<double>(best_ov);
        double z_diff = (static_cast<double>(best_direct) - static_cast<double>(second_direct)) /
            std::sqrt(std::max(1.0, static_cast<double>(best_direct + second_direct)));
        if (best_direct >= 5u &&
            z_diff >= 2.0 &&
            med_adj >= ins.p01 - ins.sigma &&
            med_adj <= ins.p99 + ins.sigma) {
            apply_circ_trim(u, cc, best_ov);
            closed++;
        }
    }
    return closed;
}

// ---------------------------------------------------------------------------
// 5. Optional N-gap PE scaffolding across unresolvable repeats or coverage gaps
// ---------------------------------------------------------------------------
struct GapScaffoldReport {
    size_t joins = 0;
    size_t total_n_bases = 0;
    size_t contigs_before = 0;
    size_t scaffolds_after = 0;
};

inline GapScaffoldReport scaffold_contigs_with_pe_gaps(
    const std::vector<Unitig>& contigs,
    const ReadPairPool* pool,
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const InsertDist& ins,
    const std::string& mode,
    std::vector<Unitig>& out_scaffolds
) {
    GapScaffoldReport rep;
    rep.contigs_before = contigs.size();
    out_scaffolds.clear();
    out_scaffolds.reserve(contigs.size());
    if (contigs.empty()) return rep;

    const bool use_pool = (pool != nullptr && pool->loaded && pool->has_r2 && pool->pair_count() > 0);
    const bool has_r2 = use_pool || (!fq2.empty() && fq2 != "-");
    if (!has_r2) {
        out_scaffolds = contigs;
        rep.scaffolds_after = out_scaffolds.size();
        return rep;
    }

    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const double cov_lo = is_meta ? 0.50 : 0.33;
    const double cov_hi = is_meta ? 2.00 : 3.00;
    constexpr size_t MIN_SCAF_CONTIG = 500u;
    constexpr int SK = 25;
    const size_t win_len = std::clamp<size_t>(
        static_cast<size_t>(std::ceil(ins.p99 + 2.5 * ins.sigma)), 1000u, 8000u
    );
    const double max_gap_cap = std::max(2000.0, ins.p99);
    const double min_gap_cap = -std::max(200.0, 2.0 * ins.sigma);
    const double max_mad = std::max(150.0, 2.0 * ins.sigma);

    // Select eligible linear contigs (>= 500 bp); pass circular & short contigs straight through
    std::vector<size_t> elig;
    std::vector<uint8_t> is_elig(contigs.size(), 0u);
    for (size_t i = 0; i < contigs.size(); ++i) {
        if (contigs[i].active && !contigs[i].is_circular && contigs[i].seq.size() >= MIN_SCAF_CONTIG) {
            is_elig[i] = 1u;
            elig.push_back(i);
        }
    }
    if (elig.size() < 2u) {
        out_scaffolds = contigs;
        rep.scaffolds_after = out_scaffolds.size();
        return rep;
    }

    // Build unique 25-mer end index (head & tail windows of eligible contigs) using unified global contig coordinates
    KmerCodec<uint64_t> codec(SK);
    struct EndSeed {
        uint32_t eidx = 0;
        uint32_t g_pos = 0; // unified global coordinate on contigs[elig[eidx]].seq
        uint8_t is_rc = 0;
    };
    static constexpr uint32_t DUP_MARK = UINT32_MAX;
    FlatRobinHoodMap<uint64_t, EndSeed> eidx_map(8192, 0.72f);

    auto index_win = [&](uint32_t ei, const std::string& s, size_t off, size_t len) {
        if (len < static_cast<size_t>(SK)) return;
        uint64_t curr = 0, rc = 0;
        int valid = 0;
        for (size_t i = 0; i < len; ++i) {
            uint8_t b = char_to_2bit(s[off + i]);
            if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
            if (valid < SK) {
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid < SK) continue;
                rc = codec.rev_comp(curr);
            } else {
                codec.shift_left_pair(curr, rc, b);
            }
            uint64_t ck = (curr < rc) ? curr : rc;
            uint8_t irc = (curr < rc) ? 0u : 1u;
            uint32_t gp = static_cast<uint32_t>(off + i + 1u - static_cast<size_t>(SK));
            EndSeed* ptr = eidx_map.find(ck);
            if (!ptr) eidx_map.set(ck, EndSeed{ei, gp, irc});
            else ptr->eidx = DUP_MARK;
        }
    };
    auto mask_non_end_region = [&](const std::string& s, size_t off, size_t len) {
        if (len < static_cast<size_t>(SK)) return;
        uint64_t curr = 0, rc = 0;
        int valid = 0;
        for (size_t i = 0; i < len; ++i) {
            uint8_t b = char_to_2bit(s[off + i]);
            if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
            if (valid < SK) {
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid < SK) continue;
                rc = codec.rev_comp(curr);
            } else {
                codec.shift_left_pair(curr, rc, b);
            }
            uint64_t ck = (curr < rc) ? curr : rc;
            EndSeed* ptr = eidx_map.find(ck);
            if (ptr != nullptr) ptr->eidx = DUP_MARK;
        }
    };
    for (uint32_t ei = 0; ei < static_cast<uint32_t>(elig.size()); ++ei) {
        const std::string& s = contigs[elig[ei]].seq;
        size_t w = std::min(s.size(), win_len);
        if (w * 2u <= s.size()) {
            index_win(ei, s, 0u, w);
            index_win(ei, s, s.size() - w, w);
        } else {
            // Contig shorter than 2*win_len: index full sequence once in unified coordinates (no midpoint split loss)
            index_win(ei, s, 0u, s.size());
        }
    }
    // Genome-wide repeat masking: any 25-mer appearing in short (<500 bp) contigs, circular contigs,
    // or interior regions of eligible contigs cannot serve as a unique scaffolding anchor.
    for (size_t i = 0; i < contigs.size(); ++i) {
        if (!contigs[i].active) continue;
        const std::string& s = contigs[i].seq;
        if (!is_elig[i]) {
            mask_non_end_region(s, 0u, s.size());
        } else if (s.size() > 2u * win_len) {
            const size_t sk_u = static_cast<size_t>(SK);
            const size_t int_start = (win_len >= sk_u) ? (win_len - sk_u + 1u) : 0u;
            const size_t int_end = std::min(s.size(), s.size() - win_len + sk_u - 1u);
            if (int_end > int_start && (int_end - int_start) >= sk_u) {
                mask_non_end_region(s, int_start, int_end - int_start);
            }
        }
    }

    auto map_end = [&](std::string_view sv, uint32_t& out_ei, bool& out_fwd, double& out_dist_to_end) -> bool {
        if (sv.size() < static_cast<size_t>(SK) + 8u) return false;
        struct Vote { uint32_t ei; uint8_t fwd; int64_t g_st; int hits; };
        Vote vs[4]{};
        size_t nv = 0u;
        const size_t max_p = sv.size() - static_cast<size_t>(SK);
        const size_t step = (max_p > 0u) ? std::max<size_t>(1u, max_p / 7u) : 1u;
        auto probe = [&](size_t p) {
            uint64_t km = 0;
            if (!codec.encode(sv, p, km)) return;
            uint64_t rc = codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_rc = (km < rc) ? 0u : 1u;
            const EndSeed* sp = eidx_map.find(ck);
            if (!sp || sp->eidx == DUP_MARK) return;
            bool fwd = (r_rc == sp->is_rc);
            int64_t g_st = fwd
                ? (static_cast<int64_t>(sp->g_pos) - static_cast<int64_t>(p))
                : (static_cast<int64_t>(sp->g_pos + static_cast<uint32_t>(SK) + p) - static_cast<int64_t>(sv.size()));
            for (size_t i = 0; i < nv; ++i) {
                if (vs[i].ei == sp->eidx && vs[i].fwd == (fwd ? 1u : 0u) && vs[i].g_st == g_st) {
                    vs[i].hits++;
                    return;
                }
            }
            if (nv < 4u) vs[nv++] = Vote{sp->eidx, static_cast<uint8_t>(fwd ? 1u : 0u), g_st, 1};
        };
        for (size_t p = 0; p <= max_p; p += step) probe(p);
        if (max_p > 0u && (max_p % step) != 0u) probe(max_p);
        if (nv != 1u || vs[0].hits < 2) return false;
        const auto& v = vs[0];
        const std::string& cseq = contigs[elig[v.ei]].seq;
        const int64_t g_st = v.g_st;
        if (g_st < 0 || static_cast<size_t>(g_st) + sv.size() > cseq.size()) return false;
        int mm = 0;
        bool fwd = (v.fwd != 0u);
        for (size_t i = 0; i < sv.size(); ++i) {
            char rb = fwd ? sv[i] : BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - i]);
            if (rb != cseq[static_cast<size_t>(g_st) + i] && ++mm > 1) return false;
        }
        out_ei = v.ei;
        out_fwd = fwd;
        // Outward distance from read's 5' end to the contig exit end it faces
        out_dist_to_end = fwd
            ? static_cast<double>(cseq.size() - static_cast<size_t>(g_st))
            : static_cast<double>(static_cast<size_t>(g_st) + sv.size());
        return true;
    };

    const int n_threads = std::max(1, threads);
    auto okey = [](uint32_t ei, uint8_t dir) noexcept -> uint64_t {
        return (static_cast<uint64_t>(ei) << 1) | static_cast<uint64_t>(dir);
    };
    auto make_lkey = [](uint64_t a, uint64_t b) noexcept -> uint64_t {
        return (a << 32) | b;
    };
    std::vector<std::unordered_map<uint64_t, std::vector<double>>> t_gaps(static_cast<size_t>(n_threads));

    auto record_pair = [&](std::string_view s1, std::string_view s2, int tid) {
        uint32_t e1 = 0, e2 = 0;
        bool f1 = true, f2 = true;
        double d1 = 0.0, d2 = 0.0;
        if (!map_end(s1, e1, f1, d1) || !map_end(s2, e2, f2, d2)) return;
        if (e1 == e2) return;
        // Orient read1 facing outward (dir1 = f1 ? 0 : 1) and rc(read2) entering B (dir2 = f2 ? 1 : 0)
        uint8_t dir1 = f1 ? 0u : 1u;
        uint8_t dir2 = f2 ? 1u : 0u;
        double gap = ins.mu - (d1 + d2);
        if (gap < min_gap_cap || gap > max_gap_cap) return;
        auto& mp = t_gaps[static_cast<size_t>(tid)];
        uint64_t k1 = okey(e1, dir1);
        uint64_t k2 = okey(e2, dir2);
        uint64_t k1r = okey(e1, dir1 ^ 1u);
        uint64_t k2r = okey(e2, dir2 ^ 1u);
        mp[make_lkey(k1, k2)].push_back(gap);
        mp[make_lkey(k2r, k1r)].push_back(gap);
    };

    if (use_pool) {
        const size_t np = pool->pair_count();
        auto probe_scaf_slot = [&](size_t slot) -> bool {
            const size_t rlen = pool->seq_len(slot);
            if (rlen < static_cast<size_t>(SK) + 8u) return false;
            const uint64_t* n_lo = nullptr;
            const uint64_t* n_hi = nullptr;
            pool->slot_n_range(slot, n_lo, n_hi);
            const size_t max_p = rlen - static_cast<size_t>(SK);
            const size_t step = (max_p > 0u) ? std::max<size_t>(1u, max_p / 7u) : 1u;
            int hits = 0;
            auto check_p = [&](size_t p) -> bool {
                uint64_t km = 0;
                if (!pool->encode_kmer_2bit(slot, p, SK, n_lo, n_hi, km)) return false;
                uint64_t rc = codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                const EndSeed* sp = eidx_map.find(ck);
                if (sp != nullptr && sp->eidx != DUP_MARK) {
                    if (++hits >= 2) return true;
                }
                return false;
            };
            for (size_t p = 0u; p <= max_p; p += step) {
                if (check_p(p)) return true;
            }
            if (max_p > 0u && (max_p % step) != 0u) {
                if (check_p(max_p)) return true;
            }
            return false;
        };

        #pragma omp parallel num_threads(n_threads)
        {
            int tid = omp_get_thread_num();
            std::string b1, b2;
            #pragma omp for schedule(static, 1024)
            for (size_t i = 0; i < np; ++i) {
                const size_t s1 = pool->r1_slot(i);
                const size_t s2 = pool->r2_slot(i);
                if (!probe_scaf_slot(s1) || !probe_scaf_slot(s2)) continue;
                pool->decode_slot_into(s1, b1);
                pool->decode_slot_into(s2, b2);
                record_pair(b1, b2, tid);
            }
        }
    } else {
        FastqFileReader r1(fq1), r2(fq2);
        std::string s1, s2;
        size_t cnt = 0;
        while (r1.is_open() && r2.is_open()) {
            if (max_pairs > 0 && cnt >= max_pairs) break;
            if (!r1.next_seq(s1) || !r2.next_seq(s2)) break;
            record_pair(s1, s2, 0);
            cnt++;
        }
    }

    // Aggregate directed links
    std::unordered_map<uint64_t, std::vector<double>> all_gaps;
    for (auto& mp : t_gaps) {
        for (auto& kv : mp) {
            auto& dst = all_gaps[kv.first];
            dst.insert(dst.end(), kv.second.begin(), kv.second.end());
        }
    }

    struct ScafLink {
        uint64_t src = 0;
        uint64_t dst = 0;
        size_t support = 0;
        double med_gap = 0.0;
    };
    std::unordered_map<uint64_t, std::vector<ScafLink>> out_links;
    for (auto& kv : all_gaps) {
        uint64_t src = kv.first >> 32;
        uint64_t dst = kv.first & 0xFFFFFFFFULL;
        uint32_t e_a = static_cast<uint32_t>(src >> 1);
        uint32_t e_b = static_cast<uint32_t>(dst >> 1);
        auto& gv = kv.second;
        double cov_a = contigs[elig[e_a]].cov;
        double cov_b = contigs[elig[e_b]].cov;
        if (cov_a > 0.0 && cov_b > 0.0) {
            double r = cov_a / cov_b;
            if (r < cov_lo || r > cov_hi) continue;
        }
        size_t min_sup = static_cast<size_t>(std::clamp(
            static_cast<int>(std::ceil(0.08 * std::min(cov_a, cov_b))), 5, 15
        ));
        if (gv.size() < min_sup) continue;
        std::sort(gv.begin(), gv.end());
        double med = gv[gv.size() / 2u];
        std::vector<double> devs;
        devs.reserve(gv.size());
        for (double x : gv) devs.push_back(std::fabs(x - med));
        std::sort(devs.begin(), devs.end());
        double mad = devs[devs.size() / 2u];
        if (mad > max_mad) continue;
        out_links[src].push_back(ScafLink{src, dst, gv.size(), med});
    }

    // Keep only reciprocal unique best links (best >= 3 * second on both ends)
    auto find_unique_best = [&](uint64_t node, uint64_t& out_dst, ScafLink& out_lk) -> bool {
        auto it = out_links.find(node);
        if (it == out_links.end() || it->second.empty()) return false;
        const auto& v = it->second;
        size_t best_i = 0, best_s = 0, sec_s = 0;
        for (size_t i = 0; i < v.size(); ++i) {
            if (v[i].support > best_s) { sec_s = best_s; best_s = v[i].support; best_i = i; }
            else if (v[i].support > sec_s) { sec_s = v[i].support; }
        }
        if (best_s < 3u * sec_s) return false;
        out_dst = v[best_i].dst;
        out_lk = v[best_i];
        return true;
    };

    std::vector<ScafLink> recip;
    for (const auto& kv : out_links) {
        uint64_t src = kv.first;
        uint64_t dst = 0, back_dst = 0;
        ScafLink lk{}, blk{};
        if (!find_unique_best(src, dst, lk)) continue;
        if (!find_unique_best(dst ^ 1ULL, back_dst, blk)) continue;
        if (back_dst != (src ^ 1ULL)) continue;
        if (src < (dst ^ 1ULL)) recip.push_back(lk);
    }
    std::sort(recip.begin(), recip.end(), [](const ScafLink& a, const ScafLink& b) {
        if (a.support != b.support) return a.support > b.support;
        return a.src < b.src;
    });

    // Acyclic chain linking using union-find on eligible contig indices
    const size_t ne = elig.size();
    std::vector<uint32_t> uf(ne);
    for (size_t i = 0; i < ne; ++i) uf[i] = static_cast<uint32_t>(i);
    std::function<uint32_t(uint32_t)> find_uf = [&](uint32_t x) -> uint32_t {
        while (uf[x] != x) { uf[x] = uf[uf[x]]; x = uf[x]; }
        return x;
    };

    std::unordered_map<uint64_t, std::pair<uint64_t, double>> next_edge;
    std::unordered_map<uint64_t, std::pair<uint64_t, double>> prev_edge;
    for (const auto& lk : recip) {
        if (next_edge.count(lk.src) || prev_edge.count(lk.dst)) continue;
        if (prev_edge.count(lk.src ^ 1ULL) || next_edge.count(lk.dst ^ 1ULL)) continue;
        uint32_t ea = static_cast<uint32_t>(lk.src >> 1);
        uint32_t eb = static_cast<uint32_t>(lk.dst >> 1);
        uint32_t ra = find_uf(ea), rb = find_uf(eb);
        if (ra == rb) continue;
        uf[ra] = rb;
        next_edge[lk.src] = {lk.dst, lk.med_gap};
        prev_edge[lk.dst] = {lk.src, lk.med_gap};
        next_edge[lk.dst ^ 1ULL] = {lk.src ^ 1ULL, lk.med_gap};
        prev_edge[lk.src ^ 1ULL] = {lk.dst ^ 1ULL, lk.med_gap};
        rep.joins++;
    }

    auto orient_contig = [&](uint32_t ei, uint8_t dir) -> std::string {
        const std::string& s = contigs[elig[ei]].seq;
        return (dir == 0u) ? s : rev_comp_str(s);
    };

    std::vector<uint8_t> emitted(ne, 0u);
    for (uint32_t ei = 0; ei < static_cast<uint32_t>(ne); ++ei) {
        if (emitted[ei]) continue;
        // Pick start end with no predecessor (try dir=0 then dir=1)
        uint64_t cur = okey(ei, 0u);
        if (prev_edge.count(cur)) {
            uint64_t alt = okey(ei, 1u);
            if (!prev_edge.count(alt)) cur = alt;
            else continue; // interior node; will be emitted from its chain head
        }
        std::string seq = orient_contig(static_cast<uint32_t>(cur >> 1), static_cast<uint8_t>(cur & 1ULL));
        double wsum = static_cast<double>(seq.size());
        double cwsum = contigs[elig[cur >> 1]].cov * wsum;
        emitted[cur >> 1] = 1u;

        while (true) {
            auto it = next_edge.find(cur);
            if (it == next_edge.end()) break;
            uint64_t nxt = it->second.first;
            double mgap = it->second.second;
            uint32_t n_ei = static_cast<uint32_t>(nxt >> 1);
            if (emitted[n_ei]) break;
            std::string nseq = orient_contig(n_ei, static_cast<uint8_t>(nxt & 1ULL));
            size_t ov = 0u;
            if (mgap <= 10.0) {
                const double ov_tol = std::max(80.0, 2.5 * ins.sigma);
                size_t max_ov = std::min<size_t>({static_cast<size_t>(200), seq.size(), nseq.size()});
                for (size_t cand = max_ov; cand >= 15u; --cand) {
                    if (std::fabs(static_cast<double>(cand) + mgap) > ov_tol) continue;
                    if (std::memcmp(seq.data() + seq.size() - cand, nseq.data(), cand) == 0) {
                        ov = cand;
                        break;
                    }
                }
            }
            if (ov >= 15u) {
                seq.append(nseq.data() + ov, nseq.size() - ov);
            } else {
                size_t n_len = ins.estimated
                    ? static_cast<size_t>(std::clamp(std::llround(mgap), 10LL, static_cast<long long>(max_gap_cap)))
                    : 100u;
                seq.append(n_len, 'N');
                rep.total_n_bases += n_len;
                seq.append(nseq);
            }
            double nw = static_cast<double>(nseq.size());
            wsum += nw;
            cwsum += contigs[elig[n_ei]].cov * nw;
            emitted[n_ei] = 1u;
            cur = nxt;
        }
        Unitig su;
        su.id = static_cast<uint32_t>(out_scaffolds.size());
        su.seq = std::move(seq);
        su.cov = (wsum > 0.0) ? (cwsum / wsum) : contigs[elig[ei]].cov;
        su.is_circular = false;
        su.active = true;
        out_scaffolds.push_back(std::move(su));
    }

    // Preserve all non-eligible (circular or short) contigs unchanged
    for (size_t i = 0; i < contigs.size(); ++i) {
        if (is_elig[i]) continue;
        Unitig u = contigs[i];
        u.id = static_cast<uint32_t>(out_scaffolds.size());
        out_scaffolds.push_back(std::move(u));
    }
    rep.scaffolds_after = out_scaffolds.size();
    return rep;
}

} // namespace ngcs_v2

#endif // NGCS_PATH_EXPANDER_PHASING_HPP
