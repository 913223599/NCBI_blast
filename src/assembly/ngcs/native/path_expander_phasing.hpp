// -*- coding: utf-8 -*-
// NGCS v3 Local Dead-End Assembly, Multi-Bubble Haplotype Phasing,
// exSPAnder-Style Path Resolver & PE-Verified Circularization
#ifndef NGCS_PATH_EXPANDER_PHASING_HPP
#define NGCS_PATH_EXPANDER_PHASING_HPP

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <functional>
#include <queue>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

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

        // Collect non-circular dead ends with sufficient flank length
        std::vector<OrientNode> dead_ends;
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
            if (g.nodes[u].seq.size() < 300u) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode ep{u, d};
                if (g.out_deg(ep) == 0) dead_ends.push_back(ep);
            }
        }
        if (dead_ends.size() < 2u) return 0;

        std::unordered_set<uint64_t> dead_set;
        for (const auto& ep : dead_ends) dead_set.insert(port_key(ep));

        struct DeadPairStat {
            std::vector<int64_t> est_gaps;
            std::vector<uint32_t> read_slots;
        };
        auto pair_key = [](uint64_t a, uint64_t b) noexcept -> std::pair<uint64_t, uint64_t> {
            return (a <= b) ? std::make_pair(a, b) : std::make_pair(b, a);
        };
        struct PairHash {
            size_t operator()(const std::pair<uint64_t, uint64_t>& p) const noexcept {
                return static_cast<size_t>(splitmix64(p.first ^ splitmix64(p.second + 0x9E3779B97F4A7C15ULL)));
            }
        };

        std::unordered_map<std::pair<uint64_t, uint64_t>, DeadPairStat, PairHash> stats;
        std::unordered_map<uint64_t, std::vector<uint32_t>> unmapped_mates;

        for (const auto& ep : dead_ends) {
            uint64_t epk = port_key(ep);
            const size_t Lu = g.nodes[ep.u].seq.size();
            for (uint32_t slot : rps.slots_for_node(ep.u)) {
                if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u) continue;
                const auto& m = rps.mappings[slot];
                if (m.path_len != 1u) continue;
                OrientNode n = rps.path_data(slot)[0];
                if (n != ep) continue; // only reads pointing outward toward ep exit
                double dist_out = static_cast<double>(Lu - m.start_off);
                if (dist_out > edge_win) continue;

                uint32_t mate = slot ^ 1u;
                if (mate >= rps.mappings.size()) continue;
                if (!rps.is_mapped(mate)) {
                    auto& um = unmapped_mates[epk];
                    if (um.size() < 120u) um.push_back(mate);
                    continue;
                }
                if (!rps.is_unique(mate) || rps.mappings[mate].mm > 0u) continue;
                const auto& mm = rps.mappings[mate];
                if (mm.path_len != 1u) continue;
                OrientNode ep2 = rps.path_data(mate)[0];
                if (ep2.u == ep.u) continue;
                uint64_t ep2k = port_key(ep2);
                if (!dead_set.count(ep2k)) continue;
                const size_t L2 = g.nodes[ep2.u].seq.size();
                double dist2 = static_cast<double>(L2 - mm.start_off);
                if (dist2 > edge_win) continue;

                double est_gap = rps.ins.mu - dist_out - dist2;
                if (est_gap < -200.0 || est_gap > rps.ins.mu + rps.ins.sigma) continue;

                auto pk = pair_key(epk, ep2k);
                auto& st = stats[pk];
                st.est_gaps.push_back(static_cast<int64_t>(std::round(est_gap)));
                if (st.read_slots.size() < 250u) {
                    st.read_slots.push_back(slot);
                    st.read_slots.push_back(mate);
                }
            }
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

        constexpr int KL = 25;
        KmerCodec<uint64_t> codec(KL);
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
            if (med_gap < -60.0 || med_gap > rps.ins.mu + rps.ins.sigma) continue;

            OrientNode ep1{static_cast<uint32_t>(k1 >> 1), static_cast<uint8_t>(k1 & 1)};
            OrientNode ep2{static_cast<uint32_t>(k2 >> 1), static_cast<uint8_t>(k2 & 1)};
            if (!g.nodes[ep1.u].active || !g.nodes[ep2.u].active) continue;
            double cov_r = g.nodes[ep1.u].cov / std::max(0.1, g.nodes[ep2.u].cov);
            if (cov_r < cov_lo || cov_r > cov_hi) continue;
            // ep1 points outward; ep2 points outward so entry into ep2.rc() continues the chain
            OrientNode dst2 = ep2.rc();
            std::string s1 = g.orient_seq(ep1);
            std::string s2 = g.orient_seq(dst2);
            if (s1.size() < 200u || s2.size() < 200u) continue;

            // Collect local reads for micro-assembly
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
            for (uint32_t sl : kv.second.read_slots) ingest_slot(sl);
            if (unmapped_mates.count(k1)) for (uint32_t sl : unmapped_mates[k1]) ingest_slot(sl);
            if (unmapped_mates.count(k2)) for (uint32_t sl : unmapped_mates[k2]) ingest_slot(sl);

            uint64_t start_km = 0, goal_km = 0;
            if (!codec.encode(flank1, flank1.size() - static_cast<size_t>(KL), start_km)) continue;
            if (!codec.encode(flank2, 0u, goal_km)) continue;

            int max_steps = std::max(60, static_cast<int>(std::round(med_gap + 2.0 * rps.ins.sigma + 150.0)));
            auto bfs_find = [&](uint32_t min_k_cov, std::string& out_interior) -> bool {
                std::queue<uint64_t> q;
                std::unordered_map<uint64_t, std::pair<uint64_t, char>> parent;
                std::unordered_map<uint64_t, int> dist;
                q.push(start_km);
                dist[start_km] = 0;
                int goal_found = 0;
                int goal_dist = max_steps + 1;
                constexpr size_t MAX_STATES = 5000u;

                while (!q.empty() && parent.size() < MAX_STATES) {
                    uint64_t cur = q.front();
                    q.pop();
                    int d = dist[cur];
                    if (d >= goal_dist || d >= max_steps) continue;
                    for (uint8_t b = 0; b < 4; ++b) {
                        uint64_t nxt = codec.shift_left(cur, b);
                        const uint32_t* cp = ktab.find(nxt);
                        if (!cp || *cp < min_k_cov) continue;
                        if (nxt == goal_km) {
                            if (goal_found == 0) {
                                goal_found = 1;
                                goal_dist = d + 1;
                                parent[nxt] = {cur, bit2_to_char(b)};
                            } else {
                                goal_found = 2; // reject ambiguous multi-path micro-assembly
                            }
                            continue;
                        }
                        if (dist.count(nxt)) continue;
                        dist[nxt] = d + 1;
                        parent[nxt] = {cur, bit2_to_char(b)};
                        q.push(nxt);
                    }
                }
                if (goal_found != 1) return false;
                std::string walk;
                uint64_t cur = goal_km;
                while (cur != start_km) {
                    auto it = parent.find(cur);
                    if (it == parent.end()) return false;
                    walk.push_back(it->second.second);
                    cur = it->second.first;
                }
                std::reverse(walk.begin(), walk.end());
                // walk contains interior + goal_km (KL bp)
                if (walk.size() < static_cast<size_t>(KL)) return false;
                out_interior = walk.substr(0, walk.size() - static_cast<size_t>(KL));
                return true;
            };

            std::string interior;
            bool ok_bfs = bfs_find(2u, interior);
            if (!ok_bfs && !is_meta && med_gap <= 80.0) {
                ok_bfs = bfs_find(1u, interior);
            }
            if (!ok_bfs) continue;

            double tol = std::max(80.0, 2.5 * rps.ins.sigma);
            if (std::fabs(static_cast<double>(interior.size()) - std::max(0.0, med_gap)) > tol) continue;

            // Attach bridge node respecting bidirected overlap contract
            if (s1.size() < ol || s2.size() < ol) continue;
            std::string bridge_seq = s1.substr(s1.size() - ol) + interior + s2.substr(0, ol);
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
        return bridged;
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

    static size_t phase_bubble_chains(
        BidirectedUnitigGraph& g,
        const ReadPathStore& rps,
        const std::string& mode
    ) {
        const bool is_meta = (mode == "metagenome" || mode == "meta");
        const size_t max_bubble_len = static_cast<size_t>(std::max(4 * g.k, 1000));
        const double min_cov_ratio = is_meta ? 0.08 : 0.15;
        const size_t ol = static_cast<size_t>(g.overlap);

        std::vector<int> dp_prev, dp_curr;
        auto try_make_site = [&](OrientNode entry, Site& out_s) -> bool {
            if (!g.nodes[entry.u].active || g.nodes[entry.u].is_circular) return false;
            if (g.out_deg(entry) != 2) return false;
            OrientNode b0 = g.outs(entry)[0];
            OrientNode b1 = g.outs(entry)[1];
            if (b0.u == b1.u || b0.u == entry.u || b1.u == entry.u) return false;
            if (!g.nodes[b0.u].active || !g.nodes[b1.u].active) return false;
            if (g.nodes[b0.u].is_circular || g.nodes[b1.u].is_circular) return false;
            if (g.in_deg(b0) != 1 || g.out_deg(b0) != 1) return false;
            if (g.in_deg(b1) != 1 || g.out_deg(b1) != 1) return false;
            OrientNode ex0 = g.outs(b0)[0];
            OrientNode ex1 = g.outs(b1)[0];
            if (ex0 != ex1) return false;
            if (!g.nodes[ex0.u].active || g.nodes[ex0.u].is_circular) return false;
            if (ex0.u == entry.u || ex0.u == b0.u || ex0.u == b1.u) return false;
            if (g.in_deg(ex0) != 2) return false;

            size_t l0 = g.nodes[b0.u].seq.size();
            size_t l1 = g.nodes[b1.u].seq.size();
            size_t max_l = std::max(l0, l1);
            size_t min_l = std::min(l0, l1);
            if (max_l > max_bubble_len || min_l < ol) return false;

            double c0 = g.nodes[b0.u].cov;
            double c1 = g.nodes[b1.u].cov;
            double hi = std::max(c0, c1);
            double lo = std::min(c0, c1);
            if (hi <= 0.0) return false;
            double ratio = lo / hi;
            if (ratio < min_cov_ratio) return false;
            if (is_meta && lo <= 2.5 && ratio < 0.15) return false;

            int len_diff = static_cast<int>(max_l - min_l);
            if (len_diff > std::max(15, static_cast<int>(0.10 * static_cast<double>(max_l)))) return false;
            std::string s0 = g.orient_seq(b0);
            std::string s1 = g.orient_seq(b1);
            int max_ed = std::max(1, static_cast<int>(std::floor(0.12 * static_cast<double>(max_l))));
            int ed = banded_edit_distance(s0, s1, std::min(max_ed, std::max(8, len_diff + 4)), dp_prev, dp_curr);
            if (ed > max_ed) return false;
            if (1.0 - static_cast<double>(ed) / static_cast<double>(max_l) < 0.88) return false;

            out_s.entry = entry;
            out_s.exit = ex0;
            out_s.b[0] = b0;
            out_s.b[1] = b1;
            out_s.cov[0] = c0;
            out_s.cov[1] = c1;
            out_s.span_bp = (l0 + l1) / 2u - std::min((l0 + l1) / 2u, ol);
            return true;
        };

        auto flip_site = [](const Site& s) -> Site {
            Site r;
            r.entry = s.exit.rc();
            r.exit = s.entry.rc();
            r.b[0] = s.b[0].rc();
            r.b[1] = s.b[1].rc();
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
                if (g.out_deg(en) != 2) continue;
                Site s;
                if (!try_make_site(en, s)) continue;
                if (used_node[s.b[0].u] || used_node[s.b[1].u]) continue;
                used_node[s.b[0].u] = 1u;
                used_node[s.b[1].u] = 1u;
                size_t si = all_sites.size();
                by_entry[pkey(s.entry)] = {si, false};
                by_exit[pkey(s.exit)] = {si, false};
                by_entry[pkey(s.exit.rc())] = {si, true};
                by_exit[pkey(s.entry.rc())] = {si, true};
                all_sites.push_back(s);
            }
        }
        if (all_sites.size() < 2u) return 0;

        // 2. Chain adjacent sites in consistent orientation (flipping site on-the-fly when entered from exit.rc)
        std::vector<uint8_t> site_used(all_sites.size(), 0u);
        std::vector<std::vector<size_t>> chains;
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
                auto it = by_entry.find(pkey(cur_exit));
                if (it == by_entry.end()) break;
                size_t nxt = it->second.first;
                bool nxt_flip = it->second.second;
                if (site_used[nxt] || seen_shared.count(cur_exit.u)) break;
                if (g.out_deg(cur_exit) != 2 || g.in_deg(cur_exit) != 2) break;
                seen_shared.insert(cur_exit.u);
                cur = nxt;
                cur_flip = nxt_flip;
            }
            if (ch.size() >= 2u) chains.push_back(std::move(ch));
        };
        for (size_t si = 0; si < all_sites.size(); ++si) {
            if (site_used[si]) continue;
            // Start from a true left endpoint (either s.entry has no predecessor, or s.exit.rc() has no predecessor)
            if (!by_exit.count(pkey(all_sites[si].entry))) build_chain_from(si, false);
            else if (!by_exit.count(pkey(all_sites[si].exit.rc()))) build_chain_from(si, true);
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
                size_t mid_l = g.nodes[st.exit.u].seq.size();
                acc += static_cast<double>(st.span_bp + (mid_l > ol ? (mid_l - ol) : 0u));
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

            for (size_t li = 0; li < S; ++li) {
                const Site& st = all_sites[ch[li]];
                for (int ab = 0; ab < 2; ++ab) {
                    for (uint32_t slot : rps.slots_for_node(st.b[ab].u)) {
                        if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u) continue;
                        if (visited_slots.insert(slot).second) {
                            // Single-read multi-site evidence (exact unique read only, weight +2.0)
                            const OrientNode* p = rps.path_data(slot);
                            size_t plen = rps.path_size(slot);
                            std::vector<std::pair<size_t, uint8_t>> hits;
                            for (size_t j = 0; j < plen; ++j) {
                                auto it = bmap.find(p[j].u);
                                if (it != bmap.end() && it->second.cidx == ci) {
                                    hits.emplace_back(it->second.sidx, it->second.allele);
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
                        if (!visited_pairs.insert(pid).second) continue;
                        uint32_t s1 = pid << 1;
                        uint32_t s2 = s1 + 1u;
                        if (!rps.is_unique(s1) || !rps.is_unique(s2) ||
                            rps.mappings[s1].mm > 0u || rps.mappings[s2].mm > 0u) continue;
                        // Gather chain site hits on r1 and r2
                        std::vector<std::tuple<size_t, uint8_t, uint8_t>> h1, h2;
                        auto gather = [&](uint32_t sl, auto& out) {
                            const OrientNode* p = rps.path_data(sl);
                            size_t plen = rps.path_size(sl);
                            for (size_t j = 0; j < plen; ++j) {
                                auto it = bmap.find(p[j].u);
                                if (it != bmap.end() && it->second.cidx == ci) {
                                    uint8_t fwd = (p[j].dir == it->second.ori_dir) ? 1u : 0u;
                                    out.emplace_back(it->second.sidx, it->second.allele, fwd);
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
                                double d_est = std::fabs(all_sites[ch[t2]].pos_bp - all_sites[ch[t1]].pos_bp);
                                if (d_est > rps.ins.p99 + 2.5 * rps.ins.sigma) continue;
                                double est_frag = std::clamp(
                                    d_est + 120.0,
                                    rps.ins.p01,
                                    rps.ins.p99 + 2.0 * rps.ins.sigma
                                );
                                double w = std::max(0.25, static_cast<double>(rps.ins.weight(est_frag))) * std::max(0.5, w_scale);
                                add_link(t1, a1, t2, a2, w);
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

            // Partition into strongly-connected phase blocks (0 blind guess)
            std::vector<int> phase(S, 0);
            std::vector<int> block_id(S, 0);
            int cur_blk = 0;
            size_t blk_start = 0;

            for (size_t t = 1; t < S; ++t) {
                double s_same = 0.0, s_cross = 0.0;
                uint32_t c_same = 0u, c_cross = 0u;
                for (const auto& nb : adj[t]) {
                    size_t p = std::get<0>(nb);
                    if (p < blk_start || p >= t) continue;
                    double ws = std::get<1>(nb), wc = std::get<2>(nb);
                    uint32_t cs = std::get<3>(nb), cc = std::get<4>(nb);
                    if (phase[p] == 0) { s_same += ws; s_cross += wc; c_same += cs; c_cross += cc; }
                    else { s_same += wc; s_cross += ws; c_same += cc; c_cross += cs; }
                }
                const Site& st = all_sites[ch[t]];
                double min_bcov = std::min(st.cov[0], st.cov[1]);
                double min_req = std::max(3.0, 0.05 * min_bcov);
                double hi_s = std::max(s_same, s_cross);
                double lo_s = std::min(s_same, s_cross);
                uint32_t hi_cnt = (s_same >= s_cross) ? c_same : c_cross;
                uint32_t lo_cnt = (s_same >= s_cross) ? c_cross : c_same;
                if (hi_cnt >= 3u && hi_s >= min_req && hi_s >= 5.0 * lo_s &&
                    (lo_cnt <= 1u || hi_cnt >= 5u * lo_cnt)) {
                    phase[t] = (s_same >= s_cross) ? 0 : 1;
                    block_id[t] = cur_blk;
                } else {
                    cur_blk++;
                    blk_start = t;
                    phase[t] = 0;
                    block_id[t] = cur_blk;
                }
            }

            // 3 rounds of single-site and suffix flip local search inside each block
            size_t bs = 0;
            while (bs < S) {
                size_t be = bs + 1;
                while (be < S && block_id[be] == block_id[bs]) be++;
                if (be - bs >= 2u) {
                    for (int iter = 0; iter < 3; ++iter) {
                        bool changed = false;
                        // Single-site flip
                        for (size_t t = bs; t < be; ++t) {
                            double gain = 0.0;
                            for (const auto& nb : adj[t]) {
                                size_t p = std::get<0>(nb);
                                if (p < bs || p >= be) continue;
                                double ws = std::get<1>(nb), wc = std::get<2>(nb);
                                bool cur_same = (phase[t] == phase[p]);
                                gain += cur_same ? (wc - ws) : (ws - wc);
                            }
                            if (gain > 1e-6) {
                                phase[t] ^= 1;
                                changed = true;
                            }
                        }
                        // Suffix flip across every cut (t, t+1)
                        for (size_t t = bs; t + 1 < be; ++t) {
                            double gain = 0.0;
                            for (size_t u = bs; u <= t; ++u) {
                                for (const auto& nb : adj[u]) {
                                    size_t v = std::get<0>(nb);
                                    if (v <= t || v >= be) continue;
                                    double ws = std::get<1>(nb), wc = std::get<2>(nb);
                                    bool cur_same = (phase[u] == phase[v]);
                                    gain += cur_same ? (wc - ws) : (ws - wc);
                                }
                            }
                            if (gain > 1e-6) {
                                for (size_t v = t + 1; v < be; ++v) phase[v] ^= 1;
                                changed = true;
                            }
                        }
                        if (!changed) break;
                    }
                }
                bs = be;
            }

            // 4. Unroll every verified adjacent cut (t, t+1) inside each phase block
            for (size_t t = 0; t + 1 < S; ++t) {
                if (block_id[t] != block_id[t + 1]) continue;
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
                if (agree_c < 3u || agree < min_req || agree < 5.0 * disagree) continue;
                // Per-haplotype diagonal consistency check
                if ((w_h0 + w_x01) > 0.0 && w_h0 < 3.0 * w_x01) continue;
                if ((w_h1 + w_x10) > 0.0 && w_h1 < 2.0 * w_x10) continue;

                const Site& sL = all_sites[ch[t]];
                const Site& sR = all_sites[ch[t + 1]];
                OrientNode M = sL.exit;
                if (M != sR.entry || !g.nodes[M.u].active || shared_touched[M.u]) continue;
                if (g.in_deg(M) != 2 || g.out_deg(M) != 2) continue;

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
                OrientNode L0 = sL.b[pL];
                OrientNode L1 = sL.b[1 - pL];
                OrientNode R0 = sR.b[pR];
                OrientNode R1 = sR.b[1 - pR];
                if (!g.has_edge(L0, M) || !g.has_edge(L1, M) || !g.has_edge(M, R0) || !g.has_edge(M, R1)) continue;

                double c_tot = std::max(1.0, sL.cov[0] + sL.cov[1]);
                double frac0 = std::clamp(sL.cov[pL] / c_tot, 0.05, 0.95);
                double m_cov = g.nodes[M.u].cov;
                std::string m_seq = g.orient_seq(M);

                // Remove old cross edges
                g.remove_edge(L0, M);
                g.remove_edge(L1, M);
                g.remove_edge(M, R0);
                g.remove_edge(M, R1);

                // Reuse M node for hap0 (stored in M's orientation) and clone a fresh node for hap1
                g.nodes[M.u].cov = m_cov * frac0;
                uint32_t mid1 = static_cast<uint32_t>(g.nodes.size());
                Unitig clone;
                clone.id = mid1;
                clone.seq = std::move(m_seq);
                clone.cov = m_cov * (1.0 - frac0);
                clone.is_circular = false;
                clone.active = true;
                g.nodes.push_back(std::move(clone));
                g.out_adj.emplace_back();
                g.out_adj.emplace_back();

                g.add_edge(L0, M);
                g.add_edge(M, R0);
                g.add_edge(L1, OrientNode{mid1, 0});
                g.add_edge(OrientNode{mid1, 0}, R1);
                shared_touched[M.u] = 1u;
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
    struct PeEdgeStats {
        static constexpr int BW = 32;
        static constexpr int NB = 64; // covers [0, 2048) bp
        uint32_t total = 0;
        std::array<uint32_t, NB> hist{};
        inline void add(double d) noexcept {
            int b = std::clamp(static_cast<int>(d / static_cast<double>(BW)), 0, NB - 1);
            hist[static_cast<size_t>(b)]++;
            total++;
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
        rep.insert_estimated = rps.ins.estimated;
        rep.insert_mean = rps.ins.mu;
        rep.insert_std = rps.ins.sigma;

        // Count initial repeat nodes (in >= 2 && out >= 2)
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active || g.nodes[u].is_circular) continue;
            OrientNode f{u, 0};
            if (g.in_deg(f) >= 2 && g.out_deg(f) >= 2) rep.n_repeat_nodes++;
        }
        if (rep.n_repeat_nodes == 0) {
            rep.status = "FULLY_RESOLVABLE";
            return rep;
        }
        if (!rps.has_r2) {
            rep.n_unresolved_repeats = rep.n_repeat_nodes;
            rep.status = "IDENTIFIABILITY_LIMIT";
            return rep;
        }

        // Step 1: Build ReadSubpaths (3-node exact transitions) & PeLinkIndex from ReadPathStore
        std::unordered_map<Sub3Key, uint32_t, Sub3Hash> sub3;
        std::unordered_map<uint64_t, std::unordered_map<uint64_t, PeEdgeStats>> pe_links;
        const size_t total_slots = rps.mappings.size();

        for (size_t s = 0; s < total_slots; ++s) {
            if (!rps.is_unique(s) || rps.mappings[s].mm > 0u) continue;
            size_t plen = rps.path_size(s);
            if (plen >= 3u) {
                const OrientNode* p = rps.path_data(s);
                for (size_t i = 0; i + 2 < plen; ++i) {
                    sub3[Sub3Key{pkey(p[i]), pkey(p[i + 1]), pkey(p[i + 2])}]++;
                    sub3[Sub3Key{pkey(p[i + 2].rc()), pkey(p[i + 1].rc()), pkey(p[i].rc())}]++;
                }
            }
        }
        for (size_t pi = 0; pi < rps.n_pairs; ++pi) {
            size_t s1 = pi << 1;
            size_t s2 = s1 + 1u;
            if (!rps.is_unique(s1) || !rps.is_unique(s2) ||
                rps.mappings[s1].mm > 0u || rps.mappings[s2].mm > 0u) continue;
            const auto& m1 = rps.mappings[s1];
            const auto& m2 = rps.mappings[s2];
            if (m1.path_len == 0u || m2.path_len == 0u) continue;
            OrientNode n1 = rps.path_data(s1)[0];
            OrientNode n2 = rps.path_data(s2)[0].rc();
            if (n1.u == n2.u) continue;
            rep.n_mapped_pairs++;
            double d1 = static_cast<double>(g.nodes[n1.u].seq.size() - m1.start_off);
            double d2 = static_cast<double>(g.nodes[n2.u].seq.size() - m2.start_off);
            double d_sum = d1 + d2;
            if (d_sum >= 0.0 && d_sum <= rps.ins.p99 + 3.5 * rps.ins.sigma) {
                pe_links[pkey(n1)][pkey(n2)].add(d_sum);
                pe_links[pkey(n2.rc())][pkey(n1.rc())].add(d_sum);
            }
        }

        auto cov_compat = [&](double c1, double c2) noexcept -> bool {
            if (c1 <= 0.0 || c2 <= 0.0) return true;
            double r = c1 / c2;
            return r >= cov_lo && r <= cov_hi;
        };

        auto is_repeat_node = [&](uint32_t u) -> bool {
            OrientNode f{u, 0};
            return g.in_deg(f) >= 2 && g.out_deg(f) >= 2;
        };

        const double max_back_win = rps.ins.p99 + 3.0 * rps.ins.sigma;
        const double max_fwd_win = rps.ins.p99 + 2.5 * rps.ins.sigma;

        // Decision oracle at a branching node curr given path history P and cumulative end positions
        auto decide_next = [&](const std::vector<OrientNode>& P, const std::vector<double>& end_pos, int& out_cross_ev) -> OrientNode {
            out_cross_ev = 0;
            OrientNode curr = P.back();
            const auto& cands = g.outs(curr);
            if (cands.empty()) return OrientNode{UINT32_MAX, 0};
            if (cands.size() == 1u) return cands[0];

            // Gather tail window W(P)
            std::vector<std::pair<OrientNode, double>> W;
            double cur_end = end_pos.back();
            double anchor_cov = 0.0;
            for (int i = static_cast<int>(P.size()) - 1; i >= 0 && W.size() < 16u; --i) {
                double dist_from_curr = cur_end - end_pos[static_cast<size_t>(i)];
                if (i < static_cast<int>(P.size()) - 1 && dist_from_curr > max_back_win) break;
                W.emplace_back(P[static_cast<size_t>(i)], dist_from_curr);
                if (anchor_cov <= 0.0 && !is_repeat_node(P[static_cast<size_t>(i)].u)) {
                    anchor_cov = g.nodes[P[static_cast<size_t>(i)].u].cov;
                }
            }
            if (anchor_cov <= 0.0) anchor_cov = g.nodes[curr.u].cov;

            // Bounded forward reach per candidate branch:
            // stores sum_{curr < u < t} (len(u) - ol), so true_mid(h, t) = dist_from_curr(h) + reach[ci][t] - ol
            const size_t nc = cands.size();
            std::vector<std::unordered_map<uint64_t, double>> reach(nc);
            std::unordered_map<uint64_t, int> node_branch_cnt;
            for (size_t ci = 0; ci < nc; ++ci) {
                OrientNode c = cands[ci];
                if (!g.nodes[c.u].active || g.nodes[c.u].is_circular) continue;
                std::queue<std::pair<OrientNode, std::pair<double, int>>> q;
                q.push({c, {0.0, 0}});
                reach[ci][pkey(c)] = 0.0;
                while (!q.empty() && reach[ci].size() < 64u) {
                    auto item = q.front();
                    q.pop();
                    OrientNode nd = item.first;
                    double mid_d = item.second.first;
                    int dep = item.second.second;
                    if (dep >= 6) continue;
                    double nd_step = static_cast<double>(g.nodes[nd.u].seq.size() > ol ? g.nodes[nd.u].seq.size() - ol : 1u);
                    double next_mid = mid_d + nd_step;
                    if (next_mid - static_cast<double>(ol) > max_fwd_win) continue;
                    for (const auto& nx : g.outs(nd)) {
                        if (!g.nodes[nx.u].active || g.nodes[nx.u].is_circular) continue;
                        uint64_t nk = pkey(nx);
                        if (!reach[ci].count(nk)) {
                            reach[ci][nk] = next_mid;
                            q.push({nx, {next_mid, dep + 1}});
                        }
                    }
                }
                for (const auto& kv : reach[ci]) node_branch_cnt[kv.first]++;
            }

            // Cooperative scoring across W(P) x discriminative reach(c) + exact 3-node subpaths
            std::vector<double> scores(nc, 0.0);
            std::vector<int> cross_evs(nc, 0);
            std::vector<double> cand_covs(nc, 0.0);

            for (size_t ci = 0; ci < nc; ++ci) {
                OrientNode c = cands[ci];
                if (!g.nodes[c.u].active || g.nodes[c.u].is_circular) continue;
                cand_covs[ci] = g.nodes[c.u].cov;
                double sc = 0.0;
                int cev = 0;

                // Exact read-subpath threading (prev, curr, c)
                if (P.size() >= 2u) {
                    auto it3 = sub3.find(Sub3Key{pkey(P[P.size() - 2u]), pkey(curr), pkey(c)});
                    if (it3 != sub3.end()) {
                        sc += 3.0 * static_cast<double>(it3->second);
                        cev += static_cast<int>(it3->second);
                    }
                }
                // Cooperative PE likelihood over history window W(P) x discriminative nodes in reach[ci]
                const bool curr_is_rep = is_repeat_node(curr.u);
                for (const auto& hw : W) {
                    // When standing on a repeat node, pairs anchored inside repeat nodes hit multiple paths and drown out SNR
                    if (curr_is_rep && is_repeat_node(hw.first.u)) continue;
                    uint64_t hk = pkey(hw.first);
                    auto it_l = pe_links.find(hk);
                    if (it_l == pe_links.end()) continue;
                    bool h_is_prior_anchor = (hw.first != curr);
                    for (const auto& rv : reach[ci]) {
                        uint64_t tk = rv.first;
                        // Keep c itself, discard common downstream nodes reachable from >= 2 candidate branches
                        if (tk != pkey(c) && node_branch_cnt[tk] >= 2) continue;
                        auto it_t = it_l->second.find(tk);
                        if (it_t == it_l->second.end()) continue;
                        const auto& pst = it_t->second;
                        double mid_dist = hw.second + rv.second - static_cast<double>(ol);
                        double pair_w = 0.0;
                        int pair_in = 0;
                        for (int b = 0; b < PeEdgeStats::NB; ++b) {
                            uint32_t cnt = pst.hist[static_cast<size_t>(b)];
                            if (cnt == 0u) continue;
                            double est_span = (static_cast<double>(b) + 0.5) * static_cast<double>(PeEdgeStats::BW) + mid_dist;
                            float w = rps.ins.weight(est_span);
                            if (w > 0.0f) {
                                pair_w += static_cast<double>(cnt) * static_cast<double>(w);
                                pair_in += static_cast<int>(cnt);
                            }
                        }
                        if (pair_in > 0) {
                            sc += pair_w;
                            if (h_is_prior_anchor || tk == pkey(c)) cev += pair_in;
                        }
                    }
                }
                // Penalize non-repeat candidate branch with severely incompatible coverage
                if (!is_repeat_node(c.u) && !cov_compat(anchor_cov, g.nodes[c.u].cov)) {
                    sc *= 0.1;
                }
                scores[ci] = sc;
                cross_evs[ci] = cev;
            }

            size_t best_i = 0;
            double best_s = 0.0, second_s = 0.0;
            for (size_t ci = 0; ci < nc; ++ci) {
                if (scores[ci] > best_s) {
                    second_s = best_s;
                    best_s = scores[ci];
                    best_i = ci;
                } else if (scores[ci] > second_s) {
                    second_s = scores[ci];
                }
            }
            if (best_s <= 0.0) return OrientNode{UINT32_MAX, 0};

            double local_cov = std::min(anchor_cov, cand_covs[best_i] > 0.0 ? cand_covs[best_i] : anchor_cov);
            double min_sup = std::clamp(0.05 * local_cov, 3.0, 15.0);
            // Compare integer in-range pair/threading count against min_sup; use likelihood score for SNR ratio
            if (cross_evs[best_i] < static_cast<int>(std::ceil(min_sup)) || best_s < 3.0 * second_s || cross_evs[best_i] < 2) {
                return OrientNode{UINT32_MAX, 0};
            }
            out_cross_ev = cross_evs[best_i];
            return cands[best_i];
        };

        auto is_anchor_seed = [&](uint32_t u) -> bool {
            if (!g.nodes[u].active || g.nodes[u].is_circular) return false;
            if (g.nodes[u].seq.size() < static_cast<size_t>(std::max(g.k + 20, 180))) return false;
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
                        std::vector<OrientNode> rev_p = {nxt.rc()};
                        std::vector<double> rev_e = {static_cast<double>(g.nodes[nxt.u].seq.size())};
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
                // Allow repeat nodes up to 3 visits along one path (needed for 2-copy circular genomes: A->R->B->R)
                int max_v = (nxt == curr) ? 3 : (is_repeat_node(nxt.u) ? 4 : 2);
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
                    // Build reverse tail window ending at cur.rc() from up to 6 suffix nodes
                    size_t w_end = std::min(P.size(), i + 6u);
                    double acc_bp = 0.0;
                    std::vector<size_t> suf_idx;
                    for (size_t j = i; j < w_end; ++j) {
                        double step = (j == i)
                            ? static_cast<double>(g.nodes[P[j].u].seq.size())
                            : static_cast<double>(g.nodes[P[j].u].seq.size() > ol ? g.nodes[P[j].u].seq.size() - ol : 1u);
                        if (j > i && acc_bp + step > max_back_win) break;
                        acc_bp += step;
                        suf_idx.push_back(j);
                    }
                    std::vector<OrientNode> rev_p;
                    std::vector<double> rev_e;
                    rev_p.reserve(suf_idx.size() + 1u);
                    rev_e.reserve(suf_idx.size() + 1u);
                    double run_e = 0.0;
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
                        if (r_nxt != prev.rc()) ok = false;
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
            std::vector<OrientNode> full;
            full.reserve(bwd.size() + fwd.size());
            for (int i = static_cast<int>(bwd.size()) - 1; i >= 1; --i) full.push_back(bwd[static_cast<size_t>(i)].rc());
            for (const auto& n : fwd) full.push_back(n);

            auto vf = verify_reverse_symmetry(full, false);
            for (const auto& n : vf) if (is_anchor_seed(n.u)) anchor_covered[n.u] = 1u;
            all_paths.push_back({std::move(vf), false});
        }

        // Stage A: Stitch compatible non-circular paths sharing suffix/prefix anchor overlaps
        auto rev_nodes = [](const std::vector<OrientNode>& v) -> std::vector<OrientNode> {
            std::vector<OrientNode> r;
            r.reserve(v.size());
            for (int i = static_cast<int>(v.size()) - 1; i >= 0; --i) {
                r.push_back(v[static_cast<size_t>(i)].rc());
            }
            return r;
        };
        auto can_merge_seq = [&](const std::vector<OrientNode>& a, const std::vector<OrientNode>& b, size_t lov) -> bool {
            bool has_non_rep_ov = false;
            for (size_t t = 0; t < lov; ++t) {
                if (!is_repeat_node(b[t].u)) { has_non_rep_ov = true; break; }
            }
            if (!has_non_rep_ov) return false;
            std::unordered_map<uint32_t, int> nr_cnt;
            std::unordered_map<uint64_t, int> rep_cnt;
            auto count_node = [&](OrientNode nd) -> bool {
                if (!is_repeat_node(nd.u)) {
                    if (++nr_cnt[nd.u] >= 2) return false;
                } else {
                    if (++rep_cnt[pkey(nd)] > 4) return false;
                }
                return true;
            };
            for (const auto& nd : a) if (!count_node(nd)) return false;
            for (size_t t = lov; t < b.size(); ++t) if (!count_node(b[t])) return false;
            return true;
        };

        for (int round = 0; round < 16; ++round) {
            bool merged_any = false;
            for (size_t i = 0; i < all_paths.size(); ++i) {
                if (all_paths[i].nodes.empty() || all_paths[i].is_circular) continue;
                for (size_t j = 0; j < all_paths.size(); ++j) {
                    if (i == j || all_paths[j].nodes.empty() || all_paths[j].is_circular) continue;
                    const auto& A = all_paths[i].nodes;
                    auto B_fwd = all_paths[j].nodes;
                    auto B_rev = rev_nodes(B_fwd);
                    size_t best_ov = 0;
                    bool best_rev = false;
                    const auto try_cand = [&](const std::vector<OrientNode>& B, bool is_r) {
                        size_t max_ov = std::min(A.size(), B.size());
                        for (size_t lov = max_ov; lov >= 1u; --lov) {
                            if (lov <= best_ov) break;
                            bool match = true;
                            for (size_t t = 0; t < lov; ++t) {
                                if (A[A.size() - lov + t] != B[t]) { match = false; break; }
                            }
                            if (match && can_merge_seq(A, B, lov)) {
                                best_ov = lov;
                                best_rev = is_r;
                                break;
                            }
                        }
                    };
                    try_cand(B_fwd, false);
                    try_cand(B_rev, true);
                    if (best_ov > 0u) {
                        const auto& chosen = best_rev ? B_rev : B_fwd;
                        all_paths[i].nodes.insert(
                            all_paths[i].nodes.end(),
                            chosen.begin() + static_cast<ptrdiff_t>(best_ov),
                            chosen.end()
                        );
                        all_paths[j].nodes.clear();
                        merged_any = true;
                        break;
                    }
                }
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

        // Stage B: Strict single-copy ownership trimming of non-repeat nodes
        auto path_bp = [&](const PathRec& pr) -> size_t {
            if (pr.nodes.empty()) return 0u;
            size_t len = g.nodes[pr.nodes[0].u].seq.size();
            for (size_t i = 1; i < pr.nodes.size(); ++i) {
                size_t nl = g.nodes[pr.nodes[i].u].seq.size();
                if (nl > ol) len += nl - ol;
            }
            return len;
        };
        std::sort(all_paths.begin(), all_paths.end(), [&](const PathRec& a, const PathRec& b) {
            if (a.is_circular != b.is_circular) return a.is_circular;
            size_t la = path_bp(a), lb = path_bp(b);
            if (la != lb) return la > lb;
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
        std::unordered_set<uint64_t> resolved_repeat_ports;
        int n_res = 0;
        for (const auto& pr : dedup_paths) {
            for (size_t i = 0; i < pr.nodes.size(); ++i) {
                uint32_t u = pr.nodes[i].u;
                node_in_path[u] = 1u;
                if (is_repeat_node(u) && i > 0 && i + 1 < pr.nodes.size()) {
                    if (resolved_repeat_ports.insert(pkey(pr.nodes[i])).second) n_res++;
                }
            }
        }
        rep.n_resolved_repeats = n_res;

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
// 4. Post-assembly self-overlap + outward FR PE circularization verifier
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

    struct CandCirc {
        size_t uidx = 0;
        size_t ovlp = 0;
        std::string head_win;
        std::string tail_win;
    };
    std::vector<CandCirc> cands;
    const size_t min_ov = 31u;
    const size_t max_ov_cap = static_cast<size_t>(std::max(k + 60, 180));
    const size_t win_len = static_cast<size_t>(std::clamp(ins.mu + 2.0 * ins.sigma, 400.0, 1200.0));

    for (size_t i = 0; i < unitigs.size(); ++i) {
        const auto& u = unitigs[i];
        if (!u.active || u.is_circular || u.seq.size() < 1000u) continue;
        size_t max_ov = std::min(max_ov_cap, u.seq.size() / 4u);
        size_t found_ov = 0;
        // Exact suffix-prefix match first
        for (size_t ov = max_ov; ov >= min_ov; --ov) {
            if (std::memcmp(u.seq.data() + (u.seq.size() - ov), u.seq.data(), ov) == 0) {
                found_ov = ov;
                break;
            }
        }
        // Fallback: >= 60 bp with <= 1 mismatch
        if (found_ov == 0u && max_ov >= 60u) {
            for (size_t ov = max_ov; ov >= 60u; --ov) {
                int mm = 0;
                const char* t = u.seq.data() + (u.seq.size() - ov);
                const char* h = u.seq.data();
                for (size_t j = 0; j < ov; ++j) {
                    if (t[j] != h[j] && ++mm > 1) break;
                }
                if (mm <= 1) { found_ov = ov; break; }
            }
        }
        if (found_ov == 0u) continue;
        size_t w = std::min(win_len, u.seq.size() / 2u);
        cands.push_back({i, found_ov, u.seq.substr(0, w), u.seq.substr(u.seq.size() - w)});
    }
    if (cands.empty()) return 0;

    // Build light 25-mer index over candidate head/tail windows
    constexpr int CK = 25;
    KmerCodec<uint64_t> codec(CK);
    struct WinLoc { uint32_t cidx; uint32_t pos; uint8_t is_tail; uint8_t is_rc; };
    FlatRobinHoodMap<uint64_t, WinLoc> widx(4096, 0.72f);

    auto index_win = [&](uint32_t ci, const std::string& w, uint8_t is_tail) {
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = 0; i < w.size(); ++i) {
            uint8_t b = char_to_2bit(w[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= CK) {
                uint64_t rc = codec.rev_comp(curr);
                uint64_t ck = (curr < rc) ? curr : rc;
                uint8_t irc = (curr < rc) ? 0u : 1u;
                uint32_t p = static_cast<uint32_t>(i + 1 - static_cast<size_t>(CK));
                if (!widx.find(ck)) widx.set(ck, WinLoc{ci, p, is_tail, irc});
            }
        }
    };
    for (size_t ci = 0; ci < cands.size(); ++ci) {
        index_win(static_cast<uint32_t>(ci), cands[ci].head_win, 0u);
        index_win(static_cast<uint32_t>(ci), cands[ci].tail_win, 1u);
    }

    auto map_win = [&](std::string_view sv, WinLoc& out_loc, bool& out_fwd, int64_t& out_r_start, int64_t& out_r_end) -> bool {
        if (sv.size() < static_cast<size_t>(CK)) return false;
        size_t hits = 0;
        WinLoc last{};
        bool last_fwd = true;
        int64_t r_st = 0;
        for (size_t p = 0; p + static_cast<size_t>(CK) <= sv.size(); p += 10u) {
            uint64_t km = 0;
            if (!codec.encode(sv, p, km)) continue;
            uint64_t rc = codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_rc = (km < rc) ? 0u : 1u;
            const WinLoc* wl = widx.find(ck);
            if (!wl) continue;
            bool fwd = (r_rc == wl->is_rc);
            if (hits == 0) {
                last = *wl;
                last_fwd = fwd;
                r_st = fwd
                    ? (static_cast<int64_t>(wl->pos) - static_cast<int64_t>(p))
                    : (static_cast<int64_t>(wl->pos + CK + p) - static_cast<int64_t>(sv.size()));
                hits = 1;
            } else if (wl->cidx == last.cidx && wl->is_tail == last.is_tail && fwd == last_fwd) {
                hits++;
            }
        }
        if (hits >= 2u) {
            out_loc = last;
            out_fwd = last_fwd;
            out_r_start = r_st;
            out_r_end = r_st + static_cast<int64_t>(sv.size());
            return true;
        }
        return false;
    };

    const int n_threads = std::max(1, threads);
    std::vector<std::vector<std::vector<int64_t>>> t_spans(static_cast<size_t>(n_threads), std::vector<std::vector<int64_t>>(cands.size()));

    auto handle_pair = [&](std::string_view s1, std::string_view s2, int tid) {
        WinLoc l1, l2;
        bool f1 = true, f2 = true;
        int64_t st1 = 0, en1 = 0, st2 = 0, en2 = 0;
        if (!map_win(s1, l1, f1, st1, en1) || !map_win(s2, l2, f2, st2, en2)) return;
        if (l1.cidx != l2.cidx || l1.is_tail == l2.is_tail) return;
        const auto& cc = cands[l1.cidx];
        // Outward FR: forward read on tail, reverse read on head
        if (l1.is_tail && f1 && !l2.is_tail && !f2) {
            int64_t span = (static_cast<int64_t>(cc.tail_win.size()) - st1) + en2 - static_cast<int64_t>(cc.ovlp);
            if (span >= 50 && span <= 2000) t_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
        } else if (l2.is_tail && f2 && !l1.is_tail && !f1) {
            int64_t span = (static_cast<int64_t>(cc.tail_win.size()) - st2) + en1 - static_cast<int64_t>(cc.ovlp);
            if (span >= 50 && span <= 2000) t_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
        }
    };

    if (use_pool) {
        const size_t np = pool->pair_count();
        #pragma omp parallel num_threads(n_threads)
        {
            int tid = omp_get_thread_num();
            std::string b1, b2;
            #pragma omp for schedule(static, 1024)
            for (size_t i = 0; i < np; ++i) {
                pool->decode_r1_into(i, b1);
                pool->decode_r2_into(i, b2);
                handle_pair(b1, b2, tid);
            }
        }
    } else {
        FastqFileReader r1(fq1), r2(fq2);
        std::string s1, s2;
        size_t cnt = 0;
        while (r1.is_open() && r2.is_open()) {
            if (max_pairs > 0 && cnt >= max_pairs) break;
            if (!r1.next_seq(s1) || !r2.next_seq(s2)) break;
            handle_pair(s1, s2, 0);
            cnt++;
        }
    }

    size_t closed = 0;
    for (size_t ci = 0; ci < cands.size(); ++ci) {
        std::vector<int64_t> all;
        for (int t = 0; t < n_threads; ++t) {
            const auto& v = t_spans[static_cast<size_t>(t)][ci];
            all.insert(all.end(), v.begin(), v.end());
        }
        auto& u = unitigs[cands[ci].uidx];
        size_t min_req = static_cast<size_t>(std::max(5.0, std::floor(0.10 * u.cov)));
        if (all.size() < min_req) continue;
        std::sort(all.begin(), all.end());
        double med = static_cast<double>(all[all.size() / 2]);
        if (med >= ins.p01 - ins.sigma && med <= ins.p99 + ins.sigma) {
            u.seq.resize(u.seq.size() - cands[ci].ovlp);
            u.is_circular = true;
            closed++;
        }
    }
    return closed;
}

} // namespace ngcs_v2

#endif // NGCS_PATH_EXPANDER_PHASING_HPP
