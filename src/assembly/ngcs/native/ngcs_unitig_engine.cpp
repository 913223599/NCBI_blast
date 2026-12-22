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
#include "read_path_index.hpp"
#include "path_expander_phasing.hpp"
#include "contig_polisher.hpp"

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
    SnrEstimate snr;
    size_t prior_raised_kmers = 0;
    size_t mercy_rescued_kmers = 0;
    size_t raw_unitigs = 0;
    size_t simplified_unitigs = 0;
    size_t circular_unitigs = 0;
    double elapsed_sec = 0.0;
};

inline double kmer_cov_to_phys_depth(double kmer_cov, double mean_read_len, int final_k) noexcept {
    if (mean_read_len <= 0.0) return kmer_cov;
    double denom = std::max(1.0, mean_read_len - static_cast<double>(final_k) + 1.0);
    return kmer_cov * mean_read_len / denom;
}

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

        // Inject merged FR pseudo-long reads ONLY after SNR histogram estimation (avoids double-count peak skew)
        if (k >= 77 && merged_pool != nullptr && merged_pool->size() > 0u) {
            table.ingest_merged_pool(*merged_pool);
        }

        if (prev_graph != nullptr && prev_k > 0) {
            stats.prior_raised_kmers = inject_prior_graph(
                table, *prev_graph, prev_k, stats.snr.min_cov, prior_min_cov, mean_read_len, stats.snr.main_peak, mode
            );
        }

        // Mercy k-mer rescue: classic mercy for low-peak non-meta; dead-end-guided 1x gap rescue with explosion guard
        if (k >= 77 && stats.snr.main_peak < 500 && mode != "metagenome" && mode != "meta") {
            stats.mercy_rescued_kmers = table.rescue_mercy_kmers(
                fq1, fq2, max_pairs, stats.snr.min_cov, stats.snr, pool
            );
        }
        if (k >= 77 || (k >= 55 && stats.snr.main_peak < 500 && stats.unique_canon_kmers < 8000000u)) {
            stats.mercy_rescued_kmers += table.rescue_deadend_1x_mercy_kmers(
                fq1, fq2, max_pairs, stats.snr.min_cov, mode, pool, stats.snr.main_peak, mean_read_len, &stats.snr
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
    }
    graph.clean_spectral_valley_isolated_noise(stats.snr, mode, mean_read_len);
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
    const MergeReport* merged_pool,
    TierStats& stats
) {
    if (k <= 32) {
        return run_single_tier<uint64_t>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, stats
        );
    } else if (k <= 64) {
        return run_single_tier<uint128_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, stats
        );
    } else if (k <= 128) {
        return run_single_tier<uint256_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, stats
        );
    } else {
        return run_single_tier<uint512_kmer>(
            k, fq1, fq2, max_pairs, threads, mode, prev_graph, prev_k, prior_min_cov, mean_read_len, expected_peak, is_final_tier, pool, merged_pool, stats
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
    size_t ec_bases_corrected,
    size_t pe_pairs_merged,
    size_t snps_polished,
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
    ofs << "  \"ec_bases_corrected\": " << ec_bases_corrected << ",\n";
    ofs << "  \"pe_pairs_merged\": " << pe_pairs_merged << ",\n";
    ofs << "  \"snps_polished\": " << snps_polished << ",\n";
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
                  << " [out_manifest_json] [out_repeat_json] [out_gfa]\n";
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
    std::string out_gfa = (argc > 10) ? argv[10] : "";

    int threads = resolve_threads(user_threads);
    omp_set_num_threads(threads);

    // Single-pass load into 4-bit quality-aware packed memory pool when total bases <= 4.0 Gbp (~2.0 GB)
    std::cout << "[Stage] Loading reads into memory pool...\n" << std::flush;
    ReadPairPool pool = ReadPairPool::try_load(fq1, fq2, max_pairs, ReadPairPool::DEFAULT_MAX_TOTAL_BASES);
    ReadLengthStats rstats = pool.loaded
        ? pool.compute_length_stats(20000)
        : estimate_read_length_stats(fq1, fq2, max_pairs, 20000);
    if (rstats.total_reads == 0) {
        std::cerr << "[ERROR] No reads could be read from input FASTQ: " << fq1 << "\n";
        return 2;
    }

    // Wave 5B: Lightweight quality-aware read error correction + non-destructive FR PE overlap merging
    size_t ec_bases_corrected = 0;
    size_t pe_pairs_merged = 0;
    int max_merged_len = 0;
    MergeReport merged_pool;
    if (pool.loaded) {
        std::cout << "[Stage] Quality-aware read error correction...\n" << std::flush;
        auto ec_rep = LightweightReadCorrector::correct_pool(pool, threads, 1024ULL * 1024 * 1024, mode);
        ec_bases_corrected = ec_rep.bases_corrected;
        std::cout << "[Stage] Read EC done: fixed_bases=" << ec_rep.bases_corrected
                  << " fixed_reads=" << ec_rep.reads_corrected
                  << " skipped=" << (ec_rep.skipped ? 1 : 0)
                  << " time=" << std::fixed << std::setprecision(2) << ec_rep.elapsed_sec << "s\n" << std::flush;

        if (pool.has_r2 && !fq2.empty()) {
            std::cout << "[Stage] PE overlap read merging...\n" << std::flush;
            merged_pool = PeOverlapMerger::merge_overlapping_pairs(pool, threads, 20, 0.015, 512ULL * 1024 * 1024);
            pe_pairs_merged = merged_pool.pairs_merged;
            if (merged_pool.size() > 0u) {
                size_t sample_n = std::min<size_t>(merged_pool.size(), 10000u);
                for (size_t i = 0; i < sample_n; ++i) {
                    int mlen = static_cast<int>(merged_pool.base_offsets[i + 1] - merged_pool.base_offsets[i]);
                    if (mlen > max_merged_len) max_merged_len = mlen;
                }
            }
            std::cout << "[Stage] PE merge done: merged=" << merged_pool.pairs_merged
                      << "/" << merged_pool.pairs_scanned
                      << " skipped=" << (merged_pool.skipped ? 1 : 0)
                      << " time=" << std::fixed << std::setprecision(2) << merged_pool.elapsed_sec << "s\n" << std::flush;
        }
    }

    auto raw_ks = parse_k_tiers(k_spec);
    auto ks = filter_k_tiers_by_read_len(raw_ks, rstats.p90_len, max_merged_len > 0 ? std::min(max_merged_len, rstats.p90_len + 80) : 0);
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
            pool.loaded ? &pool : nullptr,
            (merged_pool.size() > 0u) ? &merged_pool : nullptr,
            ts
        );
        // Metagenome mid-tier phasing (k=77) before projecting longer haplotype priors into k=99/119
        const bool is_meta_tier = (mode == "metagenome" || mode == "meta");
        if (is_meta_tier && k == 77 && !is_final_tier && g.nodes.size() <= 200000u) {
            ReadPathStore mid_rps;
            mid_rps.build(g, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr);
            size_t mid_phased = HaplotypeBubblePhaser::phase_at_mid_tier(g, mid_rps, mode);
            if (mid_phased > 0u) {
                g.contract_linear_paths();
                std::cout << "[Stage] Mid-tier phasing (k=77): phased_sites=" << mid_phased << "\n" << std::flush;
            }
        }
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
    merged_pool.packed_bases.clear();
    merged_pool.packed_bases.shrink_to_fit();
    merged_pool.base_offsets.clear();
    merged_pool.base_offsets.shrink_to_fit();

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

        // Post-phasing bounded superbubble cleanup (preserves >=0.55 paralog anchors & physical-depth substrains)
        size_t sb_popped = final_graph.pop_superbubbles(mode, /*post_pe=*/true, rstats.mean_len);
        if (sb_popped > 0u) {
            final_graph.simplify_until_converged(mode, 8, /*post_pe=*/false);
            rps.build(final_graph, fq1, fq2, max_pairs, threads, pool.loaded ? &pool : nullptr);
            final_ins = rps.ins;
        }

        // Export complete GFA v1 before ExSpander alters graph adjacency (for Wave 5D Hybrid threading)
        if (!out_gfa.empty()) {
            final_graph.write_gfa(out_gfa, rstats.mean_len);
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

    // Conservative cross-tier rescue derived from measured spectral valley & min_cov (no fixed peak jump)
    bool is_meta_mode = (mode == "metagenome" || mode == "meta");
    double hist_min_cov = 5.0;
    double ptf_min_cov = prior_to_final_min_cov;
    if (!all_stats.empty()) {
        const SnrEstimate& last_snr = all_stats.back().snr;
        if (!is_meta_mode) {
            double stat_floor = last_snr.has_clear_valley
                ? static_cast<double>(std::max<int>(static_cast<int>(last_snr.min_cov), last_snr.valley))
                : static_cast<double>(last_snr.min_cov);
            hist_min_cov = std::max(5.0, stat_floor);
            ptf_min_cov = std::max(prior_to_final_min_cov, stat_floor);
        } else if (last_snr.has_clear_valley && last_snr.valley > 20) {
            double meta_floor = static_cast<double>(last_snr.min_cov);
            hist_min_cov = std::max(5.0, meta_floor);
            ptf_min_cov = std::max(prior_to_final_min_cov, meta_floor);
        }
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

    // Only apply 0.9995 dedup if cross-tier rescued priors were appended
    if (rescued_count > 0) {
        final_unitigs = dedup_strict_containment(std::move(final_unitigs), 0.9995);
    }

    // Wave 5B: Lightweight double-strand unique pileup SNP polishing
    size_t snps_polished = 0;
    if (pool.loaded && !final_unitigs.empty()) {
        std::cout << "[Stage] Final contig pileup polishing...\n" << std::flush;
        auto pol_rep = ContigPolisher::polish_contigs(final_unitigs, pool, threads, 25);
        snps_polished = pol_rep.snps_corrected;
        std::cout << "[Stage] Polishing done: snps_fixed=" << pol_rep.snps_corrected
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

    const int final_k = last_executed_k;
    write_fasta(out_fasta, final_unitigs, rstats.mean_len, final_k);
    write_repeat_json(out_repeat, rep);

    auto t_end = std::chrono::steady_clock::now();
    double total_sec = std::chrono::duration<double>(t_end - t_start).count();
    write_manifest_json(
        out_manifest, fq1, fq2, out_fasta, mode, threads, max_pairs,
        rstats, all_stats, rep, final_unitigs, final_k, rescued_count,
        deadend_bridges, phased_bubble_sites, pe_circularized,
        ec_bases_corrected, pe_pairs_merged, snps_polished, total_sec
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
