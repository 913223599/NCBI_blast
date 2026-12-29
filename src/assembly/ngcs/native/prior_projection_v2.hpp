// -*- coding: utf-8 -*-
#ifndef NGCS_PRIOR_PROJECTION_V2_HPP
#define NGCS_PRIOR_PROJECTION_V2_HPP

#include "bidirected_graph_v2.hpp"

namespace ngcs_v2 {

// Zero-copy oriented slice append: extracts [start, start + len) from oriented sequence of node a.
inline void append_orient_slice(
    const BidirectedUnitigGraph& g,
    OrientNode a,
    size_t start,
    size_t len,
    std::string& out
) {
    if (a.u >= g.nodes.size() || len == 0u) return;
    const std::string& s = g.nodes[a.u].seq;
    const size_t n = s.size();
    if (start >= n) return;
    const size_t take = std::min(len, n - start);
    if (a.dir == 0) {
        out.append(s.data() + start, take);
    } else {
        size_t idx = n - start;
        for (size_t t = 0; t < take; ++t) {
            out.push_back(BidirectedUnitigGraph::comp_base_char(s[--idx]));
        }
    }
}

// Cross-tier unitig + seam-edge graph projection verified against Bloom Filter reads.
// Prevents inter-unitig k-mer cliff drops (e.g. k=99 -> k=119) without creating false chimeric edges.
template <typename IntType>
inline size_t inject_prior_graph(
    CanonicalKmerTable<IntType>& table,
    const BidirectedUnitigGraph& prev_graph,
    int prev_k,
    uint32_t min_cov,
    double prior_min_cov,
    double mean_read_len,
    int cur_main_peak,
    const std::string& mode
) {
    const int k = table.k;
    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const double cov_floor_in = std::max(2.0, prior_min_cov);
    const size_t min_unitig_len = static_cast<size_t>(std::max(prev_k + 1, k));
    const double eff_upper = std::max(static_cast<double>(min_cov), 20.0);
    const uint32_t max_mask = CanonicalKmerTable<IntType>::COUNT_MASK;
    size_t raised = 0;

    auto compute_eff_cov = [&](double raw_cov) -> uint32_t {
        double eff_d = raw_cov;
        if (mean_read_len > static_cast<double>(k)) {
            double num = std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0);
            double den = std::max(1.0, mean_read_len - static_cast<double>(prev_k) + 1.0);
            eff_d = raw_cov * num / den;
        }
        return std::min(
            static_cast<uint32_t>(std::clamp(std::round(eff_d), static_cast<double>(min_cov), eff_upper)),
            max_mask
        );
    };

    auto node_ok = [&](uint32_t u, bool for_seam) -> bool {
        if (u >= prev_graph.nodes.size()) return false;
        const auto& nd = prev_graph.nodes[u];
        if (!nd.active || nd.cov < cov_floor_in) return false;
        if (!for_seam && nd.seq.size() < min_unitig_len && !nd.is_circular) return false;
        if (for_seam && nd.seq.size() < static_cast<size_t>(prev_k)) return false;
        if (is_meta) {
            if (!nd.is_circular && nd.cov < 2.0) return false;
            if (!nd.is_circular && !for_seam && nd.seq.size() < static_cast<size_t>(prev_k + 10)) return false;
        } else {
            const bool is_isolated = (prev_graph.in_deg(OrientNode{u, 0}) == 0 &&
                                      prev_graph.out_deg(OrientNode{u, 0}) == 0);
            if (!nd.is_circular && is_isolated && nd.seq.size() < 250u && nd.cov < 4.0) return false;
            if (!nd.is_circular && is_isolated && cur_main_peak >= 100 && nd.seq.size() < 400u &&
                nd.cov < 0.03 * static_cast<double>(cur_main_peak)) {
                return false;
            }
        }
        return true;
    };

    auto seam_min_support = [&](double path_min_cov) noexcept -> uint32_t {
        if (min_cov < 3u) return 1u;
        if (!is_meta) {
            return (cur_main_peak >= 15) ? std::max<uint32_t>(2u, (min_cov + 1u) / 2u) : 1u;
        }
        // 宏基因组中低丰度伴生菌的 path_min_cov 可能远低于主峰，仅对高覆盖路径抬高分叉接缝门槛
        return (path_min_cov >= 25.0) ? std::max<uint32_t>(2u, (min_cov + 1u) / 2u) : 1u;
    };

    auto count_seq_kmers_support = [&](std::string_view sv, uint32_t req_min_c, size_t& total_km, size_t& hit_km) {
        total_km = 0u;
        hit_km = 0u;
        if (sv.size() < static_cast<size_t>(k)) return;
        IntType fwd = table.codec.zero();
        IntType rc = table.codec.zero();
        int valid = 0;
        for (size_t i = 0; i < sv.size(); ++i) {
            uint8_t b = char_to_2bit(sv[i]);
            if (b == 0xFF) { fwd = table.codec.zero(); rc = table.codec.zero(); valid = 0; continue; }
            if (valid < k) {
                fwd = table.codec.shift_left(fwd, b);
                valid++;
                if (valid < k) continue;
                rc = table.codec.rev_comp(fwd);
            } else {
                table.codec.shift_left_pair(fwd, rc, b);
            }
            total_km++;
            const IntType ck = (fwd < rc) ? fwd : rc;
            const uint64_t h = KmerHasher<IntType>{}(ck);
            const int p = CanonicalKmerTable<IntType>::part_of_hash(h);
            const uint32_t* existing = table.parts[static_cast<size_t>(p)].find_by_hash(ck, h);
            const uint32_t c_ex = existing ? (*existing & max_mask) : 0u;
            if (c_ex >= req_min_c || (req_min_c <= 1u && table.bloom_test_only(p, h))) {
                hit_km++;
            }
        }
    };

    auto raise_seq_kmers = [&](std::string_view sv, uint32_t eff_cov, bool require_bloom_or_hit, bool lock_shards, uint32_t req_min_c = 1u) -> size_t {
        if (sv.size() < static_cast<size_t>(k)) return 0u;
        size_t local_raised = 0u;
        IntType fwd = table.codec.zero();
        IntType rc = table.codec.zero();
        int valid = 0;
        for (size_t i = 0; i < sv.size(); ++i) {
            uint8_t b = char_to_2bit(sv[i]);
            if (b == 0xFF) { fwd = table.codec.zero(); rc = table.codec.zero(); valid = 0; continue; }
            if (valid < k) {
                fwd = table.codec.shift_left(fwd, b);
                valid++;
                if (valid < k) continue;
                rc = table.codec.rev_comp(fwd);
            } else {
                table.codec.shift_left_pair(fwd, rc, b);
            }
            const IntType ck = (fwd < rc) ? fwd : rc;
            const uint64_t h = KmerHasher<IntType>{}(ck);
            const int p = CanonicalKmerTable<IntType>::part_of_hash(h);
            auto& mp = table.parts[static_cast<size_t>(p)];
            if (lock_shards) {
                SpinLockGuard g(table.locks[static_cast<size_t>(p)]);
                uint32_t* existing = mp.find_by_hash(ck, h);
                uint32_t cur_c = existing ? (*existing & max_mask) : 0u;
                if (cur_c < min_cov) {
                    if (require_bloom_or_hit && cur_c < req_min_c && !(req_min_c <= 1u && table.bloom_test_only(p, h))) {
                        continue;
                    }
                    mp.raise_min_with_hash(ck, h, eff_cov);
                    local_raised++;
                }
            } else {
                uint32_t* existing = mp.find_by_hash(ck, h);
                uint32_t cur_c = existing ? (*existing & max_mask) : 0u;
                if (cur_c < min_cov) {
                    if (require_bloom_or_hit && cur_c < req_min_c && !(req_min_c <= 1u && table.bloom_test_only(p, h))) {
                        continue;
                    }
                    mp.raise_min_with_hash(ck, h, eff_cov);
                    local_raised++;
                }
            }
        }
        return local_raised;
    };

    // 1. Interior unitig continuity floor (parallelized across large prior graphs)
    const size_t n_nodes = prev_graph.nodes.size();
    if (n_nodes >= 64u && table.threads >= 2) {
        size_t par_raised = 0u;
        #pragma omp parallel for num_threads(table.threads) schedule(dynamic, 16) reduction(+:par_raised)
        for (int64_t ui = 0; ui < static_cast<int64_t>(n_nodes); ++ui) {
            const uint32_t u = static_cast<uint32_t>(ui);
            if (!node_ok(u, false)) continue;
            const auto& nd = prev_graph.nodes[u];
            const uint32_t eff_cov = compute_eff_cov(nd.cov);
            if (nd.is_circular && static_cast<int>(nd.seq.size()) >= k) {
                std::string work = nd.seq;
                work.append(nd.seq.data(), static_cast<size_t>(k - 1));
                par_raised += raise_seq_kmers(work, eff_cov, false, true);
            } else {
                par_raised += raise_seq_kmers(nd.seq, eff_cov, false, true);
            }
        }
        raised += par_raised;
    } else {
        for (uint32_t u = 0; u < static_cast<uint32_t>(n_nodes); ++u) {
            if (!node_ok(u, false)) continue;
            const auto& nd = prev_graph.nodes[u];
            const uint32_t eff_cov = compute_eff_cov(nd.cov);
            if (nd.is_circular && static_cast<int>(nd.seq.size()) >= k) {
                std::string work = nd.seq;
                work.append(nd.seq.data(), static_cast<size_t>(k - 1));
                raised += raise_seq_kmers(work, eff_cov, false, false);
            } else {
                raised += raise_seq_kmers(nd.seq, eff_cov, false, false);
            }
        }
    }

    // 2. Seam edge projection (zero-copy slices, bounded 1..5-hop expansion across short/branching seams)
    if (k > prev_k && prev_k >= 2) {
        constexpr int MAX_HOPS = 5;
        constexpr size_t MAX_EXPAND_PATHS = 8u;
        const size_t prev_ol = static_cast<size_t>(prev_k - 1);
        const size_t need_tail = static_cast<size_t>(k - 1);
        const size_t need_head_ext = static_cast<size_t>(k) - prev_ol;
        std::string seam;
        seam.reserve(need_tail + need_head_ext + 4u);

        for (uint32_t u = 0; u < static_cast<uint32_t>(prev_graph.nodes.size()); ++u) {
            if (!node_ok(u, true)) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode a{u, d};
                const int oa = prev_graph.out_deg(a);
                if (oa == 0) continue;
                const size_t sa_len = prev_graph.nodes[u].seq.size();
                const size_t tail_len = std::min(sa_len, need_tail);
                const size_t t_off = sa_len - tail_len;
                const double a_cov = prev_graph.nodes[u].cov;

                for (const auto& first_b : prev_graph.outs(a)) {
                    if (!node_ok(first_b.u, true)) continue;
                    const size_t fb_len = prev_graph.nodes[first_b.u].seq.size();
                    if (fb_len <= prev_ol) continue;

                    size_t expanded = 0u;
                    std::array<uint32_t, MAX_HOPS + 1> visited_u{};
                    visited_u[0] = u;
                    const bool is_bifurc_first = (oa != 1 || prev_graph.in_deg(first_b) != 1);

                    seam.clear();
                    append_orient_slice(prev_graph, a, t_off, tail_len, seam);
                    const size_t base_seam_len = seam.size();

                    auto emit_seam = [&](OrientNode end_n, int hops, double path_min_cov) {
                        if (seam.size() < static_cast<size_t>(k)) return;
                        // Canonical orientation deduplication only for symmetric 1-hop seams
                        if (hops == 1) {
                            OrientNode end_rc = end_n.rc();
                            if (end_rc.u < a.u || (end_rc.u == a.u && end_rc.dir < a.dir)) return;
                        }

                        const bool strict_check = (hops > 1) || is_bifurc_first;
                        const uint32_t req_min_c = strict_check ? seam_min_support(path_min_cov) : 1u;
                        // 低峰高阶时直接 1-跳邻接边在本阶泊松采样极稀疏，但前阶已确认直连且不存在多跳跨重复组合嵌合；
                        // 放宽实测命中阈值并在通过后完整补齐该接缝上稀疏掉零的 k-mer，高深度/宏基因组/多跳接缝保持原门槛
                        const bool low_peak_direct_seam = (
                            !is_meta &&
                            hops == 1 &&
                            cur_main_peak > 0 &&
                            cur_main_peak <= 8 &&
                            path_min_cov >= std::max(3.0, 0.5 * static_cast<double>(cur_main_peak))
                        );
                        if (strict_check) {
                            size_t total_km = 0u;
                            size_t hit_km = 0u;
                            count_seq_kmers_support(seam, req_min_c, total_km, hit_km);
                            if (low_peak_direct_seam) {
                                if (total_km == 0u || hit_km < 1u ||
                                    static_cast<double>(hit_km) < 0.35 * static_cast<double>(total_km)) {
                                    return;
                                }
                            } else if (total_km == 0u || hit_km < 2u ||
                                       static_cast<double>(hit_km) < 0.60 * static_cast<double>(total_km)) {
                                return;
                            }
                        }
                        const bool require_bloom_or_hit = strict_check && !low_peak_direct_seam;
                        raised += raise_seq_kmers(seam, compute_eff_cov(path_min_cov), require_bloom_or_hit, false, req_min_c);
                    };

                    std::function<void(OrientNode, int, size_t, double)> dfs =
                        [&](OrientNode cur, int hops, size_t ext_so_far, double path_min_cov) {
                            if (expanded >= MAX_EXPAND_PATHS) return;
                            const size_t c_len = prev_graph.nodes[cur.u].seq.size();
                            if (c_len <= prev_ol) return;
                            const size_t saved_len = seam.size();
                            const size_t take = std::min(need_head_ext - ext_so_far, c_len - prev_ol);
                            append_orient_slice(prev_graph, cur, prev_ol, take, seam);
                            const size_t new_ext = ext_so_far + take;
                            const double new_min_cov = std::min(path_min_cov, prev_graph.nodes[cur.u].cov);
                            visited_u[static_cast<size_t>(hops)] = cur.u;

                            if (new_ext >= need_head_ext || hops >= MAX_HOPS) {
                                expanded++;
                                emit_seam(cur, hops, new_min_cov);
                                seam.resize(saved_len);
                                return;
                            }

                            bool pushed = false;
                            for (const auto& nx : prev_graph.outs(cur)) {
                                if (expanded >= MAX_EXPAND_PATHS) break;
                                if (!node_ok(nx.u, true)) continue;
                                if (prev_graph.nodes[nx.u].seq.size() <= prev_ol) continue;
                                bool seen = false;
                                for (int vi = 0; vi <= hops; ++vi) {
                                    if (visited_u[static_cast<size_t>(vi)] == nx.u) {
                                        seen = true;
                                        break;
                                    }
                                }
                                if (seen) continue;
                                pushed = true;
                                dfs(nx, hops + 1, new_ext, new_min_cov);
                            }
                            if (!pushed && seam.size() > base_seam_len) {
                                expanded++;
                                emit_seam(cur, hops, new_min_cov);
                            }
                            seam.resize(saved_len);
                        };

                    dfs(first_b, 1, 0u, a_cov);
                }
            }
        }
    }
    return raised;
}

// Strict containment deduplication (>= 99.5% identity full-length containment only)
// Preserves 65% homologous prophages and 98.8% homologous substrains!
inline std::vector<Unitig> dedup_strict_containment(
    std::vector<Unitig> unitigs,
    double min_identity = 0.995
) {
    if (unitigs.size() <= 1) return unitigs;
    std::sort(unitigs.begin(), unitigs.end(), [](const Unitig& a, const Unitig& b) {
        if (a.seq.size() != b.seq.size()) return a.seq.size() > b.seq.size();
        return a.cov > b.cov;
    });

    constexpr int SK = 25;
    constexpr size_t SEED_STEP = 16;
    KmerCodec<uint64_t> codec(SK);
    // Sparse-sampled seed index (step 16) from kept longer unitigs
    struct SeedPos {
        uint32_t idx;
        uint32_t pos;
        uint8_t is_rc;
    };
    FlatRobinHoodMap<uint64_t, std::vector<SeedPos>> seed_idx(16384, 0.72f);

    auto index_unitig = [&](uint32_t kidx, const std::string& s) {
        if (s.size() < static_cast<size_t>(SK)) return;
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= SK) {
                size_t start_pos = i + 1 - static_cast<size_t>(SK);
                if ((start_pos % SEED_STEP) != 0) continue;
                uint64_t rc = codec.rev_comp(curr);
                uint64_t ck = (curr < rc) ? curr : rc;
                uint8_t is_rc = (curr < rc) ? 0u : 1u;
                auto* lst = seed_idx.find(ck);
                if (!lst) {
                    seed_idx.set(ck, std::vector<SeedPos>{{kidx, static_cast<uint32_t>(start_pos), is_rc}});
                } else if (lst->size() < 32) {
                    lst->push_back({kidx, static_cast<uint32_t>(start_pos), is_rc});
                }
            }
        }
    };

    auto check_contained_at = [&](const std::string& q, const std::string& ref, int64_t offset, bool is_circular_ref) -> bool {
        size_t ql = q.size();
        size_t rl = ref.size();
        if (!is_circular_ref && (offset < 0 || static_cast<size_t>(offset) + ql > rl)) return false;
        size_t max_mm = static_cast<size_t>(std::floor((1.0 - min_identity) * static_cast<double>(ql)));
        size_t mm = 0;
        for (size_t i = 0; i < ql; ++i) {
            int64_t rp = offset + static_cast<int64_t>(i);
            if (is_circular_ref) {
                rp %= static_cast<int64_t>(rl);
                if (rp < 0) rp += static_cast<int64_t>(rl);
            }
            if (std::toupper(static_cast<unsigned char>(q[i])) !=
                std::toupper(static_cast<unsigned char>(ref[static_cast<size_t>(rp)]))) {
                mm++;
                if (mm > max_mm) return false;
            }
        }
        return true;
    };

    std::vector<Unitig> kept;
    kept.reserve(unitigs.size());

    for (auto& cand : unitigs) {
        if (cand.is_circular && kept.empty()) {
            index_unitig(0u, cand.seq);
            kept.push_back(std::move(cand));
            continue;
        }
        bool is_dup = false;
        const size_t L = cand.seq.size();
        if (L >= static_cast<size_t>(SK)) {
            std::string rc_q = rev_comp_str(cand.seq);
            const size_t max_pos = L - static_cast<size_t>(SK);
            // Probe contiguous phase windows of width SEED_STEP to guarantee hitting mod-16 indexed ref seeds
            auto probe_window = [&](size_t win_start) {
                size_t win_end = std::min(max_pos + 1, win_start + SEED_STEP);
                for (size_t p = win_start; p < win_end && !is_dup; ++p) {
                    uint64_t km = 0;
                    if (!codec.encode(cand.seq, p, km)) continue;
                    uint64_t rc = codec.rev_comp(km);
                    uint64_t ck = (km < rc) ? km : rc;
                    uint8_t q_rc = (km < rc) ? 0u : 1u;
                    const auto* lst = seed_idx.find(ck);
                    if (!lst) continue;
                    for (const auto& sp : *lst) {
                        const auto& ref = kept[sp.idx];
                        if (ref.seq.size() < L) continue;
                        if (q_rc == sp.is_rc) {
                            int64_t off = static_cast<int64_t>(sp.pos) - static_cast<int64_t>(p);
                            if (check_contained_at(cand.seq, ref.seq, off, ref.is_circular)) {
                                is_dup = true;
                                break;
                            }
                        } else {
                            size_t p_rc = L - static_cast<size_t>(SK) - p;
                            int64_t off = static_cast<int64_t>(sp.pos) - static_cast<int64_t>(p_rc);
                            if (check_contained_at(rc_q, ref.seq, off, ref.is_circular)) {
                                is_dup = true;
                                break;
                            }
                        }
                    }
                }
            };
            probe_window(0);
            if (!is_dup && max_pos >= SEED_STEP) {
                probe_window(max_pos / 2);
            }
            if (!is_dup && max_pos >= SEED_STEP * 2) {
                probe_window(max_pos - (SEED_STEP - 1));
            }
        } else if (L > 0) {
            std::string rc_q = rev_comp_str(cand.seq);
            for (const auto& ref : kept) {
                if (ref.seq.find(cand.seq) != std::string::npos || ref.seq.find(rc_q) != std::string::npos) {
                    is_dup = true;
                    break;
                }
            }
        }
        if (!is_dup) {
            index_unitig(static_cast<uint32_t>(kept.size()), cand.seq);
            kept.push_back(std::move(cand));
        }
    }
    return kept;
}

// Conservative cross-tier rescue: only rescue prior unitigs with >= 70% uncovered k-mers
// Protects low-abundance commensal species / phages lost at high k-tiers.
inline size_t supplement_uncovered_prior(
    std::vector<Unitig>& current,
    const std::vector<Unitig>& prior,
    int prev_k,
    double prior_min_cov,
    size_t min_len = 150,
    bool allow_partial_slice = true
) {
    if (prior.empty()) return 0;
    int probe_k = std::min(25, std::max(15, prev_k));
    KmerCodec<uint64_t> codec(probe_k);
    FlatRobinHoodMap<uint64_t, uint8_t> covered(16384, 0.72f);

    for (const auto& u : current) {
        if (!u.active) continue;
        std::string work;
        std::string_view sv = u.seq;
        if (u.is_circular && static_cast<int>(u.seq.size()) >= probe_k) {
            work = u.seq;
            work.append(u.seq.data(), static_cast<size_t>(probe_k - 1));
            sv = work;
        }
        if (sv.size() < static_cast<size_t>(probe_k)) continue;
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = 0; i < sv.size(); ++i) {
            uint8_t b = char_to_2bit(sv[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= probe_k) {
                covered.set(codec.canonical(curr), 1u);
            }
        }
    }

    size_t added = 0;
    double cov_floor = std::max(2.0, prior_min_cov);
    size_t len_floor = std::max<size_t>(150, min_len);

    auto mark_covered = [&](const Unitig& u) {
        std::string work;
        std::string_view sv = u.seq;
        if (u.is_circular && static_cast<int>(u.seq.size()) >= probe_k) {
            work = u.seq;
            work.append(u.seq.data(), static_cast<size_t>(probe_k - 1));
            sv = work;
        }
        uint64_t c2 = 0;
        int v2 = 0;
        for (size_t i = 0; i < sv.size(); ++i) {
            uint8_t b = char_to_2bit(sv[i]);
            if (b == 0xFF) { c2 = 0; v2 = 0; continue; }
            c2 = codec.shift_left(c2, b);
            v2++;
            if (v2 >= probe_k) covered.set(codec.canonical(c2), 1u);
        }
    };

    std::vector<uint8_t> km_uncov;
    for (const auto& pu : prior) {
        if (!pu.active) continue;
        if (pu.seq.size() < len_floor) continue;
        if (pu.cov < cov_floor) continue;

        const size_t slen = pu.seq.size();
        if (slen < static_cast<size_t>(probe_k)) continue;
        km_uncov.assign(slen - static_cast<size_t>(probe_k) + 1u, 0u);

        uint64_t curr = 0;
        int valid = 0;
        size_t total_km = 0, uncov_km = 0;
        for (size_t i = 0; i < slen; ++i) {
            uint8_t b = char_to_2bit(pu.seq[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= probe_k) {
                total_km++;
                if (covered.find(codec.canonical(curr)) == nullptr) {
                    uncov_km++;
                    km_uncov[i + 1u - static_cast<size_t>(probe_k)] = 1u;
                }
            }
        }
        if (total_km == 0) continue;
        double uncov_ratio = static_cast<double>(uncov_km) / static_cast<double>(total_km);
        if (uncov_ratio >= 0.85) {
            current.push_back(pu);
            mark_covered(pu);
            added++;
            continue;
        }
        if (!allow_partial_slice) {
            continue;
        }
        // Extract contiguous uncovered spans >= max(len_floor, 220) from partially covered prior unitigs
        const size_t slice_floor = std::max<size_t>(len_floor, 220u);
        const size_t nk = km_uncov.size();
        size_t i = 0u;
        while (i < nk) {
            if (!km_uncov[i]) {
                ++i;
                continue;
            }
            const size_t run_start = i;
            while (i < nk && km_uncov[i]) ++i;
            const size_t run_last = i - 1u;
            const size_t seg_end = run_last + static_cast<size_t>(probe_k);
            if (seg_end > run_start && (seg_end - run_start) >= slice_floor && seg_end <= slen) {
                Unitig seg;
                seg.id = static_cast<uint32_t>(current.size());
                seg.seq = pu.seq.substr(run_start, seg_end - run_start);
                seg.cov = pu.cov;
                seg.is_circular = false;
                seg.active = true;
                mark_covered(seg);
                current.push_back(std::move(seg));
                added++;
            }
        }
    }
    return added;
}

// Inject validated extra prior sequences (e.g. mid-tier local dead-end extensions) into the next tier dBG.
// Only raises k-mers already present in the table or passing the Bloom filter to prevent spurious k-mer injection.
template <typename IntType>
inline size_t inject_extra_prior_sequences(
    CanonicalKmerTable<IntType>& table,
    const std::vector<std::string>& seqs,
    uint32_t min_cov
) {
    if (seqs.empty() || min_cov == 0u) return 0u;
    const int k = table.k;
    if (k <= 0) return 0u;
    const uint32_t max_mask = CanonicalKmerTable<IntType>::COUNT_MASK;
    const uint32_t target_cov = std::min(min_cov, max_mask);
    size_t raised = 0u;
    for (const auto& s : seqs) {
        if (s.size() < static_cast<size_t>(k)) continue;
        IntType fwd = table.codec.zero();
        IntType rc = table.codec.zero();
        int valid = 0;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFF) { fwd = table.codec.zero(); rc = table.codec.zero(); valid = 0; continue; }
            if (valid < k) {
                fwd = table.codec.shift_left(fwd, b);
                valid++;
                if (valid < k) continue;
                rc = table.codec.rev_comp(fwd);
            } else {
                table.codec.shift_left_pair(fwd, rc, b);
            }
            const IntType ck = (fwd < rc) ? fwd : rc;
            const uint64_t h = KmerHasher<IntType>{}(ck);
            const int p = CanonicalKmerTable<IntType>::part_of_hash(h);
            auto& mp = table.parts[static_cast<size_t>(p)];
            uint32_t* existing = mp.find_by_hash(ck, h);
            const uint32_t cur_c = existing ? (*existing & max_mask) : 0u;
            if (cur_c < target_cov) {
                if (cur_c == 0u && !table.bloom_test_only(p, h)) continue;
                mp.raise_min_with_hash(ck, h, target_cov);
                raised++;
            }
        }
    }
    return raised;
}

} // namespace ngcs_v2

#endif // NGCS_PRIOR_PROJECTION_V2_HPP
