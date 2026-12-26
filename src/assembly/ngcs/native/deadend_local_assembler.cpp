// -*- coding: utf-8 -*-
#include "deadend_local_assembler.hpp"

#include <algorithm>
#include <cmath>
#include <functional>
#include <limits>
#include <queue>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>

#include <omp.h>

namespace ngcs_v2 {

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

} // namespace ngcs_v2
