// -*- coding: utf-8 -*-
#include "exspander_resolver.hpp"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <functional>
#include <limits>
#include <queue>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

#include <omp.h>

namespace ngcs_v2 {

RepeatReport ExSpanderPathResolver::resolve(
    BidirectedUnitigGraph& g,
    const ReadPathStore& rps,
    const std::string& mode,
    int threads
) {
    (void)threads;
    RepeatReport rep;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const size_t orig_n_nodes = g.nodes.size();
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

        // Wave 17.5: Pure graph-flow cycle-throat multi-copy classification (isolate only).
        // A short branching node u (id==1&&od>=2 or od==1&&id>=2) whose integer copy-number flow is >=2
        // and cov >= 1.15*base, directly adjacent on its unique side to a multi-copy node anchor that lies
        // on a short directed cycle (<=4 hops) through u, is physically multi-copy even if hairpin/short-read
        // attenuation pulls its single k-mer coverage slightly below 1.50*base.
        if (!is_meta) {
            for (uint32_t u = 0; u < static_cast<uint32_t>(N); ++u) {
                if (!g.nodes[u].active || g.nodes[u].is_circular || is_multi_copy[u]) continue;
                if (g.nodes[u].seq.size() >= long_sc_len && g.nodes[u].cov < 1.45 * comp_base_cov[u]) continue;
                if (int_copy[u] < 2 || g.nodes[u].cov < 1.15 * comp_base_cov[u]) continue;
                OrientNode f{u, 0};
                const int id = g.in_deg(f);
                const int od = g.out_deg(f);
                if (!((id == 1 && od >= 2) || (od == 1 && id >= 2))) continue;

                const bool search_fwd = (id == 1 && od >= 2);
                const OrientNode anchor = search_fwd ? g.ins(f)[0] : g.outs(f)[0];
                if (anchor.u >= N || anchor.u == u || !is_multi_copy[anchor.u]) continue;

                bool forms_short_cycle = false;
                std::queue<std::pair<OrientNode, int>> bq;
                std::unordered_set<uint64_t> seen_b;
                bq.push({f, 0});
                seen_b.insert(pkey(f));
                while (!bq.empty() && seen_b.size() < 64u && !forms_short_cycle) {
                    auto [cur_n, dep] = bq.front();
                    bq.pop();
                    if (dep >= 8) continue;
                    const auto nexts = search_fwd ? g.outs(cur_n) : g.ins(cur_n);
                    for (const auto& nx : nexts) {
                        if (nx == anchor) {
                            forms_short_cycle = true;
                            break;
                        }
                        if (nx.u < N && g.nodes[nx.u].active && !g.nodes[nx.u].is_circular &&
                            seen_b.insert(pkey(nx)).second) {
                            bq.push({nx, dep + 1});
                        }
                    }
                }
                if (forms_short_cycle) {
                    is_multi_copy[u] = 1u;
                }
            }
        }
    };
    recompute_copy_and_multi();

    auto is_repeat_node = [&](uint32_t u) -> bool {
        return (u < is_multi_copy.size() && is_multi_copy[u] != 0u);
    };

    // Record initial classified repeat nodes and handle zero-repeat / single-end fast returns
    std::vector<OrientNode> clone_head_orig(orig_n_nodes * 2u);
    std::vector<OrientNode> clone_tail_orig(orig_n_nodes * 2u);
    for (uint32_t u = 0; u < static_cast<uint32_t>(orig_n_nodes); ++u) {
        clone_head_orig[pkey(OrientNode{u, 0})] = OrientNode{u, 0};
        clone_head_orig[pkey(OrientNode{u, 1})] = OrientNode{u, 1};
        clone_tail_orig[pkey(OrientNode{u, 0})] = OrientNode{u, 0};
        clone_tail_orig[pkey(OrientNode{u, 1})] = OrientNode{u, 1};
    }
    auto head_orig = [&](OrientNode n) noexcept -> OrientNode {
        const uint64_t k = pkey(n);
        return (k < clone_head_orig.size()) ? clone_head_orig[k] : n;
    };
    auto tail_orig = [&](OrientNode n) noexcept -> OrientNode {
        const uint64_t k = pkey(n);
        return (k < clone_tail_orig.size()) ? clone_tail_orig[k] : n;
    };
    auto register_clone_orig = [&](const std::vector<OrientNode>& chain) {
        const OrientNode fwd_h = head_orig(chain.front());
        const OrientNode fwd_t = tail_orig(chain.back());
        clone_head_orig.push_back(fwd_h);
        clone_head_orig.push_back(fwd_t.rc());
        clone_tail_orig.push_back(fwd_t);
        clone_tail_orig.push_back(fwd_h.rc());
    };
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
            register_clone_orig(chain);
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
            register_clone_orig({src});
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

                    // Inspect 0-mm non-periodic unique reads (merged pseudo-long reads first, then raw slots, dedup by pid)
                    int m_obs_min = has_shortcut ? 0 : 1;
                    std::unordered_map<int, uint32_t> exact_span_cnt;
                    std::unordered_set<uint32_t> merged_l1_pids;
                    std::unordered_set<uint32_t> seen_raw_slots;
                    std::unordered_set<uint32_t> exact_hit_pids;
                    const OrientNode Rrc = Rn.rc();
                    const OrientNode Arc = A.rc();
                    const OrientNode Brc = B.rc();
                    auto scan_1node_path = [&](uint32_t pid, const OrientNode* p, size_t plen) {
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
                                    if (exact_hit_pids.insert(pid).second) {
                                        exact_span_cnt[k_run]++;
                                    }
                                    if (k_run > m_obs_min) m_obs_min = k_run;
                                    break;
                                }
                            }
                        }
                    };
                    for (uint32_t pi : rps.merged_pairs_for_node(r)) {
                        if (!merged_l1_pids.insert(pi).second) continue;
                        scan_1node_path(pi, rps.merged_path_data(pi), rps.merged_path_size(pi));
                    }
                    for (uint32_t slot : rps.slots_for_node(r)) {
                        const uint32_t pid = slot >> 1;
                        if (merged_l1_pids.count(pid)) continue;
                        if (!seen_raw_slots.insert(slot).second) continue;
                        if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) continue;
                        scan_1node_path(pid, rps.path_data(slot), rps.path_size(slot));
                    }
                    if (has_shortcut) {
                        auto scan_shortcut_path = [&](uint32_t pid, const OrientNode* p, size_t plen) {
                            for (size_t j = 0; j + 1u < plen; ++j) {
                                if ((p[j] == A && p[j + 1u] == B) || (p[j] == Brc && p[j + 1u] == Arc)) {
                                    if (exact_hit_pids.insert(pid).second) {
                                        exact_span_cnt[0]++;
                                    }
                                    break;
                                }
                            }
                        };
                        std::unordered_set<uint32_t> sc_merged_pids;
                        for (uint32_t pi : rps.merged_pairs_for_node(A.u)) {
                            if (!sc_merged_pids.insert(pi).second) continue;
                            scan_shortcut_path(pi, rps.merged_path_data(pi), rps.merged_path_size(pi));
                        }
                        for (uint32_t slot : rps.slots_for_node(A.u)) {
                            const uint32_t pid = slot >> 1;
                            if (sc_merged_pids.count(pid) || merged_l1_pids.count(pid)) continue;
                            if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) continue;
                            scan_shortcut_path(pid, rps.path_data(slot), rps.path_size(slot));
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
                        // Decouple topological connectivity test (H1: A linked to B vs H0: background)
                        // from point-estimate copy-number separation when a tandem self-loop is strictly
                        // closed with zero competing ports and step_R << insert_sigma (e.g. short VNTRs).
                        const bool isolated_closed_tandem =
                            !is_repeat_node(A.u) &&
                            !is_repeat_node(B.u) &&
                            g.out_deg(A) == (has_shortcut ? 2 : 1) &&
                            g.in_deg(B) == (has_shortcut ? 2 : 1);
                        bool decoupled_closed_ok = false;
                        if (delta_ll < 4.0 &&
                            isolated_closed_tandem &&
                            best_m >= 1 &&
                            best_m >= m_obs_min &&
                            has_in_range[static_cast<size_t>(best_m)] &&
                            d_sums.size() >= min_span_pairs &&
                            !(best_m == 1 && g.nodes[r].cov >= 1.65 * c_base) &&
                            (!has_shortcut || ll_total[static_cast<size_t>(best_m)] > ll_total[0])) {
                            const int dm = std::abs(best_m - sec_m);
                            const bool unimodal_short_step =
                                (dm == 1) || (static_cast<double>(dm * step_R) <= 0.75 * eff_sigma);
                            if (unimodal_short_step) {
                                const double G_best = static_cast<double>(best_m * step_R) - static_cast<double>(ol);
                                const double log_bg = std::log(bg_density);
                                double llr_link = 0.0;
                                std::vector<double> frags_best;
                                frags_best.reserve(d_sums.size());
                                for (double ds : d_sums) {
                                    double f = ds + G_best;
                                    frags_best.push_back(f);
                                    llr_link += (frag_log_pdf(f) - log_bg);
                                }
                                std::sort(frags_best.begin(), frags_best.end());
                                const double med_frag = frags_best[frags_best.size() / 2u];
                                if (llr_link >= 6.0 && std::fabs(med_frag - rps.ins.mu) <= 2.0 * eff_sigma) {
                                    decoupled_closed_ok = true;
                                }
                            }
                        }
                        if (decoupled_closed_ok) {
                            chosen_m = best_m;
                        } else {
                            if (delta_ll < 4.0) continue;
                            if (best_m < m_obs_min) continue;
                            if (!has_in_range[static_cast<size_t>(best_m)]) continue;
                            if (ll_pe_vec[static_cast<size_t>(best_m)] < ll_pe_vec[static_cast<size_t>(sec_m)] - 1.0) continue;
                            if (best_m == 1 && g.nodes[r].cov >= 1.65 * c_base) continue;
                            if (best_m == 0 && (!has_shortcut || g.nodes[r].cov >= 0.35 * c_base)) continue;
                            chosen_m = best_m;
                        }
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

                // Wave 19.2: allow m == 0 hypothesis only in isolate mode when loop body L is clearly sub-single-copy
                const bool allow_m0 = (!is_meta && g.nodes[Ln.u].cov < 0.55 * c_base);
                const int m_start = allow_m0 ? 0 : 1;

                // Scan 0-mm non-periodic unique reads (merged pseudo-long reads first, then raw slots, dedup by pid)
                // for exact A -> R -> B (m=0) and A -> (R -> L)^k -> R -> B (k>=1) counts & cycle lower bound
                int m_obs_min = m_start;
                std::unordered_map<int, uint32_t> exact_span_cnt;
                std::unordered_set<uint32_t> merged_l1_pids;
                std::unordered_set<uint32_t> seen_r_slots;
                std::unordered_set<uint32_t> exact_hit_pids;
                const OrientNode Rrc = Rn.rc();
                const OrientNode Lrc = Ln.rc();
                const OrientNode Arc = A.rc();
                const OrientNode Brc = B.rc();
                auto scan_path_2node = [&](uint32_t pid, const OrientNode* p, size_t plen) {
                    int l_runs = 0;
                    for (size_t j = 0; j < plen; ++j) {
                        if (p[j] == Ln || p[j] == Lrc) l_runs++;
                    }
                    if (l_runs >= 2 && l_runs > m_obs_min) {
                        m_obs_min = l_runs;
                    } else if (!allow_m0 && l_runs > m_obs_min) {
                        m_obs_min = l_runs;
                    }
                    if (plen >= 3u) {
                        for (size_t j = 0; j + 2u < plen; ++j) {
                            const bool fwd_m = (p[j] == A && p[j + 1u] == Rn);
                            const bool rev_m = (p[j] == Brc && p[j + 1u] == Rrc);
                            if (!fwd_m && !rev_m) continue;
                            const OrientNode mid_r = fwd_m ? Rn : Rrc;
                            const OrientNode mid_l = fwd_m ? Ln : Lrc;
                            const OrientNode end_n = fwd_m ? B : Arc;
                            if (p[j + 2u] == end_n) {
                                if (exact_hit_pids.insert(pid).second) {
                                    exact_span_cnt[0]++;
                                }
                                break;
                            }
                            size_t q = j + 2u;
                            int k_cyc = 0;
                            while (q + 1u < plen && p[q] == mid_l && p[q + 1u] == mid_r) {
                                k_cyc++;
                                q += 2u;
                            }
                            if (k_cyc >= 1 && q < plen && p[q] == end_n) {
                                if (exact_hit_pids.insert(pid).second) {
                                    exact_span_cnt[k_cyc]++;
                                }
                                if ((!allow_m0 || k_cyc >= 2) && k_cyc > m_obs_min) {
                                    m_obs_min = k_cyc;
                                }
                                break;
                            }
                        }
                    }
                };
                for (uint32_t pi : rps.merged_pairs_for_node(r)) {
                    if (!merged_l1_pids.insert(pi).second) continue;
                    scan_path_2node(pi, rps.merged_path_data(pi), rps.merged_path_size(pi));
                }
                for (uint32_t pi : rps.merged_pairs_for_node(Ln.u)) {
                    if (!merged_l1_pids.insert(pi).second) continue;
                    scan_path_2node(pi, rps.merged_path_data(pi), rps.merged_path_size(pi));
                }
                auto scan_slot_2node = [&](uint32_t slot) {
                    const uint32_t pid = slot >> 1;
                    if (merged_l1_pids.count(pid)) return;
                    if (!seen_r_slots.insert(slot).second) return;
                    if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) return;
                    scan_path_2node(pid, rps.path_data(slot), rps.path_size(slot));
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
                        for (int m = m_start; m <= m_max; ++m) {
                            double frag = d_sum + static_cast<double>((m + 1) * step_R + m * step_L) - static_cast<double>(ol);
                            if (rps.ins.in_range(frag)) {
                                any_in_range = true;
                                break;
                            }
                        }
                        if (any_in_range) d_sums.push_back(d_sum);
                    }
                }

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
                constexpr double kExactErr2 = 0.01;
                const double log_hit2 = std::log(1.0 - kExactErr2);
                const double log_err2 = std::log(kExactErr2);

                std::vector<double> ll_total(static_cast<size_t>(m_max + 1), -1e30);
                std::vector<double> ll_pe_vec(static_cast<size_t>(m_max + 1), 0.0);
                std::vector<uint8_t> has_in_range(static_cast<size_t>(m_max + 1), 0u);
                int best_m = m_start;
                int sec_m = m_start;
                double best_ll = -1e30;
                double sec_ll = -1e30;
                for (int m = m_start; m <= m_max; ++m) {
                    double G_m = static_cast<double>((m + 1) * step_R + m * step_L) - static_cast<double>(ol);
                    uint8_t any_ok = 0u;
                    for (double d_sum : d_sums) {
                        if (rps.ins.in_range(d_sum + G_m)) { any_ok = 1u; break; }
                    }
                    double ll_pe = truncated_ll_pe(d_sums, G_m, L_up, L_dn);
                    double lam_R = std::max(1e-3, static_cast<double>(m + 1) * c_base * eff_R);
                    double lam_L = std::max(
                        1e-3,
                        ((m == 0) ? 0.01 : static_cast<double>(m)) * c_base * eff_L
                    );
                    double ll_cov = (k_obs_R * std::log(lam_R) - lam_R) + (k_obs_L * std::log(lam_L) - lam_L);
                    uint32_t hit_m = exact_span_cnt.count(m) ? exact_span_cnt[m] : 0u;
                    uint32_t oth_m = (exact_total >= hit_m) ? (exact_total - hit_m) : 0u;
                    double ll_exact = static_cast<double>(hit_m) * log_hit2 +
                                      static_cast<double>(oth_m) * log_err2;
                    double ll = ll_pe + ll_cov + ll_exact;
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
                    if (exact_best_m >= m_obs_min) {
                        if (exact_best_m == 0) {
                            if (allow_m0) chosen_m = 0;
                        } else {
                            chosen_m = exact_best_m;
                        }
                    }
                } else {
                    double delta_ll = best_ll - sec_ll;
                    const bool isolated_closed_2loop =
                        !is_repeat_node(A.u) &&
                        !is_repeat_node(B.u) &&
                        g.out_deg(A) == 1 &&
                        g.in_deg(B) == 1;
                    bool decoupled_2loop_ok = false;
                    if (delta_ll < 4.0 &&
                        isolated_closed_2loop &&
                        best_m >= 1 &&
                        best_m >= m_obs_min &&
                        has_in_range[static_cast<size_t>(best_m)] &&
                        d_sums.size() >= min_span_pairs &&
                        !(best_m == 1 && g.nodes[Ln.u].cov >= 1.65 * c_base) &&
                        (!allow_m0 || ll_total[static_cast<size_t>(best_m)] > ll_total[0])) {
                        const int dm = std::abs(best_m - sec_m);
                        const int64_t period_2 = step_R + step_L;
                        const bool unimodal_short_step =
                            (dm == 1) || (static_cast<double>(dm * period_2) <= 0.75 * eff_sigma);
                        if (unimodal_short_step) {
                            const double G_best = static_cast<double>((best_m + 1) * step_R + best_m * step_L) - static_cast<double>(ol);
                            const double log_bg = std::log(bg_density);
                            double llr_link = 0.0;
                            std::vector<double> frags_best;
                            frags_best.reserve(d_sums.size());
                            for (double ds : d_sums) {
                                double f = ds + G_best;
                                frags_best.push_back(f);
                                llr_link += (frag_log_pdf(f) - log_bg);
                            }
                            std::sort(frags_best.begin(), frags_best.end());
                            const double med_frag = frags_best[frags_best.size() / 2u];
                            if (llr_link >= 6.0 && std::fabs(med_frag - rps.ins.mu) <= 2.0 * eff_sigma) {
                                decoupled_2loop_ok = true;
                            }
                        }
                    }
                    if (decoupled_2loop_ok) {
                        chosen_m = best_m;
                    } else {
                        if (delta_ll < 4.0) continue;
                        if (best_m < m_obs_min) continue;
                        if (!has_in_range[static_cast<size_t>(best_m)]) continue;
                        if (ll_pe_vec[static_cast<size_t>(best_m)] < ll_pe_vec[static_cast<size_t>(sec_m)] - 1.0) continue;
                        // Prevent collapsing an obviously multi-copy loop body L (m >= 2) down to m == 1
                        if (best_m == 1 && g.nodes[Ln.u].cov >= 1.65 * c_base) continue;
                        // Strict anti-collapse & metagenome guard for m == 0 bypass elimination
                        if (best_m == 0 && (!allow_m0 || g.nodes[Ln.u].cov >= 0.45 * c_base)) continue;
                        chosen_m = best_m;
                    }
                }
                if (chosen_m < m_start || chosen_m > m_max) continue;

                int sup = static_cast<int>(d_sums.size() + exact_total);
                repeat_support_pairs[r] = std::max(repeat_support_pairs[r], sup);
                if (chosen_m == 0) {
                    // Verified spurious 2-node bypass loop (m == 0): strip R<->L loop, keep straight A -> R -> B
                    g.remove_edge(Rn, Ln);
                    g.remove_edge(Ln, Rn);
                    g.deactivate_node(Ln.u);
                    g.nodes[r].cov = c_base;
                    touched[r] = 1u;
                    touched[Ln.u] = 1u;
                    touched[A.u] = 1u;
                    touched[B.u] = 1u;
                    changed = true;
                    continue;
                }

                // Safe materialization: clone m+1 copies of R and m copies of L BEFORE deactivating r and Ln.u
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
            register_clone_orig(chain);
            return nid;
        };

        const size_t long_sc_len = static_cast<size_t>(std::max(1000.0, 2.0 * rps.ins.p99));
        const size_t anchor_min_len = std::max<size_t>(
            static_cast<size_t>(std::ceil(rps.ins.p99)),
            500u
        );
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

                // 终端端口（无外侧入边或无外侧出边，即使为 2x+ 重复）保留为外部整数容量端口，不吞入 C
                auto is_terminal_port = [&](OrientNode v) noexcept -> bool {
                    return v.u < n_cur && (g.in_deg(v) == 0 || g.out_deg(v) == 0);
                };

                auto try_add_c = [&](OrientNode v) -> bool {
                    uint64_t vk = pkey(v);
                    if (c_idx_map.count(vk)) return true;
                    // 反链自折叠节点、终端端口或冻结边界节点不再吞入 C，保留为外部只读边界
                    if (c_units.count(v.u) || is_frozen_boundary(v) || is_terminal_port(v) || C.size() >= 8u) return false;
                    c_idx_map[vk] = C.size();
                    c_units.insert(v.u);
                    C.push_back(v);
                    cq.push(v);
                    return true;
                };

                auto is_short_sandwiched_relay = [&](OrientNode v) -> bool {
                    if (is_frozen_boundary(v) || is_terminal_port(v) || is_repeat_node(v.u)) return false;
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
                        if (nx.u < n_cur && !is_frozen_boundary(nx) && !is_terminal_port(nx) &&
                            (is_repeat_node(nx.u) || is_short_sandwiched_relay(nx))) {
                            try_add_c(nx);
                        }
                    }
                    for (const auto& pr : g.ins(cur)) {
                        if (c_idx_map.count(pkey(pr))) continue;
                        if (pr.u < n_cur && !is_frozen_boundary(pr) && !is_terminal_port(pr) &&
                            (is_repeat_node(pr.u) || is_short_sandwiched_relay(pr))) {
                            try_add_c(pr);
                        }
                    }
                }

                for (const auto& v : C) {
                    if (is_repeat_node(v.u)) visited_seed[v.u] = 1u;
                }
                if (C.size() < 1u || C.size() > 8u) continue;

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
                if (I_ports.size() < 2u || I_ports.size() > 8u || O_ports.size() < 2u || O_ports.size() > 8u) continue;
                const size_t nI = I_ports.size();
                const size_t nO = O_ports.size();
                const size_t d = std::max(nI, nO);

                bool struct_ports_ok = true;
                // Distinct oriented ports & distinct unitig IDs within I and O;
                // allow inverted-repeat spacer U (U.rc in I and U in O) and Wave 20.2 long single-copy
                // direct-repeat loop arm U (U in both I and O when len(U) >= max(anchor_min_len, ins.p99 + sigma)
                // so its 5' entry and 3' exit ends are physically decoupled by insert length).
                const size_t direct_loop_port_min_len = std::max<size_t>(
                    anchor_min_len,
                    static_cast<size_t>(std::ceil(rps.ins.p99 + eff_sigma))
                );
                if (i_units.size() != nI || o_units.size() != nO) struct_ports_ok = false;
                for (const auto& pi_n : I_ports) {
                    if (pi_n.u >= n_cur || !g.nodes[pi_n.u].active || g.nodes[pi_n.u].is_circular) { struct_ports_ok = false; break; }
                    if (c_units.count(pi_n.u)) { struct_ports_ok = false; break; }
                    if (o_idx_map.count(pkey(pi_n))) {
                        if (is_repeat_node(pi_n.u) || g.nodes[pi_n.u].seq.size() < direct_loop_port_min_len) {
                            struct_ports_ok = false;
                            break;
                        }
                    }
                }
                for (const auto& po_n : O_ports) {
                    if (!struct_ports_ok) break;
                    if (po_n.u >= n_cur || !g.nodes[po_n.u].active || g.nodes[po_n.u].is_circular) { struct_ports_ok = false; break; }
                    if (c_units.count(po_n.u)) { struct_ports_ok = false; break; }
                }
                if (!struct_ports_ok) continue;

                auto is_long_sc_port_comp = [&](OrientNode p) noexcept -> bool {
                    return p.u < n_cur &&
                           !touched[p.u] &&
                           g.nodes[p.u].active &&
                           !g.nodes[p.u].is_circular &&
                           g.nodes[p.u].seq.size() >= anchor_min_len &&
                           !is_repeat_node(p.u);
                };

                // Estimate integer port copy capacities strictly from graph topology & measured coverage:
                // - In metagenome mode, unequal abundances reflect strain ratios rather than copy multiplicity,
                //   so only 1:1 matching (nI == nO) is allowed for full global resolution.
                // - In isolate mode, allow cap > 1 when port counts are asymmetric (nI != nO) or a port is
                //   genuinely multi-copy relative to its component baseline, with balanced total port flow.
                // - When full global resolution is not feasible (broken/unbalanced/open weak arm), retain
                //   the DAG for non-destructive partial port decoupling if at least one long single-copy I/O pair exists.
                bool full_solver_feasible = true;
                double min_pcov = std::numeric_limits<double>::max();
                double max_pcov = 0.0;
                double sum_in_cov = 0.0;
                double sum_out_cov = 0.0;
                for (const auto& pn : I_ports) {
                    double cv = g.nodes[pn.u].cov;
                    if (cv <= 0.0) { full_solver_feasible = false; break; }
                    min_pcov = std::min(min_pcov, cv);
                    max_pcov = std::max(max_pcov, cv);
                    sum_in_cov += cv;
                }
                for (const auto& pn : O_ports) {
                    if (!full_solver_feasible) break;
                    double cv = g.nodes[pn.u].cov;
                    if (cv <= 0.0) { full_solver_feasible = false; break; }
                    min_pcov = std::min(min_pcov, cv);
                    max_pcov = std::max(max_pcov, cv);
                    sum_out_cov += cv;
                }
                const double sum_pcov = sum_in_cov + sum_out_cov;
                if (min_pcov <= 0.0 || min_pcov == std::numeric_limits<double>::max()) full_solver_feasible = false;

                std::vector<int> cap_in(nI, 1);
                std::vector<int> cap_out(nO, 1);
                int F_tot = 0;
                bool all_cap_one = true;
                double unit_cov_est = (sum_pcov > 0.0) ? (sum_pcov / static_cast<double>(nI + nO)) : 1.0;
                const bool is_meta_res = (mode == "metagenome" || mode == "meta");
                if (full_solver_feasible) {
                    const bool has_rep_port = [&]() {
                        for (const auto& pn : I_ports) if (is_repeat_node(pn.u)) return true;
                        for (const auto& pn : O_ports) if (is_repeat_node(pn.u)) return true;
                        return false;
                    }();
                    if (nI == nO && (is_meta_res || max_pcov <= 1.6 * min_pcov || !has_rep_port)) {
                        F_tot = static_cast<int>(nI);
                    } else if (is_meta_res) {
                        full_solver_feasible = false;
                    } else {
                        const double flow_max = std::max(sum_in_cov, sum_out_cov);
                        if (flow_max <= 0.0 || std::fabs(sum_in_cov - sum_out_cov) > 0.25 * flow_max) {
                            full_solver_feasible = false;
                        } else {
                            all_cap_one = false;
                            int sum_in = 0, sum_out = 0;
                            bool cap_ok = true;
                            for (size_t i = 0; i < nI && cap_ok; ++i) {
                                double ratio = g.nodes[I_ports[i].u].cov / min_pcov;
                                int c = static_cast<int>(std::llround(ratio));
                                if (c < 1 || c > 4 || std::fabs(ratio - static_cast<double>(c)) > 0.35 * static_cast<double>(c)) {
                                    cap_ok = false;
                                    break;
                                }
                                cap_in[i] = c;
                                sum_in += c;
                            }
                            for (size_t o = 0; o < nO && cap_ok; ++o) {
                                double ratio = g.nodes[O_ports[o].u].cov / min_pcov;
                                int c = static_cast<int>(std::llround(ratio));
                                if (c < 1 || c > 4 || std::fabs(ratio - static_cast<double>(c)) > 0.35 * static_cast<double>(c)) {
                                    cap_ok = false;
                                    break;
                                }
                                cap_out[o] = c;
                                sum_out += c;
                            }
                            if (!cap_ok || sum_in != sum_out || sum_in < 2 || sum_in > 16) {
                                full_solver_feasible = false;
                            } else {
                                F_tot = sum_in;
                                unit_cov_est = sum_pcov / static_cast<double>(2 * F_tot);
                            }
                        }
                    }
                }

                // Every port must be untouched, closed into C, and single-copy / frozen ultra-long / validated cap>=2
                // for full global resolution.
                auto is_frozen_long_port = [&](uint32_t u) noexcept -> bool {
                    return g.nodes[u].seq.size() > static_cast<size_t>(rps.ins.p99) ||
                           g.nodes[u].seq.size() >= long_sc_len;
                };
                if (full_solver_feasible) {
                    for (size_t i = 0; i < nI && full_solver_feasible; ++i) {
                        OrientNode pi_n = I_ports[i];
                        if (touched[pi_n.u]) { full_solver_feasible = false; break; }
                        if (is_repeat_node(pi_n.u) && !is_frozen_long_port(pi_n.u) && cap_in[i] < 2) { full_solver_feasible = false; break; }
                        for (const auto& nx : g.outs(pi_n)) {
                            if (!c_idx_map.count(pkey(nx))) { full_solver_feasible = false; break; }
                        }
                    }
                    for (size_t o = 0; o < nO && full_solver_feasible; ++o) {
                        OrientNode po_n = O_ports[o];
                        if (touched[po_n.u]) { full_solver_feasible = false; break; }
                        if (is_repeat_node(po_n.u) && !is_frozen_long_port(po_n.u) && cap_out[o] < 2) { full_solver_feasible = false; break; }
                        for (const auto& pr : g.ins(po_n)) {
                            if (!c_idx_map.count(pkey(pr))) { full_solver_feasible = false; break; }
                        }
                    }
                }
                if (!full_solver_feasible) {
                    bool has_long_i = false, has_long_o = false;
                    for (const auto& pi_n : I_ports) {
                        if (!is_long_sc_port_comp(pi_n)) continue;
                        bool closed_in = true;
                        for (const auto& nx : g.outs(pi_n)) {
                            if (!c_idx_map.count(pkey(nx))) { closed_in = false; break; }
                        }
                        if (closed_in) { has_long_i = true; break; }
                    }
                    for (const auto& po_n : O_ports) {
                        if (!is_long_sc_port_comp(po_n)) continue;
                        bool closed_out = true;
                        for (const auto& pr : g.ins(po_n)) {
                            if (!c_idx_map.count(pkey(pr))) { closed_out = false; break; }
                        }
                        if (closed_out) { has_long_o = true; break; }
                    }
                    if (!has_long_i || !has_long_o) continue;
                }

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
                    nI, std::vector<std::vector<InnerPath>>(nO)
                );
                bool path_overflow = false;
                for (size_t ii = 0; ii < nI && !path_overflow; ++ii) {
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

                for (size_t ii = 0; ii < nI; ++ii) {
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
                for (size_t oi = 0; oi < nO; ++oi) {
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
                std::vector<std::vector<PairObs>> obs(nI, std::vector<PairObs>(nO));
                for (size_t ii = 0; ii < nI; ++ii) {
                    for (size_t oi = 0; oi < nO; ++oi) {
                        obs[ii][oi].exact_cnt.assign(paths[ii][oi].size(), 0u);
                    }
                }

                // Layer 1: full-spanning 0-mm unique reads (merged pseudo-long reads first, then raw slots, dedup by pid)
                std::unordered_set<uint32_t> l1_pids;
                std::unordered_set<uint32_t> seen_l1_merged;
                std::unordered_set<uint32_t> seen_l1_slots;
                std::vector<OrientNode> tmp_seq;
                auto scan_l1_path = [&](uint32_t pid, const OrientNode* p_raw, size_t plen) {
                    if (plen < 3u) return;
                    auto check_dir = [&](bool rev) -> bool {
                        tmp_seq.resize(plen);
                        for (size_t k_i = 0; k_i < plen; ++k_i) {
                            tmp_seq[k_i] = rev ? p_raw[plen - 1u - k_i].rc() : p_raw[k_i];
                        }
                        for (size_t a = 0; a + 2u < plen; ++a) {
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
                auto scan_l1_merged = [&](uint32_t pi) {
                    if (!seen_l1_merged.insert(pi).second) return;
                    scan_l1_path(pi, rps.merged_path_data(pi), rps.merged_path_size(pi));
                };
                auto scan_l1_slot = [&](uint32_t slot) {
                    const uint32_t pid = slot >> 1;
                    if (seen_l1_merged.count(pid) || l1_pids.count(pid)) return;
                    if (!seen_l1_slots.insert(slot).second) return;
                    if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) return;
                    scan_l1_path(pid, rps.path_data(slot), rps.path_size(slot));
                };
                for (size_t ii = 0; ii < nI; ++ii) {
                    for (uint32_t pi : rps.merged_pairs_for_node(I_ports[ii].u)) scan_l1_merged(pi);
                }
                for (const auto& cv : C) {
                    for (uint32_t pi : rps.merged_pairs_for_node(cv.u)) scan_l1_merged(pi);
                }
                for (size_t ii = 0; ii < nI; ++ii) {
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
                        // Wave 20.2: Skip normal internal FR pairs mapped inside the same single-copy port node
                        // so a long direct-repeat loop arm U (present in both I_ports and O_ports) never leaks
                        // internal pairs into self-loop rival counts obs[ii][oi].
                        if (rps.path_size(s1) == 1u && rps.path_size(s2) == 1u) {
                            const OrientNode p1n = rps.path_data(s1)[0];
                            const OrientNode p2n = rps.path_data(s2)[0];
                            if (p1n == p2n.rc() && p1n.u < n_cur) {
                                const int64_t self_frag = static_cast<int64_t>(g.nodes[p1n.u].seq.size()) -
                                    static_cast<int64_t>(rps.mappings[s1].start_off) -
                                    static_cast<int64_t>(rps.mappings[s2].start_off);
                                if (self_frag >= 0 && static_cast<double>(self_frag) <= max_d_hi) {
                                    continue;
                                }
                            }
                        }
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
                        if (!paths[ii][oi].empty()) {
                            for (const auto& ip : paths[ii][oi]) {
                                double frag = d_sum + ip.net_bp - static_cast<double>(ol);
                                if (rps.ins.in_range(frag)) { any_ok = true; break; }
                            }
                        } else if (rps.ins.in_range(d_sum)) {
                            // Retain competing cross-cluster PE counts even when no internal DAG path exists
                            any_ok = true;
                        }
                        if (any_ok) obs[ii][oi].d_sums.push_back(d_sum);
                    }
                }

                // 7) Internal path uniqueness test for each (i, o) pair (blocks equal-length internal bubbles!)
                constexpr double kPathErr = 0.01;
                const double log_hit = std::log(1.0 - kPathErr);
                const double log_err = std::log(kPathErr);
                const double eq_len_tol = std::max(15.0, 0.5 * eff_sigma);

                std::vector<std::vector<size_t>> best_p(nI, std::vector<size_t>(nO, SIZE_MAX));
                std::vector<std::vector<uint8_t>> inner_ambig(nI, std::vector<uint8_t>(nO, 1u));
                std::vector<std::vector<double>> pair_ll_hit(nI, std::vector<double>(nO, 0.0));
                std::vector<std::vector<double>> pair_ll_bg(nI, std::vector<double>(nO, 0.0));
                std::vector<std::vector<double>> ll_adv(nI, std::vector<double>(nO, 0.0));
                std::vector<std::vector<uint32_t>> n_sup(nI, std::vector<uint32_t>(nO, 0u));

                for (size_t ii = 0; ii < nI; ++ii) {
                    for (size_t oi = 0; oi < nO; ++oi) {
                        const auto& plist = paths[ii][oi];
                        const auto& ob = obs[ii][oi];
                        uint32_t tot_exact = 0u;
                        for (uint32_t c : ob.exact_cnt) tot_exact += c;
                        n_sup[ii][oi] = tot_exact + static_cast<uint32_t>(ob.d_sums.size());
                        // Background error log-likelihood when (ii, oi) is NOT paired in permutation
                        pair_ll_bg[ii][oi] = static_cast<double>(tot_exact) * log_err +
                                             static_cast<double>(ob.d_sums.size()) * std::log(kPathErr * bg_density);
                        if (plist.empty()) {
                            double ll_rival = 0.0;
                            for (double ds : ob.d_sums) ll_rival += frag_log_pdf(ds);
                            ll_adv[ii][oi] = std::max(0.0, ll_rival - pair_ll_bg[ii][oi]);
                            continue;
                        }

                        if (plist.size() == 1u) {
                            best_p[ii][oi] = 0u;
                            inner_ambig[ii][oi] = 0u;
                            double ll_h = static_cast<double>(ob.exact_cnt[0]) * log_hit;
                            for (double ds : ob.d_sums) {
                                ll_h += frag_log_pdf(ds + plist[0].net_bp - static_cast<double>(ol));
                            }
                            pair_ll_hit[ii][oi] = ll_h;
                            ll_adv[ii][oi] = ll_h - pair_ll_bg[ii][oi];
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
                            ll_adv[ii][oi] = b_ll - pair_ll_bg[ii][oi];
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
                double c_port_mean = unit_cov_est;
                c_port_mean = std::max(0.5, c_port_mean);
                for (size_t ci_n = 0; ci_n < nc_sz; ++ci_n) {
                    double step_v = static_cast<double>(g.nodes[C[ci_n].u].seq.size() > ol ? (g.nodes[C[ci_n].u].seq.size() - ol) : 1u);
                    eff_c[ci_n] = std::max(0.5, (step_v + std::max(0.0, avg_read_len - static_cast<double>(g.k))) / avg_read_len);
                    k_obs_c[ci_n] = std::max(0.0, g.nodes[C[ci_n].u].cov * eff_c[ci_n]);
                }

                // 8) Dual-track exact solver + Wave 19.3 non-destructive partial port decoupling fallback:
                //    (a) 1:1 bijection permutation ML when |I|==|O|<=6 and all capacities==1
                //    (b) Exact Min-Cost Max-Flow (SPFA) for asymmetric copy capacities or |I|,|O| in [7..8]
                //    (c) If full global resolution fails (e.g. one weak/broken arm), decouple only verified
                //        bidirectionally dominant long single-copy port pairs without deactivating C.
                std::vector<int> node_use_cnt(nc_sz, 0);
                std::vector<double> node_exp_cov(nc_sz, 0.0);
                bool full_resolved = false;

                if (full_solver_feasible && all_cap_one && nI == nO && nI <= 6u) {
                    std::vector<size_t> perm(d);
                    for (size_t i = 0; i < d; ++i) perm[i] = i;

                    std::vector<size_t> best_perm;
                    double best_ll = -1e30, sec_ll = -1e30;
                    double best_ll_read = -1e30, sec_ll_read = -1e30;
                    int valid_perms = 0;

                    do {
                        bool perm_ok = true;
                        std::fill(node_use_cnt.begin(), node_use_cnt.end(), 0);
                        std::fill(node_exp_cov.begin(), node_exp_cov.end(), 0.0);
                        for (size_t ii = 0; ii < d; ++ii) {
                            size_t oi = perm[ii];
                            if (I_ports[ii] == O_ports[oi] || best_p[ii][oi] == SIZE_MAX) { perm_ok = false; break; }
                            if (!cov_compat(g.nodes[I_ports[ii].u].cov, g.nodes[O_ports[oi].u].cov)) { perm_ok = false; break; }
                            double port_cov = 0.5 * (g.nodes[I_ports[ii].u].cov + g.nodes[O_ports[oi].u].cov);
                            const auto& ip = paths[ii][oi][best_p[ii][oi]];
                            for (size_t c_node : ip.c_nodes) {
                                node_use_cnt[c_node]++;
                                node_exp_cov[c_node] += (port_cov > 0.0 ? port_cov : c_port_mean);
                            }
                        }
                        if (!perm_ok) continue;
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

                    bool perm_global_ok = (valid_perms > 0 && !best_perm.empty());
                    if (perm_global_ok && valid_perms >= 2) {
                        double req_delta = std::max(6.0, 3.0 * static_cast<double>(d));
                        if ((best_ll - sec_ll) < req_delta || (best_ll_read - sec_ll_read) < 6.0) {
                            perm_global_ok = false;
                        }
                    }

                    bool edges_ok = perm_global_ok;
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
                        for (size_t oj = 0; oj < d; ++oj) {
                            if (oj == oi) continue;
                            if (sup_sel < 3u * n_sup[ii][oj]) { edges_ok = false; break; }
                            double ll_alt_adv = pair_ll_hit[ii][oj] - pair_ll_bg[ii][oj];
                            if ((ll_sel_adv - ll_alt_adv) < 4.6) { edges_ok = false; break; }
                        }
                        if (!edges_ok) break;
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

                    bool copy_collapse_bad = false;
                    if (edges_ok) {
                        for (size_t ci_n = 0; ci_n < nc_sz; ++ci_n) {
                            double obs_cov = g.nodes[C[ci_n].u].cov;
                            double exp_cov = node_exp_cov[ci_n];
                            if (obs_cov > 0.0 && exp_cov > 0.0 && obs_cov >= 1.75 * exp_cov &&
                                int_copy[C[ci_n].u] > node_use_cnt[ci_n]) {
                                copy_collapse_bad = true;
                                break;
                            }
                        }
                    }
                    if (edges_ok && !copy_collapse_bad) {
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
                        full_resolved = true;
                        changed = true;
                    }
                } else if (full_solver_feasible) {
                    // Exact integer-capacity Min-Cost Max-Flow (SPFA)
                    struct FlowEdge {
                        int to = 0;
                        int rev = 0;
                        int cap = 0;
                        double cost = 0.0;
                    };
                    auto solve_mcmf = [&](
                        const std::vector<std::vector<int>>& cap_mat,
                        std::vector<std::vector<int>>& flow_out,
                        double& cost_out
                    ) -> int {
                        const int S = 0;
                        const int off_in = 1;
                        const int off_out = 1 + static_cast<int>(nI);
                        const int T = 1 + static_cast<int>(nI + nO);
                        const int V = T + 1;
                        std::vector<std::vector<FlowEdge>> adj(static_cast<size_t>(V));
                        auto add_fe = [&](int u, int v, int cap, double c) {
                            int ru = static_cast<int>(adj[static_cast<size_t>(u)].size());
                            int rv = static_cast<int>(adj[static_cast<size_t>(v)].size());
                            adj[static_cast<size_t>(u)].push_back(FlowEdge{v, rv, cap, c});
                            adj[static_cast<size_t>(v)].push_back(FlowEdge{u, ru, 0, -c});
                        };
                        std::vector<std::vector<std::pair<int, int>>> e_ref(nI, std::vector<std::pair<int, int>>(nO, {-1, -1}));
                        for (size_t i = 0; i < nI; ++i) add_fe(S, off_in + static_cast<int>(i), cap_in[i], 0.0);
                        for (size_t o = 0; o < nO; ++o) add_fe(off_out + static_cast<int>(o), T, cap_out[o], 0.0);
                        for (size_t i = 0; i < nI; ++i) {
                            for (size_t o = 0; o < nO; ++o) {
                                if (cap_mat[i][o] <= 0 || best_p[i][o] == SIZE_MAX) continue;
                                double ec = -(pair_ll_hit[i][o] - pair_ll_bg[i][o]) + (n_sup[i][o] == 0u ? 1.0 : 0.0);
                                int u = off_in + static_cast<int>(i);
                                int ei = static_cast<int>(adj[static_cast<size_t>(u)].size());
                                e_ref[i][o] = {u, ei};
                                add_fe(u, off_out + static_cast<int>(o), cap_mat[i][o], ec);
                            }
                        }
                        constexpr double kInf = 1e30;
                        std::vector<double> dist(static_cast<size_t>(V), kInf);
                        std::vector<int> prev_v(static_cast<size_t>(V), -1);
                        std::vector<int> prev_e(static_cast<size_t>(V), -1);
                        std::vector<uint8_t> inq(static_cast<size_t>(V), 0u);
                        int tot_flow = 0;
                        cost_out = 0.0;
                        while (tot_flow < F_tot) {
                            std::fill(dist.begin(), dist.end(), kInf);
                            std::fill(prev_v.begin(), prev_v.end(), -1);
                            std::fill(prev_e.begin(), prev_e.end(), -1);
                            std::fill(inq.begin(), inq.end(), 0u);
                            std::queue<int> sq;
                            dist[static_cast<size_t>(S)] = 0.0;
                            sq.push(S);
                            inq[static_cast<size_t>(S)] = 1u;
                            int relax_guard = 0;
                            const int max_relax = V * V * 4 + 64;
                            while (!sq.empty() && relax_guard < max_relax) {
                                int u = sq.front();
                                sq.pop();
                                inq[static_cast<size_t>(u)] = 0u;
                                for (size_t ei = 0; ei < adj[static_cast<size_t>(u)].size(); ++ei) {
                                    const auto& e = adj[static_cast<size_t>(u)][ei];
                                    if (e.cap <= 0) continue;
                                    double nd = dist[static_cast<size_t>(u)] + e.cost;
                                    if (nd + 1e-9 < dist[static_cast<size_t>(e.to)]) {
                                        dist[static_cast<size_t>(e.to)] = nd;
                                        prev_v[static_cast<size_t>(e.to)] = u;
                                        prev_e[static_cast<size_t>(e.to)] = static_cast<int>(ei);
                                        if (!inq[static_cast<size_t>(e.to)]) {
                                            sq.push(e.to);
                                            inq[static_cast<size_t>(e.to)] = 1u;
                                        }
                                        relax_guard++;
                                    }
                                }
                            }
                            if (prev_v[static_cast<size_t>(T)] < 0) break;
                            int cur = T;
                            while (cur != S) {
                                int pv = prev_v[static_cast<size_t>(cur)];
                                int pe = prev_e[static_cast<size_t>(cur)];
                                auto& fe = adj[static_cast<size_t>(pv)][static_cast<size_t>(pe)];
                                fe.cap -= 1;
                                adj[static_cast<size_t>(cur)][static_cast<size_t>(fe.rev)].cap += 1;
                                cur = pv;
                            }
                            tot_flow += 1;
                            cost_out += dist[static_cast<size_t>(T)];
                        }
                        flow_out.assign(nI, std::vector<int>(nO, 0));
                        for (size_t i = 0; i < nI; ++i) {
                            for (size_t o = 0; o < nO; ++o) {
                                if (e_ref[i][o].first < 0) continue;
                                int u = e_ref[i][o].first;
                                int ei = e_ref[i][o].second;
                                flow_out[i][o] = cap_mat[i][o] - adj[static_cast<size_t>(u)][static_cast<size_t>(ei)].cap;
                            }
                        }
                        return tot_flow;
                    };

                    std::vector<std::vector<int>> base_cap(nI, std::vector<int>(nO, 0));
                    for (size_t i = 0; i < nI; ++i) {
                        for (size_t o = 0; o < nO; ++o) {
                            if (I_ports[i] != O_ports[o] && best_p[i][o] != SIZE_MAX) {
                                base_cap[i][o] = std::min(cap_in[i], cap_out[o]);
                            }
                        }
                    }
                    std::vector<std::vector<int>> f_star;
                    double cost_star = 0.0;
                    int flow_star = solve_mcmf(base_cap, f_star, cost_star);

                    bool flow_ok = (flow_star == F_tot);
                    std::fill(node_use_cnt.begin(), node_use_cnt.end(), 0);
                    std::fill(node_exp_cov.begin(), node_exp_cov.end(), 0.0);
                    int tot_sup_sum = 0;
                    const uint32_t min_edge_sup = std::max<uint32_t>(3u, static_cast<uint32_t>(std::ceil(0.05 * c_port_mean)));
                    for (size_t i = 0; i < nI && flow_ok; ++i) {
                        for (size_t o = 0; o < nO && flow_ok; ++o) {
                            int fv = f_star[i][o];
                            if (fv <= 0) continue;
                            if (inner_ambig[i][o] != 0u || n_sup[i][o] < min_edge_sup) {
                                flow_ok = false;
                                break;
                            }
                            for (size_t oj = 0; oj < nO; ++oj) {
                                if (oj == o || f_star[i][oj] > 0) continue;
                                if (n_sup[i][o] < 3u * n_sup[i][oj]) { flow_ok = false; break; }
                            }
                            if (!flow_ok) break;
                            for (size_t ij = 0; ij < nI; ++ij) {
                                if (ij == i || f_star[ij][o] > 0) continue;
                                if (n_sup[i][o] < 3u * n_sup[ij][o]) { flow_ok = false; break; }
                            }
                            if (!flow_ok) break;
                            std::vector<std::vector<int>> alt_cap = base_cap;
                            alt_cap[i][o] = fv - 1;
                            std::vector<std::vector<int>> f_alt;
                            double cost_alt = 0.0;
                            int flow_alt = solve_mcmf(alt_cap, f_alt, cost_alt);
                            if (flow_alt == F_tot && (cost_alt - cost_star) < 4.6) {
                                flow_ok = false;
                                break;
                            }
                            tot_sup_sum += static_cast<int>(n_sup[i][o]);
                            const auto& ip = paths[i][o][best_p[i][o]];
                            for (size_t c_node : ip.c_nodes) {
                                node_use_cnt[c_node] += fv;
                                node_exp_cov[c_node] += static_cast<double>(fv) * c_port_mean;
                            }
                        }
                    }
                    if (flow_ok) {
                        for (size_t ci_n = 0; ci_n < nc_sz; ++ci_n) {
                            if (node_use_cnt[ci_n] < 1) { flow_ok = false; break; }
                            double obs_cov = g.nodes[C[ci_n].u].cov;
                            double exp_cov = node_exp_cov[ci_n];
                            if (obs_cov > 0.0 && exp_cov > 0.0 && obs_cov >= 1.75 * exp_cov &&
                                int_copy[C[ci_n].u] > node_use_cnt[ci_n]) {
                                flow_ok = false;
                                break;
                            }
                        }
                    }
                    if (flow_ok) {
                        struct FlowClone {
                            size_t ii = 0;
                            size_t oi = 0;
                            uint32_t cid = 0;
                        };
                        std::vector<FlowClone> clones;
                        clones.reserve(static_cast<size_t>(F_tot));
                        for (size_t i = 0; i < nI; ++i) {
                            for (size_t o = 0; o < nO; ++o) {
                                int fv = f_star[i][o];
                                if (fv <= 0) continue;
                                const auto& ip = paths[i][o][best_p[i][o]];
                                std::vector<OrientNode> seq_chain;
                                seq_chain.reserve(ip.c_nodes.size());
                                for (size_t c_node : ip.c_nodes) seq_chain.push_back(C[c_node]);
                                for (int cp = 0; cp < fv; ++cp) {
                                    clones.push_back(FlowClone{i, o, append_path_unitig(seq_chain, c_port_mean)});
                                }
                            }
                        }
                        for (const auto& v : C) {
                            repeat_support_pairs[v.u] = std::max(repeat_support_pairs[v.u], tot_sup_sum);
                            g.deactivate_node(v.u);
                            touched[v.u] = 1u;
                        }
                        for (const auto& fc : clones) {
                            g.add_edge(I_ports[fc.ii], OrientNode{fc.cid, 0});
                            g.add_edge(OrientNode{fc.cid, 0}, O_ports[fc.oi]);
                            touched[I_ports[fc.ii].u] = 1u;
                            touched[O_ports[fc.oi].u] = 1u;
                        }
                        full_resolved = true;
                        changed = true;
                    }
                }

                // Wave 19.3 fallback: non-destructive partial port decoupling for acyclic composite subgraphs
                // when global full bijection/MCMF fails due to weak/broken/unbalanced arms.
                if (!full_resolved) {
                    struct PartialCand {
                        size_t ii = 0;
                        size_t oi = 0;
                        uint32_t sup = 0;
                        double adv = 0.0;
                    };
                    std::vector<PartialCand> pcands;
                    for (size_t ii = 0; ii < nI; ++ii) {
                        if (!is_long_sc_port_comp(I_ports[ii])) continue;
                        bool i_closed_into_c = true;
                        for (const auto& nx : g.outs(I_ports[ii])) {
                            if (!c_idx_map.count(pkey(nx))) { i_closed_into_c = false; break; }
                        }
                        if (!i_closed_into_c) continue;
                        for (size_t oi = 0; oi < nO; ++oi) {
                            if (!is_long_sc_port_comp(O_ports[oi])) continue;
                            if (I_ports[ii].u == O_ports[oi].u) continue;
                            if (best_p[ii][oi] == SIZE_MAX || inner_ambig[ii][oi] != 0u) continue;
                            if (!cov_compat(g.nodes[I_ports[ii].u].cov, g.nodes[O_ports[oi].u].cov)) continue;
                            bool o_closed_from_c = true;
                            for (const auto& pr : g.ins(O_ports[oi])) {
                                if (!c_idx_map.count(pkey(pr))) { o_closed_from_c = false; break; }
                            }
                            if (!o_closed_from_c) continue;

                            const double port_cov = 0.5 * (g.nodes[I_ports[ii].u].cov + g.nodes[O_ports[oi].u].cov);
                            const uint32_t min_sup = std::max<uint32_t>(3u, static_cast<uint32_t>(std::ceil(0.05 * port_cov)));
                            const uint32_t sup_sel = n_sup[ii][oi];
                            if (sup_sel < min_sup || ll_adv[ii][oi] < 6.0) continue;

                            bool dom_ok = true;
                            for (size_t oj = 0; oj < nO; ++oj) {
                                if (oj == oi) continue;
                                if (sup_sel < 3u * n_sup[ii][oj] || (ll_adv[ii][oi] - ll_adv[ii][oj]) < 4.6) {
                                    dom_ok = false;
                                    break;
                                }
                            }
                            if (!dom_ok) continue;
                            for (size_t ij = 0; ij < nI; ++ij) {
                                if (ij == ii) continue;
                                if (sup_sel < 3u * n_sup[ij][oi] || (ll_adv[ii][oi] - ll_adv[ij][oi]) < 4.6) {
                                    dom_ok = false;
                                    break;
                                }
                            }
                            if (!dom_ok) continue;

                            const auto& ob = obs[ii][oi];
                            const auto& ip = paths[ii][oi][best_p[ii][oi]];
                            if (!ob.d_sums.empty()) {
                                std::vector<double> frags;
                                frags.reserve(ob.d_sums.size());
                                for (double ds : ob.d_sums) frags.push_back(ds + ip.net_bp - static_cast<double>(ol));
                                std::sort(frags.begin(), frags.end());
                                double med_frag = frags[frags.size() / 2u];
                                if (std::fabs(med_frag - rps.ins.mu) > 1.75 * eff_sigma) continue;
                            }
                            pcands.push_back(PartialCand{ii, oi, sup_sel, ll_adv[ii][oi]});
                        }
                    }
                    if (!pcands.empty()) {
                        std::sort(pcands.begin(), pcands.end(), [](const PartialCand& a, const PartialCand& b) {
                            if (a.sup != b.sup) return a.sup > b.sup;
                            return a.adv > b.adv;
                        });
                        std::vector<uint8_t> used_i(nI, 0u), used_o(nO, 0u);
                        for (const auto& mc : pcands) {
                            if (used_i[mc.ii] || used_o[mc.oi]) continue;
                            OrientNode pi_n = I_ports[mc.ii];
                            OrientNode po_n = O_ports[mc.oi];
                            if (touched[pi_n.u] || touched[po_n.u]) continue;
                            const auto& ip = paths[mc.ii][mc.oi][best_p[mc.ii][mc.oi]];
                            std::vector<OrientNode> seq_chain;
                            seq_chain.reserve(ip.c_nodes.size());
                            for (size_t c_node : ip.c_nodes) seq_chain.push_back(C[c_node]);

                            const double port_cov = 0.5 * (g.nodes[pi_n.u].cov + g.nodes[po_n.u].cov);
                            uint32_t bridge_id = append_path_unitig(seq_chain, port_cov);

                            auto pi_outs = g.outs(pi_n);
                            for (const auto& nx : pi_outs) {
                                if (c_idx_map.count(pkey(nx))) g.remove_edge(pi_n, nx);
                            }
                            auto po_ins = g.ins(po_n);
                            for (const auto& pr : po_ins) {
                                if (c_idx_map.count(pkey(pr))) g.remove_edge(pr, po_n);
                            }
                            g.add_edge(pi_n, OrientNode{bridge_id, 0});
                            g.add_edge(OrientNode{bridge_id, 0}, po_n);

                            for (size_t c_node : ip.c_nodes) {
                                uint32_t cu = C[c_node].u;
                                repeat_support_pairs[cu] = std::max(repeat_support_pairs[cu], static_cast<int>(mc.sup));
                                if (g.nodes[cu].cov > port_cov + 1.0) {
                                    g.nodes[cu].cov -= port_cov;
                                }
                            }
                            used_i[mc.ii] = 1u;
                            used_o[mc.oi] = 1u;
                            touched[pi_n.u] = 1u;
                            touched[po_n.u] = 1u;
                            changed = true;
                        }
                    }
                }
            }
            if (!changed) break;
            recompute_copy_and_multi();
        }
    };

    // Wave 17.3 + 17.5: Contracted Graph port-level resolver for cyclic short repeat clusters
    // - Multi-port (nI > 1 || nO > 1): pairs flanking long single-copy anchor ports via bidirectional
    //   PE/read LLR and non-destructively clones verified simple bridges.
    // - Closed 1-in / 1-out (Wave 17.5, isolate only): peels linear entry/exit tails, enumerates
    //   coverage-bounded revisit paths inside the cyclic core, and selects the joint maximum-likelihood
    //   path (all-path mixture PE density + Lander-Waterman Poisson coverage + sub3/sub4 read threading)
    //   with per-cut physical connectivity verification.
    auto resolve_contracted_cyclic_clusters = [&](int max_rounds) {
        if (!rps.has_r2) return;

        // Estimate empirical mean single-node read length for Lander-Waterman coverage likelihood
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
        auto frag_pdf_raw = [&](double frag) -> double {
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
            return p;
        };
        auto frag_log_pdf = [&](double frag) -> double {
            return std::log((1.0 - kBgMix) * frag_pdf_raw(frag) + kBgMix * bg_density);
        };

        auto append_bridge_unitig = [&](const std::vector<OrientNode>& chain, double cov_alloc) -> uint32_t {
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
            register_clone_orig(chain);
            return nid;
        };

        const size_t anchor_min_len = std::max<size_t>(
            static_cast<size_t>(std::ceil(rps.ins.p99)),
            500u
        );
        const double comp_back_win = rps.ins.p99 + 3.0 * eff_sigma;
        constexpr double kPathErr = 0.01;
        const double log_hit = std::log(1.0 - kPathErr);
        const double log_err = std::log(kPathErr);
        const double eq_len_tol = std::max(15.0, 0.5 * eff_sigma);

        for (int rd = 0; rd < max_rounds; ++rd) {
            bool changed = false;
            const uint32_t n_cur = static_cast<uint32_t>(g.nodes.size());
            std::vector<uint8_t> touched(n_cur, 0u);
            std::vector<uint8_t> visited_seed(n_cur, 0u);

            for (uint32_t seed_u = 0; seed_u < n_cur; ++seed_u) {
                if (!g.nodes[seed_u].active || g.nodes[seed_u].is_circular || touched[seed_u] || visited_seed[seed_u]) continue;
                if (g.nodes[seed_u].seq.size() >= anchor_min_len) continue;
                OrientNode seed_n{seed_u, 0};
                if (g.in_deg(seed_n) == 0 || g.out_deg(seed_n) == 0) continue;
                if (g.in_deg(seed_n) < 2 && g.out_deg(seed_n) < 2) continue;

                // 1) Contract short internal nodes (< anchor_min_len) around seed into cluster C
                std::vector<OrientNode> C;
                std::unordered_map<uint64_t, size_t> c_idx_map;
                std::unordered_set<uint32_t> c_units;
                std::queue<OrientNode> cq;

                auto is_contractable = [&](OrientNode v) noexcept -> bool {
                    if (v.u >= n_cur || !g.nodes[v.u].active || g.nodes[v.u].is_circular || touched[v.u]) return false;
                    if (g.nodes[v.u].seq.size() >= anchor_min_len) return false;
                    if (g.in_deg(v) == 0 || g.out_deg(v) == 0) return false;
                    return true;
                };
                auto try_add_c = [&](OrientNode v) -> bool {
                    uint64_t vk = pkey(v);
                    if (c_idx_map.count(vk)) return true;
                    if (c_units.count(v.u) || !is_contractable(v) || C.size() >= 32u) return false;
                    c_idx_map[vk] = C.size();
                    c_units.insert(v.u);
                    C.push_back(v);
                    cq.push(v);
                    return true;
                };

                try_add_c(seed_n);
                while (!cq.empty() && C.size() < 32u) {
                    OrientNode cur = cq.front();
                    cq.pop();
                    for (const auto& nx : g.outs(cur)) {
                        if (!c_idx_map.count(pkey(nx)) && is_contractable(nx)) try_add_c(nx);
                    }
                    for (const auto& pr : g.ins(cur)) {
                        if (!c_idx_map.count(pkey(pr)) && is_contractable(pr)) try_add_c(pr);
                    }
                }
                for (const auto& v : C) visited_seed[v.u] = 1u;
                if (C.size() < 2u || C.size() > 32u) continue;

                // Canonical orientation guard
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

                // 2) Only handle clusters that actually contain an internal directed cycle (DAGs are owned above)
                const size_t nc_sz = C.size();
                std::vector<int> kahn_indeg(nc_sz, 0);
                std::vector<std::vector<size_t>> c_adj(nc_sz);
                for (size_t i = 0; i < nc_sz; ++i) {
                    for (const auto& nx : g.outs(C[i])) {
                        auto it = c_idx_map.find(pkey(nx));
                        if (it != c_idx_map.end()) {
                            c_adj[i].push_back(it->second);
                            kahn_indeg[it->second]++;
                        }
                    }
                }
                std::queue<size_t> tq;
                for (size_t i = 0; i < nc_sz; ++i) {
                    if (kahn_indeg[i] == 0) tq.push(i);
                }
                size_t topo_cnt = 0u;
                while (!tq.empty()) {
                    size_t u = tq.front();
                    tq.pop();
                    topo_cnt++;
                    for (size_t v : c_adj[u]) {
                        if (--kahn_indeg[v] == 0) tq.push(v);
                    }
                }
                if (topo_cnt == nc_sz) continue; // Acyclic cluster -> handled by DAG resolver

                // 3) Collect all external entry ports I_ports and exit ports O_ports
                std::vector<OrientNode> I_ports, O_ports;
                std::unordered_map<uint64_t, size_t> i_idx_map, o_idx_map;
                for (const auto& v : C) {
                    for (const auto& pr : g.ins(v)) {
                        uint64_t pk = pkey(pr);
                        if (c_idx_map.count(pk) || c_units.count(pr.u)) continue;
                        if (pr.u >= n_cur || !g.nodes[pr.u].active || g.nodes[pr.u].is_circular) continue;
                        if (!i_idx_map.count(pk)) {
                            i_idx_map[pk] = I_ports.size();
                            I_ports.push_back(pr);
                        }
                    }
                    for (const auto& nx : g.outs(v)) {
                        uint64_t nk = pkey(nx);
                        if (c_idx_map.count(nk) || c_units.count(nx.u)) continue;
                        if (nx.u >= n_cur || !g.nodes[nx.u].active || g.nodes[nx.u].is_circular) continue;
                        if (!o_idx_map.count(nk)) {
                            o_idx_map[nk] = O_ports.size();
                            O_ports.push_back(nx);
                        }
                    }
                }
                if (I_ports.empty() || O_ports.empty() || I_ports.size() > 16u || O_ports.size() > 16u) continue;
                const size_t nI = I_ports.size();
                const size_t nO = O_ports.size();

                // Wave 17.5: Closed 1-in / 1-out cyclic repeat cluster joint ML resolution (isolate only).
                // Resolves strictly closed single-entry/single-exit cyclic clusters (including 1-loop/2-loop
                // tandem arrays and companion low-coverage recombinant shortcut edges) via coverage-bounded
                // revisit DFS, mixture PE + Poisson coverage + sub3/sub4 ML, and per-cut connectivity proof.
                if (!is_meta && nI == 1u && nO == 1u) {
                    auto try_resolve_closed_1in_1out = [&]() -> bool {
                        std::vector<OrientNode> core = C;
                        std::unordered_map<uint64_t, size_t> core_map = c_idx_map;
                        std::unordered_set<uint32_t> core_units = c_units;
                        OrientNode I0 = I_ports[0];
                        OrientNode O0 = O_ports[0];

                        // Peel pure linear (in_deg==1 && out_deg==1) entry/exit tails out of core so newly
                        // cloned upstream/downstream relays stay on the flanking single-copy arms.
                        bool peeled = true;
                        while (peeled && core.size() > 2u) {
                            peeled = false;
                            // Check single linear entry successor of I0
                            auto i0_outs = g.outs(I0);
                            if (i0_outs.size() == 1u) {
                                OrientNode cand = i0_outs[0];
                                auto it_c = core_map.find(pkey(cand));
                                if (it_c != core_map.end() &&
                                    g.in_deg(cand) == 1 && g.out_deg(cand) == 1 &&
                                    !is_repeat_node(cand.u)) {
                                    OrientNode nx = g.outs(cand)[0];
                                    if (core_map.count(pkey(nx))) {
                                        size_t idx = it_c->second;
                                        core_units.erase(cand.u);
                                        core.erase(core.begin() + static_cast<ptrdiff_t>(idx));
                                        core_map.clear();
                                        for (size_t k_i = 0; k_i < core.size(); ++k_i) core_map[pkey(core[k_i])] = k_i;
                                        I0 = cand;
                                        peeled = true;
                                        continue;
                                    }
                                }
                            }
                            // Check single linear exit predecessor of O0
                            auto o0_ins = g.ins(O0);
                            if (o0_ins.size() == 1u) {
                                OrientNode cand = o0_ins[0];
                                auto it_c = core_map.find(pkey(cand));
                                if (it_c != core_map.end() &&
                                    g.in_deg(cand) == 1 && g.out_deg(cand) == 1 &&
                                    !is_repeat_node(cand.u)) {
                                    OrientNode pr = g.ins(cand)[0];
                                    if (core_map.count(pkey(pr))) {
                                        size_t idx = it_c->second;
                                        core_units.erase(cand.u);
                                        core.erase(core.begin() + static_cast<ptrdiff_t>(idx));
                                        core_map.clear();
                                        for (size_t k_i = 0; k_i < core.size(); ++k_i) core_map[pkey(core[k_i])] = k_i;
                                        O0 = cand;
                                        peeled = true;
                                        continue;
                                    }
                                }
                            }
                        }

                        const size_t ncore = core.size();
                        if (ncore < 2u || ncore > 16u) return false;
                        if (I0.u == O0.u || I0.u >= n_cur || O0.u >= n_cur) return false;
                        if (touched[I0.u] || touched[O0.u]) return false;
                        if (!g.nodes[I0.u].active || !g.nodes[O0.u].active) return false;
                        if (g.nodes[I0.u].is_circular || g.nodes[O0.u].is_circular) return false;
                        if (core_units.count(I0.u) || core_units.count(O0.u)) return false;

                        // Require every core node to be original (indexed in rps) and untouched
                        for (const auto& cv : core) {
                            if (cv.u >= orig_n_nodes || touched[cv.u] || !g.nodes[cv.u].active || g.nodes[cv.u].is_circular) {
                                return false;
                            }
                        }

                        // Verify absolute closure of core between I0 and O0 + internal directed cycle
                        for (const auto& nx : g.outs(I0)) {
                            if (!core_map.count(pkey(nx))) return false;
                        }
                        for (const auto& pr : g.ins(O0)) {
                            if (!core_map.count(pkey(pr))) return false;
                        }
                        std::vector<int> k_in(ncore, 0);
                        std::vector<std::vector<size_t>> adj_core(ncore);
                        for (size_t i = 0; i < ncore; ++i) {
                            for (const auto& pr : g.ins(core[i])) {
                                if (!core_map.count(pkey(pr)) && pr != I0) return false;
                            }
                            for (const auto& nx : g.outs(core[i])) {
                                auto it = core_map.find(pkey(nx));
                                if (it != core_map.end()) {
                                    adj_core[i].push_back(it->second);
                                    k_in[it->second]++;
                                } else if (nx != O0) {
                                    return false;
                                }
                            }
                        }
                        {
                            std::queue<size_t> tq_c;
                            for (size_t i = 0; i < ncore; ++i) if (k_in[i] == 0) tq_c.push(i);
                            size_t tcnt = 0u;
                            while (!tq_c.empty()) {
                                size_t u = tq_c.front();
                                tq_c.pop();
                                tcnt++;
                                for (size_t v : adj_core[u]) if (--k_in[v] == 0) tq_c.push(v);
                            }
                            if (tcnt == ncore) return false;
                        }

                        // Trace upstream/downstream single-copy arms from I0 / O0
                        struct ArmReach {
                            double dist_bp = 0.0;
                        };
                        std::unordered_map<uint64_t, ArmReach> up_arm, dn_arm;
                        std::unordered_set<uint32_t> scan_units;
                        double L_up_arm = 0.0, L_dn_arm = 0.0;
                        double up_cov_w = 0.0, up_cov_cw = 0.0;
                        double dn_cov_w = 0.0, dn_cov_cw = 0.0;
                        {
                            OrientNode cur = I0;
                            double dist = 0.0;
                            std::unordered_set<uint32_t> seen_u;
                            for (int hop = 0; hop < 24; ++hop) {
                                if (cur.u >= g.nodes.size() || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) break;
                                if (core_units.count(cur.u) || cur.u == O0.u || is_repeat_node(cur.u)) break;
                                if (!seen_u.insert(cur.u).second) break;
                                double nl = static_cast<double>(g.nodes[cur.u].seq.size());
                                double st = (hop == 0) ? nl : static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                                if (cur.u < orig_n_nodes && dist <= comp_back_win) {
                                    up_arm[pkey(cur)] = ArmReach{dist};
                                    scan_units.insert(cur.u);
                                }
                                L_up_arm += st;
                                if (g.nodes[cur.u].cov > 0.0) {
                                    double w = std::min(nl, 5000.0);
                                    up_cov_w += w;
                                    up_cov_cw += g.nodes[cur.u].cov * w;
                                }
                                if (g.in_deg(cur) != 1) break;
                                OrientNode pr = g.ins(cur)[0];
                                if (g.out_deg(pr) != 1 || pr.u >= g.nodes.size() || is_repeat_node(pr.u) ||
                                    core_units.count(pr.u) || pr.u == O0.u) break;
                                double step_cur = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                                dist += step_cur;
                                cur = pr;
                                if (dist > comp_back_win && L_up_arm >= static_cast<double>(anchor_min_len)) break;
                            }
                        }
                        {
                            OrientNode cur = O0;
                            double dist = 0.0;
                            std::unordered_set<uint32_t> seen_u;
                            for (int hop = 0; hop < 24; ++hop) {
                                if (cur.u >= g.nodes.size() || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) break;
                                if (core_units.count(cur.u) || cur.u == I0.u || is_repeat_node(cur.u)) break;
                                if (!seen_u.insert(cur.u).second) break;
                                double nl = static_cast<double>(g.nodes[cur.u].seq.size());
                                double st = (hop == 0) ? nl : static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                                if (cur.u < orig_n_nodes && dist <= comp_back_win) {
                                    dn_arm[pkey(cur)] = ArmReach{dist};
                                    scan_units.insert(cur.u);
                                }
                                L_dn_arm += st;
                                if (g.nodes[cur.u].cov > 0.0) {
                                    double w = std::min(nl, 5000.0);
                                    dn_cov_w += w;
                                    dn_cov_cw += g.nodes[cur.u].cov * w;
                                }
                                if (g.out_deg(cur) != 1) break;
                                OrientNode nx = g.outs(cur)[0];
                                if (g.in_deg(nx) != 1 || nx.u >= g.nodes.size() || is_repeat_node(nx.u) ||
                                    core_units.count(nx.u) || nx.u == I0.u) break;
                                double step_cur = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                                dist += step_cur;
                                cur = nx;
                                if (dist > comp_back_win && L_dn_arm >= static_cast<double>(anchor_min_len)) break;
                            }
                        }

                        if (L_up_arm < static_cast<double>(anchor_min_len) ||
                            L_dn_arm < static_cast<double>(anchor_min_len) ||
                            up_arm.empty() || dn_arm.empty() ||
                            up_cov_w <= 0.0 || dn_cov_w <= 0.0) {
                            return false;
                        }
                        const double c_up = up_cov_cw / up_cov_w;
                        const double c_dn = dn_cov_cw / dn_cov_w;
                        if (!cov_compat(c_up, c_dn)) return false;
                        const double c_base = (up_cov_cw + dn_cov_cw) / (up_cov_w + dn_cov_w);
                        if (c_base <= 0.0) return false;

                        std::vector<double> core_step(ncore, 1.0);
                        std::vector<int> max_vis(ncore, 1);
                        double L_cov = 0.0;
                        double max_node_ratio = 0.0;
                        for (size_t i = 0; i < ncore; ++i) {
                            size_t sl = g.nodes[core[i].u].seq.size();
                            core_step[i] = static_cast<double>(sl > ol ? (sl - ol) : 1u);
                            double ratio = std::max(0.0, g.nodes[core[i].u].cov / c_base);
                            L_cov += core_step[i] * ratio;
                            if (ratio > max_node_ratio) max_node_ratio = ratio;
                            max_vis[i] = std::clamp(static_cast<int>(std::ceil(1.35 * ratio)), 1, 4);
                        }
                        // Identifiability & search-space completeness guard: refuse ultra-long or high-copy
                        // tandem arrays whose true traversal lies beyond insert visibility or DFS visit cap.
                        const double ident_len_cap = 1.5 * rps.ins.p99 + 2.0 * eff_sigma;
                        if (L_cov > ident_len_cap || max_node_ratio > 3.5) {
                            return false;
                        }
                        const double max_path_bp = std::min(
                            std::max(rps.ins.p99 + 2.0 * eff_sigma, 1.6 * L_cov),
                            2.0 * rps.ins.p99 + 3.0 * eff_sigma
                        );

                        // Bounded revisit DFS from I0 through core to O0
                        struct ClosedPath {
                            std::vector<size_t> c_nodes;
                            double net_bp = 0.0;
                        };
                        std::vector<ClosedPath> cpaths;
                        std::vector<size_t> cur_p;
                        std::vector<int> vis_cnt(ncore, 0);
                        size_t dfs_steps = 0u;
                        bool overflow = false;
                        std::function<void(size_t, double)> dfs_closed = [&](size_t ci, double acc_net) {
                            if (overflow || ++dfs_steps > 25000u) { overflow = true; return; }
                            if (cur_p.size() >= 16u) return;
                            double new_net = acc_net + core_step[ci];
                            if (new_net > max_path_bp) return;
                            vis_cnt[ci]++;
                            cur_p.push_back(ci);
                            for (const auto& nx : g.outs(core[ci])) {
                                if (nx == O0) {
                                    if (cpaths.size() < 128u) {
                                        cpaths.push_back(ClosedPath{cur_p, new_net});
                                    } else {
                                        overflow = true;
                                        break;
                                    }
                                } else {
                                    auto it = core_map.find(pkey(nx));
                                    if (it != core_map.end() && vis_cnt[it->second] < max_vis[it->second]) {
                                        dfs_closed(it->second, new_net);
                                    }
                                }
                            }
                            cur_p.pop_back();
                            vis_cnt[ci]--;
                        };
                        for (const auto& nx : g.outs(I0)) {
                            auto it = core_map.find(pkey(nx));
                            if (it != core_map.end()) dfs_closed(it->second, 0.0);
                        }
                        if (cpaths.empty() || overflow) return false;

                        // Unified node IDs along Q_P = [UP(0), core[0..ncore-1](1..ncore), DN(ncore+1)]
                        const size_t ID_UP = 0u;
                        const size_t ID_DN = ncore + 1u;
                        const size_t N_SYM = ncore + 2u;

                        // Collect fixed sub3 & sub4 read-threading pool involving core + {I0, O0}
                        std::unordered_set<uint64_t> allowed_keys;
                        allowed_keys.insert(pkey(I0));
                        allowed_keys.insert(pkey(O0));
                        for (const auto& cv : core) allowed_keys.insert(pkey(cv));

                        struct ObsSub3 {
                            uint64_t a = 0, b = 0, c = 0;
                            uint32_t cnt = 0;
                        };
                        struct ObsSub4 {
                            uint64_t a = 0, b = 0, c = 0, d = 0;
                            uint32_t cnt = 0;
                        };
                        std::vector<ObsSub3> obs_s3;
                        std::vector<ObsSub4> obs_s4;
                        std::vector<uint64_t> all_k_list(allowed_keys.begin(), allowed_keys.end());
                        for (uint64_t ka : all_k_list) {
                            OrientNode na{static_cast<uint32_t>(ka >> 1), static_cast<uint8_t>(ka & 1u)};
                            for (const auto& nb : g.outs(na)) {
                                uint64_t kb = pkey(nb);
                                if (!allowed_keys.count(kb)) continue;
                                for (const auto& nc : g.outs(nb)) {
                                    uint64_t kc = pkey(nc);
                                    if (!allowed_keys.count(kc)) continue;
                                    if (!core_map.count(ka) && !core_map.count(kb) && !core_map.count(kc)) continue;
                                    Sub3Key sk{ka, kb, kc};
                                    auto it3 = sub3.find(sk);
                                    if (it3 != sub3.end() && it3->second > 0u) {
                                        obs_s3.push_back(ObsSub3{ka, kb, kc, it3->second});
                                    }
                                    auto itn = subn_by_prefix.find(sk);
                                    if (itn != subn_by_prefix.end()) {
                                        for (const auto& en : itn->second) {
                                            if (en.slen == 1u && en.cnt > 0u && allowed_keys.count(en.suf[0])) {
                                                obs_s4.push_back(ObsSub4{ka, kb, kc, en.suf[0], en.cnt});
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // Collect fixed physical-fragment pool:
                        // 1) Direct spanning single/merged reads for per-cut edge evidence (dedup by pid)
                        // 2) FR PE pairs mapped to (left_sym, d1, right_sym, d2) with priority to single-copy UP/DN arms
                        struct PeObsItem {
                            uint32_t pid = 0;
                            size_t l_sym = 0;
                            size_t r_sym = 0;
                            double d1 = 0.0;
                            double d2 = 0.0;
                        };
                        std::vector<PeObsItem> pe_obs;
                        // Map directed edge (u_key, v_key) -> set of supporting physical fragment pids
                        std::unordered_map<uint64_t, std::unordered_set<uint32_t>> edge_pids;
                        auto edge_key = [](uint64_t a, uint64_t b) noexcept -> uint64_t {
                            return splitmix64(a ^ splitmix64(b + 0x9E3779B97F4A7C15ULL));
                        };

                        for (const auto& cv : core) scan_units.insert(cv.u);
                        std::unordered_set<uint32_t> seen_pids;

                        auto record_read_edges = [&](uint32_t pid, const OrientNode* p, size_t plen) {
                            if (plen < 2u) return;
                            for (size_t j = 0; j + 1u < plen; ++j) {
                                uint64_t ka = pkey(p[j]);
                                uint64_t kb = pkey(p[j + 1u]);
                                if (allowed_keys.count(ka) && allowed_keys.count(kb)) {
                                    edge_pids[edge_key(ka, kb)].insert(pid);
                                }
                                uint64_t rka = pkey(p[j + 1u].rc());
                                uint64_t rkb = pkey(p[j].rc());
                                if (allowed_keys.count(rka) && allowed_keys.count(rkb)) {
                                    edge_pids[edge_key(rka, rkb)].insert(pid);
                                }
                            }
                        };

                        auto map_slot_left = [&](size_t slot, size_t& out_sym, double& out_d) -> bool {
                            const auto& m = rps.mappings[slot];
                            const OrientNode* p = rps.path_data(slot);
                            const size_t plen = static_cast<size_t>(m.path_len);
                            if (plen == 0u) return false;
                            auto calc_d = [&](size_t j) -> double {
                                double d = static_cast<double>(g.nodes[p[0].u].seq.size()) - static_cast<double>(m.start_off);
                                for (size_t q = 1u; q <= j; ++q) {
                                    size_t lq = g.nodes[p[q].u].seq.size();
                                    d += static_cast<double>(lq > ol ? (lq - ol) : 0u);
                                }
                                return d;
                            };
                            // Prefer unambiguous single-copy upstream arm over internal repeat nodes
                            for (size_t j = plen; j-- > 0u; ) {
                                auto it_u = up_arm.find(pkey(p[j]));
                                if (it_u != up_arm.end()) {
                                    double dj = calc_d(j);
                                    if (dj < 0.0) return false;
                                    out_sym = ID_UP;
                                    out_d = dj + it_u->second.dist_bp;
                                    return true;
                                }
                            }
                            for (size_t j = plen; j-- > 0u; ) {
                                auto it_c = core_map.find(pkey(p[j]));
                                if (it_c != core_map.end()) {
                                    double dj = calc_d(j);
                                    if (dj < 0.0) return false;
                                    out_sym = 1u + it_c->second;
                                    out_d = dj;
                                    return true;
                                }
                            }
                            return false;
                        };
                        auto map_slot_right = [&](size_t slot, size_t& out_sym, double& out_d) -> bool {
                            const auto& m = rps.mappings[slot];
                            const OrientNode* p = rps.path_data(slot);
                            const size_t plen = static_cast<size_t>(m.path_len);
                            if (plen == 0u) return false;
                            auto calc_d = [&](size_t j) -> double {
                                double d = static_cast<double>(g.nodes[p[0].u].seq.size()) - static_cast<double>(m.start_off);
                                for (size_t q = 1u; q <= j; ++q) {
                                    size_t lq = g.nodes[p[q].u].seq.size();
                                    d += static_cast<double>(lq > ol ? (lq - ol) : 0u);
                                }
                                return d;
                            };
                            for (size_t j = plen; j-- > 0u; ) {
                                auto it_d = dn_arm.find(pkey(p[j].rc()));
                                if (it_d != dn_arm.end()) {
                                    double dj = calc_d(j);
                                    if (dj < 0.0) return false;
                                    out_sym = ID_DN;
                                    out_d = dj + it_d->second.dist_bp;
                                    return true;
                                }
                            }
                            for (size_t j = plen; j-- > 0u; ) {
                                auto it_c = core_map.find(pkey(p[j].rc()));
                                if (it_c != core_map.end()) {
                                    double dj = calc_d(j);
                                    if (dj < 0.0) return false;
                                    out_sym = 1u + it_c->second;
                                    out_d = dj;
                                    return true;
                                }
                            }
                            return false;
                        };

                        // Precompute per-path symbol occurrence indices & cumulative net distances
                        struct PathGeom {
                            std::vector<size_t> q_syms;   // [0, c0+1, ..., c_{m-1}+1, ncore+1]
                            std::vector<double> pref_net; // pref_net[pos] = sum_{t=1..pos-1} step(q_syms[t])
                            std::vector<std::vector<size_t>> sym_pos;
                            std::vector<int> core_vis;
                            std::unordered_set<uint64_t> sub3_set;
                            std::unordered_set<uint64_t> sub4_set;
                        };
                        auto s3_hash_key = [](uint64_t a, uint64_t b, uint64_t c) noexcept -> uint64_t {
                            return splitmix64(a ^ splitmix64(b ^ splitmix64(c + 0x9E3779B97F4A7C15ULL)));
                        };
                        auto s4_hash_key = [](uint64_t a, uint64_t b, uint64_t c, uint64_t d) noexcept -> uint64_t {
                            return splitmix64(a ^ splitmix64(b ^ splitmix64(c ^ splitmix64(d + 0xBF58476D1CE4E5B9ULL))));
                        };
                        std::vector<PathGeom> pgeoms(cpaths.size());
                        for (size_t pi = 0; pi < cpaths.size(); ++pi) {
                            auto& pg = pgeoms[pi];
                            const auto& cp = cpaths[pi];
                            const size_t qlen = cp.c_nodes.size() + 2u;
                            pg.q_syms.resize(qlen);
                            pg.pref_net.assign(qlen + 1u, 0.0);
                            pg.sym_pos.assign(N_SYM, {});
                            pg.core_vis.assign(ncore, 0);
                            pg.q_syms[0] = ID_UP;
                            pg.sym_pos[ID_UP].push_back(0u);
                            for (size_t t = 0; t < cp.c_nodes.size(); ++t) {
                                size_t ci = cp.c_nodes[t];
                                pg.q_syms[t + 1u] = 1u + ci;
                                pg.sym_pos[1u + ci].push_back(t + 1u);
                                pg.core_vis[ci]++;
                                pg.pref_net[t + 2u] = pg.pref_net[t + 1u] + core_step[ci];
                            }
                            pg.q_syms[qlen - 1u] = ID_DN;
                            pg.sym_pos[ID_DN].push_back(qlen - 1u);
                            pg.pref_net[qlen] = pg.pref_net[qlen - 1u];

                            std::vector<uint64_t> q_keys(qlen);
                            q_keys[0] = pkey(I0);
                            for (size_t t = 0; t < cp.c_nodes.size(); ++t) q_keys[t + 1u] = pkey(core[cp.c_nodes[t]]);
                            q_keys[qlen - 1u] = pkey(O0);
                            for (size_t t = 0; t + 2u < qlen; ++t) {
                                pg.sub3_set.insert(s3_hash_key(q_keys[t], q_keys[t + 1u], q_keys[t + 2u]));
                            }
                            for (size_t t = 0; t + 3u < qlen; ++t) {
                                pg.sub4_set.insert(s4_hash_key(q_keys[t], q_keys[t + 1u], q_keys[t + 2u], q_keys[t + 3u]));
                            }
                        }

                        const double max_d_hi = rps.ins.p99 + 3.5 * eff_sigma;
                        for (uint32_t su : scan_units) {
                            if (su >= orig_n_nodes) continue;
                            for (uint32_t pi : rps.merged_pairs_for_node(su)) {
                                record_read_edges(pi, rps.merged_path_data(pi), rps.merged_path_size(pi));
                            }
                            for (uint32_t sl : rps.slots_for_node(su)) {
                                uint32_t pid = sl >> 1;
                                if (!seen_pids.insert(pid).second) continue;
                                size_t s1 = static_cast<size_t>(pid << 1);
                                size_t s2 = s1 + 1u;
                                const bool u1 = (s1 < rps.mappings.size() && rps.is_unique(s1) &&
                                                 rps.mappings[s1].mm == 0u && !rps.is_merged_periodic(s1));
                                const bool u2 = (s2 < rps.mappings.size() && rps.is_unique(s2) &&
                                                 rps.mappings[s2].mm == 0u && !rps.is_merged_periodic(s2));
                                if (rps.has_clean_merged_pair(pid)) {
                                    record_read_edges(pid, rps.merged_path_data(pid), rps.merged_path_size(pid));
                                } else {
                                    if (u1) record_read_edges(pid, rps.path_data(s1), rps.path_size(s1));
                                    if (u2) record_read_edges(pid, rps.path_data(s2), rps.path_size(s2));
                                }
                                if (!u1 || !u2) continue;
                                size_t ls = 0, rs = 0;
                                double d1 = 0.0, d2 = 0.0;
                                bool ok_p = false;
                                if (map_slot_left(s1, ls, d1) && map_slot_right(s2, rs, d2)) {
                                    ok_p = true;
                                } else if (map_slot_left(s2, ls, d1) && map_slot_right(s1, rs, d2)) {
                                    ok_p = true;
                                }
                                if (!ok_p) continue;
                                if (d1 < 0.0 || d2 < 0.0 || (d1 + d2) > max_d_hi) continue;
                                bool any_path_ok = false;
                                for (size_t pi = 0; pi < pgeoms.size() && !any_path_ok; ++pi) {
                                    const auto& pg = pgeoms[pi];
                                    const auto& lp = pg.sym_pos[ls];
                                    const auto& rp = pg.sym_pos[rs];
                                    for (size_t p1 : lp) {
                                        for (size_t p2 : rp) {
                                            if (p2 <= p1) continue;
                                            double mid = pg.pref_net[p2] - pg.pref_net[p1 + 1u];
                                            double frag = d1 + mid - static_cast<double>(ol) + d2;
                                            if (rps.ins.in_range(frag)) { any_path_ok = true; break; }
                                        }
                                        if (any_path_ok) break;
                                    }
                                }
                                if (any_path_ok) {
                                    pe_obs.push_back(PeObsItem{pid, ls, rs, d1, d2});
                                }
                            }
                        }

                        // Precompute per-node Lander-Waterman effective read count for coverage likelihood
                        std::vector<double> eff_v(ncore, 0.5);
                        std::vector<double> k_obs_v(ncore, 0.0);
                        for (size_t i = 0; i < ncore; ++i) {
                            eff_v[i] = std::max(
                                0.5,
                                (core_step[i] + std::max(0.0, avg_read_len - static_cast<double>(g.k))) / avg_read_len
                            );
                            k_obs_v[i] = std::max(0.0, g.nodes[core[i].u].cov * eff_v[i]);
                        }

                        // Joint ML scoring across all candidate paths (track best and runner-up)
                        size_t best_pi = SIZE_MAX;
                        size_t sec_pi = SIZE_MAX;
                        double best_ll = -1e30;
                        double sec_ll = -1e30;
                        const double log_bg_mix = std::log(kBgMix * bg_density);
                        for (size_t pi = 0; pi < cpaths.size(); ++pi) {
                            const auto& pg = pgeoms[pi];
                            // 1) Mixture PE likelihood over fixed observation pool (avoids multi-copy inflation)
                            double ll_pe = 0.0;
                            for (const auto& po : pe_obs) {
                                const auto& lp = pg.sym_pos[po.l_sym];
                                const auto& rp = pg.sym_pos[po.r_sym];
                                if (lp.empty() || rp.empty()) {
                                    ll_pe += log_bg_mix;
                                    continue;
                                }
                                double sum_p = 0.0;
                                size_t n_valid = 0u;
                                for (size_t p1 : lp) {
                                    for (size_t p2 : rp) {
                                        if (p2 <= p1) continue;
                                        double mid = pg.pref_net[p2] - pg.pref_net[p1 + 1u];
                                        double frag = po.d1 + mid - static_cast<double>(ol) + po.d2;
                                        sum_p += frag_pdf_raw(frag);
                                        n_valid++;
                                    }
                                }
                                if (n_valid == 0u) {
                                    ll_pe += log_bg_mix;
                                } else {
                                    // Normalize by total multiplicity lp.size() * rp.size() so extra spurious loops dilute density
                                    double denom = static_cast<double>(lp.size() * rp.size());
                                    double p_mix = (1.0 - kBgMix) * (sum_p / denom) + kBgMix * bg_density;
                                    ll_pe += std::log(std::max(1e-30, p_mix));
                                }
                            }
                            // 2) Lander-Waterman Poisson coverage likelihood over all nodes in core
                            double ll_cov = 0.0;
                            for (size_t i = 0; i < ncore; ++i) {
                                double mult = (pg.core_vis[i] > 0) ? static_cast<double>(pg.core_vis[i]) : 0.05;
                                double lam = std::max(1e-3, mult * c_base * eff_v[i]);
                                ll_cov += k_obs_v[i] * std::log(lam) - lam;
                            }
                            // 3) Read-threading likelihood (sub3 + sub4)
                            double ll_sub = 0.0;
                            for (const auto& s3 : obs_s3) {
                                bool hit = (pg.sub3_set.count(s3_hash_key(s3.a, s3.b, s3.c)) != 0u);
                                ll_sub += static_cast<double>(s3.cnt) * (hit ? log_hit : log_err);
                            }
                            for (const auto& s4 : obs_s4) {
                                bool hit = (pg.sub4_set.count(s4_hash_key(s4.a, s4.b, s4.c, s4.d)) != 0u);
                                ll_sub += static_cast<double>(s4.cnt) * (hit ? log_hit : log_err);
                            }
                            double ll_tot = ll_pe + ll_cov + ll_sub;
                            if (ll_tot > best_ll) {
                                sec_ll = best_ll;
                                sec_pi = best_pi;
                                best_ll = ll_tot;
                                best_pi = pi;
                            } else if (ll_tot > sec_ll) {
                                sec_ll = ll_tot;
                                sec_pi = pi;
                            }
                        }
                        if (best_pi == SIZE_MAX) return false;
                        // Require statistically significant separation from alternative traversals
                        if (sec_pi != SIZE_MAX && (best_ll - sec_ll) < 4.0) return false;

                        // Mass-conservation & zero-collapse guard on P*
                        const auto& best_cp = cpaths[best_pi];
                        const auto& best_pg = pgeoms[best_pi];
                        if (best_cp.net_bp < 0.65 * L_cov) return false;
                        for (size_t i = 0; i < ncore; ++i) {
                            const double obs_c = g.nodes[core[i].u].cov;
                            const int vis_i = best_pg.core_vis[i];
                            if (vis_i == 0) {
                                // Do not drop a full single-copy node (>= 0.75*c_base, step >= 20 bp)
                                if (obs_c >= 0.75 * c_base && core_step[i] >= 20.0) return false;
                            } else {
                                // Do not collapse a node whose observed depth clearly exceeds its visited multiplicity
                                const double exp_c = static_cast<double>(vis_i) * c_base;
                                if (obs_c >= 1.65 * exp_c && int_copy[core[i].u] > vis_i) return false;
                            }
                        }

                        // Per-cut physical connectivity verification on P* (blocks zero-PE / split-cluster fusion)
                        const size_t qlen = best_pg.q_syms.size();
                        const size_t n_cuts = qlen - 1u;
                        std::vector<std::unordered_set<uint32_t>> cut_pids(n_cuts);

                        std::vector<uint64_t> best_q_keys(qlen);
                        best_q_keys[0] = pkey(I0);
                        for (size_t t = 0; t < best_cp.c_nodes.size(); ++t) {
                            best_q_keys[t + 1u] = pkey(core[best_cp.c_nodes[t]]);
                        }
                        best_q_keys[qlen - 1u] = pkey(O0);

                        for (size_t cut = 0; cut < n_cuts; ++cut) {
                            auto it_e = edge_pids.find(edge_key(best_q_keys[cut], best_q_keys[cut + 1u]));
                            if (it_e != edge_pids.end()) {
                                cut_pids[cut].insert(it_e->second.begin(), it_e->second.end());
                            }
                        }

                        double llr_port = 0.0;
                        const double log_bg = std::log(bg_density);
                        size_t up_pe_cnt = 0u, dn_pe_cnt = 0u;
                        std::vector<double> direct_io_frags;
                        for (const auto& po : pe_obs) {
                            const auto& lp = best_pg.sym_pos[po.l_sym];
                            const auto& rp = best_pg.sym_pos[po.r_sym];
                            if (lp.empty() || rp.empty()) continue;
                            double sum_p = 0.0;
                            size_t best_p1 = SIZE_MAX, best_p2 = SIZE_MAX;
                            double best_f_pdf = -1.0;
                            double best_frag = 0.0;
                            for (size_t p1 : lp) {
                                for (size_t p2 : rp) {
                                    if (p2 <= p1) continue;
                                    double mid = best_pg.pref_net[p2] - best_pg.pref_net[p1 + 1u];
                                    double frag = po.d1 + mid - static_cast<double>(ol) + po.d2;
                                    double fp = frag_pdf_raw(frag);
                                    sum_p += fp;
                                    if (rps.ins.in_range(frag) && fp > best_f_pdf) {
                                        best_f_pdf = fp;
                                        best_p1 = p1;
                                        best_p2 = p2;
                                        best_frag = frag;
                                    }
                                }
                            }
                            if (best_p1 != SIZE_MAX) {
                                for (size_t cut = best_p1; cut < best_p2; ++cut) {
                                    cut_pids[cut].insert(po.pid);
                                }
                                if (po.l_sym == ID_UP || po.r_sym == ID_DN) {
                                    double denom = static_cast<double>(lp.size() * rp.size());
                                    double p_mix = (1.0 - kBgMix) * (sum_p / denom) + kBgMix * bg_density;
                                    llr_port += (std::log(std::max(1e-30, p_mix)) - log_bg);
                                    if (po.l_sym == ID_UP) up_pe_cnt++;
                                    if (po.r_sym == ID_DN) dn_pe_cnt++;
                                    if (po.l_sym == ID_UP && po.r_sym == ID_DN) {
                                        direct_io_frags.push_back(best_frag);
                                    }
                                }
                            }
                        }

                        const size_t min_cut_sup = std::max<size_t>(
                            3u,
                            static_cast<size_t>(std::ceil(0.05 * c_base))
                        );
                        if (llr_port < 6.0 || up_pe_cnt < min_cut_sup || dn_pe_cnt < min_cut_sup) {
                            return false;
                        }
                        size_t min_obs_cut = SIZE_MAX;
                        for (size_t cut = 0; cut < n_cuts; ++cut) {
                            if (cut_pids[cut].size() < min_cut_sup) return false;
                            if (cut_pids[cut].size() < min_obs_cut) min_obs_cut = cut_pids[cut].size();
                        }
                        // When sufficient direct UP<->DN pairs span the whole cluster, check median fragment length
                        if (direct_io_frags.size() >= min_cut_sup) {
                            std::sort(direct_io_frags.begin(), direct_io_frags.end());
                            double med_f = direct_io_frags[direct_io_frags.size() / 2u];
                            if (std::fabs(med_f - rps.ins.mu) > 2.0 * eff_sigma) return false;
                        }

                        // Safe materialization: clone bridge BEFORE deactivating strictly closed core nodes
                        std::vector<OrientNode> seq_chain;
                        seq_chain.reserve(best_cp.c_nodes.size());
                        for (size_t ci : best_cp.c_nodes) seq_chain.push_back(core[ci]);
                        uint32_t bridge_id = append_bridge_unitig(seq_chain, c_base);

                        auto i0_outs = g.outs(I0);
                        for (const auto& nx : i0_outs) {
                            if (core_map.count(pkey(nx))) g.remove_edge(I0, nx);
                        }
                        auto o0_ins = g.ins(O0);
                        for (const auto& pr : o0_ins) {
                            if (core_map.count(pkey(pr))) g.remove_edge(pr, O0);
                        }
                        int sup_rec = static_cast<int>(min_obs_cut);
                        for (const auto& cv : core) {
                            repeat_support_pairs[cv.u] = std::max(repeat_support_pairs[cv.u], sup_rec);
                            g.deactivate_node(cv.u);
                            touched[cv.u] = 1u;
                        }
                        g.add_edge(I0, OrientNode{bridge_id, 0});
                        g.add_edge(OrientNode{bridge_id, 0}, O0);
                        touched[I0.u] = 1u;
                        touched[O0.u] = 1u;
                        return true;
                    };
                    if (try_resolve_closed_1in_1out()) {
                        changed = true;
                        continue;
                    }
                }

                auto is_long_sc_port = [&](OrientNode p) noexcept -> bool {
                    return p.u < n_cur &&
                           !touched[p.u] &&
                           g.nodes[p.u].active &&
                           !g.nodes[p.u].is_circular &&
                           g.nodes[p.u].seq.size() >= anchor_min_len &&
                           !is_repeat_node(p.u);
                };
                bool has_long_i = false, has_long_o = false;
                for (const auto& p : I_ports) if (is_long_sc_port(p)) has_long_i = true;
                for (const auto& p : O_ports) if (is_long_sc_port(p)) has_long_o = true;
                if (!has_long_i || !has_long_o) continue;

                // 4) Bounded revisit DFS inside cyclic G[C] (net_bp < ins.p99, hops <= 14, cap <= 32 per pair)
                // Multi-port clusters allow high-coverage repeat hubs (>= 1.65x single-copy port cov) to be
                // revisited once (1-loop traversal), while single-copy loop arms remain capped at 1 visit.
                double port_cov_ref = std::numeric_limits<double>::max();
                for (const auto& p : I_ports) {
                    if (is_long_sc_port(p) && g.nodes[p.u].cov > 0.0) {
                        port_cov_ref = std::min(port_cov_ref, g.nodes[p.u].cov);
                    }
                }
                for (const auto& p : O_ports) {
                    if (is_long_sc_port(p) && g.nodes[p.u].cov > 0.0) {
                        port_cov_ref = std::min(port_cov_ref, g.nodes[p.u].cov);
                    }
                }
                if (port_cov_ref == std::numeric_limits<double>::max()) {
                    port_cov_ref = (!C.empty() && C[0].u < comp_base_cov.size()) ? comp_base_cov[C[0].u] : 0.0;
                }
                const bool allow_multiport_1loop = (nI > 1u || nO > 1u);
                std::vector<uint8_t> max_vis(nc_sz, 1u);
                if (allow_multiport_1loop && port_cov_ref > 0.0) {
                    for (size_t ci = 0; ci < nc_sz; ++ci) {
                        if (g.nodes[C[ci].u].cov >= 1.65 * port_cov_ref) {
                            max_vis[ci] = 2u;
                        }
                    }
                }

                struct InnerPath {
                    std::vector<size_t> c_nodes;
                    double net_bp = 0.0;
                };
                std::vector<std::vector<std::vector<InnerPath>>> paths(
                    nI, std::vector<std::vector<InnerPath>>(nO)
                );
                for (size_t ii = 0; ii < nI; ++ii) {
                    std::vector<size_t> cur_path;
                    std::vector<uint8_t> vis_cnt(nc_sz, 0u);
                    bool pair_overflow = false;
                    size_t dfs_steps = 0u;
                    std::function<void(size_t, double)> dfs = [&](size_t u_ci, double acc_net) {
                        if (pair_overflow || cur_path.size() >= 14u) return;
                        if (++dfs_steps > 25000u) { pair_overflow = true; return; }
                        double step_u = static_cast<double>(g.nodes[C[u_ci].u].seq.size() > ol ? (g.nodes[C[u_ci].u].seq.size() - ol) : 1u);
                        double new_net = acc_net + step_u;
                        if (new_net >= rps.ins.p99) return;
                        vis_cnt[u_ci]++;
                        cur_path.push_back(u_ci);
                        for (const auto& nx : g.outs(C[u_ci])) {
                            uint64_t nk = pkey(nx);
                            auto it_o = o_idx_map.find(nk);
                            if (it_o != o_idx_map.end()) {
                                auto& plist = paths[ii][it_o->second];
                                if (plist.size() < 32u) {
                                    plist.push_back(InnerPath{cur_path, new_net});
                                } else {
                                    pair_overflow = true;
                                }
                            } else {
                                auto it_c = c_idx_map.find(nk);
                                if (it_c != c_idx_map.end() && vis_cnt[it_c->second] < max_vis[it_c->second]) {
                                    dfs(it_c->second, new_net);
                                }
                            }
                        }
                        cur_path.pop_back();
                        vis_cnt[u_ci]--;
                    };
                    for (const auto& nx : g.outs(I_ports[ii])) {
                        auto it_c = c_idx_map.find(pkey(nx));
                        if (it_c != c_idx_map.end()) dfs(it_c->second, 0.0);
                    }
                }

                // 5) Build upstream/downstream reach maps for ALL external ports (so competing links are never missed)
                struct PortReach {
                    size_t port_idx = 0;
                    double dist_bp = 0.0;
                };
                std::unordered_map<uint64_t, PortReach> up_port, dn_port;
                std::unordered_set<uint32_t> up_scan_units;
                for (size_t ii = 0; ii < nI; ++ii) {
                    OrientNode cur = I_ports[ii];
                    double dist = 0.0;
                    std::unordered_set<uint32_t> seen_u;
                    for (int hop = 0; hop < 16; ++hop) {
                        if (cur.u >= n_cur || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) break;
                        if (!seen_u.insert(cur.u).second) break;
                        const bool cur_rep = is_repeat_node(cur.u);
                        if (cur_rep && hop > 0) break;
                        uint64_t ck = pkey(cur);
                        if (up_port.count(ck)) break;
                        up_port[ck] = PortReach{ii, dist};
                        up_scan_units.insert(cur.u);
                        if (cur_rep || g.in_deg(cur) != 1) break;
                        OrientNode pr = g.ins(cur)[0];
                        if (g.out_deg(pr) != 1 || pr.u >= n_cur || is_repeat_node(pr.u) || c_units.count(pr.u)) break;
                        double step = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                        if (dist + step > comp_back_win) break;
                        dist += step;
                        cur = pr;
                    }
                }
                for (size_t oi = 0; oi < nO; ++oi) {
                    OrientNode cur = O_ports[oi];
                    double dist = 0.0;
                    std::unordered_set<uint32_t> seen_u;
                    for (int hop = 0; hop < 16; ++hop) {
                        if (cur.u >= n_cur || !g.nodes[cur.u].active || g.nodes[cur.u].is_circular) break;
                        if (!seen_u.insert(cur.u).second) break;
                        const bool cur_rep = is_repeat_node(cur.u);
                        if (cur_rep && hop > 0) break;
                        uint64_t ck = pkey(cur);
                        if (dn_port.count(ck)) break;
                        dn_port[ck] = PortReach{oi, dist};
                        if (cur_rep || g.out_deg(cur) != 1) break;
                        OrientNode nx = g.outs(cur)[0];
                        if (g.in_deg(nx) != 1 || nx.u >= n_cur || is_repeat_node(nx.u) || c_units.count(nx.u)) break;
                        double step = static_cast<double>(g.nodes[cur.u].seq.size() > ol ? (g.nodes[cur.u].seq.size() - ol) : 1u);
                        if (dist + step > comp_back_win) break;
                        dist += step;
                        cur = nx;
                    }
                }

                // 6) Dual-layer physical-fragment evidence (deduplicated by pid = slot >> 1)
                struct PairObs {
                    std::vector<uint32_t> exact_cnt;
                    std::vector<double> d_sums;
                };
                std::vector<std::vector<PairObs>> obs(nI, std::vector<PairObs>(nO));
                for (size_t ii = 0; ii < nI; ++ii) {
                    for (size_t oi = 0; oi < nO; ++oi) {
                        obs[ii][oi].exact_cnt.assign(paths[ii][oi].size(), 0u);
                    }
                }

                std::unordered_set<uint32_t> l1_pids;
                std::unordered_set<uint32_t> seen_l1_merged;
                std::unordered_set<uint32_t> seen_l1_slots;
                std::vector<OrientNode> tmp_seq;
                auto scan_l1_path = [&](uint32_t pid, const OrientNode* p_raw, size_t plen) {
                    if (plen < 3u) return;
                    auto check_dir = [&](bool rev) -> bool {
                        tmp_seq.resize(plen);
                        for (size_t k_i = 0; k_i < plen; ++k_i) {
                            tmp_seq[k_i] = rev ? p_raw[plen - 1u - k_i].rc() : p_raw[k_i];
                        }
                        for (size_t a = 0; a + 2u < plen; ++a) {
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
                                        if (l1_pids.insert(pid).second) obs[ii][oi].exact_cnt[pi_idx]++;
                                        return true;
                                    }
                                }
                            }
                        }
                        return false;
                    };
                    if (!check_dir(false)) check_dir(true);
                };
                auto scan_l1_merged = [&](uint32_t pi) {
                    if (!seen_l1_merged.insert(pi).second) return;
                    scan_l1_path(pi, rps.merged_path_data(pi), rps.merged_path_size(pi));
                };
                auto scan_l1_slot = [&](uint32_t slot) {
                    const uint32_t pid = slot >> 1;
                    if (seen_l1_merged.count(pid) || l1_pids.count(pid)) return;
                    if (!seen_l1_slots.insert(slot).second) return;
                    if (!rps.is_unique(slot) || rps.mappings[slot].mm > 0u || rps.is_merged_periodic(slot)) return;
                    scan_l1_path(pid, rps.path_data(slot), rps.path_size(slot));
                };
                for (size_t ii = 0; ii < nI; ++ii) {
                    for (uint32_t pi : rps.merged_pairs_for_node(I_ports[ii].u)) scan_l1_merged(pi);
                }
                for (const auto& cv : C) {
                    for (uint32_t pi : rps.merged_pairs_for_node(cv.u)) scan_l1_merged(pi);
                }
                for (size_t ii = 0; ii < nI; ++ii) {
                    for (uint32_t sl : rps.slots_for_node(I_ports[ii].u)) scan_l1_slot(sl);
                }
                for (const auto& cv : C) {
                    for (uint32_t sl : rps.slots_for_node(cv.u)) scan_l1_slot(sl);
                }

                auto map_slot_to_up = [&](size_t slot, size_t& out_ii, double& out_d1) -> bool {
                    const auto& m = rps.mappings[slot];
                    const OrientNode* p = rps.path_data(slot);
                    const size_t plen = static_cast<size_t>(m.path_len);
                    if (plen == 0u) return false;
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
                        // Wave 20.2: Skip normal internal FR pairs mapped inside the same single-copy port node
                        // so a long direct-repeat loop arm U (present in both I_ports and O_ports) never leaks
                        // internal pairs into self-loop rival counts obs[ii][oi].
                        if (rps.path_size(s1) == 1u && rps.path_size(s2) == 1u) {
                            const OrientNode p1n = rps.path_data(s1)[0];
                            const OrientNode p2n = rps.path_data(s2)[0];
                            if (p1n == p2n.rc() && p1n.u < n_cur) {
                                const int64_t self_frag = static_cast<int64_t>(g.nodes[p1n.u].seq.size()) -
                                    static_cast<int64_t>(rps.mappings[s1].start_off) -
                                    static_cast<int64_t>(rps.mappings[s2].start_off);
                                if (self_frag >= 0 && static_cast<double>(self_frag) <= max_d_hi) {
                                    continue;
                                }
                            }
                        }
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
                        if (!paths[ii][oi].empty()) {
                            for (const auto& ip : paths[ii][oi]) {
                                if (rps.ins.in_range(d_sum + ip.net_bp - static_cast<double>(ol))) { any_ok = true; break; }
                            }
                        } else if (rps.ins.in_range(d_sum)) {
                            // Retain competing cross-cluster PE counts even when no short simple path exists
                            any_ok = true;
                        }
                        if (any_ok) obs[ii][oi].d_sums.push_back(d_sum);
                    }
                }

                // 7) Score internal paths and port-to-port LLR advantages
                std::vector<std::vector<size_t>> best_p(nI, std::vector<size_t>(nO, SIZE_MAX));
                std::vector<std::vector<uint8_t>> inner_ambig(nI, std::vector<uint8_t>(nO, 1u));
                std::vector<std::vector<double>> ll_adv(nI, std::vector<double>(nO, 0.0));
                std::vector<std::vector<uint32_t>> n_sup(nI, std::vector<uint32_t>(nO, 0u));

                for (size_t ii = 0; ii < nI; ++ii) {
                    for (size_t oi = 0; oi < nO; ++oi) {
                        const auto& plist = paths[ii][oi];
                        const auto& ob = obs[ii][oi];
                        uint32_t tot_exact = 0u;
                        for (uint32_t c : ob.exact_cnt) tot_exact += c;
                        n_sup[ii][oi] = tot_exact + static_cast<uint32_t>(ob.d_sums.size());
                        const double ll_bg = static_cast<double>(tot_exact) * log_err +
                                             static_cast<double>(ob.d_sums.size()) * std::log(kPathErr * bg_density);
                        if (plist.empty()) {
                            // Unreachable pair with PE evidence still counts as rival support
                            double ll_rival = 0.0;
                            for (double ds : ob.d_sums) ll_rival += frag_log_pdf(ds);
                            ll_adv[ii][oi] = std::max(0.0, ll_rival - ll_bg);
                            continue;
                        }
                        if (plist.size() == 1u) {
                            best_p[ii][oi] = 0u;
                            inner_ambig[ii][oi] = 0u;
                            double ll_h = static_cast<double>(ob.exact_cnt[0]) * log_hit;
                            for (double ds : ob.d_sums) ll_h += frag_log_pdf(ds + plist[0].net_bp - static_cast<double>(ol));
                            ll_adv[ii][oi] = ll_h - ll_bg;
                        } else {
                            size_t b_idx = 0u;
                            double b_ll = -1e30, s_ll = -1e30;
                            for (size_t pi_idx = 0; pi_idx < plist.size(); ++pi_idx) {
                                uint32_t ex_hit = ob.exact_cnt[pi_idx];
                                uint32_t ex_oth = tot_exact - ex_hit;
                                double ll_p = static_cast<double>(ex_hit) * log_hit +
                                              static_cast<double>(ex_oth) * log_err;
                                for (double ds : ob.d_sums) ll_p += frag_log_pdf(ds + plist[pi_idx].net_bp - static_cast<double>(ol));
                                if (ll_p > b_ll) {
                                    s_ll = b_ll;
                                    b_ll = ll_p;
                                    b_idx = pi_idx;
                                } else if (ll_p > s_ll) {
                                    s_ll = ll_p;
                                }
                            }
                            best_p[ii][oi] = b_idx;
                            ll_adv[ii][oi] = b_ll - ll_bg;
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
                            bool unique_ok = ((b_ll - s_ll) >= 4.6);
                            if (has_eq_len_rival && (ex_best < 3u || ex_best < 3u * ex_sec_rival)) unique_ok = false;
                            inner_ambig[ii][oi] = unique_ok ? 0u : 1u;
                        }
                    }
                }

                // 8) Collect bidirectionally dominant, insert-consistent long single-copy port pairs
                struct PortMatchCand {
                    size_t ii = 0;
                    size_t oi = 0;
                    uint32_t sup = 0;
                    double adv = 0.0;
                };
                std::vector<PortMatchCand> cands;
                for (size_t ii = 0; ii < nI; ++ii) {
                    if (!is_long_sc_port(I_ports[ii])) continue;
                    // Require I_ports[ii] to enter only C (no external competing exits outside C)
                    bool i_closed_into_c = true;
                    for (const auto& nx : g.outs(I_ports[ii])) {
                        if (!c_idx_map.count(pkey(nx))) { i_closed_into_c = false; break; }
                    }
                    if (!i_closed_into_c) continue;
                    for (size_t oi = 0; oi < nO; ++oi) {
                        if (!is_long_sc_port(O_ports[oi])) continue;
                        if (I_ports[ii].u == O_ports[oi].u) continue;
                        if (best_p[ii][oi] == SIZE_MAX || inner_ambig[ii][oi] != 0u) continue;
                        if (!cov_compat(g.nodes[I_ports[ii].u].cov, g.nodes[O_ports[oi].u].cov)) continue;
                        bool o_closed_from_c = true;
                        for (const auto& pr : g.ins(O_ports[oi])) {
                            if (!c_idx_map.count(pkey(pr))) { o_closed_from_c = false; break; }
                        }
                        if (!o_closed_from_c) continue;

                        const double port_cov = 0.5 * (g.nodes[I_ports[ii].u].cov + g.nodes[O_ports[oi].u].cov);
                        const uint32_t min_sup = std::max<uint32_t>(3u, static_cast<uint32_t>(std::ceil(0.05 * port_cov)));
                        const uint32_t sup_sel = n_sup[ii][oi];
                        if (sup_sel < min_sup || ll_adv[ii][oi] < 6.0) continue;

                        // Bidirectional dominance across ALL external ports (including short/repeat rivals)
                        bool dom_ok = true;
                        for (size_t oj = 0; oj < nO; ++oj) {
                            if (oj == oi) continue;
                            if (sup_sel < 3u * n_sup[ii][oj] || (ll_adv[ii][oi] - ll_adv[ii][oj]) < 4.6) {
                                dom_ok = false;
                                break;
                            }
                        }
                        if (!dom_ok) continue;
                        for (size_t ij = 0; ij < nI; ++ij) {
                            if (ij == ii) continue;
                            if (sup_sel < 3u * n_sup[ij][oi] || (ll_adv[ii][oi] - ll_adv[ij][oi]) < 4.6) {
                                dom_ok = false;
                                break;
                            }
                        }
                        if (!dom_ok) continue;

                        // Cycle-collapse guard: verify empirical PE fragment median matches chosen simple path length
                        const auto& ob = obs[ii][oi];
                        const auto& ip = paths[ii][oi][best_p[ii][oi]];
                        if (!ob.d_sums.empty()) {
                            std::vector<double> frags;
                            frags.reserve(ob.d_sums.size());
                            for (double ds : ob.d_sums) frags.push_back(ds + ip.net_bp - static_cast<double>(ol));
                            std::sort(frags.begin(), frags.end());
                            double med_frag = frags[frags.size() / 2u];
                            if (std::fabs(med_frag - rps.ins.mu) > 1.75 * eff_sigma) continue;
                        }
                        cands.push_back(PortMatchCand{ii, oi, sup_sel, ll_adv[ii][oi]});
                    }
                }
                if (cands.empty()) continue;

                std::sort(cands.begin(), cands.end(), [](const PortMatchCand& a, const PortMatchCand& b) {
                    if (a.sup != b.sup) return a.sup > b.sup;
                    return a.adv > b.adv;
                });

                // 9) Non-destructive local cloning & port decoupling (preserves unresolved cluster branches)
                std::vector<uint8_t> used_i(nI, 0u), used_o(nO, 0u);
                for (const auto& mc : cands) {
                    if (used_i[mc.ii] || used_o[mc.oi]) continue;
                    OrientNode pi_n = I_ports[mc.ii];
                    OrientNode po_n = O_ports[mc.oi];
                    if (touched[pi_n.u] || touched[po_n.u]) continue;
                    const auto& ip = paths[mc.ii][mc.oi][best_p[mc.ii][mc.oi]];
                    std::vector<OrientNode> seq_chain;
                    seq_chain.reserve(ip.c_nodes.size());
                    for (size_t c_node : ip.c_nodes) seq_chain.push_back(C[c_node]);

                    const double port_cov = 0.5 * (g.nodes[pi_n.u].cov + g.nodes[po_n.u].cov);
                    uint32_t bridge_id = append_bridge_unitig(seq_chain, port_cov);

                    auto pi_outs = g.outs(pi_n);
                    for (const auto& nx : pi_outs) {
                        if (c_idx_map.count(pkey(nx))) g.remove_edge(pi_n, nx);
                    }
                    auto po_ins = g.ins(po_n);
                    for (const auto& pr : po_ins) {
                        if (c_idx_map.count(pkey(pr))) g.remove_edge(pr, po_n);
                    }
                    g.add_edge(pi_n, OrientNode{bridge_id, 0});
                    g.add_edge(OrientNode{bridge_id, 0}, po_n);

                    for (size_t c_node : ip.c_nodes) {
                        uint32_t cu = C[c_node].u;
                        repeat_support_pairs[cu] = std::max(repeat_support_pairs[cu], static_cast<int>(mc.sup));
                        if (g.nodes[cu].cov > port_cov + 1.0) {
                            g.nodes[cu].cov -= port_cov;
                        }
                    }
                    used_i[mc.ii] = 1u;
                    used_o[mc.oi] = 1u;
                    touched[pi_n.u] = 1u;
                    touched[po_n.u] = 1u;
                    changed = true;
                }
            }
            if (!changed) break;
            recompute_copy_and_multi();
        }
    };

    resolve_tandem_self_loops(2);
    resolve_local_multi_repeats(2);
    resolve_composite_repeat_subgraphs(2);
    resolve_contracted_cyclic_clusters(2);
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
                Sub3Key pk{
                    pkey(tail_orig(P[j])),
                    pkey(tail_orig(P[j + 1u])),
                    pkey(tail_orig(P[j + 2u]))
                };
                auto it_n = subn_by_prefix.find(pk);
                if (it_n == subn_by_prefix.end()) continue;
                std::vector<int> level_cnt(nc, 0);
                int level_max = 0;
                for (size_t ci = 0; ci < nc; ++ci) {
                    uint64_t ck = pkey(head_orig(cands[ci]));
                    int sum_c = 0;
                    for (const auto& en : it_n->second) {
                        if (en.slen != req_slen) continue;
                        bool ok_m = true;
                        for (uint8_t t = 0u; t + 1u < req_slen; ++t) {
                            if (en.suf[t] != pkey(tail_orig(P[j + 3u + t]))) { ok_m = false; break; }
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

            // Exact read-subpath threading: prefer multi-hop subN without double-counting sub3.
            // Wave 20.3: Never consume unanchored sub3(REPEAT, REPEAT, c) when P[end-2] is itself a repeat node,
            // as read traffic from an unrelated paralogous copy would falsely vote across the nested repeat.
            if (use_subn) {
                sub3_cnt[ci] = subn_cnt[ci];
            } else if (P.size() >= 2u && !is_repeat_node(P[P.size() - 2u].u)) {
                auto it3 = sub3.find(Sub3Key{
                    pkey(tail_orig(P[P.size() - 2u])),
                    pkey(tail_orig(curr)),
                    pkey(head_orig(c))
                });
                if (it3 != sub3.end()) {
                    sub3_cnt[ci] = static_cast<int>(it3->second);
                }
            }

            // Cooperative PE counts + exact expected pair capture area over W(P) x discriminative reach[ci]
            for (const auto& hw : W) {
                // Wave 20.3: Upstream multi-copy repeat nodes in W(P) must never vote as unique anchors
                // (even when !curr_is_rep, curr itself is non-repeat and still votes cleanly).
                if (is_repeat_node(hw.nd.u)) continue;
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
                if (is_repeat_node(hw.nd.u)) continue;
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
                        if (is_repeat_node(hw.nd.u)) continue;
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
                        if (!is_circ && r_nxt.u == UINT32_MAX && acc_bp < 0.6 * rps.ins.mu && i >= 2u &&
                            !is_repeat_node(P[i - 2u].u)) {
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
                        if (r_nxt.u == UINT32_MAX && g.nodes[prev.u].seq.size() <= 200u &&
                            !is_repeat_node(P[i - 2].u)) {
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
            if (i > 0 && i + 1 < pr.nodes.size() &&
                (is_repeat_node(u) ||
                 (u < orig_n_nodes && g.in_deg(OrientNode{u, 0}) <= 1 && g.out_deg(OrientNode{u, 0}) <= 1))) {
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

} // namespace ngcs_v2
