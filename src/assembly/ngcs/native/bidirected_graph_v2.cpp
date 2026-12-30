// -*- coding: utf-8 -*-
#include "bidirected_graph_v2.hpp"

namespace ngcs_v2 {

void BidirectedUnitigGraph::build_from_unitigs(std::vector<Unitig> unitigs) {
    nodes = std::move(unitigs);
    for (uint32_t i = 0; i < static_cast<uint32_t>(nodes.size()); ++i) {
        nodes[i].id = i;
    }
    out_adj.assign(nodes.size() * 2u, {});
    if (overlap <= 0 || overlap > 256 || nodes.empty()) return;
    if (overlap <= 128) {
        build_from_unitigs_impl<uint256_kmer>();
    } else {
        build_from_unitigs_impl<uint512_kmer>();
    }
}

size_t BidirectedUnitigGraph::compact_active_nodes() {
    const size_t n = nodes.size();
    if (n == 0) return 0;
    std::vector<uint32_t> remap(n, UINT32_MAX);
    uint32_t new_n = 0;
    for (size_t u = 0; u < n; ++u) {
        if (nodes[u].active && !nodes[u].seq.empty()) {
            remap[u] = new_n++;
        }
    }
    if (new_n == n) return 0;

    std::vector<Unitig> new_nodes;
    new_nodes.reserve(new_n);
    std::vector<std::vector<OrientNode>> new_adj(static_cast<size_t>(new_n) * 2u);

    for (size_t u = 0; u < n; ++u) {
        uint32_t nu = remap[u];
        if (nu == UINT32_MAX) continue;
        Unitig nd = std::move(nodes[u]);
        nd.id = nu;
        new_nodes.push_back(std::move(nd));
        for (uint8_t d = 0; d < 2; ++d) {
            const auto& old_v = out_adj[u * 2u + d];
            auto& new_v = new_adj[static_cast<size_t>(nu) * 2u + d];
            new_v.reserve(old_v.size());
            for (const auto& t : old_v) {
                uint32_t nt = remap[t.u];
                if (nt != UINT32_MAX) {
                    new_v.push_back({nt, t.dir});
                }
            }
        }
    }
    nodes.swap(new_nodes);
    out_adj.swap(new_adj);
    return n - new_n;
}

size_t BidirectedUnitigGraph::contract_linear_paths(bool allow_compact) {
    size_t total_merges = 0;

    auto can_merge_forward = [&](OrientNode a, OrientNode b) -> bool {
        if (a.u == b.u) return false;
        if (!nodes[a.u].active || nodes[a.u].is_circular) return false;
        if (!nodes[b.u].active || nodes[b.u].is_circular) return false;
        if (out_deg(a) != 1 || outs(a)[0] != b) return false;
        if (in_deg(b) != 1 || outs(b.rc())[0] != a.rc()) return false;
        return true;
    };

    auto has_mergeable_prev = [&](OrientNode n) -> bool {
        if (in_deg(n) != 1) return false;
        OrientNode p = outs(n.rc())[0].rc();
        return can_merge_forward(p, n);
    };

    auto close_single_self_loops = [&]() -> size_t {
        size_t closed = 0;
        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode fwd{u, 0};
            if (out_deg(fwd) == 1 && in_deg(fwd) == 1 && outs(fwd)[0] == fwd) {
                if (static_cast<int>(nodes[u].seq.size()) > overlap) {
                    size_t circ_len = nodes[u].seq.size() - static_cast<size_t>(overlap);
                    if (std::memcmp(
                            nodes[u].seq.data(),
                            nodes[u].seq.data() + circ_len,
                            static_cast<size_t>(overlap)
                        ) == 0) {
                        remove_edge(fwd, fwd);
                        nodes[u].seq.resize(circ_len);
                        if (circ_len >= 500) {
                            nodes[u].is_circular = true;
                        }
                        closed++;
                    }
                }
            }
        }
        return closed;
    };

    std::vector<uint8_t> visited;
    std::vector<OrientNode> chain;

    auto merge_chain = [&](const std::vector<OrientNode>& ch, bool closed_cycle) -> size_t {
        if (ch.size() < 2) return 0;
        OrientNode first = ch.front();
        OrientNode last = ch.back();

        // Precompute exact merged length and weighted coverage in a single pass
        size_t total_len = nodes[first.u].seq.size();
        double w_sum = 0.0;
        double cw_sum = 0.0;
        for (size_t i = 0; i < ch.size(); ++i) {
            const auto& nd = nodes[ch[i].u];
            if (static_cast<int>(nd.seq.size()) < overlap) return 0;
            double w = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nd.seq.size()) - overlap));
            w_sum += w;
            cw_sum += nd.cov * w;
            if (i > 0) total_len += nd.seq.size() - static_cast<size_t>(overlap);
        }

        std::string merged_seq;
        merged_seq.reserve(total_len);
        append_orient_seq(merged_seq, first, 0);
        for (size_t i = 1; i < ch.size(); ++i) {
            append_orient_seq(merged_seq, ch[i], static_cast<size_t>(overlap));
        }
        double merged_cov = (w_sum > 0.0) ? (cw_sum / w_sum) : nodes[first.u].cov;

        // Snapshot boundary neighborhoods before disconnecting
        auto a_ins = ins(first);
        auto b_outs = outs(last);

        // Disconnect all boundary and internal edges
        for (const auto& p : a_ins) remove_edge(p, first);
        for (const auto& q : b_outs) remove_edge(last, q);
        for (size_t i = 0; i + 1 < ch.size(); ++i) {
            remove_edge(ch[i], ch[i + 1]);
        }
        for (const auto& cn : ch) {
            out_adj[idx_of(cn)].clear();
            out_adj[idx_of(cn.rc())].clear();
        }

        uint32_t keep_u = first.u;
        OrientNode new_a{keep_u, 0};
        nodes[keep_u].seq = std::move(merged_seq);
        nodes[keep_u].cov = merged_cov;
        for (size_t i = 1; i < ch.size(); ++i) {
            nodes[ch[i].u].active = false;
            nodes[ch[i].u].seq.clear();
        }

        if (closed_cycle && static_cast<int>(nodes[keep_u].seq.size()) > overlap) {
            size_t circ_len = nodes[keep_u].seq.size() - static_cast<size_t>(overlap);
            nodes[keep_u].seq.resize(circ_len);
            if (circ_len >= 500) {
                nodes[keep_u].is_circular = true;
            }
        } else {
            OrientNode first_rc = first.rc();
            OrientNode last_rc = last.rc();
            auto map_port = [&](OrientNode p) -> OrientNode {
                if (p == first || p == last) return new_a;
                if (p == first_rc || p == last_rc) return new_a.rc();
                return p;
            };
            for (const auto& p : a_ins) {
                OrientNode np = map_port(p);
                if (np == new_a.rc()) continue; // forbid hairpin edge (u,1)->(u,0)
                if (!nodes[np.u].active) continue;
                add_edge(np, new_a);
            }
            for (const auto& q : b_outs) {
                OrientNode nq = map_port(q);
                if (nq == new_a.rc()) continue; // forbid hairpin edge (u,0)->(u,1)
                if (!nodes[nq.u].active) continue;
                add_edge(new_a, nq);
            }
        }
        return ch.size() - 1;
    };

    for (int pass = 0; pass < 64; ++pass) {
        size_t round_merges = close_single_self_loops();
        const size_t n = nodes.size();
        visited.assign(n, 0u);

        // Pass 1: Trace all maximal non-pure-cycle linear chains from true endpoints
        for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
            if (!nodes[u].active || nodes[u].is_circular || visited[u]) continue;
            for (uint8_t du = 0; du < 2; ++du) {
                OrientNode start{u, du};
                if (!nodes[u].active || nodes[u].is_circular || visited[u]) break;
                if (out_deg(start) != 1) continue;
                OrientNode first_nxt = outs(start)[0];
                if (!can_merge_forward(start, first_nxt)) continue;
                if (has_mergeable_prev(start)) continue; // interior node, wait for its endpoint

                chain.clear();
                chain.push_back(start);
                visited[start.u] = 1u;
                OrientNode curr = start;
                while (out_deg(curr) == 1) {
                    OrientNode nxt = outs(curr)[0];
                    if (visited[nxt.u]) break;
                    if (!can_merge_forward(curr, nxt)) break;
                    visited[nxt.u] = 1u;
                    chain.push_back(nxt);
                    curr = nxt;
                }
                if (chain.size() >= 2) {
                    OrientNode f = chain.front();
                    OrientNode l = chain.back();
                    bool closed_cycle = (
                        out_deg(l) == 1 && outs(l)[0] == f &&
                        in_deg(f) == 1 && outs(f.rc())[0] == l.rc()
                    );
                    round_merges += merge_chain(chain, closed_cycle);
                }
            }
        }

        // Pass 2: Trace remaining unvisited pure isolated cycles (every node has in==1 && out==1)
        for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
            if (!nodes[u].active || nodes[u].is_circular || visited[u]) continue;
            OrientNode start{u, 0};
            if (out_deg(start) != 1) continue;
            OrientNode first_nxt = outs(start)[0];
            if (!can_merge_forward(start, first_nxt)) continue;

            chain.clear();
            chain.push_back(start);
            visited[start.u] = 1u;
            OrientNode curr = start;
            bool closed_cycle = false;
            while (out_deg(curr) == 1) {
                OrientNode nxt = outs(curr)[0];
                if (nxt == start) {
                    closed_cycle = (in_deg(start) == 1 && outs(start.rc())[0] == curr.rc());
                    break;
                }
                if (visited[nxt.u]) break;
                if (!can_merge_forward(curr, nxt)) break;
                visited[nxt.u] = 1u;
                chain.push_back(nxt);
                curr = nxt;
            }
            if (chain.size() >= 2) {
                round_merges += merge_chain(chain, closed_cycle);
            }
        }

        total_merges += round_merges;
        if (round_merges == 0) break;
    }

    if (allow_compact && nodes.size() >= 10000) {
        size_t active_cnt = 0;
        for (const auto& nd : nodes) {
            if (nd.active && !nd.seq.empty()) active_cnt++;
        }
        if (active_cnt * 2 < nodes.size()) {
            compact_active_nodes();
        }
    }
    return total_merges;
}

std::vector<double> BidirectedUnitigGraph::compute_component_median_cov(
    std::vector<uint32_t>* comp_id_out,
    std::vector<size_t>* comp_len_out
) const {
    const size_t n = nodes.size();
    std::vector<uint32_t> cid(n, UINT32_MAX);
    std::vector<double> comp_med;
    std::vector<size_t> comp_len;
    std::vector<uint32_t> q;
    std::vector<std::pair<double, size_t>> entries;
    q.reserve(64);
    entries.reserve(64);
    uint32_t cur_cid = 0;

    for (uint32_t start = 0; start < static_cast<uint32_t>(n); ++start) {
        if (!nodes[start].active || nodes[start].seq.empty() || cid[start] != UINT32_MAX) continue;
        q.clear();
        entries.clear();
        cid[start] = cur_cid;
        q.push_back(start);
        size_t total_len = 0;
        for (size_t qi = 0; qi < q.size(); ++qi) {
            uint32_t u = q[qi];
            size_t ul = std::max<size_t>(1u, nodes[u].seq.size());
            entries.emplace_back(nodes[u].cov, ul);
            total_len += ul;
            for (uint8_t d = 0; d < 2; ++d) {
                for (const auto& t : outs(OrientNode{u, d})) {
                    if (t.u < n && nodes[t.u].active && !nodes[t.u].seq.empty() && cid[t.u] == UINT32_MAX) {
                        cid[t.u] = cur_cid;
                        q.push_back(t.u);
                    }
                }
            }
        }
        std::sort(entries.begin(), entries.end(), [](const auto& a, const auto& b) {
            return a.first < b.first;
        });
        double med = entries.front().first;
        size_t acc = 0;
        const size_t half = (total_len + 1u) / 2u;
        for (const auto& e : entries) {
            acc += e.second;
            if (acc >= half) {
                med = e.first;
                break;
            }
        }
        comp_med.push_back(med);
        comp_len.push_back(total_len);
        cur_cid++;
    }
    if (comp_id_out) *comp_id_out = std::move(cid);
    if (comp_len_out) *comp_len_out = std::move(comp_len);
    return comp_med;
}

size_t BidirectedUnitigGraph::prune_low_local_coverage_branches(const std::string& mode) {
    bool is_meta = (mode == "metagenome" || mode == "meta");
    double min_max_cov = is_meta ? 35.0 : 30.0;
    double base_rel_ratio = is_meta ? 0.02 : 0.03;
    double high_rel_ratio = is_meta ? 0.03 : 0.04;
    size_t max_branch_len = static_cast<size_t>(std::max(3 * k, 400));

    const size_t n = nodes.size();
    std::vector<uint32_t> comp_id;
    std::vector<double> comp_med = compute_component_median_cov(&comp_id);
    std::vector<uint8_t> mark(n, 0u);
    size_t pruned = 0;

    for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
        if (!nodes[u].active || nodes[u].is_circular) continue;
        uint32_t cid = comp_id[u];
        (void)cid;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode src{u, d};
            if (out_deg(src) < 2) continue;

            double max_cov = 0.0;
            for (const auto& t : outs(src)) {
                if (t.u == u || !nodes[t.u].active) continue;
                if (nodes[t.u].cov > max_cov) max_cov = nodes[t.u].cov;
            }
            // Use sibling max coverage at the junction so error clouds cannot dilute local_med;
            // only protect a branch if it enters a real long trunk consistent with its own coverage.
            double ref_cov = max_cov;
            if (ref_cov < min_max_cov) continue;
            double rel_ratio = (ref_cov >= 100.0) ? high_rel_ratio : base_rel_ratio;

            for (const auto& t : outs(src)) {
                if (t.u == u || mark[t.u]) continue;
                if (!nodes[t.u].active || nodes[t.u].is_circular) continue;
                if (nodes[t.u].seq.size() > max_branch_len) continue;
                double c = nodes[t.u].cov;
                if (c >= rel_ratio * ref_cov) continue;

                // Protect if t leads into a coexisting lower-abundance real genome trunk (consistent depth & long)
                // or is the sole incoming bridge into a high-coverage downstream node.
                bool is_protected = false;
                for (const auto& nxt : outs(t)) {
                    if (nxt.u == t.u || nxt.u == u || !nodes[nxt.u].active) continue;
                    if (in_deg(nxt) == 1 && nodes[nxt.u].cov >= 0.30 * ref_cov) {
                        is_protected = true;
                        break;
                    }
                    if (nodes[nxt.u].seq.size() >= 1000u && c >= 10.0 &&
                        nodes[nxt.u].cov >= 0.40 * c && nodes[nxt.u].cov <= 2.50 * c) {
                        is_protected = true;
                        break;
                    }
                }
                if (is_protected) continue;

                mark[t.u] = 1u;
                pruned++;
            }
        }
    }

    if (pruned > 0) {
        for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
            if (mark[u]) deactivate_node(u);
        }
    }
    return pruned;
}

size_t BidirectedUnitigGraph::clip_tips(const std::string& mode, double eff_read_len) {
    bool is_meta = (mode == "metagenome" || mode == "meta");
    double tip_ratio = is_meta ? 0.30 : 0.50;
    size_t max_tip_len = static_cast<size_t>(std::max(2 * k + 20, 150));
    size_t ext_tip_len = (eff_read_len > 0.0)
        ? std::max<size_t>(max_tip_len, static_cast<size_t>(std::ceil(eff_read_len)) + 30u)
        : max_tip_len;
    std::vector<uint32_t> comp_id;
    std::vector<double> comp_med = compute_component_median_cov(&comp_id);
    size_t clipped = 0;

    auto sib_is_strong = [&](OrientNode sib, OrientNode sib_far_end, size_t tip_len) -> bool {
        if (nodes[sib.u].is_circular) return true;
        if (out_deg(sib_far_end) > 0) return true;
        return nodes[sib.u].seq.size() >= std::max<size_t>(2u * tip_len, static_cast<size_t>(2 * k + 20));
    };

    for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
        if (!nodes[u].active || nodes[u].is_circular) continue;
        if (nodes[u].seq.size() >= ext_tip_len) continue;

        OrientNode fwd{u, 0};
        int dl = in_deg(fwd);
        int dr = out_deg(fwd);
        if (!((dl == 0 && dr > 0) || (dr == 0 && dl > 0))) continue;

        double max_sib_cov = 0.0;
        double max_sib_kmers = 0.0;
        size_t max_sib_len = 0u;
        double max_anchor_cov = 0.0;
        size_t max_anchor_len = 0u;
        bool has_sibling = false;
        bool has_strong_sib = false;
        bool has_non_de_sib = false;
        const size_t u_len = nodes[u].seq.size();
        if (dl == 0 && dr > 0) {
            for (const auto& tgt : outs(fwd)) {
                if (tgt.u != u && nodes[tgt.u].active) {
                    max_anchor_cov = std::max(max_anchor_cov, nodes[tgt.u].cov);
                    max_anchor_len = std::max(max_anchor_len, nodes[tgt.u].seq.size());
                }
                for (const auto& sib : ins(tgt)) {
                    if (sib.u == u || !nodes[sib.u].active) continue;
                    has_sibling = true;
                    const size_t sl = nodes[sib.u].seq.size();
                    if (nodes[sib.u].cov > max_sib_cov) max_sib_cov = nodes[sib.u].cov;
                    if (sl > max_sib_len) max_sib_len = sl;
                    const double skm = static_cast<double>(sl > static_cast<size_t>(overlap) ? (sl - static_cast<size_t>(overlap)) : 1u) * nodes[sib.u].cov;
                    if (skm > max_sib_kmers) max_sib_kmers = skm;
                    if (sib_is_strong(sib, sib.rc(), u_len)) has_strong_sib = true;
                    if (nodes[sib.u].is_circular || out_deg(sib.rc()) > 0) has_non_de_sib = true;
                }
            }
        } else {
            for (const auto& src : ins(fwd)) {
                if (src.u != u && nodes[src.u].active) {
                    max_anchor_cov = std::max(max_anchor_cov, nodes[src.u].cov);
                    max_anchor_len = std::max(max_anchor_len, nodes[src.u].seq.size());
                }
                for (const auto& sib : outs(src)) {
                    if (sib.u == u || !nodes[sib.u].active) continue;
                    has_sibling = true;
                    const size_t sl = nodes[sib.u].seq.size();
                    if (nodes[sib.u].cov > max_sib_cov) max_sib_cov = nodes[sib.u].cov;
                    if (sl > max_sib_len) max_sib_len = sl;
                    const double skm = static_cast<double>(sl > static_cast<size_t>(overlap) ? (sl - static_cast<size_t>(overlap)) : 1u) * nodes[sib.u].cov;
                    if (skm > max_sib_kmers) max_sib_kmers = skm;
                    if (sib_is_strong(sib, sib, u_len)) has_strong_sib = true;
                    if (nodes[sib.u].is_circular || out_deg(sib) > 0) has_non_de_sib = true;
                }
            }
        }

        if (!has_sibling) continue;
        uint32_t cid = comp_id[u];
        double local_med = (cid != UINT32_MAX && cid < comp_med.size()) ? comp_med[cid] : 0.0;
        double c = nodes[u].cov;
        double ref_cov = max_sib_cov;
        const bool anchor_is_repeat = (local_med >= 4.0 && max_anchor_cov >= 1.55 * local_med);
        const bool sib_is_repeat = (local_med >= 4.0 && max_sib_cov > 1.60 * local_med);
        bool matches_real_comp = (
            local_med >= 4.0 &&
            (anchor_is_repeat || sib_is_repeat) &&
            c >= 0.50 * local_med &&
            c >= 3.5
        );
        bool in_err_cov = (c <= 4.0) || (local_med > 0.0 && c < 0.25 * local_med);
        bool should_clip = false;
        if (u_len >= max_tip_len) {
            // Extended merged-read dead-end error tip zone [max_tip_len, ext_tip_len)
            if (has_strong_sib && !matches_real_comp) {
                if (!is_meta) {
                    should_clip = (c <= 2.2) || (ref_cov > 0.0 && c < 0.38 * ref_cov);
                } else {
                    should_clip = (c <= 2.1 && ref_cov >= 2.5 * c);
                }
            }
        } else if (!is_meta) {
            bool is_err_tip = (c <= 1.5) || (c <= 2.1 && (ref_cov >= 3.0 || has_strong_sib));
            bool is_low_ratio_tip = (ref_cov > 0.0 && c < tip_ratio * ref_cov);
            bool protect_single_copy = (
                local_med >= 4.0 && c >= 0.60 * local_med && c >= 4.0 &&
                u_len > static_cast<size_t>(k + 25)
            );
            bool is_short_dom_tip = (
                !protect_single_copy &&
                u_len <= static_cast<size_t>(2 * k) &&
                has_strong_sib &&
                (c < ref_cov || (u_len <= static_cast<size_t>(k + 25) && c <= ref_cov))
            );
            bool is_short_blind_end = (
                u_len <= static_cast<size_t>(k + 25) &&
                has_non_de_sib &&
                in_err_cov &&
                max_anchor_len >= static_cast<size_t>(2 * k) &&
                max_anchor_cov > 0.0 &&
                c < 0.65 * max_anchor_cov
            );
            // Wave 17.4a: Ultra-short (<=15 bp net) systematic-error dead-end spur hanging off a
            // verified non-repeat single-copy anchor alongside a vastly longer sibling trunk.
            const double u_kmers = static_cast<double>(u_len > static_cast<size_t>(overlap) ? (u_len - static_cast<size_t>(overlap)) : 1u) * c;
            bool is_ultrashort_syserr_spur = (
                !anchor_is_repeat &&
                !sib_is_repeat &&
                u_len <= static_cast<size_t>(k + 14) &&
                max_anchor_len >= static_cast<size_t>(4 * k) &&
                max_sib_len >= std::max<size_t>(static_cast<size_t>(4 * k), 300u) &&
                (has_non_de_sib || max_sib_len >= static_cast<size_t>(6 * k)) &&
                max_anchor_cov > 0.0 &&
                c <= 2.0 * max_anchor_cov &&
                u_kmers * 100.0 <= max_sib_kmers
            );
            should_clip = (is_err_tip || is_short_dom_tip || is_short_blind_end || is_low_ratio_tip || is_ultrashort_syserr_spur) && !matches_real_comp;
        } else {
            bool is_err_tip = (c <= 1.2);
            bool is_low_ratio_tip = (ref_cov > 0.0 && c < tip_ratio * ref_cov);
            bool is_meta_hair = (u_len <= static_cast<size_t>(k + 20) && c <= 2.1 && has_strong_sib && ref_cov >= 2.0 * c);
            should_clip = is_err_tip || is_meta_hair || (is_low_ratio_tip && !matches_real_comp);
        }
        if (should_clip) {
            deactivate_node(u);
            clipped++;
        }
    }

    // Bounded compound dead-end subtree clipping: catches cascading short error trees
    // (e.g., stem -> {leaf1, leaf2}) and Illumina systematic-error 2-node closed subtrees.
    constexpr size_t MAX_SUBTREE_NODES = 8u;
    const size_t n_nodes = nodes.size();
    for (uint32_t ru = 0; ru < static_cast<uint32_t>(n_nodes); ++ru) {
        if (!nodes[ru].active || nodes[ru].is_circular) continue;
        if (nodes[ru].seq.size() >= max_tip_len) continue;
        const uint32_t cid = comp_id[ru];
        const double local_med = (cid != UINT32_MAX && cid < comp_med.size()) ? comp_med[cid] : 0.0;
        const double rc = nodes[ru].cov;

        for (uint8_t rd = 0; rd < 2; ++rd) {
            OrientNode root{ru, rd};
            const auto anchor_list = ins(root);
            if (anchor_list.size() != 1u) continue;
            OrientNode anchor = anchor_list[0];
            if (anchor.u == ru || !nodes[anchor.u].active) continue;

            // Require a strictly stronger competing sibling leaving the same anchor end
            double max_sib_cov = 0.0;
            bool has_sibling = false;
            bool has_strong_sib = false;
            const size_t ru_len = nodes[ru].seq.size();
            for (const auto& sib : outs(anchor)) {
                if (sib.u == ru || !nodes[sib.u].active) continue;
                has_sibling = true;
                if (nodes[sib.u].cov > max_sib_cov) max_sib_cov = nodes[sib.u].cov;
                if (sib_is_strong(sib, sib, ru_len)) has_strong_sib = true;
            }
            if (!has_sibling || max_sib_cov <= 0.0) continue;
            bool is_err_root = (rc <= 1.5) || (rc <= 2.1 && (max_sib_cov >= 3.0 || (!is_meta && has_strong_sib)));
            bool is_low_root = (rc < tip_ratio * max_sib_cov);
            const bool anchor_is_repeat = (local_med >= 4.0 && nodes[anchor.u].cov >= 1.55 * local_med);
            const bool sib_is_repeat = (local_med >= 4.0 && max_sib_cov > 1.60 * local_med);
            bool matches_real_comp = (
                local_med >= 4.0 &&
                (anchor_is_repeat || sib_is_repeat) &&
                rc >= 0.50 * local_med &&
                rc >= 3.5
            );
            bool is_dom_root = (!is_meta && has_strong_sib && rc < max_sib_cov && ru_len <= static_cast<size_t>(2 * k));
            if (!(is_err_root || (is_low_root && !matches_real_comp) || (is_dom_root && !matches_real_comp))) continue;
            const bool strict_dom_mode = !(is_err_root || (is_low_root && !matches_real_comp));
            const size_t max_sub_dist_limit = strict_dom_mode ? static_cast<size_t>(2 * k) : max_tip_len;

            // Bounded BFS away from anchor; abort if tree escapes, exceeds budget, or contains a strong node
            const double max_sub_cov = strict_dom_mode ? std::nextafter(max_sib_cov, 0.0) : (rc * 1.25);
            std::unordered_set<uint32_t> tree_set;
            std::vector<std::pair<OrientNode, size_t>> q;
            tree_set.insert(ru);
            q.emplace_back(root, nodes[ru].seq.size());
            bool closed_deadend = true;

            for (size_t qi = 0; qi < q.size(); ++qi) {
                OrientNode cur = q[qi].first;
                size_t cur_dist = q[qi].second;
                // Outgoing neighbors continue away from anchor
                for (const auto& nx : outs(cur)) {
                    if (nx.u == anchor.u || !nodes[nx.u].active) {
                        closed_deadend = false;
                        break;
                    }
                    if (tree_set.count(nx.u)) continue;
                    if (nodes[nx.u].is_circular || nodes[nx.u].seq.size() >= max_tip_len) {
                        closed_deadend = false;
                        break;
                    }
                    if (nodes[nx.u].cov > max_sub_cov) {
                        closed_deadend = false;
                        break;
                    }
                    size_t step_bp = (nodes[nx.u].seq.size() > static_cast<size_t>(overlap))
                        ? (nodes[nx.u].seq.size() - static_cast<size_t>(overlap))
                        : 1u;
                    size_t next_dist = cur_dist + step_bp;
                    if (next_dist > max_sub_dist_limit || tree_set.size() >= MAX_SUBTREE_NODES) {
                        closed_deadend = false;
                        break;
                    }
                    tree_set.insert(nx.u);
                    q.emplace_back(nx, next_dist);
                }
                if (!closed_deadend) break;

                // Verify no external incoming edge attaches to any tree node except root <- anchor
                for (const auto& pv : ins(cur)) {
                    if (cur.u == ru && pv == anchor) continue;
                    if (!tree_set.count(pv.u)) {
                        closed_deadend = false;
                        break;
                    }
                }
                if (!closed_deadend) break;
            }

            // Only fire here when subtree has >= 2 nodes (single-node tips handled above)
            if (closed_deadend && tree_set.size() >= 2u) {
                for (uint32_t tu : tree_set) {
                    if (nodes[tu].active) {
                        deactivate_node(tu);
                        clipped++;
                    }
                }
                break;
            }
        }
    }

    // Break symmetric low-coverage short dead-end tip deadlocks at strong isolate trunk ends
    if (!is_meta) {
        const size_t short_lim = static_cast<size_t>(k + 60);
        const size_t sym_max_len = static_cast<size_t>(2 * k);
        const size_t min_anchor_len = static_cast<size_t>(2 * k);
        for (uint32_t u = 0; u < static_cast<uint32_t>(n_nodes); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            if (nodes[u].seq.size() < min_anchor_len || nodes[u].cov < 4.0) continue;
            const double anc_cov = nodes[u].cov;
            const uint32_t u_cid = comp_id[u];
            const double local_med = (u_cid != UINT32_MAX && u_cid < comp_med.size()) ? comp_med[u_cid] : 0.0;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode anc{u, d};
                const auto olist = outs(anc);
                if (olist.size() < 2u) continue;
                bool all_short_tips = true;
                size_t best_idx = 0u;
                for (size_t i = 0; i < olist.size(); ++i) {
                    OrientNode t = olist[i];
                    if (t.u == u || !nodes[t.u].active || nodes[t.u].is_circular ||
                        nodes[t.u].seq.size() > sym_max_len ||
                        out_deg(t) != 0 || in_deg(t) != 1) {
                        all_short_tips = false;
                        break;
                    }
                    const double tcov = nodes[t.u].cov;
                    const bool in_err_cov = (tcov <= 4.0) || (local_med > 0.0 && tcov < 0.25 * local_med);
                    const bool cov_ok = (nodes[t.u].seq.size() <= short_lim)
                        ? (in_err_cov && tcov <= 0.60 * anc_cov)
                        : (tcov <= 2.2 && tcov <= 0.50 * anc_cov);
                    if (!cov_ok) {
                        all_short_tips = false;
                        break;
                    }
                    const auto& best_nd = nodes[olist[best_idx].u];
                    const auto& cur_nd = nodes[t.u];
                    if (cur_nd.cov > best_nd.cov + 0.05 ||
                        (std::fabs(cur_nd.cov - best_nd.cov) <= 0.05 && cur_nd.seq.size() > best_nd.seq.size())) {
                        best_idx = i;
                    }
                }
                if (!all_short_tips) continue;
                for (size_t i = 0; i < olist.size(); ++i) {
                    if (i == best_idx) continue;
                    uint32_t tu = olist[i].u;
                    if (nodes[tu].active) {
                        deactivate_node(tu);
                        clipped++;
                    }
                }
            }
        }
    }
    return clipped;
}

size_t BidirectedUnitigGraph::pop_bubbles(const std::string& mode, bool post_pe, double mean_read_len) {
    bool is_meta = (mode == "metagenome" || mode == "meta");
    const double phys_scale = (is_meta && mean_read_len > static_cast<double>(k))
        ? (mean_read_len / std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0))
        : 1.0;
    size_t max_bubble_len = static_cast<size_t>(std::max(4 * k, 800));
    size_t popped = 0;

    struct BranchPath {
        std::vector<OrientNode> mids;
        OrientNode target{};
        uint64_t target_key = 0;
        std::string full_seq;
        double avg_cov = 0.0;
        bool valid = false;
    };

    auto make_pkey = [](OrientNode n) noexcept -> uint64_t {
        return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
    };

    auto shares_node = [](const BranchPath& p1, const BranchPath& p2) -> bool {
        for (const auto& m1 : p1.mids) {
            for (const auto& m2 : p2.mids) {
                if (m1.u == m2.u) return true;
            }
        }
        return false;
    };

    const size_t n = nodes.size();
    std::vector<uint8_t> popped_mark(n, 0u);
    std::vector<int> dp_prev;
    std::vector<int> dp_curr;
    std::vector<BranchPath> branches;
    std::vector<uint32_t> comp_id;
    std::vector<double> comp_med;
    if (!is_meta && post_pe) {
        comp_med = compute_component_median_cov(&comp_id);
    }

    auto collect_branches = [&](OrientNode src) {
        branches.clear();
        for (const auto& a : outs(src)) {
            if (!nodes[a.u].active || nodes[a.u].is_circular || popped_mark[a.u]) continue;
            if (in_deg(a) != 1 || out_deg(a) != 1) continue;
            if (a.u == src.u) continue;
            size_t len_a = nodes[a.u].seq.size();
            if (len_a > max_bubble_len) continue;
            OrientNode t1 = outs(a)[0];
            if (t1.u != a.u && t1.u != src.u) {
                BranchPath bp;
                bp.mids = {a};
                bp.target = t1;
                bp.target_key = make_pkey(t1);
                bp.full_seq = orient_seq(a);
                bp.avg_cov = nodes[a.u].cov;
                bp.valid = true;
                branches.push_back(std::move(bp));
            }
            if (nodes[t1.u].active && !nodes[t1.u].is_circular && !popped_mark[t1.u] &&
                in_deg(t1) == 1 && out_deg(t1) == 1 &&
                len_a + nodes[t1.u].seq.size() <= max_bubble_len + static_cast<size_t>(overlap) &&
                t1.u != a.u && t1.u != src.u) {
                OrientNode t2 = outs(t1)[0];
                if (t2.u != t1.u && t2.u != a.u && t2.u != src.u &&
                    static_cast<int>(nodes[t1.u].seq.size()) >= overlap) {
                    BranchPath bp;
                    bp.mids = {a, t1};
                    bp.target = t2;
                    bp.target_key = make_pkey(t2);
                    bp.full_seq.reserve(len_a + nodes[t1.u].seq.size() - static_cast<size_t>(overlap));
                    append_orient_seq(bp.full_seq, a, 0);
                    append_orient_seq(bp.full_seq, t1, static_cast<size_t>(overlap));
                    if (bp.full_seq.size() <= max_bubble_len) {
                        double w1 = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(len_a) - overlap));
                        double w2 = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nodes[t1.u].seq.size()) - overlap));
                        bp.avg_cov = (nodes[a.u].cov * w1 + nodes[t1.u].cov * w2) / (w1 + w2);
                        bp.valid = true;
                        branches.push_back(std::move(bp));
                    }
                }
            }
        }
    };

    for (uint32_t su = 0; su < static_cast<uint32_t>(n); ++su) {
        if (!nodes[su].active || nodes[su].is_circular || popped_mark[su]) continue;
        for (uint8_t sd = 0; sd < 2; ++sd) {
            OrientNode src{su, sd};
            if (out_deg(src) < 2) continue;
            collect_branches(src);
            if (branches.size() < 2) continue;

            // Group by target_key, descending by coverage within each group
            std::sort(branches.begin(), branches.end(), [](const BranchPath& x, const BranchPath& y) {
                if (x.target_key != y.target_key) return x.target_key < y.target_key;
                if (x.avg_cov != y.avg_cov) return x.avg_cov > y.avg_cov;
                return x.full_seq.size() > y.full_seq.size();
            });

            size_t g_begin = 0;
            while (g_begin < branches.size()) {
                size_t g_end = g_begin + 1;
                while (g_end < branches.size() && branches[g_end].target_key == branches[g_begin].target_key) {
                    g_end++;
                }
                if (g_end - g_begin >= 2) {
                    for (size_t i = g_begin; i < g_end; ++i) {
                        if (!branches[i].valid) continue;
                        bool hi_alive = true;
                        for (const auto& m : branches[i].mids) {
                            if (!nodes[m.u].active || popped_mark[m.u]) { hi_alive = false; break; }
                        }
                        if (!hi_alive) continue;

                        for (size_t j = i + 1; j < g_end; ++j) {
                            if (!branches[j].valid) continue;
                            if (shares_node(branches[i], branches[j])) continue;
                            bool lo_alive = true;
                            for (const auto& m : branches[j].mids) {
                                if (!nodes[m.u].active || popped_mark[m.u]) { lo_alive = false; break; }
                            }
                            if (!lo_alive) continue;

                            const std::string& s_hi = branches[i].full_seq;
                            const std::string& s_lo = branches[j].full_seq;
                            size_t max_l = std::max(s_hi.size(), s_lo.size());
                            size_t min_l = std::min(s_hi.size(), s_lo.size());
                            if (max_l == 0) continue;
                            int len_diff = static_cast<int>(max_l - min_l);
                            int max_diff = std::max(6, static_cast<int>(0.05 * static_cast<double>(max_l)));
                            if (len_diff > max_diff) continue;

                            int max_ed = std::max(1, static_cast<int>(std::floor(0.08 * static_cast<double>(max_l))));
                            int band = std::min(max_ed, std::max(6, len_diff + 4));
                            int ed = banded_edit_distance(s_hi, s_lo, band, dp_prev, dp_curr);
                            if (ed > max_ed) continue;
                            double identity = 1.0 - static_cast<double>(ed) / static_cast<double>(max_l);
                            if (identity < 0.92) continue;

                            double hi_cov = branches[i].avg_cov;
                            double lo_cov = branches[j].avg_cov;
                            double hi_phys = hi_cov * phys_scale;
                            double lo_phys = lo_cov * phys_scale;
                            double ratio = (hi_cov > 0.0) ? (lo_cov / hi_cov) : 1.0;

                            bool should_pop = false;
                            if (!is_meta) {
                                if (!post_pe) {
                                    // Pre-PE: only pop clear sequencing error bubbles to preserve imperfect-repeat SNP anchors
                                    if ((ratio < 0.18 && identity >= 0.96) ||
                                        (lo_phys <= 4.0 && ed <= 2 && identity >= 0.985)) {
                                        should_pop = true;
                                    }
                                } else {
                                    // Wave 20.1a: Protect genuine low-copy (2x-3x) imperfect repeat paralogs before ExSpander
                                    // while allowing high-copy (>=4x) low-ratio sequencing error bubbles (e.g. 5% on 10x repeats) to pop.
                                    const uint32_t s_cid = (src.u < comp_id.size()) ? comp_id[src.u] : UINT32_MAX;
                                    const double comp_med_src = (s_cid != UINT32_MAX && s_cid < comp_med.size()) ? comp_med[s_cid] : 0.0;
                                    const OrientNode tgt_n = branches[i].target;
                                    const bool is_paralog_repeat_bubble = (
                                        comp_med_src >= 8.0 &&
                                        nodes[src.u].cov >= 1.35 * comp_med_src &&
                                        nodes[tgt_n.u].cov >= 1.35 * comp_med_src &&
                                        (hi_cov + lo_cov) >= 1.40 * comp_med_src &&
                                        hi_cov <= 2.50 * comp_med_src &&
                                        ratio >= 0.35 &&
                                        lo_cov >= 0.45 * comp_med_src &&
                                        lo_cov >= 5.0
                                    );
                                    // Post-PE: tighten identity >= 0.96 while protecting near-equal-depth paralogs
                                    if (!is_paralog_repeat_bubble && identity >= 0.96 && (
                                            ratio < 0.40 ||
                                            (ed <= 2 && identity >= 0.985 && ratio < 0.65) ||
                                            (max_l <= static_cast<size_t>(2 * k + 20) && ed <= 2 && identity >= 0.98 && ratio < 0.65))) {
                                        should_pop = true;
                                    }
                                }
                            } else {
                                if (!post_pe) {
                                    // Pre-PE metagenome: clean clear error bubbles while preserving >=10% true substrains
                                    if ((ed <= 2 && identity >= 0.985 && ratio < 0.10) ||
                                        (lo_phys <= 3.0 && ratio < 0.20 && ed <= 2) ||
                                        (ratio < 0.04 && identity >= 0.95)) {
                                        should_pop = true;
                                    }
                                } else {
                                    // Post-PE metagenome: preserve substrains strictly
                                    if ((ed <= 2 && identity >= 0.98 && ratio < 0.08) ||
                                        (ratio < 0.15 && lo_phys <= std::max(4.0, 0.02 * hi_phys)) ||
                                        (ed <= 1 && lo_phys <= 3.5)) {
                                        should_pop = true;
                                    }
                                }
                            }

                            if (should_pop) {
                                if (ratio < 0.85) {
                                    for (const auto& m : branches[i].mids) {
                                        nodes[m.u].cov += lo_cov;
                                    }
                                    branches[i].avg_cov += lo_cov;
                                }
                                for (const auto& m : branches[j].mids) {
                                    popped_mark[m.u] = 1u;
                                }
                                branches[j].valid = false;
                                popped++;
                            }
                        }
                    }
                }
                g_begin = g_end;
            }
        }
    }

    if (popped > 0) {
        for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
            if (popped_mark[u]) deactivate_node(u);
        }
        contract_linear_paths();
    }
    return popped;
}

size_t BidirectedUnitigGraph::pop_superbubbles(const std::string& mode, bool post_pe, double mean_read_len) {
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const double phys_scale = (is_meta && mean_read_len > static_cast<double>(k))
        ? (mean_read_len / std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0))
        : 1.0;
    constexpr size_t MAX_SB_NODES = 12u;
    constexpr size_t MAX_PATHS = 16u;
    constexpr size_t MAX_VISITS = 256u;
    const size_t max_sb_len = std::max<size_t>(static_cast<size_t>(4 * k), 1000u);

    auto make_pkey = [](OrientNode nd) noexcept -> uint64_t {
        return (static_cast<uint64_t>(nd.u) << 1) | static_cast<uint64_t>(nd.dir);
    };

    auto append_ov_slice = [&](std::string& dst, OrientNode src, size_t take_tail) {
        const std::string& s = nodes[src.u].seq;
        if (s.empty() || take_tail == 0u) return;
        size_t len = std::min(take_tail, s.size());
        if (src.dir == 0) {
            dst.append(s.data() + (s.size() - len), len);
        } else {
            for (size_t i = len; i-- > 0; ) {
                dst.push_back(comp_base_char(s[i]));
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

    const size_t n = nodes.size();
    std::vector<uint8_t> popped_mark(n, 0u);
    std::vector<std::pair<OrientNode, OrientNode>> remove_edges;
    std::vector<int> dp_prev;
    std::vector<int> dp_curr;
    size_t popped = 0;

    std::vector<uint32_t> comp_id;
    std::vector<double> comp_med;
    if (!is_meta && post_pe) {
        comp_med = compute_component_median_cov(&comp_id);
    }

    for (uint32_t su = 0; su < static_cast<uint32_t>(n); ++su) {
        if (!nodes[su].active || nodes[su].is_circular || popped_mark[su]) continue;
        for (uint8_t sd = 0; sd < 2; ++sd) {
            OrientNode src{su, sd};
            if (out_deg(src) < 2) continue;

            // Bounded forward BFS collecting reachable nodes and branch reach counts
            std::unordered_map<uint64_t, uint32_t> reach_mask;
            std::unordered_map<uint64_t, size_t> reach_dist;
            std::vector<OrientNode> bfs_order;
            std::queue<std::pair<OrientNode, size_t>> q;
            const auto src_outs = outs(src);
            if (src_outs.size() < 2) continue;
            const uint32_t max_bits = static_cast<uint32_t>(std::min<size_t>(src_outs.size(), 30u));

            for (size_t bi = 0; bi < max_bits; ++bi) {
                OrientNode nb = src_outs[bi];
                if (nb.u >= n || !nodes[nb.u].active || nodes[nb.u].is_circular || popped_mark[nb.u]) continue;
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
                if (cur.u >= n || !nodes[cur.u].active || nodes[cur.u].is_circular) continue;
                uint64_t ck = make_pkey(cur);
                uint32_t c_mask = reach_mask[ck];
                size_t c_dist = reach_dist[ck];
                size_t step_add = static_cast<size_t>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nodes[cur.u].seq.size()) - overlap));
                if (cur_len + step_add > max_sb_len) continue;
                if (c_dist >= MAX_SB_NODES) continue;

                for (const auto& nx : outs(cur)) {
                    if (nx.u >= n || !nodes[nx.u].active || nodes[nx.u].is_circular || popped_mark[nx.u]) continue;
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

            // Pick closest candidate exit reached by >= 2 distinct out-branches from src
            OrientNode exit_node{};
            bool found_exit = false;
            size_t best_dist = SIZE_MAX;
            for (const auto& cand : bfs_order) {
                uint64_t ck = make_pkey(cand);
                uint32_t mask = reach_mask[ck];
                if (std::popcount(mask) < 2) continue;
                size_t d = reach_dist[ck];
                if (d < best_dist) {
                    best_dist = d;
                    exit_node = cand;
                    found_exit = true;
                }
            }
            if (!found_exit || exit_node.u == src.u) continue;

            // Enumerate bounded simple paths from src to exit_node
            std::vector<SbPath> paths;
            std::vector<OrientNode> cur_mids;
            size_t visits = 0;

            std::function<void(OrientNode, size_t)> dfs = [&](OrientNode cur, size_t len_acc) {
                if (paths.size() >= MAX_PATHS || ++visits > MAX_VISITS) return;
                for (const auto& nx : outs(cur)) {
                    if (paths.size() >= MAX_PATHS) return;
                    if (nx.u >= n || !nodes[nx.u].active || nodes[nx.u].is_circular || popped_mark[nx.u]) continue;
                    if (nx == exit_node) {
                        SbPath sp;
                        sp.mids = cur_mids;
                        if (cur_mids.empty()) {
                            sp.is_direct = true;
                            append_ov_slice(sp.seq, src, static_cast<size_t>(std::max(0, overlap)));
                            sp.avg_cov = std::min(nodes[src.u].cov, nodes[exit_node.u].cov);
                        } else {
                            sp.is_direct = false;
                            double w_sum = 0.0, cw_sum = 0.0;
                            size_t total_len = nodes[cur_mids[0].u].seq.size();
                            for (size_t i = 0; i < cur_mids.size(); ++i) {
                                size_t ml = nodes[cur_mids[i].u].seq.size();
                                double w = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(ml) - overlap));
                                w_sum += w;
                                cw_sum += nodes[cur_mids[i].u].cov * w;
                                if (i > 0) total_len += (ml > static_cast<size_t>(overlap)) ? (ml - static_cast<size_t>(overlap)) : 0u;
                            }
                            if (total_len > max_sb_len) continue;
                            sp.seq.reserve(total_len);
                            append_orient_seq(sp.seq, cur_mids[0], 0u);
                            for (size_t i = 1; i < cur_mids.size(); ++i) {
                                append_orient_seq(sp.seq, cur_mids[i], static_cast<size_t>(std::max(0, overlap)));
                            }
                            // Trim the shared exit-head overlap so internal paths align 1:1 with direct edges (src_tail_ol)
                            if (overlap > 0 && sp.seq.size() > static_cast<size_t>(overlap)) {
                                sp.seq.resize(sp.seq.size() - static_cast<size_t>(overlap));
                            }
                            sp.avg_cov = (w_sum > 0.0) ? (cw_sum / w_sum) : nodes[cur_mids[0].u].cov;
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
                    size_t ml = nodes[nx.u].seq.size();
                    size_t next_len = cur_mids.empty()
                        ? ml
                        : (len_acc + ((ml > static_cast<size_t>(overlap)) ? (ml - static_cast<size_t>(overlap)) : 0u));
                    if (next_len > max_sb_len) continue;
                    cur_mids.push_back(nx);
                    dfs(nx, next_len);
                    cur_mids.pop_back();
                }
            };
            dfs(src, 0u);
            if (paths.size() < 2) continue;

            // Sort descending by coverage; direct edge ties break after internal path of equal cov
            std::sort(paths.begin(), paths.end(), [](const SbPath& a, const SbPath& b) {
                if (a.avg_cov != b.avg_cov) return a.avg_cov > b.avg_cov;
                if (a.is_direct != b.is_direct) return !a.is_direct;
                return a.seq.size() > b.seq.size();
            });

            // Hierarchical multi-branch evaluation: keep main anchor and any protected substrain branches
            std::vector<size_t> kept_indices;
            kept_indices.push_back(0u);
            bool any_pop_local = false;

            for (size_t j = 1; j < paths.size(); ++j) {
                const auto& lo = paths[j];
                bool pop_this = false;
                size_t merged_into = 0u;

                for (size_t ki : kept_indices) {
                    const auto& hi = paths[ki];
                    size_t max_l = std::max(hi.seq.size(), lo.seq.size());
                    size_t min_l = std::min(hi.seq.size(), lo.seq.size());
                    if (max_l == 0u) continue;
                    int len_diff = static_cast<int>(max_l - min_l);
                    int max_diff = std::max(20, static_cast<int>(0.15 * static_cast<double>(max_l)));

                    double hi_cov = hi.avg_cov;
                    double lo_cov = lo.avg_cov;
                    double hi_phys = hi_cov * phys_scale;
                    double lo_phys = lo_cov * phys_scale;
                    double ratio = (hi_cov > 0.0) ? (lo_cov / hi_cov) : 1.0;

                    const uint32_t s_cid = (src.u < comp_id.size()) ? comp_id[src.u] : UINT32_MAX;
                    const double comp_med_src = (s_cid != UINT32_MAX && s_cid < comp_med.size()) ? comp_med[s_cid] : 0.0;
                    const bool is_paralog_repeat_bubble = (
                        !is_meta &&
                        post_pe &&
                        !lo.is_direct &&
                        comp_med_src >= 8.0 &&
                        nodes[src.u].cov >= 1.35 * comp_med_src &&
                        nodes[exit_node.u].cov >= 1.35 * comp_med_src &&
                        (hi_cov + lo_cov) >= 1.40 * comp_med_src &&
                        hi_cov <= 2.50 * comp_med_src &&
                        ratio >= 0.35 &&
                        lo_cov >= 0.45 * comp_med_src &&
                        lo_cov >= 5.0
                    );

                    bool should_pop = false;
                    if (len_diff <= max_diff) {
                        int max_ed = std::max(2, static_cast<int>(std::floor(0.15 * static_cast<double>(max_l))));
                        int band = std::min(max_ed, std::max(8, len_diff + 6));
                        int ed = banded_edit_distance(hi.seq, lo.seq, band, dp_prev, dp_curr);
                        if (ed <= max_ed) {
                            double identity = 1.0 - static_cast<double>(ed) / static_cast<double>(max_l);
                            if (identity >= 0.85) {
                                if (!is_meta) {
                                    if (post_pe) {
                                        // Isolate post-PE: align with pop_bubbles while protecting equal-depth & multi-copy repeat paralogs
                                        if (!is_paralog_repeat_bubble && identity >= 0.96 && (
                                                ratio < 0.40 ||
                                                (ed <= 2 && identity >= 0.985 && ratio < 0.65) ||
                                                (max_l <= static_cast<size_t>(2 * k + 20) && ed <= 2 && identity >= 0.98 && ratio < 0.65))) {
                                            should_pop = true;
                                        }
                                    } else {
                                        if ((ratio < 0.18 && identity >= 0.90) ||
                                            (lo_phys <= 4.0 && ed <= 2 && identity >= 0.95)) {
                                            should_pop = true;
                                        }
                                    }
                                } else {
                                    // Metagenome: strictly protect >= 8%-10% true substrain branches using physical depth
                                    if (post_pe) {
                                        if ((ed <= 2 && identity >= 0.97 && ratio < 0.08) ||
                                            (ratio < 0.10 && lo_phys <= std::max(4.0, 0.02 * hi_phys)) ||
                                            (ed <= 1 && lo_phys <= 3.5 && ratio < 0.08)) {
                                            should_pop = true;
                                        }
                                    } else {
                                        if ((ed <= 2 && identity >= 0.98 && ratio < 0.08) ||
                                            (lo_phys <= 3.0 && ratio < 0.10 && ed <= 2) ||
                                            (ratio < 0.04 && identity >= 0.90)) {
                                            should_pop = true;
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // Isolate post-PE local large-indel / low-cov alternative bubble guard:
                    // only fires when main arm alone explains >= 70% of both flanks (blocks 2x repeat splits).
                    if (!should_pop && !is_paralog_repeat_bubble && !is_meta && post_pe && !lo.is_direct &&
                        lo.mids.size() <= 2u &&
                        lo.seq.size() <= max_sb_len &&
                        hi.seq.size() <= max_sb_len &&
                        min_l <= static_cast<size_t>(2 * k)) {
                        const double lambda_sc = (comp_med_src > 0.0) ? std::min(hi_cov, comp_med_src) : hi_cov;
                        const bool poisson_sub_sc = (
                            comp_med_src >= 15.0 &&
                            ratio < 0.35 &&
                            lo_cov < 0.35 * comp_med_src &&
                            poisson_lower_tail(lambda_sc, static_cast<int>(std::floor(lo_cov)) + 1) < 1e-4
                        );
                        if (ratio < 0.22 || poisson_sub_sc) {
                            double flank_min = std::min(nodes[src.u].cov, nodes[exit_node.u].cov);
                            double z_cov = (hi_cov - lo_cov) / std::sqrt(std::max(1.0, hi_cov + lo_cov));
                            if (z_cov >= 3.0 && hi_cov >= 0.70 * flank_min) {
                                should_pop = true;
                            }
                        }
                    }

                    // Wave 20.1b: Isolate single-copy closed 2-arm structural indel/VNTR majority convergence.
                    // In a haploid isolate, an isolated 2-arm bubble whose flanks are both 1x single-copy
                    // trunks and whose arm coverages sum strictly to the 1x flank depth cannot represent
                    // two distinct chromosomal copies; converge to the statistically dominant major allele.
                    if (!should_pop && !is_paralog_repeat_bubble && !is_meta && post_pe &&
                        paths.size() == 2u &&
                        !hi.is_direct && !lo.is_direct &&
                        hi.mids.size() <= 2u && lo.mids.size() <= 2u &&
                        hi.seq.size() <= max_sb_len && lo.seq.size() <= max_sb_len &&
                        out_deg(src) == 2 && in_deg(exit_node) == 2) {
                        const size_t min_sc_flank = std::max<size_t>(static_cast<size_t>(2 * k), 500u);
                        const double c_src = nodes[src.u].cov;
                        const double c_ext = nodes[exit_node.u].cov;
                        const double flank_min = std::min(c_src, c_ext);
                        const double flank_max = std::max(c_src, c_ext);
                        const double flank_mean = 0.5 * (c_src + c_ext);
                        const double sum_cov = hi_cov + lo_cov;
                        bool arms_clean_disjoint = (
                            nodes[src.u].seq.size() >= min_sc_flank &&
                            nodes[exit_node.u].seq.size() >= min_sc_flank &&
                            comp_med_src >= 8.0 &&
                            c_src >= 0.65 * comp_med_src && c_src <= 1.45 * comp_med_src &&
                            c_ext >= 0.65 * comp_med_src && c_ext <= 1.45 * comp_med_src &&
                            flank_min > 0.0 && flank_max <= 1.35 * flank_min &&
                            sum_cov >= 0.75 * flank_mean && sum_cov <= 1.35 * flank_mean &&
                            sum_cov <= 1.45 * comp_med_src &&
                            ratio < 0.65 && hi_cov >= 0.55 * flank_min
                        );
                        if (arms_clean_disjoint) {
                            for (const auto& m : hi.mids) {
                                if (in_deg(m) != 1 || out_deg(m) != 1) { arms_clean_disjoint = false; break; }
                            }
                            for (const auto& m : lo.mids) {
                                if (!arms_clean_disjoint) break;
                                if (in_deg(m) != 1 || out_deg(m) != 1) { arms_clean_disjoint = false; break; }
                                for (const auto& mh : hi.mids) {
                                    if (mh.u == m.u) { arms_clean_disjoint = false; break; }
                                }
                            }
                        }
                        if (arms_clean_disjoint) {
                            // Convert k-mer depth to a conservative lower bound on independent spanning physical
                            // read count (clamped <= 4.0 to remain conservative when merged long reads are present).
                            const double geom_scale = (mean_read_len > static_cast<double>(k))
                                ? (mean_read_len / std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0))
                                : 1.0;
                            const double eff_phys_scale = std::clamp(geom_scale, 1.0, 4.0);
                            const double z_cov = ((hi_cov - lo_cov) * eff_phys_scale) /
                                std::sqrt(std::max(1.0, sum_cov * eff_phys_scale));
                            if (z_cov >= 3.0) {
                                should_pop = true;
                            }
                        }
                    }

                    if (should_pop) {
                        pop_this = true;
                        merged_into = ki;
                        break;
                    }
                }

                if (pop_this) {
                    paths[j].keep = false;
                    any_pop_local = true;
                    if (!paths[j].is_direct && !paths[merged_into].is_direct) {
                        double ratio = (paths[merged_into].avg_cov > 0.0)
                            ? (paths[j].avg_cov / paths[merged_into].avg_cov) : 1.0;
                        if (ratio < 0.85) {
                            if (paths.size() == 2u) {
                                for (const auto& m : paths[merged_into].mids) {
                                    nodes[m.u].cov += paths[j].avg_cov;
                                }
                            }
                            paths[merged_into].avg_cov += paths[j].avg_cov;
                        }
                    }
                } else {
                    kept_indices.push_back(j);
                }
            }

            if (!any_pop_local) continue;

            // Protect every node & edge participating in any kept path
            std::unordered_map<uint32_t, uint8_t> kept_node_set;
            std::unordered_map<uint32_t, uint8_t> bubble_node_set;
            bubble_node_set[src.u] = 1u;
            bubble_node_set[exit_node.u] = 1u;
            for (const auto& sp : paths) {
                for (const auto& m : sp.mids) {
                    bubble_node_set[m.u] = 1u;
                    if (sp.keep) kept_node_set[m.u] = 1u;
                }
            }

            auto is_internal_only = [&](uint32_t mu) -> bool {
                OrientNode f{mu, 0};
                for (const auto& p : ins(f)) {
                    if (bubble_node_set.find(p.u) == bubble_node_set.end()) return false;
                }
                for (const auto& qn : outs(f)) {
                    if (bubble_node_set.find(qn.u) == bubble_node_set.end()) return false;
                }
                return true;
            };

            for (const auto& sp : paths) {
                if (sp.keep) continue;
                if (sp.is_direct) {
                    remove_edges.emplace_back(src, exit_node);
                    popped++;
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
                        popped++;
                    } else {
                        // If all nodes are shared/external, only sever unique entry edge from src if safe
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
                            popped++;
                        }
                    }
                }
            }
        }
    }

    if (!remove_edges.empty() || popped > 0) {
        for (const auto& ep : remove_edges) {
            if (ep.first.u < n && ep.second.u < n &&
                nodes[ep.first.u].active && nodes[ep.second.u].active) {
                remove_edge(ep.first, ep.second);
            }
        }
        for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
            if (popped_mark[u]) deactivate_node(u);
        }
        contract_linear_paths();
    }
    return popped;
}

size_t BidirectedUnitigGraph::remove_weak_bridges(const std::string& mode) {
    bool is_meta = (mode == "metagenome" || mode == "meta");
    size_t removed = 0;
    // Include both flanking (k-1) overlaps plus up to 32 bp interior chimeric linker
    size_t max_bridge_len = static_cast<size_t>(2 * k + 32);

    for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
        if (!nodes[u].active || nodes[u].is_circular) continue;
        if (nodes[u].seq.size() >= max_bridge_len) continue;
        OrientNode fwd{u, 0};
        auto l_ns = ins(fwd);
        auto r_ns = outs(fwd);
        if (l_ns.empty() || r_ns.empty()) continue;

        double l_max = 0.0, r_max = 0.0;
        for (const auto& ln : l_ns) {
            if (ln.u != u && nodes[ln.u].active) l_max = std::max(l_max, nodes[ln.u].cov);
        }
        for (const auto& rn : r_ns) {
            if (rn.u != u && nodes[rn.u].active) r_max = std::max(r_max, nodes[rn.u].cov);
        }
        double ref_cov = std::min(l_max, r_max);
        double c = nodes[u].cov;

        bool is_weak = false;
        bool has_left_comp = false;
        for (const auto& ln : l_ns) {
            if (ln.u == u || !nodes[ln.u].active || out_deg(ln) < 2) continue;
            for (const auto& sib : outs(ln)) {
                if (sib.u != u && nodes[sib.u].active && nodes[sib.u].cov >= 0.5 * l_max) {
                    has_left_comp = true;
                    break;
                }
            }
            if (has_left_comp) break;
        }
        bool has_right_comp = false;
        for (const auto& rn : r_ns) {
            if (rn.u == u || !nodes[rn.u].active || in_deg(rn) < 2) continue;
            for (const auto& sib : ins(rn)) {
                if (sib.u != u && nodes[sib.u].active && nodes[sib.u].cov >= 0.5 * r_max) {
                    has_right_comp = true;
                    break;
                }
            }
            if (has_right_comp) break;
        }
        if (!is_meta) {
            // Protect unique high-GC bridges: require a competing higher-coverage branch on at least one flank;
            // also remove bilateral-competing short low-cov chimeric bridges (<=2*k+10, cov<=2.2, ref>=2.5*c).
            bool is_bilateral_chimeric = (
                has_left_comp && has_right_comp &&
                l_ns.size() == 1u && r_ns.size() == 1u &&
                nodes[u].seq.size() <= static_cast<size_t>(2 * k + 10) &&
                c <= 2.2 && ref_cov >= 2.5 * c
            );
            if (is_bilateral_chimeric ||
                ((has_left_comp || has_right_comp) &&
                 ref_cov >= 15.0 && c < 0.05 * ref_cov && (c <= 4.0 || ref_cov >= 100.0))) {
                is_weak = true;
            }
        } else {
            // Only remove weak bridges flanked by competing higher-coverage branches on both sides
            if (has_left_comp && has_right_comp) {
                if (ref_cov >= 150.0 && c < 0.04 * ref_cov) is_weak = true;
                else if (ref_cov >= 20.0 && c <= 2.5 && c < 0.08 * ref_cov) is_weak = true;
            }
        }
        if (is_weak) {
            deactivate_node(u);
            removed++;
        }
    }
    return removed;
}

size_t BidirectedUnitigGraph::simplify_until_converged(
    const std::string& mode,
    int max_iters,
    bool post_pe,
    double mean_read_len
) {
    size_t total_ops = 0;
    int sb_rounds = 0;
    for (int it = 0; it < max_iters; ++it) {
        size_t ops = 0;
        ops += contract_linear_paths();
        ops += prune_low_local_coverage_branches(mode);
        ops += clip_tips(mode, mean_read_len);
        ops += remove_weak_bridges(mode);
        ops += pop_bubbles(mode, post_pe, mean_read_len);
        ops += contract_linear_paths();
        if (post_pe && ops == 0 && sb_rounds < 2) {
            size_t active_cnt = 0;
            for (const auto& nd : nodes) {
                if (nd.active) active_cnt++;
            }
            if (active_cnt <= 250000u) {
                sb_rounds++;
                size_t sb_ops = pop_superbubbles(mode, post_pe, mean_read_len);
                if (sb_ops > 0) {
                    ops += sb_ops + contract_linear_paths();
                }
            } else {
                sb_rounds = 2;
            }
        }
        total_ops += ops;
        if (ops == 0) break;
    }
    return total_ops;
}

size_t BidirectedUnitigGraph::purify_low_cov_1x_graph(const SnrEstimate& snr, double mean_read_len) {
    size_t total_ops = 0u;
    const size_t init_island_len = static_cast<size_t>(2 * k) +
        static_cast<size_t>(std::max(100.0, mean_read_len));
    const size_t max_1x_tip_len = std::max<size_t>(
        static_cast<size_t>(2 * k) + static_cast<size_t>(std::ceil(std::max(0.0, mean_read_len))),
        220u
    );
    const size_t max_1x_bub_len = std::max<size_t>(static_cast<size_t>(4 * k), 256u);
    const size_t max_1x_chimera_len = static_cast<size_t>(2 * k + 24);

    // Step 1: Compact linear paths and purge isolated 1x sequencing-error islands before iterative traversal.
    total_ops += contract_linear_paths(/*allow_compact=*/true);
    {
        size_t init_islands = 0u;
        const size_t n = nodes.size();
        for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode fwd{u, 0};
            if (in_deg(fwd) == 0 && out_deg(fwd) == 0 &&
                nodes[u].cov < 2.0 && nodes[u].seq.size() < init_island_len) {
                deactivate_node(u);
                init_islands++;
            }
        }
        total_ops += init_islands;
        if (init_islands > 0u) {
            compact_active_nodes();
        }
    }

    // Step 2: Iterative topology-driven purification (tips -> 1x error bubbles -> bilateral-rival chimeras -> weld).
    std::vector<uint8_t> mark;
    std::vector<uint32_t> chimera_nodes;
    std::vector<OrientNode> hi_cands;
    hi_cands.reserve(8u);
    std::vector<int> dp_prev;
    std::vector<int> dp_curr;

    for (int iter = 0; iter < 12; ++iter) {
        size_t round_ops = 0u;

        // 2a-1: Fast linear O(V) 1x dead-end spur cleanup (protects any connected 1x unique bridge with out_deg > 0).
        {
            const size_t n = nodes.size();
            mark.assign(n, 0u);
            size_t tips_1x = 0u;
            for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
                if (!nodes[u].active || nodes[u].is_circular) continue;
                if (nodes[u].cov > 1.25 || nodes[u].seq.size() > max_1x_tip_len) continue;
                for (uint8_t d = 0; d < 2; ++d) {
                    OrientNode nd{u, d};
                    if (out_deg(nd) != 0 || in_deg(nd) != 1) continue;
                    OrientNode prev = outs(nd.rc())[0].rc();
                    if (prev.u == u || !nodes[prev.u].active) continue;
                    bool has_better_sib = false;
                    for (const auto& sib : outs(prev)) {
                        if (sib.u == u || !nodes[sib.u].active) continue;
                        if (nodes[sib.u].is_circular || out_deg(sib) > 0 ||
                            nodes[sib.u].cov > nodes[u].cov + 0.25) {
                            has_better_sib = true;
                            break;
                        }
                    }
                    if (has_better_sib) {
                        mark[u] = 1u;
                        tips_1x++;
                        break;
                    }
                }
            }
            if (tips_1x > 0u) {
                for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
                    if (mark[u]) deactivate_node(u);
                }
                round_ops += tips_1x;
                round_ops += contract_linear_paths(/*allow_compact=*/true);
            }
        }

        // 2a-2: Standard isolate tip & compound dead-end subtree clipping; immediately weld exposed unique bridges.
        {
            size_t clipped = clip_tips("isolate", mean_read_len);
            if (clipped > 0u) {
                round_ops += clipped;
                round_ops += contract_linear_paths(/*allow_compact=*/true);
            }
        }

        // 2b-1: Dedicated 1x single/double-error micro-bubble popping against any cov >= 2.0 parallel arm.
        {
            const size_t n = nodes.size();
            mark.assign(n, 0u);
            size_t popped_1x = 0u;
            for (uint32_t su = 0; su < static_cast<uint32_t>(n); ++su) {
                if (!nodes[su].active || nodes[su].is_circular || mark[su]) continue;
                for (uint8_t sd = 0; sd < 2; ++sd) {
                    OrientNode src{su, sd};
                    if (out_deg(src) < 2) continue;
                    const auto& src_outs = outs(src);
                    for (const auto& lo : src_outs) {
                        if (lo.u == su || !nodes[lo.u].active || nodes[lo.u].is_circular || mark[lo.u]) continue;
                        if (nodes[lo.u].cov > 1.25 || nodes[lo.u].seq.size() > max_1x_bub_len) continue;
                        if (in_deg(lo) != 1 || out_deg(lo) != 1) continue;
                        OrientNode tgt = outs(lo)[0];
                        if (tgt.u == lo.u || tgt.u == su || !nodes[tgt.u].active) continue;

                        const size_t lo_len = nodes[lo.u].seq.size();
                        hi_cands.clear();
                        for (const auto& cand : src_outs) {
                            if (cand.u == lo.u || cand.u == su || cand.u == tgt.u) continue;
                            if (!nodes[cand.u].active || nodes[cand.u].is_circular || mark[cand.u]) continue;
                            if (nodes[cand.u].cov < 2.0) continue;
                            const size_t hi_len = nodes[cand.u].seq.size();
                            const size_t max_l = std::max(hi_len, lo_len);
                            const size_t min_l = std::min(hi_len, lo_len);
                            if (max_l == 0u || max_l - min_l > 3u) continue;
                            if (!has_edge(cand, tgt)) continue;
                            hi_cands.push_back(cand);
                        }
                        if (hi_cands.empty()) continue;
                        if (hi_cands.size() > 1u) {
                            std::sort(hi_cands.begin(), hi_cands.end(), [&](OrientNode a, OrientNode b) {
                                return nodes[a.u].cov > nodes[b.u].cov;
                            });
                        }

                        const std::string lo_seq = orient_seq(lo);
                        for (const auto& hi : hi_cands) {
                            const std::string hi_seq = orient_seq(hi);
                            const size_t max_l = std::max(hi_seq.size(), lo_seq.size());
                            const int max_ed = std::max(2, static_cast<int>(std::floor(0.10 * static_cast<double>(max_l))));
                            const int ed = banded_edit_distance(hi_seq, lo_seq, max_ed, dp_prev, dp_curr);
                            const double identity = 1.0 - static_cast<double>(ed) / static_cast<double>(max_l);
                            if (ed <= 2 || (ed <= max_ed && identity >= 0.90)) {
                                nodes[hi.u].cov += nodes[lo.u].cov;
                                mark[lo.u] = 1u;
                                popped_1x++;
                                break;
                            }
                        }
                    }
                }
            }
            if (popped_1x > 0u) {
                for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
                    if (mark[u]) deactivate_node(u);
                }
                round_ops += popped_1x;
                round_ops += contract_linear_paths(/*allow_compact=*/true);
            }
        }

        // 2b-2: General pre-PE bubble cleanup (handles 2-hop and higher-coverage sequencing-error bubbles).
        round_ops += pop_bubbles("isolate", /*post_pe=*/false, mean_read_len);

        // 2c: Remove 1x chimeric cross-links flanked on BOTH sides by strong competing sibling branches.
        // Unique 1x bridges connecting two trunks lack bilateral rivals and are strictly preserved.
        {
            const size_t n = nodes.size();
            chimera_nodes.clear();
            for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
                if (!nodes[u].active || nodes[u].is_circular) continue;
                if (nodes[u].cov > 1.25 || nodes[u].seq.size() > max_1x_chimera_len) continue;
                OrientNode fwd{u, 0};
                if (in_deg(fwd) != 1 || out_deg(fwd) != 1) continue;
                OrientNode L = outs(fwd.rc())[0].rc();
                OrientNode R = outs(fwd)[0];
                if (L.u == u || R.u == u || !nodes[L.u].active || !nodes[R.u].active) continue;

                const double min_rival_cov = std::max(3.0, 3.0 * nodes[u].cov);
                bool has_left_rival = false;
                for (const auto& x : outs(L)) {
                    if (x != fwd && x.u != u && nodes[x.u].active && nodes[x.u].cov >= min_rival_cov) {
                        has_left_rival = true;
                        break;
                    }
                }
                if (!has_left_rival) continue;

                bool has_right_rival = false;
                for (const auto& y_rc : outs(R.rc())) {
                    OrientNode y = y_rc.rc();
                    if (y != fwd && y.u != u && nodes[y.u].active && nodes[y.u].cov >= min_rival_cov) {
                        has_right_rival = true;
                        break;
                    }
                }
                if (has_right_rival) {
                    chimera_nodes.push_back(u);
                }
            }
            for (uint32_t u : chimera_nodes) {
                if (nodes[u].active) {
                    deactivate_node(u);
                    round_ops++;
                }
            }
        }

        // 2d: Weld surviving linear paths (including unique 1x bridges now bounded by single-entry trunks).
        round_ops += contract_linear_paths(/*allow_compact=*/true);

        total_ops += round_ops;
        if (round_ops == 0u) break;
    }

    // Step 3: Sweep newly exposed isolated low-coverage fragments, then converge with standard isolate simplifier.
    {
        const double final_island_cov = std::max(2.0, 0.25 * static_cast<double>(snr.main_peak));
        size_t final_islands = 0u;
        const size_t n = nodes.size();
        for (uint32_t u = 0; u < static_cast<uint32_t>(n); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode fwd{u, 0};
            if (in_deg(fwd) == 0 && out_deg(fwd) == 0 &&
                nodes[u].cov < final_island_cov && nodes[u].seq.size() < init_island_len) {
                deactivate_node(u);
                final_islands++;
            }
        }
        total_ops += final_islands;
        if (final_islands > 0u) {
            compact_active_nodes();
        }
    }
    total_ops += simplify_until_converged("isolate", 8, /*post_pe=*/false, mean_read_len);
    return total_ops;
}

size_t BidirectedUnitigGraph::clean_short_isolated_noise(const std::string& mode) {
    bool is_meta = (mode == "metagenome" || mode == "meta");
    // Single-base sequencing error island spans up to 2*k - 1 bp
    size_t min_noise_len = static_cast<size_t>(std::max(2 * k + 1, 120));
    double min_noise_cov = is_meta ? 4.0 : 4.5;
    size_t removed = 0;

    for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
        if (!nodes[u].active || nodes[u].is_circular) continue;
        OrientNode fwd{u, 0};
        if (in_deg(fwd) != 0 || out_deg(fwd) != 0) continue;
        if (nodes[u].seq.size() < min_noise_len && nodes[u].cov < min_noise_cov) {
            deactivate_node(u);
            removed++;
        }
    }
    return removed;
}

size_t BidirectedUnitigGraph::clean_spectral_valley_isolated_noise(
    const SnrEstimate& snr,
    const std::string& mode,
    double mean_read_len
) {
    if (!snr.has_clear_valley || snr.valley <= static_cast<int>(snr.min_cov)) return 0;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const int read_len_i = (mean_read_len > 0.0) ? static_cast<int>(std::ceil(mean_read_len)) : k;
    const size_t max_len = is_meta
        ? static_cast<size_t>(std::max(2 * k + 1, 150))
        : static_cast<size_t>(std::max(2 * k + read_len_i, 2 * k + 1));

    std::vector<uint32_t> comp_id;
    std::vector<size_t> comp_len;
    std::vector<double> comp_med = compute_component_median_cov(&comp_id, &comp_len);

    const size_t min_comp_len = static_cast<size_t>(std::max(500, 3 * k));
    const double min_comp_cov = std::max(4.0, static_cast<double>(snr.min_cov));
    double min_sig_comp_med = std::numeric_limits<double>::infinity();
    for (size_t i = 0; i < comp_med.size(); ++i) {
        if (comp_len[i] >= min_comp_len && comp_med[i] >= min_comp_cov) {
            if (comp_med[i] < min_sig_comp_med) min_sig_comp_med = comp_med[i];
        }
    }

    double cutoff = static_cast<double>(snr.valley);
    if (std::isfinite(min_sig_comp_med)) {
        const double poisson_floor = std::max(0.0, min_sig_comp_med - 3.0 * std::sqrt(min_sig_comp_med));
        const double safe_floor = std::min(poisson_floor, 0.5 * min_sig_comp_med);
        cutoff = std::min(static_cast<double>(snr.valley), safe_floor);
    } else if (is_meta) {
        return 0;
    }
    if (cutoff <= 0.0) return 0;

    size_t removed = 0;
    for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
        if (!nodes[u].active || nodes[u].is_circular) continue;
        OrientNode fwd{u, 0};
        if (in_deg(fwd) != 0 || out_deg(fwd) != 0) continue;
        if (nodes[u].seq.size() <= max_len && nodes[u].cov < cutoff) {
            deactivate_node(u);
            removed++;
        }
    }
    return removed;
}

size_t BidirectedUnitigGraph::clean_high_depth_isolated_noise(
    int main_peak,
    const std::string& mode,
    double mean_read_len
) {
    if (main_peak <= 0) return 0;
    SnrEstimate synth;
    synth.main_peak = main_peak;
    synth.min_cov = 2u;
    synth.valley = std::max(0, main_peak / 4);
    synth.has_clear_valley = (synth.valley > static_cast<int>(synth.min_cov));
    return clean_spectral_valley_isolated_noise(synth, mode, mean_read_len);
}

RepeatReport BidirectedUnitigGraph::resolve_repeats_with_pe(
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const ReadPairPool* pool,
    const std::string& mode
) {
    RepeatReport rep;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const double cov_ratio_lo = is_meta ? 0.25 : 0.20;
    const double cov_ratio_hi = is_meta ? 4.00 : 5.00;
    const bool use_pool = (pool != nullptr && pool->loaded && pool->has_r2 && pool->pair_count() > 0);
    const bool has_r2 = use_pool || (!fq2.empty() && fq2 != "-");
    const int n_threads = std::max(1, threads);

    constexpr int IK = 31;
    constexpr size_t MIN_INDEX_NODE_LEN = 40u;
    constexpr size_t SPAN_BINS = 128u;
    constexpr int SPAN_BIN_WIDTH = 16; // covers [0, 2048) bp
    constexpr int MAX_ROUNDS = 3;
    constexpr size_t MAX_INS_SAMPLES = 50000u;
    constexpr size_t MAX_CROSS_KEYS_PER_THREAD = 250000u;

    KmerCodec<uint64_t> ik_codec(IK);
    struct KmerLoc {
        uint32_t u = 0;
        uint32_t pos = 0;
        uint8_t is_rc = 0; // 0 = forward matches unitig +, 1 = forward matches unitig -
        uint8_t valid = 1; // 1 = unique, 0 = ambiguous (seen >= 2 times)
    };

    struct Vote {
        uint32_t u = 0;
        bool fwd = true;
        int64_t start_est = 0; // read 0 on u+ (if fwd) or rc(u) start formula below
        int64_t end_est = 0;   // start_est + L (u+ coords)
        int cnt = 0;
    };

    struct ReadHit {
        bool mapped = false;
        uint32_t u = 0;
        int64_t start_pos = 0;
        int64_t end_pos = 0;
        bool fwd_strand = true;
        int votes = 0;
    };

    struct TransKey {
        uint32_t ridx = 0;
        uint16_t in_i = 0;
        uint16_t out_j = 0;
        bool operator==(const TransKey& o) const noexcept {
            return ridx == o.ridx && in_i == o.in_i && out_j == o.out_j;
        }
    };
    struct TransKeyHash {
        size_t operator()(const TransKey& k) const noexcept {
            uint64_t x = (static_cast<uint64_t>(k.ridx) << 32) |
                         (static_cast<uint64_t>(k.in_i) << 16) |
                         static_cast<uint64_t>(k.out_j);
            return static_cast<size_t>(splitmix64(x));
        }
    };
    struct SpanAgg {
        uint32_t total = 0;
        std::array<uint32_t, SPAN_BINS> hist{};
        inline void add_span(double est_span) noexcept {
            int b = 0;
            if (est_span > 0.0) {
                b = static_cast<int>(est_span / static_cast<double>(SPAN_BIN_WIDTH));
                if (b >= static_cast<int>(SPAN_BINS)) b = static_cast<int>(SPAN_BINS - 1);
            }
            hist[static_cast<size_t>(b)]++;
            total++;
        }
        inline void merge_from(const SpanAgg& o) noexcept {
            total += o.total;
            for (size_t i = 0; i < SPAN_BINS; ++i) hist[i] += o.hist[i];
        }
    };

    struct CrossKey {
        uint64_t k1 = 0;
        uint64_t k2 = 0;
        bool operator==(const CrossKey& o) const noexcept {
            return k1 == o.k1 && k2 == o.k2;
        }
    };
    struct CrossKeyHash {
        size_t operator()(const CrossKey& k) const noexcept {
            return static_cast<size_t>(splitmix64(k.k1 ^ splitmix64(k.k2 + 0x9E3779B97F4A7C15ULL)));
        }
    };
    struct PairStat {
        uint32_t count = 0;
        double sum_d = 0.0;
        double sum_d2 = 0.0;
        inline void add(double d) noexcept {
            count++;
            sum_d += d;
            sum_d2 += d * d;
        }
        inline void merge_from(const PairStat& o) noexcept {
            count += o.count;
            sum_d += o.sum_d;
            sum_d2 += o.sum_d2;
        }
    };

    auto make_port_key = [](OrientNode n) noexcept -> uint64_t {
        return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
    };

    auto start_on_orient = [&](uint32_t u, bool fwd, int64_t start_pos, int64_t end_pos) noexcept -> int64_t {
        int64_t Lu = static_cast<int64_t>(nodes[u].seq.size());
        return fwd ? start_pos : (Lu - end_pos);
    };

    auto check_cov_compat = [&](uint32_t u_in, uint32_t u_out) noexcept -> bool {
        double ci = nodes[u_in].cov;
        double co = nodes[u_out].cov;
        if (ci <= 0.0 || co <= 0.0) return true;
        double ratio = ci / co;
        return ratio >= cov_ratio_lo && ratio <= cov_ratio_hi;
    };

    auto build_unique_index = [&](FlatRobinHoodMap<uint64_t, KmerLoc>& uniq_idx, std::vector<uint32_t>& uniq_cnt_per_node) -> size_t {
        size_t est_kmers = 0;
        for (const auto& nd : nodes) {
            if (nd.active && nd.seq.size() >= MIN_INDEX_NODE_LEN) {
                est_kmers += nd.seq.size() - static_cast<size_t>(IK) + 1u;
            }
        }
        uniq_idx = FlatRobinHoodMap<uint64_t, KmerLoc>(std::max<size_t>(1024, est_kmers + 64), 0.72f);
        uniq_cnt_per_node.assign(nodes.size(), 0u);

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active) continue;
            const std::string& s = nodes[u].seq;
            if (s.size() < MIN_INDEX_NODE_LEN) continue;
            uint64_t curr = 0;
            int valid = 0;
            for (size_t i = 0; i < s.size(); ++i) {
                uint8_t b = char_to_2bit(s[i]);
                if (b == 0xFF) { curr = 0; valid = 0; continue; }
                curr = ik_codec.shift_left(curr, b);
                valid++;
                if (valid >= IK) {
                    uint64_t rc = ik_codec.rev_comp(curr);
                    uint64_t ck = (curr < rc) ? curr : rc;
                    uint8_t is_rc = (curr < rc) ? 0u : 1u;
                    KmerLoc* ex = uniq_idx.find(ck);
                    if (ex == nullptr) {
                        uniq_idx.set(ck, KmerLoc{u, static_cast<uint32_t>(i + 1 - static_cast<size_t>(IK)), is_rc, 1u});
                    } else {
                        ex->valid = 0u;
                    }
                }
            }
        }
        size_t n_uniq = 0;
        uniq_idx.for_each([&](uint64_t, const KmerLoc& loc) {
            if (loc.valid) {
                n_uniq++;
                if (loc.u < uniq_cnt_per_node.size()) uniq_cnt_per_node[loc.u]++;
            }
        });
        return n_uniq;
    };

    auto map_read_votes = [&](const FlatRobinHoodMap<uint64_t, KmerLoc>& uniq_idx, std::string_view rseq, std::vector<Vote>& votes) -> ReadHit {
        ReadHit best;
        votes.clear();
        const size_t L = rseq.size();
        if (L < static_cast<size_t>(IK)) return best;
        constexpr size_t step = 6u;

        auto push_probe = [&](size_t pos) {
            uint64_t km = 0;
            if (!ik_codec.encode(rseq, pos, km)) return;
            uint64_t rc = ik_codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_is_rc = (km < rc) ? 0u : 1u;
            const KmerLoc* loc = uniq_idx.find(ck);
            if (!loc || !loc->valid) return;

            bool fwd = (r_is_rc == loc->is_rc);
            int64_t start_est = fwd
                ? (static_cast<int64_t>(loc->pos) - static_cast<int64_t>(pos))
                : (static_cast<int64_t>(loc->pos) + static_cast<int64_t>(IK) + static_cast<int64_t>(pos) - static_cast<int64_t>(L));
            int64_t end_est = start_est + static_cast<int64_t>(L);

            for (auto& v : votes) {
                if (v.u == loc->u && v.fwd == fwd && std::llabs(v.start_est - start_est) <= 10) {
                    v.cnt++;
                    return;
                }
            }
            votes.push_back({loc->u, fwd, start_est, end_est, 1});
        };

        for (size_t pos = 0; pos + static_cast<size_t>(IK) <= L; pos += step) push_probe(pos);
        if ((L - static_cast<size_t>(IK)) % step != 0) push_probe(L - static_cast<size_t>(IK));

        if (votes.empty()) return best;
        std::sort(votes.begin(), votes.end(), [](const Vote& a, const Vote& b) {
            if (a.cnt != b.cnt) return a.cnt > b.cnt;
            return a.u < b.u;
        });
        if (votes.size() >= 2 && votes[0].u != votes[1].u && votes[1].cnt >= votes[0].cnt) {
            return best; // ambiguous tie
        }
        // Strictly require votes >= 2 to reject single 31-mer random collisions
        if (votes[0].cnt >= 2) {
            best.mapped = true;
            best.u = votes[0].u;
            best.fwd_strand = votes[0].fwd;
            best.start_pos = votes[0].start_est;
            best.end_pos = votes[0].end_est;
            best.votes = votes[0].cnt;
        }
        return best;
    };

    auto check_inward_to_repeat = [&](const ReadHit& h, uint8_t side, uint8_t nbr_dir, int64_t& dist_out) -> bool {
        int64_t L = static_cast<int64_t>(nodes[h.u].seq.size());
        if (side == 0) {
            if (nbr_dir == 0) {
                if (!h.fwd_strand) return false;
                dist_out = L - h.start_pos;
            } else {
                if (h.fwd_strand) return false;
                dist_out = h.end_pos;
            }
        } else {
            if (nbr_dir == 0) {
                if (h.fwd_strand) return false;
                dist_out = h.end_pos;
            } else {
                if (!h.fwd_strand) return false;
                dist_out = L - h.start_pos;
            }
        }
        return dist_out >= 0;
    };

    const size_t min_anchor_len = static_cast<size_t>(std::max(k + 20, 140));
    double mu = 400.0;
    double sigma = 100.0;
    bool insert_estimated = false;
    size_t max_ins_per_thread = std::max<size_t>(1000u, (MAX_INS_SAMPLES + static_cast<size_t>(n_threads) - 1u) / static_cast<size_t>(n_threads));

    for (int round = 0; round < MAX_ROUNDS; ++round) {
        std::vector<uint32_t> repeat_ids;
        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode fwd{u, 0};
            if (in_deg(fwd) >= 2 && out_deg(fwd) >= 2) {
                repeat_ids.push_back(u);
            }
        }
        if (round == 0) {
            rep.n_repeat_nodes = static_cast<int>(repeat_ids.size());
            if (repeat_ids.empty()) {
                rep.status = "FULLY_RESOLVABLE";
                return rep;
            }
            if (!has_r2) {
                rep.status = "IDENTIFIABILITY_LIMIT";
                rep.n_unresolved_repeats = static_cast<int>(repeat_ids.size());
                for (uint32_t ru : repeat_ids) {
                    OrientNode fwd{ru, 0};
                    rep.nodes.push_back({ru, nodes[ru].seq.size(), in_deg(fwd), out_deg(fwd), false, "single_end_no_pe_evidence", 0});
                }
                return rep;
            }
        } else if (repeat_ids.empty()) {
            break;
        }

        FlatRobinHoodMap<uint64_t, KmerLoc> uniq_idx;
        std::vector<uint32_t> uniq_cnt_per_node;
        size_t n_uniq = build_unique_index(uniq_idx, uniq_cnt_per_node);
        if (round == 0) rep.n_unique_kmers = n_uniq;

        struct RepeatInfo {
            uint32_t ru = 0;
            std::vector<OrientNode> in_ports;
            std::vector<OrientNode> out_ports;
            std::vector<std::vector<int>> ev;
            int total_ev = 0;
        };
        std::vector<RepeatInfo> rinfos;
        rinfos.reserve(repeat_ids.size());
        std::unordered_map<uint32_t, std::vector<std::tuple<size_t, uint8_t, size_t, uint8_t>>> nbr_index;

        for (uint32_t ru : repeat_ids) {
            RepeatInfo ri;
            ri.ru = ru;
            OrientNode fwd{ru, 0};
            ri.in_ports = ins(fwd);
            ri.out_ports = outs(fwd);
            ri.ev.assign(ri.in_ports.size(), std::vector<int>(ri.out_ports.size(), 0));
            size_t ridx = rinfos.size();
            for (size_t i = 0; i < ri.in_ports.size(); ++i) {
                nbr_index[ri.in_ports[i].u].push_back({ridx, 0u, i, ri.in_ports[i].dir});
            }
            for (size_t j = 0; j < ri.out_ports.size(); ++j) {
                nbr_index[ri.out_ports[j].u].push_back({ridx, 1u, j, ri.out_ports[j].dir});
            }
            rinfos.push_back(std::move(ri));
        }

        auto is_valid_anchor = [&](uint32_t u) -> bool {
            if (u >= nodes.size() || !nodes[u].active || nodes[u].is_circular) return false;
            if (nodes[u].seq.size() < min_anchor_len) return false;
            if (u >= uniq_cnt_per_node.size() || uniq_cnt_per_node[u] < 3u) return false;
            OrientNode f{u, 0};
            if (in_deg(f) >= 2 && out_deg(f) >= 2) return false;
            if ((in_deg(f) >= 2 || out_deg(f) >= 2) && nodes[u].seq.size() < static_cast<size_t>(k + 60)) return false;
            return true;
        };

        struct ThreadLocalAgg {
            std::vector<int64_t> ins_samples;
            std::unordered_map<TransKey, SpanAgg, TransKeyHash> map_1hop;
            std::unordered_map<TransKey, uint32_t, TransKeyHash> map_thread;
            std::unordered_map<CrossKey, PairStat, CrossKeyHash> map_cross;
            size_t mapped_pairs = 0;
        };
        std::vector<ThreadLocalAgg> t_aggs(static_cast<size_t>(n_threads));
        for (auto& ta : t_aggs) {
            ta.ins_samples.reserve(std::min<size_t>(max_ins_per_thread, 8192u));
        }

        // Record single-read threading across short repeats (r_len < read_len)
        auto record_read_threading = [&](const std::vector<Vote>& votes, size_t read_len, ThreadLocalAgg& ta) {
            if (votes.size() < 2) return;
            for (size_t a = 0; a < votes.size(); ++a) {
                const auto& va = votes[a];
                if (va.cnt < 2) continue;
                auto ita = nbr_index.find(va.u);
                if (ita == nbr_index.end()) continue;
                OrientNode a_n{va.u, static_cast<uint8_t>(va.fwd ? 0 : 1)};
                int64_t La = static_cast<int64_t>(nodes[a_n.u].seq.size());
                int64_t end_a_on_r = La - start_on_orient(va.u, va.fwd, va.start_est, va.end_est);

                for (size_t b = 0; b < votes.size(); ++b) {
                    if (a == b) continue;
                    const auto& vb = votes[b];
                    if (vb.cnt < 2 || vb.u == va.u) continue;
                    auto itb = nbr_index.find(vb.u);
                    if (itb == nbr_index.end()) continue;
                    OrientNode b_n{vb.u, static_cast<uint8_t>(vb.fwd ? 0 : 1)};
                    int64_t start_b_on_r = -start_on_orient(vb.u, vb.fwd, vb.start_est, vb.end_est);

                    for (const auto& ea : ita->second) {
                        size_t ridx = std::get<0>(ea);
                        if (ridx > 0xFFFFFFFFu) continue;
                        uint8_t sa = std::get<1>(ea);
                        size_t pa = std::get<2>(ea);
                        const auto& ri = rinfos[ridx];
                        size_t rlen = nodes[ri.ru].seq.size();
                        if (rlen >= read_len) continue;

                        for (const auto& eb : itb->second) {
                            if (std::get<0>(eb) != ridx) continue;
                            uint8_t sb = std::get<1>(eb);
                            if (sa == sb) continue;
                            size_t pb = std::get<2>(eb);
                            size_t in_i = (sa == 0u) ? pa : pb;
                            size_t out_j = (sa == 1u) ? pa : pb;
                            if (in_i > 0xFFFFu || out_j > 0xFFFFu) continue;

                            bool dir_ok = false;
                            if (sa == 0u && sb == 1u) {
                                dir_ok = (a_n == ri.in_ports[in_i] && b_n == ri.out_ports[out_j]);
                            } else if (sa == 1u && sb == 0u) {
                                dir_ok = (a_n == ri.out_ports[out_j].rc() && b_n == ri.in_ports[in_i].rc());
                            }
                            if (!dir_ok) continue;

                            int64_t expected_b = end_a_on_r + static_cast<int64_t>(rlen) - 2 * static_cast<int64_t>(overlap);
                            if (std::llabs(start_b_on_r - expected_b) <= 4) {
                                ta.map_thread[TransKey{static_cast<uint32_t>(ridx), static_cast<uint16_t>(in_i), static_cast<uint16_t>(out_j)}]++;
                            }
                        }
                    }
                }
            }
        };

        auto process_pair = [&](std::string_view s1, std::string_view s2, std::vector<Vote>& v1, std::vector<Vote>& v2, ThreadLocalAgg& ta) {
            ReadHit h1 = map_read_votes(uniq_idx, s1, v1);
            record_read_threading(v1, s1.size(), ta);
            ReadHit h2 = map_read_votes(uniq_idx, s2, v2);
            record_read_threading(v2, s2.size(), ta);
            if (!h1.mapped || !h2.mapped) return;

            ta.mapped_pairs++;
            if (h1.u == h2.u && h1.fwd_strand != h2.fwd_strand) {
                size_t ulen = nodes[h1.u].seq.size();
                if (ulen >= 1000 && ta.ins_samples.size() < max_ins_per_thread && (ulen >= 2000 || ta.ins_samples.size() < 400)) {
                    int64_t ins = h1.fwd_strand ? (h2.end_pos - h1.start_pos) : (h1.end_pos - h2.start_pos);
                    if (ins >= 50 && ins <= 2000) {
                        ta.ins_samples.push_back(ins);
                    }
                }
            } else if (h1.u != h2.u) {
                // 1-hop FR spanning aggregation (no lock, no hard cap, signed r_int!)
                auto it1 = nbr_index.find(h1.u);
                auto it2 = nbr_index.find(h2.u);
                if (it1 != nbr_index.end() && it2 != nbr_index.end()) {
                    for (const auto& e1 : it1->second) {
                        size_t ridx = std::get<0>(e1);
                        if (ridx > 0xFFFFFFFFu) continue;
                        uint8_t side1 = std::get<1>(e1);
                        for (const auto& e2 : it2->second) {
                            if (std::get<0>(e2) != ridx) continue;
                            uint8_t side2 = std::get<1>(e2);
                            if (side1 == side2) continue;

                            size_t in_i = (side1 == 0u) ? std::get<2>(e1) : std::get<2>(e2);
                            size_t out_j = (side1 == 1u) ? std::get<2>(e1) : std::get<2>(e2);
                            if (in_i > 0xFFFFu || out_j > 0xFFFFu) continue;
                            uint8_t in_dir = (side1 == 0u) ? std::get<3>(e1) : std::get<3>(e2);
                            uint8_t out_dir = (side1 == 1u) ? std::get<3>(e1) : std::get<3>(e2);
                            const ReadHit& h_in = (side1 == 0u) ? h1 : h2;
                            const ReadHit& h_out = (side1 == 1u) ? h1 : h2;

                            int64_t d_in = 0, d_out = 0;
                            if (!check_inward_to_repeat(h_in, 0u, in_dir, d_in)) continue;
                            if (!check_inward_to_repeat(h_out, 1u, out_dir, d_out)) continue;

                            double r_int = static_cast<double>(
                                static_cast<ptrdiff_t>(nodes[rinfos[ridx].ru].seq.size()) - 2 * static_cast<ptrdiff_t>(overlap)
                            );
                            double est_span = static_cast<double>(d_in) + r_int + static_cast<double>(d_out);
                            if (est_span >= -static_cast<double>(overlap) && est_span <= 2048.0) {
                                ta.map_1hop[TransKey{static_cast<uint32_t>(ridx), static_cast<uint16_t>(in_i), static_cast<uint16_t>(out_j)}].add_span(est_span);
                            }
                        }
                    }
                }

                // Multi-hop cross-anchor stats aggregation (symmetric, dead-end filtered)
                if (is_valid_anchor(h1.u) && is_valid_anchor(h2.u)) {
                    OrientNode n1{h1.u, static_cast<uint8_t>(h1.fwd_strand ? 0 : 1)};
                    OrientNode n2{h2.u, static_cast<uint8_t>(h2.fwd_strand ? 1 : 0)};
                    int64_t L1 = static_cast<int64_t>(nodes[h1.u].seq.size());
                    int64_t L2 = static_cast<int64_t>(nodes[h2.u].seq.size());
                    int64_t d1 = h1.fwd_strand ? (L1 - h1.start_pos) : h1.end_pos;
                    int64_t d2 = h2.fwd_strand ? (L2 - h2.start_pos) : h2.end_pos;
                    if (d1 >= 0 && d2 >= 0) {
                        double d_sum = static_cast<double>(d1 + d2);
                        if (d_sum <= 2000.0 && out_deg(n1) > 0 && in_deg(n2) > 0) {
                            CrossKey ck{make_port_key(n1), make_port_key(n2)};
                            auto it_c = ta.map_cross.find(ck);
                            if (it_c != ta.map_cross.end()) {
                                it_c->second.add(d_sum);
                            } else if (ta.map_cross.size() < MAX_CROSS_KEYS_PER_THREAD) {
                                ta.map_cross[ck].add(d_sum);
                            }
                            CrossKey ckr{make_port_key(n2.rc()), make_port_key(n1.rc())};
                            auto it_r = ta.map_cross.find(ckr);
                            if (it_r != ta.map_cross.end()) {
                                it_r->second.add(d_sum);
                            } else if (ta.map_cross.size() < MAX_CROSS_KEYS_PER_THREAD) {
                                ta.map_cross[ckr].add(d_sum);
                            }
                        }
                    }
                }
            }
        };

        if (use_pool) {
            const size_t np = pool->pair_count();
            #pragma omp parallel num_threads(n_threads)
            {
                int tid = omp_get_thread_num();
                auto& ta = t_aggs[static_cast<size_t>(tid)];
                std::string buf1, buf2;
                std::vector<Vote> v1, v2;
                v1.reserve(16);
                v2.reserve(16);
                #pragma omp for schedule(static, 512)
                for (size_t i = 0; i < np; ++i) {
                    if (pool->r1_len(i) == 0 || pool->r2_len(i) == 0) continue;
                    pool->decode_r1_into(i, buf1);
                    pool->decode_r2_into(i, buf2);
                    process_pair(buf1, buf2, v1, v2, ta);
                }
            }
        } else {
            FastqFileReader r1(fq1);
            FastqFileReader r2(fq2);
            if (r1.is_open() && r2.is_open()) {
                constexpr size_t PBATCH = 8192;
                std::vector<std::pair<std::string, std::string>> pbatch;
                pbatch.reserve(PBATCH);
                std::string seq1, seq2;
                size_t total_pairs = 0;

                auto flush_pb = [&]() {
                    int np = static_cast<int>(pbatch.size());
                    if (np == 0) return;
                    #pragma omp parallel num_threads(n_threads)
                    {
                        int tid = omp_get_thread_num();
                        auto& ta = t_aggs[static_cast<size_t>(tid)];
                        std::vector<Vote> v1, v2;
                        v1.reserve(16);
                        v2.reserve(16);
                        #pragma omp for schedule(static, 256)
                        for (int i = 0; i < np; ++i) {
                            process_pair(
                                pbatch[static_cast<size_t>(i)].first,
                                pbatch[static_cast<size_t>(i)].second,
                                v1, v2, ta
                            );
                        }
                    }
                };

                while (true) {
                    if (max_pairs > 0 && total_pairs >= max_pairs) break;
                    if (!r1.next_seq(seq1) || !r2.next_seq(seq2)) break;
                    total_pairs++;
                    pbatch.emplace_back(std::move(seq1), std::move(seq2));
                    if (pbatch.size() >= PBATCH) {
                        flush_pb();
                        pbatch.clear();
                    }
                }
                if (!pbatch.empty()) {
                    flush_pb();
                    pbatch.clear();
                }
            }
        }

        // Reduce thread-local aggregates
        std::vector<int64_t> insert_samples;
        std::unordered_map<TransKey, SpanAgg, TransKeyHash> agg_1hop;
        std::unordered_map<TransKey, uint32_t, TransKeyHash> agg_thread;
        std::unordered_map<uint64_t, std::unordered_map<uint64_t, PairStat>> links;
        size_t round_mapped_pairs = 0;

        for (auto& ta : t_aggs) {
            round_mapped_pairs += ta.mapped_pairs;
            if (insert_samples.size() < MAX_INS_SAMPLES) {
                size_t take = std::min(ta.ins_samples.size(), MAX_INS_SAMPLES - insert_samples.size());
                insert_samples.insert(insert_samples.end(), ta.ins_samples.begin(), ta.ins_samples.begin() + static_cast<ptrdiff_t>(take));
            }
            for (const auto& kv : ta.map_1hop) agg_1hop[kv.first].merge_from(kv.second);
            for (const auto& kv : ta.map_thread) agg_thread[kv.first] += kv.second;
            for (const auto& kv : ta.map_cross) links[kv.first.k1][kv.first.k2].merge_from(kv.second);
            ta = ThreadLocalAgg{}; // release thread-local memory promptly
        }

        if (round == 0) rep.n_mapped_pairs = round_mapped_pairs;

        if (insert_samples.size() >= 20) {
            std::sort(insert_samples.begin(), insert_samples.end());
            double med = static_cast<double>(insert_samples[insert_samples.size() / 2]);
            std::vector<double> devs;
            devs.reserve(insert_samples.size());
            for (int64_t x : insert_samples) devs.push_back(std::fabs(static_cast<double>(x) - med));
            std::sort(devs.begin(), devs.end());
            double mad = devs[devs.size() / 2];
            mu = med;
            sigma = std::max(25.0, 1.4826 * mad);
            insert_estimated = true;
        }
        if (round == 0) {
            rep.insert_estimated = insert_estimated;
            rep.insert_mean = mu;
            rep.insert_std = sigma;
        }

        const double span_lo = std::max(0.0, mu - 3.5 * sigma);
        const double span_hi = mu + 3.5 * sigma;

        // Populate Phase A 1-hop evidence matrix (PE spanning + Read Threading)
        size_t round_span = 0;
        for (const auto& kv : agg_1hop) {
            const auto& tk = kv.first;
            const auto& sa = kv.second;
            int in_range = 0;
            for (size_t b = 0; b < SPAN_BINS; ++b) {
                if (sa.hist[b] == 0) continue;
                double center = (static_cast<double>(b) + 0.5) * static_cast<double>(SPAN_BIN_WIDTH);
                if (center >= span_lo && center <= span_hi) {
                    in_range += static_cast<int>(sa.hist[b]);
                }
            }
            if (in_range > 0) {
                rinfos[tk.ridx].ev[tk.in_i][tk.out_j] += in_range;
                rinfos[tk.ridx].total_ev += in_range;
                round_span += static_cast<size_t>(in_range);
            }
        }
        for (const auto& kv : agg_thread) {
            const auto& tk = kv.first;
            int tc = static_cast<int>(kv.second);
            if (tc > 0) {
                rinfos[tk.ridx].ev[tk.in_i][tk.out_j] += tc;
                rinfos[tk.ridx].total_ev += tc;
                round_span += static_cast<size_t>(tc);
            }
        }
        if (round == 0) rep.n_spanning_pairs = round_span;

        // Phase A: 1-hop repeat unrolling (full + safe partial for asymmetric ports)
        int phase_a_resolved = 0;
        for (const auto& ri : rinfos) {
            uint32_t ru = ri.ru;
            if (!nodes[ru].active) continue;
            size_t rlen = nodes[ru].seq.size();
            int n_in = static_cast<int>(ri.in_ports.size());
            int n_out = static_cast<int>(ri.out_ports.size());

            if (static_cast<double>(rlen) > std::min(5000.0, mu + 2.5 * sigma) && ri.total_ev < 3) {
                if (round == 0) {
                    rep.nodes.push_back({ru, rlen, n_in, n_out, false, "exceeds_insert_size", ri.total_ev});
                }
                continue;
            }

            std::vector<std::pair<int, int>> winners;
            for (int i = 0; i < n_in; ++i) {
                int best_j = -1, best_c = 0, second_row = 0;
                for (int j = 0; j < n_out; ++j) {
                    int c = ri.ev[static_cast<size_t>(i)][static_cast<size_t>(j)];
                    if (c > best_c) {
                        second_row = best_c;
                        best_c = c;
                        best_j = j;
                    } else if (c > second_row) {
                        second_row = c;
                    }
                }
                if (best_j < 0 || best_c < 3) continue;
                if (static_cast<double>(best_c) < 2.5 * static_cast<double>(second_row)) continue;

                int best_i = -1, col_best = 0, second_col = 0;
                for (int i2 = 0; i2 < n_in; ++i2) {
                    int c = ri.ev[static_cast<size_t>(i2)][static_cast<size_t>(best_j)];
                    if (c > col_best) {
                        second_col = col_best;
                        col_best = c;
                        best_i = i2;
                    } else if (c > second_col) {
                        second_col = c;
                    }
                }
                if (best_i != i) continue;
                if (static_cast<double>(col_best) < 2.5 * static_cast<double>(second_col)) continue;
                if (!check_cov_compat(ri.in_ports[static_cast<size_t>(i)].u, ri.out_ports[static_cast<size_t>(best_j)].u)) {
                    continue;
                }
                winners.push_back({i, best_j});
            }

            bool full_unroll = (n_in == n_out && n_in >= 2 && winners.size() == static_cast<size_t>(n_in));
            bool partial_unroll = (!full_unroll && !winners.empty() && n_in >= 2 && n_out >= 2 &&
                                   static_cast<int>(winners.size()) < n_in && static_cast<int>(winners.size()) < n_out);

            if (full_unroll) {
                std::string r_seq = nodes[ru].seq;
                double r_cov = nodes[ru].cov / static_cast<double>(winners.size());
                for (const auto& lp : ri.in_ports) remove_edge(lp, OrientNode{ru, 0});
                for (const auto& rp : ri.out_ports) remove_edge(OrientNode{ru, 0}, rp);
                nodes[ru].active = false;
                nodes[ru].seq.clear();

                for (const auto& wp : winners) {
                    OrientNode lp = ri.in_ports[static_cast<size_t>(wp.first)];
                    OrientNode rp = ri.out_ports[static_cast<size_t>(wp.second)];
                    if (!nodes[lp.u].active || !nodes[rp.u].active) continue;
                    uint32_t cid = static_cast<uint32_t>(nodes.size());
                    Unitig clone;
                    clone.id = cid;
                    clone.seq = r_seq;
                    clone.cov = r_cov;
                    clone.is_circular = false;
                    clone.active = true;
                    nodes.push_back(std::move(clone));
                    out_adj.emplace_back();
                    out_adj.emplace_back();
                    add_edge(lp, OrientNode{cid, 0});
                    add_edge(OrientNode{cid, 0}, rp);
                }
                if (round == 0) {
                    rep.nodes.push_back({ru, rlen, n_in, n_out, true, "resolved_by_fr_or_threading", ri.total_ev});
                }
                phase_a_resolved++;
            } else if (partial_unroll) {
                std::string r_seq = nodes[ru].seq;
                int applied_local = 0;
                for (const auto& wp : winners) {
                    OrientNode lp = ri.in_ports[static_cast<size_t>(wp.first)];
                    OrientNode rp = ri.out_ports[static_cast<size_t>(wp.second)];
                    if (!nodes[lp.u].active || !nodes[rp.u].active) continue;
                    if (!has_edge(lp, OrientNode{ru, 0}) || !has_edge(OrientNode{ru, 0}, rp)) continue;
                    if (in_deg(OrientNode{ru, 0}) < 2 || out_deg(OrientNode{ru, 0}) < 2) break;

                    double est_cov = std::max(1.0, std::min({nodes[ru].cov * 0.5, nodes[lp.u].cov, nodes[rp.u].cov}));
                    remove_edge(lp, OrientNode{ru, 0});
                    remove_edge(OrientNode{ru, 0}, rp);
                    nodes[ru].cov = std::max(1.0, nodes[ru].cov - est_cov);

                    uint32_t cid = static_cast<uint32_t>(nodes.size());
                    Unitig clone;
                    clone.id = cid;
                    clone.seq = r_seq;
                    clone.cov = est_cov;
                    clone.is_circular = false;
                    clone.active = true;
                    nodes.push_back(std::move(clone));
                    out_adj.emplace_back();
                    out_adj.emplace_back();
                    add_edge(lp, OrientNode{cid, 0});
                    add_edge(OrientNode{cid, 0}, rp);
                    applied_local++;
                }
                if (applied_local > 0) {
                    if (round == 0) {
                        rep.nodes.push_back({ru, rlen, n_in, n_out, true, "partial_asymmetric_unroll", ri.total_ev});
                    }
                    phase_a_resolved += applied_local;
                } else if (round == 0) {
                    rep.nodes.push_back({ru, rlen, n_in, n_out, false, "ambiguous_evidence", ri.total_ev});
                }
            } else if (round == 0) {
                std::string reason = (static_cast<double>(rlen) > mu + 2.5 * sigma)
                    ? "exceeds_insert_size"
                    : (ri.total_ev < 3 ? "insufficient_evidence" : "ambiguous_evidence");
                rep.nodes.push_back({ru, rlen, n_in, n_out, false, reason, ri.total_ev});
            }
        }

        if (phase_a_resolved > 0) {
            rep.n_resolved_repeats += phase_a_resolved;
            contract_linear_paths();
            // Proceed to next round to rebuild fresh unique anchors and coordinates before Phase B
            continue;
        }

        // Phase B: Path-aware multi-hop FR bridge unrolling (executes on untouched fresh coordinates)
        int phase_b_resolved = 0;
        if (!links.empty()) {
            auto find_unique_graph_path = [&](
                OrientNode src,
                OrientNode dst,
                double max_mid_len,
                std::vector<OrientNode>& best_path,
                double& best_mid_int
            ) -> int {
                constexpr int MAX_HOPS = 6;
                constexpr int MAX_VISITS = 2000;
                int found_count = 0;
                int visits = 0;
                std::vector<OrientNode> cur_path;
                cur_path.reserve(MAX_HOPS);

                std::function<void(OrientNode, int, double)> dfs = [&](OrientNode curr, int depth, double mid_acc) {
                    if (found_count >= 2 || depth > MAX_HOPS) return;
                    if (++visits > MAX_VISITS) {
                        found_count = 2; // treat search explosion as non-unique
                        return;
                    }
                    for (const auto& nxt : outs(curr)) {
                        if (!nodes[nxt.u].active || nodes[nxt.u].is_circular) continue;
                        if (nxt == dst && depth >= 1) {
                            double mid_int = mid_acc - static_cast<double>(overlap);
                            if (mid_int >= -static_cast<double>(overlap) && mid_int <= max_mid_len) {
                                found_count++;
                                if (found_count == 1) {
                                    best_path = cur_path;
                                    best_mid_int = mid_int;
                                }
                            }
                            continue;
                        }
                        if (nxt.u == src.u || nxt.u == dst.u || depth >= MAX_HOPS) continue;
                        double step_add = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nodes[nxt.u].seq.size()) - overlap));
                        if (mid_acc + step_add - static_cast<double>(overlap) > max_mid_len) continue;
                        bool seen = false;
                        for (const auto& p : cur_path) {
                            if (p.u == nxt.u) { seen = true; break; }
                        }
                        if (seen) continue;
                        cur_path.push_back(nxt);
                        dfs(nxt, depth + 1, mid_acc + step_add);
                        cur_path.pop_back();
                        if (found_count >= 2) return;
                    }
                };
                dfs(src, 0, 0.0);
                return found_count;
            };

            auto get_best_in = [&](uint64_t dst_k, uint64_t& best_src_k, uint32_t& best_c, uint32_t& second_c) {
                best_src_k = 0; best_c = 0; second_c = 0;
                OrientNode dst_n{static_cast<uint32_t>(dst_k >> 1), static_cast<uint8_t>(dst_k & 1)};
                auto it = links.find(make_port_key(dst_n.rc()));
                if (it == links.end()) return;
                for (const auto& kv : it->second) {
                    OrientNode src_rc{static_cast<uint32_t>(kv.first >> 1), static_cast<uint8_t>(kv.first & 1)};
                    uint64_t sk = make_port_key(src_rc.rc());
                    uint32_t c = kv.second.count;
                    if (c > best_c) {
                        second_c = best_c;
                        best_c = c;
                        best_src_k = sk;
                    } else if (c > second_c) {
                        second_c = c;
                    }
                }
            };

            struct VerifiedBridge {
                OrientNode src;
                OrientNode dst;
                std::vector<OrientNode> path;
            };
            std::vector<VerifiedBridge> accepted;

            std::vector<uint64_t> src_keys;
            src_keys.reserve(links.size());
            for (const auto& kv : links) src_keys.push_back(kv.first);
            std::sort(src_keys.begin(), src_keys.end());

            std::unordered_map<uint64_t, bool> used_src, used_dst;
            const double max_d_ends = mu + 3.0 * sigma;
            for (uint64_t sk : src_keys) {
                if (used_src.count(sk)) continue;
                const auto& nbrs = links[sk];
                uint64_t best_dk = 0;
                uint32_t best_c = 0, second_c = 0;
                for (const auto& kv : nbrs) {
                    uint32_t c = kv.second.count;
                    if (c > best_c) {
                        second_c = best_c;
                        best_c = c;
                        best_dk = kv.first;
                    } else if (c > second_c) {
                        second_c = c;
                    }
                }
                if (best_c < 3u || used_dst.count(best_dk)) continue;
                if (static_cast<double>(best_c) < 2.5 * static_cast<double>(second_c)) continue;

                uint64_t rev_best_sk = 0;
                uint32_t rev_best_c = 0, rev_second_c = 0;
                get_best_in(best_dk, rev_best_sk, rev_best_c, rev_second_c);
                if (rev_best_sk != sk || rev_best_c < 3u) continue;
                if (static_cast<double>(rev_best_c) < 2.5 * static_cast<double>(rev_second_c)) continue;

                OrientNode src_n{static_cast<uint32_t>(sk >> 1), static_cast<uint8_t>(sk & 1)};
                OrientNode dst_n{static_cast<uint32_t>(best_dk >> 1), static_cast<uint8_t>(best_dk & 1)};
                if (src_n.u == dst_n.u || !nodes[src_n.u].active || !nodes[dst_n.u].active) continue;
                if (!check_cov_compat(src_n.u, dst_n.u)) continue;
                if (out_deg(src_n) == 1 && outs(src_n)[0] == dst_n && in_deg(dst_n) == 1) continue;

                const PairStat& st = nbrs.at(best_dk);
                double mean_d = st.sum_d / static_cast<double>(st.count);
                if (mean_d > max_d_ends) continue;
                double var_d = std::max(0.0, st.sum_d2 / static_cast<double>(st.count) - mean_d * mean_d);
                double std_d = std::sqrt(var_d);

                std::vector<OrientNode> path;
                double mid_int = 0.0;
                int n_paths = find_unique_graph_path(src_n, dst_n, max_d_ends, path, mid_int);
                if (n_paths != 1 || path.empty()) continue;

                // Exact signed mid_int (do NOT clamp negative mid_int to 0!)
                double est_mean_span = mean_d + mid_int;
                if (est_mean_span < span_lo || est_mean_span > span_hi) continue;
                if (std_d > std::max(60.0, 2.5 * sigma)) continue;

                uint64_t rsk = make_port_key(dst_n.rc());
                uint64_t rdk = make_port_key(src_n.rc());
                if (used_src.count(rsk) || used_dst.count(rdk)) continue;

                used_src[sk] = true;
                used_dst[best_dk] = true;
                used_src[rsk] = true;
                used_dst[rdk] = true;
                accepted.push_back({src_n, dst_n, std::move(path)});
            }

            for (const auto& br : accepted) {
                if (!nodes[br.src.u].active || !nodes[br.dst.u].active) continue;
                if (!has_edge(br.src, br.path.front()) || !has_edge(br.path.back(), br.dst)) continue;
                std::string mid_seq = orient_seq(br.path[0]);
                double cov_sum = nodes[br.path[0].u].cov;
                bool ok = true;
                for (size_t i = 1; i < br.path.size(); ++i) {
                    std::string ps = orient_seq(br.path[i]);
                    if (static_cast<int>(ps.size()) < overlap) { ok = false; break; }
                    mid_seq.append(ps.data() + overlap, ps.size() - static_cast<size_t>(overlap));
                    cov_sum += nodes[br.path[i].u].cov;
                }
                if (!ok) continue;

                remove_edge(br.src, br.path.front());
                remove_edge(br.path.back(), br.dst);

                uint32_t cid = static_cast<uint32_t>(nodes.size());
                Unitig clone;
                clone.id = cid;
                clone.seq = std::move(mid_seq);
                clone.cov = cov_sum / static_cast<double>(br.path.size());
                clone.is_circular = false;
                clone.active = true;
                nodes.push_back(std::move(clone));
                out_adj.emplace_back();
                out_adj.emplace_back();
                add_edge(br.src, OrientNode{cid, 0});
                add_edge(OrientNode{cid, 0}, br.dst);
                phase_b_resolved++;
            }

            if (phase_b_resolved > 0) {
                rep.n_resolved_repeats += phase_b_resolved;
                contract_linear_paths();
                for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                    if (!nodes[u].active || nodes[u].is_circular) continue;
                    OrientNode f{u, 0};
                    if (in_deg(f) == 0 && out_deg(f) == 0 && nodes[u].seq.size() < static_cast<size_t>(k + 20)) {
                        nodes[u].active = false;
                        nodes[u].seq.clear();
                    }
                }
                continue;
            }
        }

        // Neither Phase A nor Phase B made progress -> converged
        break;
    }

    int remain_branch = 0;
    for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
        if (!nodes[u].active || nodes[u].is_circular) continue;
        OrientNode f{u, 0};
        if (in_deg(f) >= 2 && out_deg(f) >= 2) remain_branch++;
    }
    rep.n_unresolved_repeats = remain_branch;
    rep.status = (rep.n_unresolved_repeats == 0) ? "FULLY_RESOLVABLE" : "IDENTIFIABILITY_LIMIT";
    return rep;
}

std::vector<Unitig> BidirectedUnitigGraph::collect_active_unitigs() const {
    std::vector<Unitig> res;
    for (const auto& nd : nodes) {
        if (nd.active && !nd.seq.empty()) res.push_back(nd);
    }
    return res;
}

bool BidirectedUnitigGraph::write_gfa(const std::string& gfa_path, double mean_read_len) const {
    if (gfa_path.empty()) return false;
    FILE* fp = std::fopen(gfa_path.c_str(), "wb");
    if (!fp) return false;

    const double phys_scale = (mean_read_len > static_cast<double>(k))
        ? (mean_read_len / std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0))
        : 1.0;

    std::fprintf(fp, "H\tVN:Z:1.0\n");

    for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
        const auto& nd = nodes[u];
        if (!nd.active || nd.seq.empty()) continue;
        double phys_depth = nd.cov * phys_scale;
        int64_t n_kmers = nd.is_circular
            ? static_cast<int64_t>(nd.seq.size())
            : std::max<int64_t>(1, static_cast<int64_t>(nd.seq.size()) - static_cast<int64_t>(k) + 1);
        double kc_raw = std::max(0.0, std::round(nd.cov * static_cast<double>(n_kmers)));
        uint64_t kc = (kc_raw >= static_cast<double>(std::numeric_limits<uint64_t>::max()))
            ? std::numeric_limits<uint64_t>::max()
            : static_cast<uint64_t>(kc_raw);
        std::fprintf(
            fp,
            "S\t%u\t%s\tDP:f:%.2f\tKC:i:%llu\tCL:i:%d\n",
            u,
            nd.seq.c_str(),
            phys_depth,
            static_cast<unsigned long long>(kc),
            nd.is_circular ? 1 : 0
        );
    }

    for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
        if (!nodes[u].active || nodes[u].seq.empty()) continue;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode a{u, d};
            for (const auto& b : outs(a)) {
                if (b.u >= nodes.size() || !nodes[b.u].active || nodes[b.u].seq.empty()) continue;
                OrientNode br = b.rc();
                OrientNode ar = a.rc();
                if (br.u < a.u ||
                    (br.u == a.u && (br.dir < a.dir ||
                        (br.dir == a.dir && (ar.u < b.u || (ar.u == b.u && ar.dir < b.dir)))))) {
                    continue;
                }
                std::fprintf(
                    fp,
                    "L\t%u\t%c\t%u\t%c\t%dM\n",
                    a.u, (a.dir == 0 ? '+' : '-'),
                    b.u, (b.dir == 0 ? '+' : '-'),
                    overlap
                );
            }
        }
    }

    const bool ok = (std::ferror(fp) == 0);
    if (std::fclose(fp) != 0) return false;
    return ok;
}

} // namespace ngcs_v2
