// -*- coding: utf-8 -*-
#include "haplotype_bubble_phaser.hpp"

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <functional>
#include <limits>
#include <queue>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace ngcs_v2 {

size_t HaplotypeBubblePhaser::phase_at_mid_tier(
    BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const std::string& mode
) {
    return phase_bubble_chains(g, rps, mode, /*allow_cov_bridge=*/false);
}

size_t HaplotypeBubblePhaser::phase_bubble_chains(
    BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const std::string& mode,
    bool allow_cov_bridge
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

size_t HaplotypeBubblePhaser::collapse_unphasable_meta_bubbles(
    BidirectedUnitigGraph& g,
    const std::string& strain_variants_gfa_path,
    double mean_read_len
) {
    if (!strain_variants_gfa_path.empty()) {
        g.write_gfa(strain_variants_gfa_path, mean_read_len);
    }
    const int ol = std::max(0, g.overlap);
    const size_t ol_sz = static_cast<size_t>(ol);
    constexpr size_t MAX_SIMPLE_LEN = 8000u;
    constexpr size_t MAX_SB_NODES = 12u;
    constexpr size_t MAX_PATHS = 16u;
    constexpr size_t MAX_VISITS = 256u;
    constexpr int MAX_ROUNDS = 16;
    const size_t max_sb_len = std::max<size_t>(static_cast<size_t>(8 * g.k), 2000u);

    auto is_high_sim_pair = [](
        std::string_view sa,
        std::string_view sb,
        std::vector<int>& dp_prev,
        std::vector<int>& dp_curr
    ) -> bool {
        const size_t max_l = std::max(sa.size(), sb.size());
        const size_t min_l = std::min(sa.size(), sb.size());
        if (max_l == 0u) return false;
        const size_t len_diff = max_l - min_l;
        if (static_cast<double>(len_diff) > 0.05 * static_cast<double>(max_l)) return false;
        const int max_ed = std::max(1, static_cast<int>(std::floor(0.02 * static_cast<double>(max_l))));
        const int band = std::min(160, std::max(max_ed + 2, static_cast<int>(len_diff) + 4));
        const int ed = banded_edit_distance(sa, sb, band, dp_prev, dp_curr);
        if (ed > max_ed) return false;
        const double identity = 1.0 - static_cast<double>(ed) / static_cast<double>(max_l);
        return identity >= 0.98;
    };

    auto make_pkey = [](OrientNode nd) noexcept -> uint64_t {
        return (static_cast<uint64_t>(nd.u) << 1) | static_cast<uint64_t>(nd.dir);
    };

    auto append_ov_slice = [&](std::string& dst, OrientNode src, size_t take_tail) {
        const std::string& s = g.nodes[src.u].seq;
        if (s.empty() || take_tail == 0u) return;
        const size_t len = std::min(take_tail, s.size());
        if (src.dir == 0u) {
            dst.append(s.data() + (s.size() - len), len);
        } else {
            for (size_t i = len; i-- > 0u; ) {
                dst.push_back(BidirectedUnitigGraph::comp_base_char(s[i]));
            }
        }
    };

    struct SbPath {
        std::vector<OrientNode> mids; // empty for direct edge src -> exit
        std::string seq;
        double avg_cov = 0.0;
        bool is_direct = false;
        bool keep = true;
    };

    std::vector<int> dp_prev;
    std::vector<int> dp_curr;
    size_t total_collapsed = 0u;

    for (int round = 0; round < MAX_ROUNDS; ++round) {
        size_t round_collapsed = 0u;

        // Step A: fast path for isolated symmetric simple bubbles (chained bubbles resolve across iterations)
        {
            const uint32_t n = static_cast<uint32_t>(g.nodes.size());
            if (n < 4u) break;
            std::vector<uint8_t> touched(n, 0u);
            size_t simple_collapsed = 0u;

            for (uint32_t su = 0u; su < n; ++su) {
                if (!g.nodes[su].active || g.nodes[su].is_circular || touched[su]) continue;
                for (uint8_t sd = 0u; sd < 2u; ++sd) {
                    OrientNode src{su, sd};
                    if (g.out_deg(src) != 2) continue;
                    auto outs_s = g.outs(src);
                    if (outs_s.size() != 2u) continue;
                    OrientNode a = outs_s[0];
                    OrientNode b = outs_s[1];
                    if (a.u >= n || b.u >= n || a.u == b.u || a.u == src.u || b.u == src.u) continue;
                    if (!g.nodes[a.u].active || !g.nodes[b.u].active) continue;
                    if (g.nodes[a.u].is_circular || g.nodes[b.u].is_circular) continue;
                    if (touched[a.u] || touched[b.u]) continue;
                    if (g.in_deg(a) != 1 || g.out_deg(a) != 1 || g.in_deg(b) != 1 || g.out_deg(b) != 1) continue;

                    OrientNode ex_a = g.outs(a)[0];
                    OrientNode ex_b = g.outs(b)[0];
                    if (ex_a != ex_b) continue;
                    OrientNode exit_n = ex_a;
                    if (exit_n.u >= n || !g.nodes[exit_n.u].active || g.nodes[exit_n.u].is_circular) continue;
                    if (exit_n.u == src.u || exit_n.u == a.u || exit_n.u == b.u || touched[exit_n.u]) continue;
                    if (g.in_deg(exit_n) != 2) continue;

                    std::string sa = g.orient_seq(a);
                    std::string sb = g.orient_seq(b);
                    if (std::max(sa.size(), sb.size()) > MAX_SIMPLE_LEN) continue;
                    if (!is_high_sim_pair(sa, sb, dp_prev, dp_curr)) continue;

                    OrientNode hi = (g.nodes[b.u].cov > g.nodes[a.u].cov) ? b : a;
                    OrientNode lo = (hi == a) ? b : a;
                    g.nodes[hi.u].cov += g.nodes[lo.u].cov;
                    g.deactivate_node(lo.u);
                    touched[src.u] = 1u;
                    touched[exit_n.u] = 1u;
                    touched[a.u] = 1u;
                    touched[b.u] = 1u;
                    simple_collapsed++;
                    break;
                }
            }
            if (simple_collapsed > 0u) {
                g.contract_linear_paths();
                round_collapsed += simple_collapsed;
            }
        }

        // Step B: bounded high-similarity superbubble collapse (multi-hop arms, direct shortcuts, multi-arm bubbles)
        {
            const uint32_t n = static_cast<uint32_t>(g.nodes.size());
            std::vector<uint8_t> popped_mark(n, 0u);
            std::vector<std::pair<OrientNode, OrientNode>> remove_edges;
            size_t sb_collapsed = 0u;

            for (uint32_t su = 0u; su < n; ++su) {
                if (!g.nodes[su].active || g.nodes[su].is_circular || popped_mark[su]) continue;
                for (uint8_t sd = 0u; sd < 2u; ++sd) {
                    OrientNode src{su, sd};
                    if (g.out_deg(src) < 2) continue;
                    const auto src_outs = g.outs(src);
                    if (src_outs.size() < 2u) continue;

                    std::unordered_map<uint64_t, uint32_t> reach_mask;
                    std::unordered_map<uint64_t, size_t> reach_dist;
                    std::vector<OrientNode> bfs_order;
                    std::queue<std::pair<OrientNode, size_t>> q;
                    const uint32_t max_bits = static_cast<uint32_t>(std::min<size_t>(src_outs.size(), 30u));

                    for (size_t bi = 0u; bi < max_bits; ++bi) {
                        OrientNode nb = src_outs[bi];
                        if (nb.u >= n || !g.nodes[nb.u].active || g.nodes[nb.u].is_circular || popped_mark[nb.u]) continue;
                        if (nb.u == src.u) continue;
                        uint64_t nk = make_pkey(nb);
                        uint32_t bit = (1u << bi);
                        if (reach_mask.find(nk) == reach_mask.end()) {
                            reach_dist[nk] = 1u;
                            reach_mask[nk] = bit;
                            bfs_order.push_back(nb);
                            q.push({nb, 0u});
                        } else {
                            reach_mask[nk] |= bit;
                        }
                    }

                    while (!q.empty() && bfs_order.size() <= MAX_SB_NODES + 8u) {
                        auto [cur, cur_len] = q.front();
                        q.pop();
                        if (cur.u >= n || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) continue;
                        uint64_t ck = make_pkey(cur);
                        uint32_t c_mask = reach_mask[ck];
                        size_t c_dist = reach_dist[ck];
                        size_t step_add = static_cast<size_t>(
                            std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(g.nodes[cur.u].seq.size()) - ol)
                        );
                        if (cur_len + step_add > max_sb_len) continue;
                        if (c_dist >= MAX_SB_NODES) continue;

                        for (const auto& nx : g.outs(cur)) {
                            if (nx.u >= n || !g.nodes[nx.u].active || g.nodes[nx.u].is_circular || popped_mark[nx.u]) continue;
                            if (nx.u == src.u) continue;
                            uint64_t nk = make_pkey(nx);
                            auto it = reach_mask.find(nk);
                            if (it == reach_mask.end()) {
                                if (bfs_order.size() > MAX_SB_NODES + 8u) continue;
                                reach_mask[nk] = c_mask;
                                reach_dist[nk] = c_dist + 1u;
                                bfs_order.push_back(nx);
                                q.push({nx, cur_len + step_add});
                            } else {
                                it->second |= c_mask;
                            }
                        }
                    }

                    OrientNode exit_node{};
                    bool found_exit = false;
                    size_t best_dist = SIZE_MAX;
                    for (const auto& cand : bfs_order) {
                        uint64_t ck = make_pkey(cand);
                        if (std::popcount(reach_mask[ck]) < 2) continue;
                        size_t d = reach_dist[ck];
                        if (d < best_dist) {
                            best_dist = d;
                            exit_node = cand;
                            found_exit = true;
                        }
                    }
                    if (!found_exit || exit_node.u == src.u) continue;

                    std::vector<SbPath> paths;
                    std::vector<OrientNode> cur_mids;
                    size_t visits = 0u;
                    std::function<void(OrientNode, size_t)> dfs = [&](OrientNode cur, size_t len_acc) {
                        if (paths.size() >= MAX_PATHS || ++visits > MAX_VISITS) return;
                        for (const auto& nx : g.outs(cur)) {
                            if (paths.size() >= MAX_PATHS) return;
                            if (nx.u >= n || !g.nodes[nx.u].active || g.nodes[nx.u].is_circular || popped_mark[nx.u]) continue;
                            if (nx == exit_node) {
                                SbPath sp;
                                sp.mids = cur_mids;
                                if (cur_mids.empty()) {
                                    sp.is_direct = true;
                                    append_ov_slice(sp.seq, src, ol_sz);
                                    sp.avg_cov = std::min(g.nodes[src.u].cov, g.nodes[exit_node.u].cov);
                                } else {
                                    sp.is_direct = false;
                                    double w_sum = 0.0, cw_sum = 0.0;
                                    size_t total_len = g.nodes[cur_mids[0].u].seq.size();
                                    for (size_t i = 0u; i < cur_mids.size(); ++i) {
                                        size_t ml = g.nodes[cur_mids[i].u].seq.size();
                                        double w = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(ml) - ol));
                                        w_sum += w;
                                        cw_sum += g.nodes[cur_mids[i].u].cov * w;
                                        if (i > 0u) total_len += (ml > ol_sz) ? (ml - ol_sz) : 0u;
                                    }
                                    if (total_len > max_sb_len) continue;
                                    sp.seq.reserve(total_len);
                                    g.append_orient_seq(sp.seq, cur_mids[0], 0u);
                                    for (size_t i = 1u; i < cur_mids.size(); ++i) {
                                        g.append_orient_seq(sp.seq, cur_mids[i], ol_sz);
                                    }
                                    if (ol_sz > 0u && sp.seq.size() > ol_sz) {
                                        sp.seq.resize(sp.seq.size() - ol_sz);
                                    }
                                    sp.avg_cov = (w_sum > 0.0) ? (cw_sum / w_sum) : g.nodes[cur_mids[0].u].cov;
                                }
                                paths.push_back(std::move(sp));
                                continue;
                            }
                            if (nx.u == src.u || nx.u == exit_node.u) continue;
                            if (cur_mids.size() >= MAX_SB_NODES) continue;
                            uint64_t nk = make_pkey(nx);
                            if (reach_mask.find(nk) == reach_mask.end()) continue;
                            bool seen = false;
                            for (const auto& m : cur_mids) {
                                if (m.u == nx.u) { seen = true; break; }
                            }
                            if (seen) continue;
                            size_t ml = g.nodes[nx.u].seq.size();
                            size_t next_len = cur_mids.empty()
                                ? ml
                                : (len_acc + ((ml > ol_sz) ? (ml - ol_sz) : 0u));
                            if (next_len > max_sb_len) continue;
                            cur_mids.push_back(nx);
                            dfs(nx, next_len);
                            cur_mids.pop_back();
                        }
                    };
                    dfs(src, 0u);
                    if (paths.size() < 2u) continue;

                    std::sort(paths.begin(), paths.end(), [](const SbPath& a, const SbPath& b) {
                        if (a.avg_cov != b.avg_cov) return a.avg_cov > b.avg_cov;
                        if (a.is_direct != b.is_direct) return !a.is_direct;
                        return a.seq.size() > b.seq.size();
                    });

                    std::vector<size_t> kept_indices;
                    kept_indices.push_back(0u);
                    std::vector<size_t> merged_into_idx(paths.size(), 0u);
                    bool any_pop_local = false;

                    for (size_t j = 1u; j < paths.size(); ++j) {
                        const auto& lo = paths[j];
                        bool pop_this = false;
                        for (size_t ki : kept_indices) {
                            if (is_high_sim_pair(paths[ki].seq, lo.seq, dp_prev, dp_curr)) {
                                pop_this = true;
                                merged_into_idx[j] = ki;
                                break;
                            }
                        }
                        if (pop_this) {
                            paths[j].keep = false;
                            any_pop_local = true;
                        } else {
                            kept_indices.push_back(j);
                        }
                    }
                    if (!any_pop_local) continue;

                    std::unordered_map<uint32_t, uint8_t> kept_node_set;
                    std::unordered_map<uint32_t, uint8_t> bubble_node_set;
                    std::unordered_map<uint32_t, int> kept_path_hits;
                    std::unordered_map<uint32_t, uint8_t> dropped_node_set;
                    bubble_node_set[src.u] = 1u;
                    bubble_node_set[exit_node.u] = 1u;
                    for (size_t pi = 0u; pi < paths.size(); ++pi) {
                        for (const auto& m : paths[pi].mids) {
                            bubble_node_set[m.u] = 1u;
                            if (paths[pi].keep) {
                                kept_node_set[m.u] = 1u;
                                kept_path_hits[m.u]++;
                            } else {
                                dropped_node_set[m.u] = 1u;
                            }
                        }
                    }

                    auto is_internal_only = [&](uint32_t mu) -> bool {
                        OrientNode f{mu, 0};
                        for (const auto& p : g.ins(f)) {
                            if (bubble_node_set.find(p.u) == bubble_node_set.end()) return false;
                        }
                        for (const auto& qn : g.outs(f)) {
                            if (bubble_node_set.find(qn.u) == bubble_node_set.end()) return false;
                        }
                        return true;
                    };

                    for (size_t pi = 0u; pi < paths.size(); ++pi) {
                        const auto& sp = paths[pi];
                        if (sp.keep) continue;
                        if (sp.is_direct) {
                            remove_edges.emplace_back(src, exit_node);
                            sb_collapsed++;
                        } else {
                            bool popped_any = false;
                            for (const auto& m : sp.mids) {
                                if (kept_node_set.find(m.u) != kept_node_set.end()) continue;
                                if (popped_mark[m.u]) continue;
                                if (!is_internal_only(m.u)) continue;
                                popped_mark[m.u] = 1u;
                                popped_any = true;
                            }
                            if (popped_any) {
                                sb_collapsed++;
                                // Transfer folded path coverage to internal nodes exclusive to merged_into
                                const size_t ki = merged_into_idx[pi];
                                if (ki < paths.size() && paths[ki].keep && !paths[ki].is_direct) {
                                    for (const auto& km : paths[ki].mids) {
                                        if (dropped_node_set.find(km.u) == dropped_node_set.end() &&
                                            kept_path_hits[km.u] == 1 && !popped_mark[km.u]) {
                                            g.nodes[km.u].cov += sp.avg_cov;
                                        }
                                    }
                                }
                            } else {
                                OrientNode first_m = sp.mids.front();
                                bool edge_shared = false;
                                for (size_t ki : kept_indices) {
                                    if (!paths[ki].mids.empty() && paths[ki].mids.front() == first_m) {
                                        edge_shared = true;
                                        break;
                                    }
                                }
                                if (!edge_shared) {
                                    remove_edges.emplace_back(src, first_m);
                                    sb_collapsed++;
                                }
                            }
                        }
                    }
                }
            }

            if (!remove_edges.empty() || sb_collapsed > 0u) {
                for (const auto& ep : remove_edges) {
                    if (ep.first.u < n && ep.second.u < n &&
                        g.nodes[ep.first.u].active && g.nodes[ep.second.u].active) {
                        g.remove_edge(ep.first, ep.second);
                    }
                }
                for (uint32_t u = 0u; u < n; ++u) {
                    if (popped_mark[u]) g.deactivate_node(u);
                }
                g.contract_linear_paths();
                round_collapsed += sb_collapsed;
            }
        }

        total_collapsed += round_collapsed;
        if (round_collapsed == 0u) break;
    }
    return total_collapsed;
}

} // namespace ngcs_v2
