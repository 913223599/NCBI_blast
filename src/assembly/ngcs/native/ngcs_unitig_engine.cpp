// -*- coding: utf-8 -*-
// NGCS v2 Compacted Bidirected Unitig & In-Graph FR Repeat Resolution Engine
// CLI:
//   ngcs_cxx_engine_v2 <r1.fq[.gz]> <r2.fq[.gz]> <output.fasta>
//                      [threads] [max_pairs] [k_tiers] [mode]
//                      [out_manifest_json] [out_repeat_json] [out_gfa]

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "compact_dbg_v2.hpp"
#include "read_ec_merger.hpp"
#include "graph_guided_ec.hpp"
#include "read_path_index.hpp"
#include "path_expander_phasing.hpp"
#include "contig_polisher.hpp"
#include "polypolish_engine.hpp"

using namespace ngcs_v2;

namespace {

int resolve_threads(int user_threads) {
    int hw = static_cast<int>(std::thread::hardware_concurrency());
    if (hw <= 0) hw = omp_get_num_procs();
    if (hw <= 0) hw = 4;
    if (user_threads > 0) return std::clamp(user_threads, 1, std::min(16, hw));
    int def = std::max(1, static_cast<int>(std::round(hw * 0.75)));
    return std::min(16, def);
}

std::vector<int> parse_k_tiers(const std::string& spec) {
    std::vector<int> ks;
    std::stringstream ss(spec);
    std::string tok;
    while (std::getline(ss, tok, ',')) {
        if (tok.empty()) continue;
        try {
            int v = std::stoi(tok);
            if (v >= 15 && v <= 255) {
                if (v % 2 == 0) v -= 1; // prefer odd k to avoid self-RC k-mers
                if (std::find(ks.begin(), ks.end(), v) == ks.end()) {
                    ks.push_back(v);
                }
            }
        } catch (const std::exception&) {
            // ignore malformed token
        }
    }
    if (ks.empty()) {
        ks = {21, 31, 55, 77, 99, 119};
    }
    std::sort(ks.begin(), ks.end());
    return ks;
}

std::vector<int> filter_k_tiers_by_read_len(const std::vector<int>& raw_ks, int p90_len, int max_merged_len = 0) {
    if (p90_len <= 0) return raw_ks;
    int eff_len = std::max(p90_len, max_merged_len);
    int max_allowed = eff_len - 15;
    if (max_allowed < 15) max_allowed = 15;
    if (max_allowed > 255) max_allowed = 255;

    std::vector<int> filtered;
    for (int k : raw_ks) {
        if (k <= max_allowed) filtered.push_back(k);
    }
    if (filtered.empty()) {
        int fallback = max_allowed;
        if (fallback % 2 == 0) fallback -= 1;
        fallback = std::clamp(fallback, 15, 255);
        filtered.push_back(fallback);
    }
    return filtered;
}

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (char c : s) {
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '"': out += "\\\""; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default: out.push_back(c); break;
        }
    }
    return out;
}

struct TierStats {
    int k = 0;
    size_t unique_canon_kmers = 0;
    size_t distinct_kmers = 0;
    SnrEstimate snr;
    size_t prior_raised_kmers = 0;
    size_t mercy_rescued_kmers = 0;
    size_t raw_unitigs = 0;
    size_t simplified_unitigs = 0;
    size_t circular_unitigs = 0;
    bool used_low_cov_1x = false;
    double elapsed_sec = 0.0;
};

inline double kmer_cov_to_phys_depth(double kmer_cov, double mean_read_len, int final_k) noexcept {
    if (mean_read_len <= 0.0 || mean_read_len <= static_cast<double>(final_k)) return kmer_cov;
    double denom = std::max(1.0, mean_read_len - static_cast<double>(final_k) + 1.0);
    return kmer_cov * mean_read_len / denom;
}

inline double compute_phys_depth_scale(
    int target_k,
    double mean_read_len,
    const ReadPairPool* pool,
    const MergeReport* merged_pool,
    bool include_merged,
    int p75_merged_len
) noexcept {
    double fallback_scale = (mean_read_len > static_cast<double>(target_k) && mean_read_len > 0.0)
        ? (mean_read_len / std::max(1.0, mean_read_len - static_cast<double>(target_k) + 1.0))
        : 1.0;
    if (pool == nullptr || !pool->loaded || target_k <= 0) {
        return fallback_scale;
    }
    uint64_t valid_kmers = 0u;
    uint64_t active_bases = 0u;
    const bool zero_dup_merged = (
        include_merged &&
        merged_pool != nullptr &&
        merged_pool->size() > 0u &&
        pool->has_r2 &&
        merged_pool->pair_to_merged.size() == pool->pair_count()
    );
    const size_t n_slots = pool->slot_count();
    for (size_t i = 0; i < n_slots; ++i) {
        if (zero_dup_merged) {
            const size_t pi = i >> 1;
            const uint32_t midx = merged_pool->pair_to_merged[pi];
            if (midx != UINT32_MAX && !merged_pool->is_periodic_or_indel(midx)) continue;
        }
        uint64_t rlen = pool->base_offsets[i + 1u] - pool->base_offsets[i];
        active_bases += rlen;
        if (rlen >= static_cast<uint64_t>(target_k)) {
            valid_kmers += rlen - static_cast<uint64_t>(target_k) + 1u;
        }
    }
    if (include_merged && merged_pool != nullptr && merged_pool->size() > 0u) {
        const size_t n_m = merged_pool->size();
        for (size_t i = 0; i < n_m; ++i) {
            if (zero_dup_merged && merged_pool->is_periodic_or_indel(i)) continue;
            uint64_t mlen = merged_pool->base_offsets[i + 1u] - merged_pool->base_offsets[i];
            active_bases += mlen;
            if (mlen >= static_cast<uint64_t>(target_k)) {
                valid_kmers += mlen - static_cast<uint64_t>(target_k) + 1u;
            }
        }
    }
    if (valid_kmers == 0u || active_bases == 0u) {
        return fallback_scale;
    }
    double max_scale = std::max(1.0, std::max(mean_read_len, static_cast<double>(p75_merged_len)) / 5.0);
    double measured = static_cast<double>(active_bases) / static_cast<double>(valid_kmers);
    return std::clamp(measured, 1.0, max_scale);
}

inline double phys_depth_to_kmer_cov(double phys_depth, double mean_read_len, int target_k) noexcept {
    if (mean_read_len <= 0.0) return phys_depth;
    double num = std::max(1.0, mean_read_len - static_cast<double>(target_k) + 1.0);
    return phys_depth * num / mean_read_len;
}

// Compute length-weighted 5th percentile coverage among active non-isolated unitigs.
inline double compute_graph_p05_cov(const BidirectedUnitigGraph& g) {
    std::vector<std::pair<double, uint64_t>> items;
    uint64_t tot_bp = 0u;
    for (const auto& nd : g.nodes) {
        if (!nd.active || nd.cov <= 0.0) continue;
        OrientNode f{nd.id, 0};
        if (nd.seq.size() < 500u && g.in_deg(f) == 0 && g.out_deg(f) == 0) continue;
        uint64_t w = static_cast<uint64_t>(nd.seq.size());
        items.emplace_back(nd.cov, w);
        tot_bp += w;
    }
    if (tot_bp == 0u || items.empty()) return 0.0;
    std::sort(items.begin(), items.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
    uint64_t target = std::max<uint64_t>(1u, tot_bp / 20u);
    uint64_t acc = 0u;
    for (const auto& p : items) {
        acc += p.second;
        if (acc >= target) return p.first;
    }
    return items.back().first;
}

// Lander-Waterman adaptive intermediate-tier skip check using measured p05 coverage.
inline bool should_skip_intermediate_k(
    int cur_k,
    int next_k,
    double p05_kmer_cov,
    double mean_read_len,
    uint64_t est_genome_bp,
    int c_min
) noexcept {
    if (cur_k <= 0 || next_k <= cur_k || next_k - cur_k > 34) return false;
    if (p05_kmer_cov <= 0.0 || est_genome_bp == 0u) return false;
    double lam_next = predict_next_tier_depth(cur_k, next_k, p05_kmer_cov, mean_read_len);
    int eff_cmin = std::max(2, c_min);
    if (lam_next < 2.5 * static_cast<double>(eff_cmin)) return false;
    double e_gaps = static_cast<double>(est_genome_bp) * poisson_lower_tail(lam_next, eff_cmin);
    return e_gaps < 0.5;
}

// evaluate_next_k_support & should_use_merged_in_tier live in bidirected_graph_v2.hpp for unit testability.

template <typename IntType>
BidirectedUnitigGraph run_single_tier(
    int k,
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const std::string& mode,
    const BidirectedUnitigGraph* prev_graph,
    int prev_k,
    double prior_min_cov,
    double mean_read_len,
    double expected_peak,
    bool is_final_tier,
    const ReadPairPool* pool,
    const MergeReport* merged_pool,
    size_t est_unique_hint,
    size_t prev_distinct_kmers,
    TierStats& stats,
    const std::vector<std::string>* extra_priors = nullptr,
    int p75_merged_len = 0,
    size_t ec_peak_k25 = 0u
) {
    auto t0 = std::chrono::steady_clock::now();
    stats.k = k;

    const bool use_merged_in_tier = should_use_merged_in_tier(k, mean_read_len, merged_pool);
    (void)is_final_tier;

    const bool low_cov_1x_k21 = should_use_low_cov_1x_k21(
        mode,
        k,
        prev_graph != nullptr,
        (pool && pool->loaded) ? pool->total_bases : 0ULL,
        ec_peak_k25,
        mean_read_len
    );
    stats.used_low_cov_1x = low_cov_1x_k21;

    std::vector<Unitig> raw_unitigs;
    {
        size_t bloom_bytes = 0u;
        size_t table_unique_hint = est_unique_hint;
        if (low_cov_1x_k21) {
            bloom_bytes = 0u;
            table_unique_hint = std::max(est_unique_hint, prev_distinct_kmers);
        } else {
            bloom_bytes = 256ULL * 1024 * 1024;
            const int bloom_prev_k = (prev_k > 0) ? prev_k : ((prev_distinct_kmers > 0u) ? 25 : 0);
            if (prev_distinct_kmers == 0u || bloom_prev_k <= 0) {
                if (pool && pool->loaded) {
                    bloom_bytes = std::clamp<size_t>(
                        pool->total_bases / 2u,
                        16ULL * 1024 * 1024,
                        512ULL * 1024 * 1024
                    );
                }
            } else {
                const double k_ratio = static_cast<double>(k) / static_cast<double>(bloom_prev_k);
                const double win_num = std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0);
                const double win_den = std::max(1.0, mean_read_len - static_cast<double>(bloom_prev_k) + 1.0);
                const double gamma = std::max(1.0, k_ratio * win_num / win_den);
                double n_est = std::ceil(static_cast<double>(prev_distinct_kmers) * gamma);
                if (use_merged_in_tier && merged_pool != nullptr && merged_pool->size() > 0u) {
                    uint64_t merged_kmers = 0u;
                    const size_t n_m = merged_pool->size();
                    for (size_t i = 0; i < n_m; ++i) {
                        const uint64_t mlen = merged_pool->base_offsets[i + 1u] - merged_pool->base_offsets[i];
                        if (mlen >= static_cast<uint64_t>(k)) {
                            merged_kmers += mlen - static_cast<uint64_t>(k) + 1u;
                        }
                    }
                    double scaled_merged = static_cast<double>(merged_kmers) / std::max(1.0, expected_peak);
                    if (pool && pool->loaded && pool->total_bases > 0u) {
                        const double by_ratio = static_cast<double>(prev_distinct_kmers) *
                            (static_cast<double>(merged_pool->total_bases()) / static_cast<double>(pool->total_bases));
                        scaled_merged = std::max(scaled_merged, by_ratio);
                    }
                    n_est += std::ceil(std::min(static_cast<double>(merged_kmers), scaled_merged));
                }
                // Single-word 3-bit Poisson blocked Bloom exact bit budget at eps=0.02, S=1.25:
                // c0 = -ln(1 - 0.02^(1/3)) ~= 0.316688; bits/item = S*(3/c0)*(1 + 3/(64*c0)) ~= 13.6
                const double m_bits = 13.6 * std::max(1.0, n_est);
                const size_t raw_bytes = static_cast<size_t>(std::ceil(m_bits / 8.0));
                bloom_bytes = std::clamp<size_t>(raw_bytes, 256ULL * 1024, 512ULL * 1024 * 1024);
            }
        }
        CanonicalKmerTable<IntType> table(
            k, threads, 8192, bloom_bytes, /*enable_bloom=*/!low_cov_1x_k21, table_unique_hint
        );
        const bool zero_dup_merged = (
            use_merged_in_tier &&
            merged_pool != nullptr &&
            merged_pool->size() > 0u &&
            pool != nullptr &&
            pool->loaded &&
            pool->has_r2 &&
            merged_pool->pair_to_merged.size() == pool->pair_count()
        );
        double eff_expected_peak = expected_peak;
        if (zero_dup_merged) {
            // Ingest each physical DNA molecule exactly once (unmerged/periodic raw R1+R2 + valid merged read)
            // so single-molecule 1x errors never double-hit the Bloom filter and leak as 2x k-mers.
            table.ingest_pool(*pool, &merged_pool->pair_to_merged, &merged_pool->periodic_ambig);
            table.ingest_merged_pool(*merged_pool, /*skip_periodic=*/true);
            if (expected_peak > 0.0) {
                uint64_t all_raw_k = 0u;
                uint64_t unm_raw_k = 0u;
                const size_t ns = pool->slot_count();
                for (size_t si = 0; si < ns; ++si) {
                    const uint64_t rlen = pool->base_offsets[si + 1u] - pool->base_offsets[si];
                    if (rlen >= static_cast<uint64_t>(k)) {
                        const uint64_t kc = rlen - static_cast<uint64_t>(k) + 1u;
                        all_raw_k += kc;
                        const size_t pi = si >> 1;
                        const uint32_t midx = merged_pool->pair_to_merged[pi];
                        const bool is_valid_merged = (midx != UINT32_MAX && !merged_pool->is_periodic_or_indel(midx));
                        if (!is_valid_merged) unm_raw_k += kc;
                    }
                }
                if (all_raw_k == 0u) {
                    eff_expected_peak = 0.0;
                } else {
                    uint64_t val_m_k = 0u;
                    const size_t nm = merged_pool->size();
                    for (size_t mi = 0; mi < nm; ++mi) {
                        if (merged_pool->is_periodic_or_indel(mi)) continue;
                        const uint64_t mlen = merged_pool->base_offsets[mi + 1u] - merged_pool->base_offsets[mi];
                        if (mlen >= static_cast<uint64_t>(k)) val_m_k += mlen - static_cast<uint64_t>(k) + 1u;
                    }
                    eff_expected_peak = expected_peak * (static_cast<double>(unm_raw_k + val_m_k) / static_cast<double>(all_raw_k));
                }
            }
        } else {
            if (pool && pool->loaded) {
                table.ingest_pool(*pool);
            } else {
                table.ingest_fastq_files(fq1, fq2, max_pairs);
            }
            if (use_merged_in_tier && merged_pool != nullptr && merged_pool->size() > 0u) {
                table.ingest_merged_pool(*merged_pool);
            }
        }
        stats.unique_canon_kmers = table.total_entries();

        auto hist = table.build_histogram();
        if (table.bloom_enabled) {
            uint64_t approx_1x_est = hist.bins[1];
            if (approx_1x_est == 0ULL) {
                approx_1x_est = table.approx_1x_filtered_total();
            }
            stats.distinct_kmers = static_cast<size_t>(
                static_cast<uint64_t>(stats.unique_canon_kmers) + approx_1x_est
            );
        } else {
            stats.distinct_kmers = stats.unique_canon_kmers;
        }
        stats.snr = estimate_spectral_snr_valley(hist, mode, eff_expected_peak);

        if (prev_graph != nullptr && prev_k > 0) {
            stats.prior_raised_kmers = inject_prior_graph(
                table, *prev_graph, prev_k, stats.snr.min_cov, prior_min_cov, mean_read_len, stats.snr.main_peak, mode
            );
        }
        if (extra_priors != nullptr && !extra_priors->empty()) {
            stats.prior_raised_kmers += inject_extra_prior_sequences(
                table, *extra_priors, stats.snr.min_cov
            );
        }
        // Release main Bloom filter immediately after ingest + histogram + prior injection
        table.release_bloom();

        if (!low_cov_1x_k21) {
            // Mercy k-mer rescue: classic mercy for low-peak non-meta; dead-end-guided 1x gap rescue with explosion guard
            if (k >= 77 && stats.snr.main_peak < 500 && mode != "metagenome" && mode != "meta") {
                stats.mercy_rescued_kmers = table.rescue_mercy_kmers(
                    fq1, fq2, max_pairs, stats.snr.min_cov, stats.snr, pool
                );
            }
            if (k >= 77 ||
                (k >= 55 && stats.snr.main_peak < 500 && stats.unique_canon_kmers < 8000000u) ||
                (k >= 31 && stats.snr.main_peak > 0 && stats.snr.main_peak <= 20 && stats.unique_canon_kmers < 8000000u)) {
                const MergeReport* mercy_merged = (k >= 31 && merged_pool != nullptr && merged_pool->size() > 0u)
                    ? merged_pool
                    : nullptr;
                stats.mercy_rescued_kmers += table.rescue_deadend_1x_mercy_kmers(
                    fq1, fq2, max_pairs, stats.snr.min_cov, mode, pool, stats.snr.main_peak, mean_read_len, &stats.snr, mercy_merged
                );
            }
        }

        raw_unitigs = table.extract_compacted_unitigs(low_cov_1x_k21 ? 1u : stats.snr.min_cov);
        stats.raw_unitigs = raw_unitigs.size();
    } // destroy k-mer hash table & bloom filter before building unitig graph

    BidirectedUnitigGraph graph(k);
    graph.build_from_unitigs(std::move(raw_unitigs));
    // Defer aggressive bubble popping until after repeat resolution
    const double eff_tip_read_len = (use_merged_in_tier && merged_pool != nullptr && p75_merged_len > static_cast<int>(mean_read_len))
        ? std::max(mean_read_len, static_cast<double>(p75_merged_len))
        : mean_read_len;
    if (low_cov_1x_k21) {
        graph.purify_low_cov_1x_graph(stats.snr, eff_tip_read_len);
        graph.compact_active_nodes();
    } else {
        graph.simplify_until_converged(mode, 16, /*post_pe=*/false, eff_tip_read_len);
        graph.clean_spectral_valley_isolated_noise(stats.snr, mode, mean_read_len);
        graph.compact_active_nodes();
    }

    auto active = graph.collect_active_unitigs();
    stats.simplified_unitigs = active.size();
    size_t n_circ = 0;
    for (const auto& u : active) {
        if (u.is_circular) n_circ++;
    }
    stats.circular_unitigs = n_circ;

    auto t1 = std::chrono::steady_clock::now();
    stats.elapsed_sec = std::chrono::duration<double>(t1 - t0).count();
    return graph;
}

BidirectedUnitigGraph dispatch_tier(
    int k,
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const std::string& mode,
    const BidirectedUnitigGraph* prev_graph,
    int prev_k,
    double prior_min_cov,
    double mean_read_len,
    double expected_peak,
    bool is_final_tier,
    const ReadPairPool* pool,
    const MergeReport* merged_pool,
    size_t est_unique_hint,
    size_t prev_distinct_kmers,
    TierStats& stats,
    const std::vector<std::string>* extra_priors = nullptr,
    int p75_merged_len = 0,
    size_t ec_peak_k25 = 0u
) {
    if (k <= 32) {
        return run_single_tier<uint64_t>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, est_unique_hint, prev_distinct_kmers, stats, extra_priors, p75_merged_len, ec_peak_k25
        );
    } else if (k <= 64) {
        return run_single_tier<uint128_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, est_unique_hint, prev_distinct_kmers, stats, extra_priors, p75_merged_len, ec_peak_k25
        );
    } else if (k <= 96) {
        return run_single_tier<uint192_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, est_unique_hint, prev_distinct_kmers, stats, extra_priors, p75_merged_len, ec_peak_k25
        );
    } else if (k <= 128) {
        return run_single_tier<uint256_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, est_unique_hint, prev_distinct_kmers, stats, extra_priors, p75_merged_len, ec_peak_k25
        );
    } else {
        return run_single_tier<uint512_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, est_unique_hint, prev_distinct_kmers, stats, extra_priors, p75_merged_len, ec_peak_k25
        );
    }
}

uint64_t compute_n50(const std::vector<Unitig>& unitigs) {
    std::vector<size_t> lens;
    lens.reserve(unitigs.size());
    uint64_t total = 0;
    for (const auto& u : unitigs) {
        lens.push_back(u.seq.size());
        total += u.seq.size();
    }
    if (total == 0) return 0;
    std::sort(lens.begin(), lens.end(), std::greater<size_t>());
    uint64_t acc = 0;
    for (size_t l : lens) {
        acc += l;
        if (acc * 2 >= total) return static_cast<uint64_t>(l);
    }
    return 0;
}

void write_fasta(
    const std::string& path,
    const std::vector<Unitig>& unitigs,
    double mean_read_len,
    int final_k,
    double depth_scale = -1.0
) {
    std::ofstream ofs(path, std::ios::binary);
    if (!ofs.is_open()) {
        std::cerr << "[ERROR] Failed to open output FASTA: " << path << "\n";
        std::exit(2);
    }
    std::ostringstream oss;
    for (size_t i = 0; i < unitigs.size(); ++i) {
        const auto& u = unitigs[i];
        double gc = compute_gc_percent(u.seq);
        double phys_depth = (depth_scale > 0.0)
            ? (u.cov * depth_scale)
            : kmer_cov_to_phys_depth(u.cov, mean_read_len, final_k);
        oss.str("");
        oss.clear();
        oss << ">ngcs_u" << (i + 1)
            << " length=" << u.seq.size()
            << " depth=" << std::fixed << std::setprecision(2) << phys_depth
            << " cov=" << std::fixed << std::setprecision(2) << u.cov
            << " circular=" << (u.is_circular ? "true" : "false")
            << " gc=" << std::fixed << std::setprecision(2) << gc << "%\n";
        ofs << oss.str();
        // Write sequence wrapped at 80 chars or unwrapped; single-line is cleanest for parsers
        ofs.write(u.seq.data(), static_cast<std::streamsize>(u.seq.size()));
        ofs.put('\n');
    }
}

void write_repeat_json(const std::string& path, const RepeatReport& rep) {
    if (path.empty()) return;
    std::ofstream ofs(path, std::ios::binary);
    if (!ofs.is_open()) {
        std::cerr << "[WARN] Failed to open repeat report JSON: " << path << "\n";
        return;
    }
    ofs << "{\n";
    ofs << "  \"status\": \"" << json_escape(rep.status) << "\",\n";
    ofs << "  \"insert_estimated\": " << (rep.insert_estimated ? "true" : "false") << ",\n";
    ofs << "  \"insert_size_mean\": " << std::fixed << std::setprecision(2) << rep.insert_mean << ",\n";
    ofs << "  \"insert_size_std\": " << std::fixed << std::setprecision(2) << rep.insert_std << ",\n";
    ofs << "  \"n_unique_kmers\": " << rep.n_unique_kmers << ",\n";
    ofs << "  \"n_mapped_pairs\": " << rep.n_mapped_pairs << ",\n";
    ofs << "  \"n_spanning_pairs\": " << rep.n_spanning_pairs << ",\n";
    ofs << "  \"n_repeat_nodes\": " << rep.n_repeat_nodes << ",\n";
    ofs << "  \"n_resolved_repeats\": " << rep.n_resolved_repeats << ",\n";
    ofs << "  \"n_unresolved_repeats\": " << rep.n_unresolved_repeats << ",\n";
    ofs << "  \"repeat_nodes\": [\n";
    for (size_t i = 0; i < rep.nodes.size(); ++i) {
        const auto& nd = rep.nodes[i];
        ofs << "    {\n";
        ofs << "      \"unitig_id\": " << nd.unitig_id << ",\n";
        ofs << "      \"length\": " << nd.length << ",\n";
        ofs << "      \"in_deg\": " << nd.in_deg << ",\n";
        ofs << "      \"out_deg\": " << nd.out_deg << ",\n";
        ofs << "      \"resolved\": " << (nd.resolved ? "true" : "false") << ",\n";
        ofs << "      \"reason\": \"" << json_escape(nd.reason) << "\",\n";
        ofs << "      \"supporting_pairs\": " << nd.supporting_pairs << "\n";
        ofs << "    }" << (i + 1 < rep.nodes.size() ? "," : "") << "\n";
    }
    ofs << "  ]\n";
    ofs << "}\n";
}

void write_manifest_json(
    const std::string& path,
    const std::string& fq1,
    const std::string& fq2,
    const std::string& out_fasta,
    const std::string& mode,
    int threads,
    size_t max_pairs,
    const ReadLengthStats& rstats,
    const std::vector<TierStats>& tstats,
    const RepeatReport& rep,
    const std::vector<Unitig>& final_unitigs,
    int final_k,
    size_t rescued_count,
    size_t deadend_bridges,
    size_t phased_bubble_sites,
    size_t pe_circularized,
    size_t ec_bases_corrected,
    size_t pe_pairs_merged,
    size_t snps_polished,
    size_t indels_polished,
    bool scaffold_gaps_enabled,
    size_t gap_scaffolds_joined,
    size_t total_n_bases,
    bool meta_consensus_enabled,
    size_t meta_bubbles_collapsed,
    double total_sec,
    double depth_scale = -1.0
) {
    if (path.empty()) return;
    std::ofstream ofs(path, std::ios::binary);
    if (!ofs.is_open()) {
        std::cerr << "[WARN] Failed to open manifest JSON: " << path << "\n";
        return;
    }

    uint64_t total_bp = 0;
    size_t max_len = 0;
    size_t n_circ = 0;
    double weighted_cov = 0.0;
    double weighted_gc = 0.0;
    for (const auto& u : final_unitigs) {
        total_bp += u.seq.size();
        if (u.seq.size() > max_len) max_len = u.seq.size();
        if (u.is_circular) n_circ++;
        weighted_cov += u.cov * static_cast<double>(u.seq.size());
        weighted_gc += compute_gc_percent(u.seq) * static_cast<double>(u.seq.size());
    }
    double avg_kmer_cov = total_bp > 0 ? weighted_cov / static_cast<double>(total_bp) : 0.0;
    double avg_phys_depth = (depth_scale > 0.0)
        ? (avg_kmer_cov * depth_scale)
        : kmer_cov_to_phys_depth(avg_kmer_cov, rstats.mean_len, final_k);
    double avg_gc = total_bp > 0 ? weighted_gc / static_cast<double>(total_bp) : 0.0;
    uint64_t n50 = compute_n50(final_unitigs);

    ofs << "{\n";
    ofs << "  \"engine\": \"NGCS_v2_CompactBidirectedUnitigEngine\",\n";
    ofs << "  \"assembly_mode\": \"" << json_escape(mode) << "\",\n";
    ofs << "  \"threads\": " << threads << ",\n";
    ofs << "  \"max_pairs\": " << max_pairs << ",\n";
    ofs << "  \"input_fastq1\": \"" << json_escape(fq1) << "\",\n";
    ofs << "  \"input_fastq2\": \"" << json_escape(fq2) << "\",\n";
    ofs << "  \"output_fasta\": \"" << json_escape(out_fasta) << "\",\n";
    ofs << "  \"read_len_mean\": " << std::fixed << std::setprecision(2) << rstats.mean_len << ",\n";
    ofs << "  \"read_len_p90\": " << rstats.p90_len << ",\n";
    ofs << "  \"total_contigs\": " << final_unitigs.size() << ",\n";
    ofs << "  \"total_length_bp\": " << total_bp << ",\n";
    ofs << "  \"n50\": " << n50 << ",\n";
    ofs << "  \"max_contig_length\": " << max_len << ",\n";
    ofs << "  \"avg_depth\": " << std::fixed << std::setprecision(2) << avg_phys_depth << ",\n";
    ofs << "  \"avg_kmer_depth\": " << std::fixed << std::setprecision(2) << avg_kmer_cov << ",\n";
    ofs << "  \"gc_percent\": " << std::fixed << std::setprecision(2) << avg_gc << ",\n";
    ofs << "  \"is_circular\": " << (n_circ > 0 ? "true" : "false") << ",\n";
    ofs << "  \"circular_contigs\": " << n_circ << ",\n";
    ofs << "  \"rescued_prior_unitigs\": " << rescued_count << ",\n";
    ofs << "  \"deadend_bridges\": " << deadend_bridges << ",\n";
    ofs << "  \"phased_bubble_sites\": " << phased_bubble_sites << ",\n";
    ofs << "  \"pe_circularized\": " << pe_circularized << ",\n";
    ofs << "  \"ec_bases_corrected\": " << ec_bases_corrected << ",\n";
    ofs << "  \"pe_pairs_merged\": " << pe_pairs_merged << ",\n";
    ofs << "  \"snps_polished\": " << snps_polished << ",\n";
    ofs << "  \"indels_polished\": " << indels_polished << ",\n";
    ofs << "  \"scaffold_gaps_enabled\": " << (scaffold_gaps_enabled ? "true" : "false") << ",\n";
    ofs << "  \"gap_scaffolds_joined\": " << gap_scaffolds_joined << ",\n";
    ofs << "  \"total_n_bases\": " << total_n_bases << ",\n";
    ofs << "  \"meta_consensus\": " << (meta_consensus_enabled ? "true" : "false") << ",\n";
    ofs << "  \"meta_bubbles_collapsed\": " << meta_bubbles_collapsed << ",\n";
    ofs << "  \"repeat_status\": \"" << json_escape(rep.status) << "\",\n";
    ofs << "  \"duration_seconds\": " << std::fixed << std::setprecision(3) << total_sec << ",\n";
    ofs << "  \"tiers\": [\n";
    for (size_t i = 0; i < tstats.size(); ++i) {
        const auto& t = tstats[i];
        ofs << "    {\n";
        ofs << "      \"k\": " << t.k << ",\n";
        ofs << "      \"unique_canon_kmers\": " << t.unique_canon_kmers << ",\n";
        ofs << "      \"min_cov\": " << t.snr.min_cov << ",\n";
        ofs << "      \"err_peak\": " << t.snr.err_peak << ",\n";
        ofs << "      \"main_peak\": " << t.snr.main_peak << ",\n";
        ofs << "      \"valley\": " << t.snr.valley << ",\n";
        ofs << "      \"has_clear_valley\": " << (t.snr.has_clear_valley ? "true" : "false") << ",\n";
        ofs << "      \"prior_raised_kmers\": " << t.prior_raised_kmers << ",\n";
        ofs << "      \"mercy_rescued_kmers\": " << t.mercy_rescued_kmers << ",\n";
        ofs << "      \"raw_unitigs\": " << t.raw_unitigs << ",\n";
        ofs << "      \"simplified_unitigs\": " << t.simplified_unitigs << ",\n";
        ofs << "      \"circular_unitigs\": " << t.circular_unitigs << ",\n";
        ofs << "      \"elapsed_sec\": " << std::fixed << std::setprecision(3) << t.elapsed_sec << "\n";
        ofs << "    }" << (i + 1 < tstats.size() ? "," : "") << "\n";
    }
    ofs << "  ],\n";
    ofs << "  \"contigs\": [\n";
    for (size_t i = 0; i < final_unitigs.size(); ++i) {
        const auto& u = final_unitigs[i];
        double phys_depth = (depth_scale > 0.0)
            ? (u.cov * depth_scale)
            : kmer_cov_to_phys_depth(u.cov, rstats.mean_len, final_k);
        ofs << "    {\"id\": \"ngcs_u" << (i + 1) << "\", \"length\": " << u.seq.size()
            << ", \"depth\": " << std::fixed << std::setprecision(2) << phys_depth
            << ", \"cov\": " << std::fixed << std::setprecision(2) << u.cov
            << ", \"circular\": " << (u.is_circular ? "true" : "false")
            << ", \"gc_percent\": " << std::fixed << std::setprecision(2) << compute_gc_percent(u.seq)
            << "}" << (i + 1 < final_unitigs.size() ? "," : "") << "\n";
    }
    ofs << "  ]\n";
    ofs << "}\n";
}

} // namespace

int main(int argc, char** argv) {
    if (argc >= 2 && std::string_view(argv[1]) == "--probe") {
        std::cout << "NGCS_CXX_ENGINE_PROBE_OK\n";
        return 0;
    }
    if (argc >= 2 && std::string_view(argv[1]) == "--polypolish-sam") {
        return ngcs_v2::run_polypolish_sam_cli(argc, argv);
    }
    if (argc >= 2 && std::string_view(argv[1]) == "--filter-fastq-regions") {
        return ngcs_v2::run_filter_fastq_regions_cli(argc, argv);
    }
    bool scaffold_gaps = false;
    std::string out_scaffolds;
    bool meta_consensus = false;
    std::string strain_variants_gfa;
    std::vector<std::string> pos_args;
    pos_args.reserve(static_cast<size_t>(argc));
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--scaffold-gaps") {
            scaffold_gaps = true;
        } else if (a == "--out-scaffolds" && i + 1 < argc) {
            out_scaffolds = argv[++i];
            scaffold_gaps = true;
        } else if (a == "--meta-consensus") {
            meta_consensus = true;
        } else if (a == "--strain-variants-gfa" && i + 1 < argc) {
            strain_variants_gfa = argv[++i];
        } else {
            pos_args.push_back(std::move(a));
        }
    }
    if (pos_args.size() < 3u) {
        std::cerr << "Usage: " << argv[0]
                  << " <r1.fq[.gz]> <r2.fq[.gz]> <output.fasta>"
                  << " [threads] [max_pairs] [k_tiers] [mode]"
                  << " [out_manifest_json] [out_repeat_json] [out_gfa]"
                  << " [--scaffold-gaps] [--out-scaffolds <path>]"
                  << " [--meta-consensus] [--strain-variants-gfa <path>]\n";
        return 1;
    }

    auto t_start = std::chrono::steady_clock::now();

    std::string fq1 = pos_args[0];
    std::string fq2 = pos_args[1];
    if (fq2 == "-") fq2.clear();
    std::string out_fasta = pos_args[2];
    int user_threads = (pos_args.size() > 3u) ? std::stoi(pos_args[3]) : 0;
    size_t max_pairs = (pos_args.size() > 4u) ? static_cast<size_t>(std::stoull(pos_args[4])) : 0;
    std::string arg_k = (pos_args.size() > 5u) ? pos_args[5] : "";
    auto is_auto_k_preset = [](const std::string& spec) noexcept -> bool {
        return spec.empty() || spec == "auto" ||
               spec == "21,31,55,77,99,119" ||
               spec == "21,33,55,67" ||
               spec == "21,33,55,77,85" ||
               spec == "21,31,55,77,99,127,155" ||
               spec == "21,31,55,77,99,127,155,185,215";
    };
    bool user_custom_k = !is_auto_k_preset(arg_k);
    std::string k_spec = (arg_k.empty() || arg_k == "auto") ? "21,31,55,77,99,119" : arg_k;
    std::string mode = (pos_args.size() > 6u && !pos_args[6].empty()) ? pos_args[6] : "isolate";
    std::string out_manifest = (pos_args.size() > 7u) ? pos_args[7] : "";
    std::string out_repeat = (pos_args.size() > 8u) ? pos_args[8] : "";
    std::string out_gfa = (pos_args.size() > 9u) ? pos_args[9] : "";

    int threads = resolve_threads(user_threads);
    omp_set_num_threads(threads);

    // Single-pass load into 4-bit quality-aware packed memory pool when total bases <= 4.0 Gbp (~2.0 GB)
    std::cout << "[Stage] Loading reads into memory pool...\n" << std::flush;
    ReadPairPool pool = ReadPairPool::try_load(fq1, fq2, max_pairs, ReadPairPool::DEFAULT_MAX_TOTAL_BASES, threads);
    ReadLengthStats rstats = pool.loaded
        ? pool.compute_length_stats(20000)
        : estimate_read_length_stats(fq1, fq2, max_pairs, 20000);
    if (rstats.total_reads == 0) {
        std::cerr << "[ERROR] No reads could be read from input FASTQ: " << fq1 << "\n";
        return 2;
    }

    // Wave 5B: Lightweight quality-aware read error correction + non-destructive FR PE overlap merging
    size_t ec_bases_corrected = 0;
    size_t ec_distinct_k25 = 0;
    size_t ec_unique_k25 = 0;
    size_t ec_peak_k25 = 0;
    size_t pe_pairs_merged = 0;
    double merged_frac = 0.0;
    int p75_merged_len = 0;
    int max_merged_len = 0;
    MergeReport merged_pool;
    std::vector<HighQOrigBase> ec_hq_orig_bases;
    std::vector<uint64_t> ec_indel_slots;
    std::vector<std::pair<uint64_t, std::string>> pending_ec_indel_fixes;
    auto shrink_pool_to_2bit = [&]() {
        if (!pool.loaded || pool.packed_2bit) return;
        size_t bytes_saved = pool.shrink_to_2bit_after_ec(
            threads,
            pending_ec_indel_fixes.empty() ? nullptr : &pending_ec_indel_fixes
        );
        pending_ec_indel_fixes.clear();
        pending_ec_indel_fixes.shrink_to_fit();
        if (bytes_saved > 0u) {
            std::cout << "[Stage] Compacted read pool to 2-bit: saved="
                      << std::fixed << std::setprecision(1)
                      << (static_cast<double>(bytes_saved) / (1024.0 * 1024.0))
                      << " MB\n" << std::flush;
        }
    };
    auto run_pe_overlap_merge = [&](const char* stage_label) {
        if (!pool.loaded || !pool.has_r2 || fq2.empty()) return;
        merged_pool = PeOverlapMerger::merge_overlapping_pairs(pool, threads, 20, 0.015, 512ULL * 1024 * 1024);
        pe_pairs_merged = merged_pool.pairs_merged;
        merged_frac = (merged_pool.pairs_scanned > 0u)
            ? (static_cast<double>(merged_pool.pairs_merged) / static_cast<double>(merged_pool.pairs_scanned))
            : 0.0;
        p75_merged_len = 0;
        max_merged_len = 0;
        if (merged_pool.size() > 0u) {
            std::vector<int> sample_mlens;
            size_t sample_n = std::min<size_t>(merged_pool.size(), 10000u);
            sample_mlens.reserve(sample_n);
            for (size_t i = 0; i < merged_pool.size(); ++i) {
                int mlen = static_cast<int>(merged_pool.base_offsets[i + 1] - merged_pool.base_offsets[i]);
                if (mlen > max_merged_len) max_merged_len = mlen;
                if (i < sample_n) sample_mlens.push_back(mlen);
            }
            if (!sample_mlens.empty()) {
                std::sort(sample_mlens.begin(), sample_mlens.end());
                p75_merged_len = sample_mlens[static_cast<size_t>(0.75 * static_cast<double>(sample_mlens.size() - 1u))];
            }
        }
        std::cout << "[Stage] " << stage_label << ": merged=" << merged_pool.pairs_merged
                  << "/" << merged_pool.pairs_scanned
                  << " p75_len=" << p75_merged_len
                  << " skipped=" << (merged_pool.skipped ? 1 : 0)
                  << " time=" << std::fixed << std::setprecision(2) << merged_pool.elapsed_sec << "s\n" << std::flush;
    };
    if (pool.loaded) {
        std::cout << "[Stage] Quality-aware read error correction...\n" << std::flush;
        auto ec_rep = LightweightReadCorrector::correct_pool(pool, threads, 1024ULL * 1024 * 1024, mode);
        ec_bases_corrected = ec_rep.bases_corrected;
        ec_distinct_k25 = ec_rep.distinct_k25;
        ec_unique_k25 = ec_rep.unique_k25;
        ec_peak_k25 = ec_rep.peak_k25;
        ec_hq_orig_bases = std::move(ec_rep.high_q_orig_bases);
        pending_ec_indel_fixes = std::move(ec_rep.indel_fixes);
        ec_indel_slots.reserve(pending_ec_indel_fixes.size());
        for (const auto& kv : pending_ec_indel_fixes) ec_indel_slots.push_back(kv.first);
        std::sort(ec_indel_slots.begin(), ec_indel_slots.end());
        ec_indel_slots.erase(std::unique(ec_indel_slots.begin(), ec_indel_slots.end()), ec_indel_slots.end());
        std::cout << "[Stage] Read EC done: fixed_bases=" << ec_rep.bases_corrected
                  << " fixed_reads=" << ec_rep.reads_corrected
                  << " distinct_k25=" << ec_rep.distinct_k25
                  << " skipped=" << (ec_rep.skipped ? 1 : 0)
                  << " time=" << std::fixed << std::setprecision(2) << ec_rep.elapsed_sec << "s\n" << std::flush;

        if (pool.has_r2 && !fq2.empty()) {
            std::cout << "[Stage] PE overlap read merging...\n" << std::flush;
            run_pe_overlap_merge("PE merge done");
        }
    }

    if (arg_k.empty() || arg_k == "auto") {
        if (rstats.p90_len >= 240) {
            k_spec = "21,31,55,77,99,127,155,185,215";
        } else if (rstats.p90_len >= 180) {
            k_spec = "21,31,55,77,99,127,155";
        }
    }
    auto raw_ks = parse_k_tiers(k_spec);
    int eff_merged_len = (merged_frac >= 0.50 && p75_merged_len > 0)
        ? std::min(p75_merged_len, rstats.p90_len + 80)
        : 0;
    auto ks = filter_k_tiers_by_read_len(raw_ks, rstats.p90_len, eff_merged_len);
    // 低深度首阶 k=21 启用图引导纠错时，延后至刷新 PE 重叠合并后再压成 2-bit，保留真实 Phred 质量分级防虚假高 Q 合并
    const bool defer_2bit_shrink = (
        pool.loaded &&
        ks.size() > 1u &&
        should_use_low_cov_1x_k21(mode, ks.front(), false, pool.total_bases, ec_peak_k25, rstats.mean_len)
    );
    if (pool.loaded && !defer_2bit_shrink) {
        shrink_pool_to_2bit();
    }
    std::cout << "[Stage] Loaded reads: count=" << rstats.total_reads
              << " mean_len=" << std::fixed << std::setprecision(1) << rstats.mean_len
              << " p90_len=" << rstats.p90_len
              << " pool=" << (pool.loaded ? "memory" : "streaming")
              << " tiers=" << ks.size() << "\n" << std::flush;

    struct PriorUnitig {
        Unitig u;
        int src_k = 0;
    };
    std::vector<TierStats> all_stats;
    std::vector<Unitig> prev_unitigs;
    std::vector<Unitig> prior_to_final_unitigs;
    std::vector<PriorUnitig> historical_long_priors;
    std::vector<std::string> pending_extra_priors;
    int prev_k = 0;
    int prev_main_peak = 0;
    int prior_to_final_k = 0;
    double prev_min_cov = 2.0;
    double prior_to_final_min_cov = 2.0;
    int last_executed_k = ks.front();
    bool has_prev_graph = false;
    BidirectedUnitigGraph prev_graph(ks.front());
    BidirectedUnitigGraph final_graph(ks.back());

    const int max_read_k = std::min(
        255,
        std::max(rstats.p90_len, max_merged_len > 0 ? std::min(max_merged_len, rstats.p90_len + 80) : 0) - 15
    );
    bool added_k127 = false;
    bool added_k141 = false;
    bool added_k165 = false;
    bool added_k199 = false;
    bool added_k225 = false;
    bool prev_has_clear_valley = false;
    for (size_t ti = 0; ti < ks.size(); ++ti) {
        int k = ks[ti];
        double expected_peak = (has_prev_graph && prev_main_peak > 0)
            ? predict_next_tier_depth(prev_k, k, prev_main_peak, rstats.mean_len)
            : 0.0;
        // Isolate p05-coverage Lander-Waterman adaptive skipping of redundant intermediate tiers (never skip first/last tier)
        if (!user_custom_k && mode == "isolate" && has_prev_graph && prev_has_clear_valley && ti + 1 < ks.size()) {
            int k_after = ks[ti + 1];
            uint64_t g_bp = 0u;
            for (const auto& nd : prev_graph.nodes) {
                if (nd.active) g_bp += nd.seq.size();
            }
            double p05_cov = compute_graph_p05_cov(prev_graph);
            if (k != 77 && should_skip_intermediate_k(prev_k, k_after, p05_cov, rstats.mean_len, g_bp, std::max(2, static_cast<int>(prev_min_cov)))) {
                std::cout << "[Stage] Skipping redundant intermediate k=" << k
                          << " -> k=" << k_after
                          << " (p05_cov=" << std::fixed << std::setprecision(1) << p05_cov << ")\n" << std::flush;
                continue;
            }
        }
        // Pre-tier effective coverage gate for high-k (k >= 77) on auto ladder to prevent sparse collapse.
        if (!user_custom_k && k >= 77 && has_prev_graph) {
            int c_min = std::max(2, static_cast<int>(prev_min_cov));
            bool beyond_raw = (k > rstats.p90_len - 15);
            auto nk = evaluate_next_k_support(
                k, prev_graph, pool.loaded ? &pool : nullptr, merged_pool, merged_frac, c_min, /*require_merged_dominant=*/beyond_raw, max_read_k
            );
            bool stop_here = beyond_raw
                ? !nk.ok
                : (!nk.raw_ladder_net_gain_ok || nk.lambda_eff < static_cast<double>(c_min));
            if (stop_here) {
                std::cout << "[Stage] Stopping k-ladder before k=" << k
                          << " (lambda_eff=" << std::fixed << std::setprecision(2)
                          << nk.lambda_eff << ", lambda_merged=" << nk.lambda_merged
                          << ", lambda_unmerged=" << nk.lambda_unmerged
                          << ", E_gaps=" << nk.expected_gaps
                          << ", E_gap_clusters=" << nk.expected_gap_clusters
                          << ", res_k_br=" << nk.resolvable_k_branches
                          << ", c_min=" << c_min << ")\n" << std::flush;
                final_graph = std::move(prev_graph);
                final_graph.clean_short_isolated_noise(mode);
                last_executed_k = prev_k;
                break;
            }
        }
        bool is_final_tier = (ti + 1 == ks.size());
        std::cout << "[Stage] K-mer tier " << (ti + 1) << "/" << ks.size()
                  << " (k=" << k << ") start...\n" << std::flush;
        TierStats ts;
        // Pass measured unique k-mer count from previous tier (or EC k=25 stats for Tier 0) to avoid repeated rehashes
        size_t est_unique_hint = all_stats.empty() ? ec_unique_k25 : all_stats.back().unique_canon_kmers;
        size_t prev_distinct_kmers = all_stats.empty() ? ec_distinct_k25 : all_stats.back().distinct_kmers;
        BidirectedUnitigGraph g = dispatch_tier(
            k, fq1, fq2, max_pairs, threads, mode,
            has_prev_graph ? &prev_graph : nullptr, prev_k, prev_min_cov, rstats.mean_len, expected_peak, is_final_tier,
            pool.loaded ? &pool : nullptr,
            (merged_pool.size() > 0u) ? &merged_pool : nullptr,
            est_unique_hint,
            prev_distinct_kmers,
            ts,
            pending_extra_priors.empty() ? nullptr : &pending_extra_priors,
            p75_merged_len,
            ec_peak_k25
        );
        pending_extra_priors.clear();
        if (ts.used_low_cov_1x) {
            std::cout << "[Stage] Low-cov 1x k=" << k
                      << " purification active (ec_peak_k25=" << ec_peak_k25 << ")\n" << std::flush;
        }
        // Mid-tier phasing (meta k=77) and local dead-end extension (meta k=77; isolate/meta k=99)
        // injected directly into the next tier dBG hash table via pending_extra_priors.
        const bool is_meta_tier = (mode == "metagenome" || mode == "meta");
        size_t mid_dead_ends = 0u;
        if (!is_final_tier && (k == 99 || (is_meta_tier && k == 77)) && pool.loaded && pool.has_r2 &&
            g.nodes.size() <= 80000u && g.nodes.size() >= 2u) {
            for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
                if (!g.nodes[u].active || g.nodes[u].is_circular || g.nodes[u].seq.size() < 300u) continue;
                if (g.out_deg(OrientNode{u, 0}) == 0) mid_dead_ends++;
                if (g.out_deg(OrientNode{u, 1}) == 0) mid_dead_ends++;
            }
            if ((is_meta_tier && k == 77) || mid_dead_ends >= 2u) {
                const MergeReport* mid_merged = (
                    merged_pool.size() > 0u &&
                    merged_pool.pair_to_merged.size() == pool.pair_count()
                ) ? &merged_pool : nullptr;
                ReadPathStore mid_rps;
                mid_rps.build(g, fq1, fq2, max_pairs, threads, &pool, mid_merged);
                if (is_meta_tier && k == 77) {
                    size_t mid_phased = HaplotypeBubblePhaser::phase_at_mid_tier(g, mid_rps, mode);
                    if (mid_phased > 0u) {
                        g.contract_linear_paths();
                        std::cout << "[Stage] Mid-tier phasing (k=77): phased_sites=" << mid_phased << "\n" << std::flush;
                    }
                }
                if (mid_dead_ends >= 2u) {
                    auto loc_exts = DeadEndLocalAssembler::extend_dead_ends_local_dbg(g, mid_rps, &pool, 20u, mode, 1024u);
                    if (!loc_exts.empty()) {
                        std::cout << "[Stage] Mid-tier local dead-end extensions (k=" << k << "): count=" << loc_exts.size() << "\n" << std::flush;
                        pending_extra_priors = std::move(loc_exts);
                    }
                }
            }
        }
        std::cout << "[Stage] K-mer tier " << (ti + 1) << "/" << ks.size()
                  << " (k=" << k << ") done: kmers=" << ts.unique_canon_kmers
                  << " min_cov=" << ts.snr.min_cov
                  << " peak=" << ts.snr.main_peak
                  << " unitigs=" << ts.simplified_unitigs
                  << " circular=" << ts.circular_unitigs
                  << " time=" << std::fixed << std::setprecision(2) << ts.elapsed_sec << "s\n" << std::flush;
        // Post-tier collapse guard: if a high-k tier lost >70% canonical k-mers and has no main peak, retain prev_graph.
        if (!user_custom_k && has_prev_graph && k >= 77 && !all_stats.empty() &&
            all_stats.back().unique_canon_kmers > 0u &&
            ts.snr.main_peak == 0 &&
            static_cast<double>(ts.unique_canon_kmers) < 0.30 * static_cast<double>(all_stats.back().unique_canon_kmers)) {
            std::cout << "[Stage] High-k collapse detected at k=" << k
                      << " (kmers=" << ts.unique_canon_kmers << " vs prev=" << all_stats.back().unique_canon_kmers
                      << "), retaining k=" << prev_k << " graph\n" << std::flush;
            final_graph = std::move(prev_graph);
            final_graph.clean_short_isolated_noise(mode);
            last_executed_k = prev_k;
            break;
        }
        all_stats.push_back(ts);
        last_executed_k = k;

        prior_to_final_unitigs = prev_unitigs;
        prior_to_final_k = prev_k;
        prior_to_final_min_cov = prev_min_cov;

        // Dynamically append high-k ladder (127 -> 141 -> 165 -> 199 -> 225) on auto ladder via exact
        // k'-mer Poisson gap expectation; require merged dominance only when next_k exceeds raw read length.
        if (is_final_tier && !user_custom_k) {
            int next_k = 0;
            if (!added_k127 && k == 119) next_k = 127;
            else if (!added_k141 && k == 127) next_k = 141;
            else if (!added_k165 && k == 141) next_k = 165;
            else if (!added_k199 && k == 165) next_k = 199;
            else if (!added_k225 && k == 199) next_k = 225;
            if (next_k > 0 && next_k <= max_read_k) {
                const bool need_merged = (next_k > rstats.p90_len - 31);
                if (!need_merged || merged_pool.size() > 0u) {
                    int c_min = std::max(2, static_cast<int>(ts.snr.min_cov));
                    auto nk = evaluate_next_k_support(
                        next_k, g, pool.loaded ? &pool : nullptr, merged_pool, merged_frac, c_min, need_merged, max_read_k
                    );
                    if (nk.ok && (nk.resolvable_branches >= 2u || nk.has_resolvable_repeat)) {
                        ks.push_back(next_k);
                        if (next_k == 127) added_k127 = true;
                        else if (next_k == 141) added_k141 = true;
                        else if (next_k == 165) added_k165 = true;
                        else if (next_k == 199) added_k199 = true;
                        else if (next_k == 225) added_k225 = true;
                        is_final_tier = false;
                        std::cout << "[Stage] Enabling dynamic k=" << next_k
                                  << " (lambda_merged=" << std::fixed << std::setprecision(2) << nk.lambda_merged
                                  << ", lambda_unmerged=" << nk.lambda_unmerged
                                  << ", lambda_eff=" << nk.lambda_eff
                                  << ", E_gaps=" << nk.expected_gaps
                                  << ", c_min=" << c_min
                                  << ", branches=" << nk.branch_cnt
                                  << ", resolvable=" << nk.resolvable_branches
                                  << ", has_rep=" << (nk.has_resolvable_repeat ? 1 : 0) << ")\n" << std::flush;
                    }
                }
            }
        }

        if (!is_final_tier) {
            prev_unitigs = g.collect_active_unitigs();
            prev_k = k;
            prev_main_peak = ts.snr.main_peak;
            prev_min_cov = static_cast<double>(ts.snr.min_cov);
            prev_has_clear_valley = ts.snr.has_clear_valley;
            if (ts.used_low_cov_1x) {
                prev_min_cov = std::min(prev_min_cov, 2.0);
                if (pool.loaded) {
                    auto gec_rep = GraphGuidedCorrector::correct_and_bridge_from_graph(
                        pool,
                        g,
                        threads,
                        mode,
                        ec_indel_slots.empty() ? nullptr : &ec_indel_slots
                    );
                    ec_bases_corrected += gec_rep.bases_corrected;
                    std::cout << "[Stage] Graph-guided low-depth EC (k=" << k
                              << "): fixed_bases=" << gec_rep.bases_corrected
                              << " fixed_reads=" << gec_rep.reads_corrected
                              << " bridges=" << gec_rep.bridges_emitted << "\n" << std::flush;
                    for (auto& bs : gec_rep.bridge_seqs) {
                        pending_extra_priors.push_back(std::move(bs));
                    }
                    if (!gec_rep.orig_bases.empty()) {
                        ec_hq_orig_bases.insert(
                            ec_hq_orig_bases.end(),
                            gec_rep.orig_bases.begin(),
                            gec_rep.orig_bases.end()
                        );
                    }
                    // 图引导纠错已在 4-bit 质量读池中原地更新，按真实 Phred 质量分级刷新 PE 重叠合并池，随后再压缩为 2-bit
                    if (gec_rep.bases_corrected > 0u && pool.has_r2 && !fq2.empty()) {
                        run_pe_overlap_merge("PE merge refreshed after graph-guided EC");
                    }
                    if (defer_2bit_shrink) {
                        shrink_pool_to_2bit();
                    }
                }
            }
            if (defer_2bit_shrink && !pool.packed_2bit) {
                shrink_pool_to_2bit();
            }
            // Retain high-confidence long unitigs across all prior tiers by unified physical depth (>= 4.0x)
            for (const auto& u : prev_unitigs) {
                if (u.active && u.seq.size() >= 500 &&
                    kmer_cov_to_phys_depth(u.cov, rstats.mean_len, k) >= 4.0) {
                    historical_long_priors.push_back(PriorUnitig{u, k});
                }
            }
            prev_graph = std::move(g);
            has_prev_graph = true;
        } else {
            final_graph = std::move(g);
        }
    }
    prev_graph = BidirectedUnitigGraph(1); // release prior graph memory before PE resolution
    final_graph.clean_short_isolated_noise(mode);

    // Keep merged_pool alive through ReadPathStore / ExSpander for zero double-count slot replacement
    const MergeReport* active_merged_ptr = (
        pool.loaded &&
        merged_pool.size() > 0u &&
        merged_pool.pair_to_merged.size() == pool.pair_count()
    ) ? &merged_pool : nullptr;

    // NGCS v3: Full Read-to-Graph Path Store -> Local Dead-End Bridge -> Pre-Phasing Superbubble Pop
    //          -> Multi-Bubble Phasing -> Post-Phasing Superbubble Pop + Re-Phase -> exSPAnder
    size_t deadend_bridges = 0;
    size_t phased_bubble_sites = 0;
    size_t meta_bubbles_collapsed = 0;
    size_t pe_circularized = 0;
    InsertDist final_ins;
    RepeatReport rep;

    {
        std::cout << "[Stage] Read path mapping (ReadPathStore) start...\n" << std::flush;
        ReadPathStore rps;
        rps.build(final_graph, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr);
        final_ins = rps.ins;

        std::cout << "[Stage] Dead-end local gap bridging...\n" << std::flush;
        const double final_eff_tip_read_len = (should_use_merged_in_tier(last_executed_k, rstats.mean_len, active_merged_ptr) && p75_merged_len > static_cast<int>(rstats.mean_len))
            ? std::max(rstats.mean_len, static_cast<double>(p75_merged_len))
            : rstats.mean_len;
        // Pass 1: direct unmapped raw/merged spanning-read dead-end bridging (up to 2 rounds)
        for (int sp_rd = 0; sp_rd < 2; ++sp_rd) {
            GraphSnapshot snap = GraphSnapshot::capture(final_graph);
            size_t sp_bridges = DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
                final_graph, rps, pool.loaded ? &pool : nullptr, active_merged_ptr, threads, mode
            );
            deadend_bridges += sp_bridges;
            if (sp_bridges == 0u) break;
            final_graph.contract_linear_paths();
            final_graph.clip_tips(mode, final_eff_tip_read_len);
            final_graph.contract_linear_paths();
            rps.incremental_rebuild(
                final_graph, snap, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
            );
            final_ins = rps.ins;
        }
        // Pass 2: global dead-end local k=21 read-graph bridging (up to 2 rounds)
        for (int lg_rd = 0; lg_rd < 2; ++lg_rd) {
            GraphSnapshot snap = GraphSnapshot::capture(final_graph);
            size_t lg_bridges = DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
                final_graph, rps, pool.loaded ? &pool : nullptr, active_merged_ptr, threads, mode
            );
            deadend_bridges += lg_bridges;
            if (lg_bridges == 0u) break;
            final_graph.contract_linear_paths();
            final_graph.clip_tips(mode, final_eff_tip_read_len);
            final_graph.contract_linear_paths();
            rps.incremental_rebuild(
                final_graph, snap, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
            );
            final_ins = rps.ins;
        }
        // Pass 3: PE-guided local dead-end bridging (up to 2 rounds)
        for (int de_rd = 0; de_rd < 2; ++de_rd) {
            GraphSnapshot snap = GraphSnapshot::capture(final_graph);
            size_t round_bridges = DeadEndLocalAssembler::bridge_dead_ends(
                final_graph, rps, pool.loaded ? &pool : nullptr, threads, mode
            );
            deadend_bridges += round_bridges;
            if (round_bridges == 0u) break;
            final_graph.contract_linear_paths();
            rps.incremental_rebuild(
                final_graph, snap, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
            );
            final_ins = rps.ins;
        }
        // Pass 4: global-unique exact suffix-prefix overlap dead-end closure
        {
            GraphSnapshot snap = GraphSnapshot::capture(final_graph);
            size_t ov_bridges = DeadEndLocalAssembler::bridge_dead_ends_by_exact_overlap(
                final_graph, rps, mode
            );
            if (ov_bridges > 0u) {
                deadend_bridges += ov_bridges;
                final_graph.contract_linear_paths();
                rps.incremental_rebuild(
                    final_graph, snap, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;
            }
        }
        // Pass 5 (Wave 19.4): PE-anchored phasing-tolerant dead-end overlap & 5'-weighted pileup consensus closure
        for (int ph_rd = 0; ph_rd < 2; ++ph_rd) {
            GraphSnapshot snap = GraphSnapshot::capture(final_graph);
            size_t ph_bridges = DeadEndLocalAssembler::bridge_dead_ends_by_pe_phasing_consensus(
                final_graph, rps, pool.loaded ? &pool : nullptr, active_merged_ptr, threads, mode
            );
            deadend_bridges += ph_bridges;
            if (ph_bridges == 0u) break;
            final_graph.contract_linear_paths();
            final_graph.clip_tips(mode, final_eff_tip_read_len);
            final_graph.contract_linear_paths();
            rps.incremental_rebuild(
                final_graph, snap, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
            );
            final_ins = rps.ins;
        }

        // Pre-phasing low-depth error micro-bubble cleanup clears noise before haplotype phasing
        size_t pre_sb_total = 0u;
        size_t post_sb_total = 0u;
        {
            GraphSnapshot snap = GraphSnapshot::capture(final_graph);
            size_t pre_sb = final_graph.pop_superbubbles(mode, /*post_pe=*/false, rstats.mean_len);
            pre_sb_total = pre_sb;
            if (pre_sb > 0u) {
                final_graph.simplify_until_converged(mode, 8, /*post_pe=*/false, final_eff_tip_read_len);
                rps.incremental_rebuild(
                    final_graph, snap, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;
            }
        }

        std::cout << "[Stage] Multi-bubble haplotype phasing...\n" << std::flush;
        {
            GraphSnapshot snap = GraphSnapshot::capture(final_graph);
            phased_bubble_sites = HaplotypeBubblePhaser::phase_bubble_chains(
                final_graph, rps, mode
            );
            if (phased_bubble_sites > 0) {
                final_graph.clip_tips(mode, final_eff_tip_read_len);
                final_graph.contract_linear_paths();
                rps.incremental_rebuild(
                    final_graph, snap, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;
            }
        }

        // Post-phasing bounded superbubble cleanup + second phasing round to resolve newly exposed chains
        {
            GraphSnapshot snap = GraphSnapshot::capture(final_graph);
            size_t sb_popped = final_graph.pop_superbubbles(mode, /*post_pe=*/true, rstats.mean_len);
            post_sb_total = sb_popped;
            if (sb_popped > 0u) {
                final_graph.simplify_until_converged(mode, 8, /*post_pe=*/false, rstats.mean_len);
                rps.incremental_rebuild(
                    final_graph, snap, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;

                GraphSnapshot snap2 = GraphSnapshot::capture(final_graph);
                size_t phased_round2 = HaplotypeBubblePhaser::phase_bubble_chains(
                    final_graph, rps, mode
                );
                if (phased_round2 > 0u) {
                    phased_bubble_sites += phased_round2;
                    final_graph.contract_linear_paths();
                    rps.incremental_rebuild(
                        final_graph, snap2, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                    );
                    final_ins = rps.ins;
                }
            }
        }

        // Wave 17.4c: Post-bubble / post-phasing dead-end closure pass closes newly exposed dead ends
        if (pre_sb_total > 0u || phased_bubble_sites > 0u || post_sb_total > 0u) {
            GraphSnapshot snap_sp = GraphSnapshot::capture(final_graph);
            size_t post_sp = DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
                final_graph, rps, pool.loaded ? &pool : nullptr, active_merged_ptr, threads, mode
            );
            if (post_sp > 0u) {
                deadend_bridges += post_sp;
                final_graph.contract_linear_paths();
                final_graph.clip_tips(mode, final_eff_tip_read_len);
                final_graph.contract_linear_paths();
                rps.incremental_rebuild(
                    final_graph, snap_sp, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;
            }
            GraphSnapshot snap_lg = GraphSnapshot::capture(final_graph);
            size_t post_lg = DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
                final_graph, rps, pool.loaded ? &pool : nullptr, active_merged_ptr, threads, mode
            );
            if (post_lg > 0u) {
                deadend_bridges += post_lg;
                final_graph.contract_linear_paths();
                final_graph.clip_tips(mode, final_eff_tip_read_len);
                final_graph.contract_linear_paths();
                rps.incremental_rebuild(
                    final_graph, snap_lg, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;
            }
            GraphSnapshot snap_ov = GraphSnapshot::capture(final_graph);
            size_t post_ov = DeadEndLocalAssembler::bridge_dead_ends_by_exact_overlap(
                final_graph, rps, mode
            );
            if (post_ov > 0u) {
                deadend_bridges += post_ov;
                final_graph.contract_linear_paths();
                rps.incremental_rebuild(
                    final_graph, snap_ov, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;
            }
            GraphSnapshot snap_ph = GraphSnapshot::capture(final_graph);
            size_t post_ph = DeadEndLocalAssembler::bridge_dead_ends_by_pe_phasing_consensus(
                final_graph, rps, pool.loaded ? &pool : nullptr, active_merged_ptr, threads, mode
            );
            if (post_ph > 0u) {
                deadend_bridges += post_ph;
                final_graph.contract_linear_paths();
                final_graph.clip_tips(mode, final_eff_tip_read_len);
                final_graph.contract_linear_paths();
                rps.incremental_rebuild(
                    final_graph, snap_ph, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;
            }
        }

        // Optional metagenome consensus backbone mode: export lossless variant GFA before collapsing isolated >=98% bubbles
        if ((mode == "metagenome" || mode == "meta") && meta_consensus) {
            GraphSnapshot snap_mc = GraphSnapshot::capture(final_graph);
            meta_bubbles_collapsed = HaplotypeBubblePhaser::collapse_unphasable_meta_bubbles(
                final_graph, strain_variants_gfa, rstats.mean_len
            );
            if (meta_bubbles_collapsed > 0u) {
                std::cout << "[Stage] Meta consensus backbone: collapsed_bubbles=" << meta_bubbles_collapsed << "\n" << std::flush;
                rps.incremental_rebuild(
                    final_graph, snap_mc, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr, active_merged_ptr
                );
                final_ins = rps.ins;
            }
        }

        // Export complete GFA v1 before ExSpander alters graph adjacency (for Wave 5D Hybrid threading)
        if (!out_gfa.empty()) {
            final_graph.write_gfa(out_gfa, rstats.mean_len);
        }

        std::cout << "[Stage] Repeat resolution (ExSpander)...\n" << std::flush;
        rep = ExSpanderPathResolver::resolve(final_graph, rps, mode, threads);
    } // release ReadPathStore before post-PE dedup

    // Compute exact effective physical depth scale before releasing merged_pool
    const double final_depth_scale = compute_phys_depth_scale(
        last_executed_k,
        rstats.mean_len,
        pool.loaded ? &pool : nullptr,
        (merged_pool.size() > 0u) ? &merged_pool : nullptr,
        /*include_merged=*/should_use_merged_in_tier(last_executed_k, rstats.mean_len, (merged_pool.size() > 0u) ? &merged_pool : nullptr),
        p75_merged_len
    );

    // Release merged_pool after ReadPathStore / ExSpander finishes
    merged_pool.packed_bases.clear();
    merged_pool.packed_bases.shrink_to_fit();
    merged_pool.base_offsets.clear();
    merged_pool.base_offsets.shrink_to_fit();
    merged_pool.pair_to_merged.clear();
    merged_pool.pair_to_merged.shrink_to_fit();
    merged_pool.periodic_ambig.clear();
    merged_pool.periodic_ambig.shrink_to_fit();

    std::cout << "[Stage] Cross-tier rescue & circularization...\n" << std::flush;
    auto final_unitigs = final_graph.collect_active_unitigs();

    // Preserve 237 bp single-SNP substrain branches: only deduplicate near-exact containment on main graph
    final_unitigs = dedup_strict_containment(std::move(final_unitigs), 0.9995);

    // Conservative cross-tier rescue using unified physical-depth thresholds (avoids high-k valley skew on low-k priors)
    bool is_meta_mode = (mode == "metagenome" || mode == "meta");
    double hist_min_phys = 5.0;
    double ptf_min_cov = prior_to_final_min_cov;
    if (!all_stats.empty()) {
        const SnrEstimate& last_snr = all_stats.back().snr;
        if (!is_meta_mode) {
            double stat_floor_k = last_snr.has_clear_valley
                ? static_cast<double>(std::max<int>(static_cast<int>(last_snr.min_cov), last_snr.valley))
                : static_cast<double>(last_snr.min_cov);
            double stat_floor_phys = stat_floor_k * final_depth_scale;
            hist_min_phys = std::max(5.0, stat_floor_phys);
            if (prior_to_final_k > 0) {
                ptf_min_cov = std::max(prior_to_final_min_cov, phys_depth_to_kmer_cov(stat_floor_phys, rstats.mean_len, prior_to_final_k));
            }
        } else if (last_snr.has_clear_valley && last_snr.valley > 20) {
            double meta_floor_phys = static_cast<double>(last_snr.min_cov) * final_depth_scale;
            hist_min_phys = std::max(5.0, meta_floor_phys);
            if (prior_to_final_k > 0) {
                ptf_min_cov = std::max(prior_to_final_min_cov, phys_depth_to_kmer_cov(meta_floor_phys, rstats.mean_len, prior_to_final_k));
            }
        }
    }

    size_t rescued_count = 0;
    if (!prior_to_final_unitigs.empty() && prior_to_final_k > 0) {
        rescued_count += supplement_uncovered_prior(
            final_unitigs, prior_to_final_unitigs, prior_to_final_k, ptf_min_cov, 150, !is_meta_mode
        );
    }
    if (!historical_long_priors.empty()) {
        std::vector<Unitig> hist_filtered;
        hist_filtered.reserve(historical_long_priors.size());
        for (const auto& pu : historical_long_priors) {
            const double phys_d = kmer_cov_to_phys_depth(pu.u.cov, rstats.mean_len, pu.src_k);
            if (phys_d >= hist_min_phys) {
                hist_filtered.push_back(pu.u);
            }
        }
        // Prefer longer and higher-coverage historical unitigs first; deduplicated by k-mer coverage check
        std::sort(hist_filtered.begin(), hist_filtered.end(), [](const Unitig& a, const Unitig& b) {
            if (a.seq.size() != b.seq.size()) return a.seq.size() > b.seq.size();
            return a.cov > b.cov;
        });
        if (!hist_filtered.empty()) {
            rescued_count += supplement_uncovered_prior(
                final_unitigs, hist_filtered, 25, 2.0, 500, !is_meta_mode
            );
        }
    }

    // Only apply 0.9995 dedup if cross-tier rescued priors were appended
    if (rescued_count > 0) {
        final_unitigs = dedup_strict_containment(std::move(final_unitigs), 0.9995);
    }

    // Post-assembly self-overlap + outward FR PE circularization verifier (also closes rescued priors)
    pe_circularized = verify_and_close_circular_contigs(
        final_unitigs, last_executed_k, pool.loaded ? &pool : nullptr, fq1, fq2, max_pairs, threads, final_ins
    );

    // Wave 5B/6A/16: Restore EC-rewritten Q>=28 original bases before pileup polishing
    // (prevents low-coverage single-strand systematic errors from polluting final consensus).
    size_t snps_polished = 0;
    size_t indels_polished = 0;
    if (pool.loaded && !final_unitigs.empty()) {
        if (!ec_hq_orig_bases.empty()) {
            size_t restored_hq = restore_high_q_orig_bases(pool, ec_hq_orig_bases, ec_indel_slots);
            ec_hq_orig_bases.clear();
            ec_hq_orig_bases.shrink_to_fit();
            ec_indel_slots.clear();
            ec_indel_slots.shrink_to_fit();
            std::cout << "[Stage] Restored Q>=28 orig bases for polishing: count=" << restored_hq << "\n" << std::flush;
        }
        std::cout << "[Stage] Final contig pileup polishing...\n" << std::flush;
        auto pol_rep = ContigPolisher::polish_contigs(final_unitigs, pool, threads, 25, /*allow_indel=*/true, mode);
        snps_polished = pol_rep.snps_corrected;
        indels_polished = pol_rep.indels_corrected;
        std::cout << "[Stage] Polishing done: snps_fixed=" << pol_rep.snps_corrected
                  << " indels_fixed=" << pol_rep.indels_corrected
                  << " mapped_reads=" << pol_rep.mapped_reads
                  << " time=" << std::fixed << std::setprecision(2) << pol_rep.elapsed_sec << "s\n" << std::flush;
    }

    // Filter ultra-short fragments unless circular
    size_t min_out_len = (mode == "metagenome" || mode == "meta") ? 150 : 120;
    std::vector<Unitig> filtered;
    filtered.reserve(final_unitigs.size());
    for (auto& u : final_unitigs) {
        if (u.is_circular || u.seq.size() >= min_out_len) {
            filtered.push_back(std::move(u));
        }
    }
    final_unitigs.swap(filtered);

    // Sort by length descending, then coverage descending
    std::sort(final_unitigs.begin(), final_unitigs.end(), [](const Unitig& a, const Unitig& b) {
        if (a.seq.size() != b.seq.size()) return a.seq.size() > b.seq.size();
        return a.cov > b.cov;
    });

    // Optional N-gap PE scaffolding (disabled by default to keep strict 0-N contigs)
    GapScaffoldReport scaf_rep;
    std::vector<Unitig> scaffold_unitigs;
    if (scaffold_gaps && final_unitigs.size() > 1u) {
        std::cout << "[Stage] PE gap scaffolding...\n" << std::flush;
        scaf_rep = scaffold_contigs_with_pe_gaps(
            final_unitigs, pool.loaded ? &pool : nullptr, fq1, fq2, max_pairs, threads, final_ins, mode, scaffold_unitigs
        );
        std::sort(scaffold_unitigs.begin(), scaffold_unitigs.end(), [](const Unitig& a, const Unitig& b) {
            if (a.seq.size() != b.seq.size()) return a.seq.size() > b.seq.size();
            return a.cov > b.cov;
        });
        std::cout << "[Stage] PE gap scaffolding done: joins=" << scaf_rep.joins
                  << " total_n=" << scaf_rep.total_n_bases
                  << " contigs=" << scaf_rep.contigs_before
                  << " -> " << scaf_rep.scaffolds_after << "\n" << std::flush;
    }

    const int final_k = last_executed_k;
    const auto& primary_out = (scaffold_gaps && !scaffold_unitigs.empty() && out_scaffolds.empty())
        ? scaffold_unitigs
        : final_unitigs;
    write_fasta(out_fasta, primary_out, rstats.mean_len, final_k, final_depth_scale);
    if (scaffold_gaps && !out_scaffolds.empty()) {
        write_fasta(out_scaffolds, scaffold_unitigs.empty() ? final_unitigs : scaffold_unitigs, rstats.mean_len, final_k, final_depth_scale);
    }
    write_repeat_json(out_repeat, rep);

    auto t_end = std::chrono::steady_clock::now();
    double total_sec = std::chrono::duration<double>(t_end - t_start).count();
    write_manifest_json(
        out_manifest, fq1, fq2, out_fasta, mode, threads, max_pairs,
        rstats, all_stats, rep, primary_out, final_k, rescued_count,
        deadend_bridges, phased_bubble_sites, pe_circularized,
        ec_bases_corrected, pe_pairs_merged, snps_polished, indels_polished,
        scaffold_gaps, scaf_rep.joins, scaf_rep.total_n_bases,
        meta_consensus, meta_bubbles_collapsed, total_sec, final_depth_scale
    );

    uint64_t total_bp = 0;
    size_t n_circ = 0;
    for (const auto& u : primary_out) {
        total_bp += u.seq.size();
        if (u.is_circular) n_circ++;
    }
    std::cout << "[NGCS v2] mode=" << mode
              << " threads=" << threads
              << " read_p90=" << rstats.p90_len
              << " contigs=" << primary_out.size()
              << " total_bp=" << total_bp
              << " n50=" << compute_n50(primary_out)
              << " circular=" << n_circ
              << " repeat_status=" << rep.status
              << " time=" << std::fixed << std::setprecision(3) << total_sec << "s\n";
    return 0;
}
