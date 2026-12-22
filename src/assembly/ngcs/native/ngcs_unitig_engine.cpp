// -*- coding: utf-8 -*-
// NGCS v2 Compacted Bidirected Unitig & In-Graph FR Repeat Resolution Engine
// CLI:
//   ngcs_cxx_engine_v2 <r1.fq[.gz]> <r2.fq[.gz]> <output.fasta>
//                      [threads] [max_pairs] [k_tiers] [mode]
//                      [out_manifest_json] [out_repeat_json]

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
#include "read_path_index.hpp"
#include "path_expander_phasing.hpp"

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
            if (v >= 15 && v <= 127) {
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

std::vector<int> filter_k_tiers_by_read_len(const std::vector<int>& raw_ks, int p90_len) {
    if (p90_len <= 0) return raw_ks;
    int max_allowed = p90_len - 15;
    if (max_allowed < 15) max_allowed = 15;
    if (max_allowed > 127) max_allowed = 127;

    std::vector<int> filtered;
    for (int k : raw_ks) {
        if (k <= max_allowed) filtered.push_back(k);
    }
    if (filtered.empty()) {
        int fallback = max_allowed;
        if (fallback % 2 == 0) fallback -= 1;
        fallback = std::clamp(fallback, 15, 127);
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
    SnrEstimate snr;
    size_t prior_raised_kmers = 0;
    size_t mercy_rescued_kmers = 0;
    size_t raw_unitigs = 0;
    size_t simplified_unitigs = 0;
    size_t circular_unitigs = 0;
    double elapsed_sec = 0.0;
};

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
    TierStats& stats
) {
    auto t0 = std::chrono::steady_clock::now();
    stats.k = k;

    std::vector<Unitig> raw_unitigs;
    {
        size_t bloom_bytes = 256ULL * 1024 * 1024;
        if (pool && pool->loaded) {
            bloom_bytes = std::clamp<size_t>(
                pool->total_bases / 2u,
                32ULL * 1024 * 1024,
                512ULL * 1024 * 1024
            );
        }
        CanonicalKmerTable<IntType> table(k, threads, 8192, bloom_bytes);
        if (pool && pool->loaded) {
            table.ingest_pool(*pool);
        } else {
            table.ingest_fastq_files(fq1, fq2, max_pairs);
        }
        stats.unique_canon_kmers = table.total_entries();

        auto hist = table.build_histogram();
        stats.snr = estimate_spectral_snr_valley(hist, mode, expected_peak);

        if (prev_graph != nullptr && prev_k > 0) {
            stats.prior_raised_kmers = inject_prior_graph(
                table, *prev_graph, prev_k, stats.snr.min_cov, prior_min_cov, mean_read_len, stats.snr.main_peak, mode
            );
        }

        // Low main-peak Mercy k-mer rescue + dead-end-guided 1x gap rescue (skip low k and ultra-high-depth tiers)
        if (k >= 77 && stats.snr.main_peak < 500) {
            if (mode != "metagenome" && mode != "meta") {
                stats.mercy_rescued_kmers = table.rescue_mercy_kmers(
                    fq1, fq2, max_pairs, stats.snr.min_cov, stats.snr, pool
                );
            }
            stats.mercy_rescued_kmers += table.rescue_deadend_1x_mercy_kmers(
                fq1, fq2, max_pairs, stats.snr.min_cov, mode, pool, stats.snr.main_peak
            );
        }

        raw_unitigs = table.extract_compacted_unitigs(stats.snr.min_cov);
        stats.raw_unitigs = raw_unitigs.size();
    } // destroy k-mer hash table & bloom filter before building unitig graph

    BidirectedUnitigGraph graph(k);
    graph.build_from_unitigs(std::move(raw_unitigs));
    // Defer aggressive bubble popping until after repeat resolution
    graph.simplify_until_converged(mode, 16, /*post_pe=*/false);
    if (is_final_tier) {
        graph.clean_short_isolated_noise(mode);
    } else if ((mode == "metagenome" || mode == "meta") && k <= 99 && stats.snr.main_peak >= 500) {
        graph.clean_high_depth_isolated_noise(stats.snr.main_peak);
    }
    graph.compact_active_nodes();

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
    TierStats& stats
) {
    if (k <= 32) {
        return run_single_tier<uint64_t>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, stats
        );
    } else if (k <= 64) {
        return run_single_tier<uint128_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, stats
        );
    } else {
        return run_single_tier<uint256_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, stats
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

inline double kmer_cov_to_phys_depth(double kmer_cov, double mean_read_len, int final_k) noexcept {
    if (mean_read_len <= 0.0) return kmer_cov;
    double denom = std::max(1.0, mean_read_len - static_cast<double>(final_k) + 1.0);
    return kmer_cov * mean_read_len / denom;
}

void write_fasta(
    const std::string& path,
    const std::vector<Unitig>& unitigs,
    double mean_read_len,
    int final_k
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
        double phys_depth = kmer_cov_to_phys_depth(u.cov, mean_read_len, final_k);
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
    double total_sec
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
    double avg_phys_depth = kmer_cov_to_phys_depth(avg_kmer_cov, rstats.mean_len, final_k);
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
        double phys_depth = kmer_cov_to_phys_depth(u.cov, rstats.mean_len, final_k);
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
    if (argc < 4) {
        std::cerr << "Usage: " << argv[0]
                  << " <r1.fq[.gz]> <r2.fq[.gz]> <output.fasta>"
                  << " [threads] [max_pairs] [k_tiers] [mode]"
                  << " [out_manifest_json] [out_repeat_json]\n";
        return 1;
    }

    auto t_start = std::chrono::steady_clock::now();

    std::string fq1 = argv[1];
    std::string fq2 = argv[2];
    if (fq2 == "-") fq2.clear();
    std::string out_fasta = argv[3];
    int user_threads = (argc > 4) ? std::stoi(argv[4]) : 0;
    size_t max_pairs = (argc > 5) ? static_cast<size_t>(std::stoull(argv[5])) : 0;
    std::string k_spec = (argc > 6 && std::string(argv[6]).size() > 0) ? argv[6] : "21,31,55,77,99,119";
    std::string mode = (argc > 7 && std::string(argv[7]).size() > 0) ? argv[7] : "isolate";
    std::string out_manifest = (argc > 8) ? argv[8] : "";
    std::string out_repeat = (argc > 9) ? argv[9] : "";

    int threads = resolve_threads(user_threads);
    omp_set_num_threads(threads);

    // Single-pass load into 4-bit packed memory pool when total bases <= 4.0 Gbp (~2.0 GB)
    std::cout << "[Stage] Loading reads into memory pool...\n" << std::flush;
    ReadPairPool pool = ReadPairPool::try_load(fq1, fq2, max_pairs, ReadPairPool::DEFAULT_MAX_TOTAL_BASES);
    ReadLengthStats rstats = pool.loaded
        ? pool.compute_length_stats(20000)
        : estimate_read_length_stats(fq1, fq2, max_pairs, 20000);
    if (rstats.total_reads == 0) {
        std::cerr << "[ERROR] No reads could be read from input FASTQ: " << fq1 << "\n";
        return 2;
    }

    auto raw_ks = parse_k_tiers(k_spec);
    auto ks = filter_k_tiers_by_read_len(raw_ks, rstats.p90_len);
    std::cout << "[Stage] Loaded reads: count=" << rstats.total_reads
              << " mean_len=" << std::fixed << std::setprecision(1) << rstats.mean_len
              << " p90_len=" << rstats.p90_len
              << " pool=" << (pool.loaded ? "memory" : "streaming")
              << " tiers=" << ks.size() << "\n" << std::flush;

    std::vector<TierStats> all_stats;
    std::vector<Unitig> prev_unitigs;
    std::vector<Unitig> prior_to_final_unitigs;
    std::vector<Unitig> historical_long_priors;
    int prev_k = 0;
    int prev_main_peak = 0;
    int prior_to_final_k = 0;
    double prev_min_cov = 2.0;
    double prior_to_final_min_cov = 2.0;
    int last_executed_k = ks.front();
    bool has_prev_graph = false;
    BidirectedUnitigGraph prev_graph(ks.front());
    BidirectedUnitigGraph final_graph(ks.back());

    for (size_t ti = 0; ti < ks.size(); ++ti) {
        int k = ks[ti];
        // Note: Do not early-stop k=119 based on global main_peak; in multi-strain metagenomes
        // abundant strains still rely on k=119 to merge <500 bp fragments into >=500 bp contigs.
        bool is_final_tier = (ti + 1 == ks.size());
        double expected_peak = (has_prev_graph && prev_main_peak > 0)
            ? predict_next_tier_depth(prev_k, k, prev_main_peak, rstats.mean_len)
            : 0.0;
        std::cout << "[Stage] K-mer tier " << (ti + 1) << "/" << ks.size()
                  << " (k=" << k << ") start...\n" << std::flush;
        TierStats ts;
        BidirectedUnitigGraph g = dispatch_tier(
            k, fq1, fq2, max_pairs, threads, mode,
            has_prev_graph ? &prev_graph : nullptr, prev_k, prev_min_cov, rstats.mean_len, expected_peak, is_final_tier,
            pool.loaded ? &pool : nullptr, ts
        );
        std::cout << "[Stage] K-mer tier " << (ti + 1) << "/" << ks.size()
                  << " (k=" << k << ") done: kmers=" << ts.unique_canon_kmers
                  << " min_cov=" << ts.snr.min_cov
                  << " peak=" << ts.snr.main_peak
                  << " unitigs=" << ts.simplified_unitigs
                  << " circular=" << ts.circular_unitigs
                  << " time=" << std::fixed << std::setprecision(2) << ts.elapsed_sec << "s\n" << std::flush;
        all_stats.push_back(ts);
        last_executed_k = k;

        prior_to_final_unitigs = prev_unitigs;
        prior_to_final_k = prev_k;
        prior_to_final_min_cov = prev_min_cov;

        if (!is_final_tier) {
            prev_unitigs = g.collect_active_unitigs();
            prev_k = k;
            prev_main_peak = ts.snr.main_peak;
            prev_min_cov = static_cast<double>(ts.snr.min_cov);
            // Retain high-confidence long unitigs across all prior tiers (len >= 500, cov >= 5.0)
            for (const auto& u : prev_unitigs) {
                if (u.active && u.seq.size() >= 500 && u.cov >= 5.0) {
                    historical_long_priors.push_back(u);
                }
            }
            prev_graph = std::move(g);
            has_prev_graph = true;
        } else {
            final_graph = std::move(g);
        }
    }
    prev_graph = BidirectedUnitigGraph(1); // release prior graph memory before PE resolution

    // NGCS v3: Full Read-to-Graph Path Store -> Local Dead-End Bridge -> Multi-Bubble Phasing -> exSPAnder
    size_t deadend_bridges = 0;
    size_t phased_bubble_sites = 0;
    size_t pe_circularized = 0;
    InsertDist final_ins;
    RepeatReport rep;

    {
        std::cout << "[Stage] Read path mapping (ReadPathStore) start...\n" << std::flush;
        ReadPathStore rps;
        rps.build(final_graph, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr);
        final_ins = rps.ins;

        std::cout << "[Stage] Dead-end local gap bridging...\n" << std::flush;
        deadend_bridges = DeadEndLocalAssembler::bridge_dead_ends(
            final_graph, rps, pool.loaded ? &pool : nullptr, threads, mode
        );
        if (deadend_bridges > 0) {
            final_graph.contract_linear_paths();
            rps.build(final_graph, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr);
            final_ins = rps.ins;
        }

        std::cout << "[Stage] Multi-bubble haplotype phasing...\n" << std::flush;
        phased_bubble_sites = HaplotypeBubblePhaser::phase_bubble_chains(
            final_graph, rps, mode
        );
        if (phased_bubble_sites > 0) {
            final_graph.contract_linear_paths();
            rps.build(final_graph, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr);
            final_ins = rps.ins;
        }

        // Pre-resolution bubble cleanup while graph adjacency is intact
        if (final_graph.pop_bubbles(mode, /*post_pe=*/true) > 0) {
            final_graph.contract_linear_paths();
            rps.build(final_graph, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr);
            final_ins = rps.ins;
        }

        std::cout << "[Stage] Repeat resolution (ExSpander)...\n" << std::flush;
        rep = ExSpanderPathResolver::resolve(final_graph, rps, mode, threads);
    } // release ReadPathStore before post-PE dedup

    std::cout << "[Stage] Circularization & cross-tier rescue...\n" << std::flush;
    auto final_unitigs = final_graph.collect_active_unitigs();

    // Post-assembly self-overlap + outward FR PE circularization verifier
    pe_circularized = verify_and_close_circular_contigs(
        final_unitigs, last_executed_k, pool.loaded ? &pool : nullptr, fq1, fq2, max_pairs, threads, final_ins
    );

    // Preserve 237 bp single-SNP substrain branches: only deduplicate near-exact containment on main graph
    final_unitigs = dedup_strict_containment(std::move(final_unitigs), 0.9995);

    // Conservative cross-tier rescue of truly uncovered unique sequences (relative peak guard prevents
    // ultra-high-depth phage runs from pulling back 10x background host/noise fragments)
    int max_main_peak = 0;
    for (const auto& ts : all_stats) max_main_peak = std::max(max_main_peak, ts.snr.main_peak);
    double final_mc = all_stats.empty() ? 2.0 : static_cast<double>(all_stats.back().snr.min_cov);
    bool is_meta_mode = (mode == "metagenome" || mode == "meta");
    double hist_min_cov = 5.0;
    double ptf_min_cov = prior_to_final_min_cov;
    if (max_main_peak >= 500) {
        double rel_floor = 0.02 * static_cast<double>(max_main_peak);
        hist_min_cov = std::max(5.0, rel_floor);
        ptf_min_cov = std::max(prior_to_final_min_cov, rel_floor);
    } else if (!is_meta_mode) {
        hist_min_cov = std::max(5.0, final_mc);
        ptf_min_cov = std::max(prior_to_final_min_cov, final_mc);
    }

    size_t rescued_count = 0;
    if (!prior_to_final_unitigs.empty() && prior_to_final_k > 0) {
        rescued_count += supplement_uncovered_prior(final_unitigs, prior_to_final_unitigs, prior_to_final_k, ptf_min_cov, 150);
    }
    if (!historical_long_priors.empty()) {
        // Prefer longer and higher-coverage historical unitigs first; deduplicated by k-mer coverage check
        std::sort(historical_long_priors.begin(), historical_long_priors.end(), [](const Unitig& a, const Unitig& b) {
            if (a.seq.size() != b.seq.size()) return a.seq.size() > b.seq.size();
            return a.cov > b.cov;
        });
        rescued_count += supplement_uncovered_prior(final_unitigs, historical_long_priors, 25, hist_min_cov, 500);
    }

    // Only apply 0.995 dedup if cross-tier rescued priors were appended
    if (rescued_count > 0) {
        final_unitigs = dedup_strict_containment(std::move(final_unitigs), 0.9995);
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

    const int final_k = last_executed_k;
    write_fasta(out_fasta, final_unitigs, rstats.mean_len, final_k);
    write_repeat_json(out_repeat, rep);

    auto t_end = std::chrono::steady_clock::now();
    double total_sec = std::chrono::duration<double>(t_end - t_start).count();
    write_manifest_json(
        out_manifest, fq1, fq2, out_fasta, mode, threads, max_pairs,
        rstats, all_stats, rep, final_unitigs, final_k, rescued_count,
        deadend_bridges, phased_bubble_sites, pe_circularized, total_sec
    );

    uint64_t total_bp = 0;
    size_t n_circ = 0;
    for (const auto& u : final_unitigs) {
        total_bp += u.seq.size();
        if (u.is_circular) n_circ++;
    }
    std::cout << "[NGCS v2] mode=" << mode
              << " threads=" << threads
              << " read_p90=" << rstats.p90_len
              << " contigs=" << final_unitigs.size()
              << " total_bp=" << total_bp
              << " n50=" << compute_n50(final_unitigs)
              << " circular=" << n_circ
              << " repeat_status=" << rep.status
              << " time=" << std::fixed << std::setprecision(3) << total_sec << "s\n";
    return 0;
}
