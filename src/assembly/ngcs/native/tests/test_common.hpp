// -*- coding: utf-8 -*-
#ifndef NGCS_TEST_COMMON_HPP
#define NGCS_TEST_COMMON_HPP

#include <algorithm>
#include <cassert>
#include <chrono> // IWYU pragma: export
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <random>
#include <sstream>
#include <string>
#include <vector>

#include "../compact_dbg_v2.hpp" // IWYU pragma: export
#include "../read_ec_merger.hpp" // IWYU pragma: export
#include "../read_path_index.hpp" // IWYU pragma: export
#include "../path_expander_phasing.hpp" // IWYU pragma: export
#include "../contig_polisher.hpp" // IWYU pragma: export

using namespace ngcs_v2;
namespace fs = std::filesystem;

namespace ngcs_test {

extern std::string g_engine_bin;

inline std::string resolve_engine_bin(const char* argv0) {
    if (const char* env_bin = std::getenv("NGCS_TEST_ENGINE_BIN")) {
        if (*env_bin) return std::string(env_bin);
    }
    fs::path self_dir = fs::path(argv0).parent_path();
    fs::path cand = self_dir / "ngcs_cxx_engine";
    if (fs::exists(cand)) return cand.string();
    fs::path cand_exe = self_dir / "ngcs_cxx_engine.exe";
    if (fs::exists(cand_exe)) return cand_exe.string();
    return "./ngcs_cxx_engine";
}

#define ENGINE_BIN g_engine_bin
inline std::string resolve_test_tmp_dir() {
    std::error_code ec;
    fs::path base = fs::temp_directory_path(ec);
    if (ec || base.empty()) {
        base = fs::path("/tmp");
    }
    return (base / "ngcs_cxx_unit_tests").generic_string();
}
inline const std::string TMP_DIR = resolve_test_tmp_dir();

struct FastaRec {
    std::string header;
    std::string seq;
    size_t length = 0;
    double cov = 0.0;
    bool circular = false;
};

inline char rand_base(std::mt19937_64& rng, double gc_prob = 0.50) {
    std::uniform_real_distribution<double> u(0.0, 1.0);
    double p = u(rng);
    double at_half = (1.0 - gc_prob) * 0.5;
    double gc_half = gc_prob * 0.5;
    if (p < at_half) return 'A';
    if (p < 2.0 * at_half) return 'T';
    if (p < 2.0 * at_half + gc_half) return 'C';
    return 'G';
}

inline std::string make_random_dna(size_t len, std::mt19937_64& rng, double gc_prob = 0.50) {
    std::string s;
    s.reserve(len);
    for (size_t i = 0; i < len; ++i) s.push_back(rand_base(rng, gc_prob));
    return s;
}

inline char mutate_base(char orig, std::mt19937_64& rng) {
    static const char BASES[4] = {'A', 'C', 'G', 'T'};
    std::uniform_int_distribution<int> d(0, 2);
    int idx = d(rng);
    int c = 0;
    for (int i = 0; i < 4; ++i) {
        if (BASES[i] == orig) continue;
        if (c == idx) return BASES[i];
        c++;
    }
    return 'A';
}

inline void simulate_pe_reads(
    const std::string& ref,
    bool circular,
    double coverage,
    int read_len,
    double insert_mean,
    double insert_std,
    double err_rate,
    std::mt19937_64& rng,
    std::ofstream& r1,
    std::ofstream& r2,
    const std::string& prefix,
    size_t& id_counter,
    bool inject_n = false
) {
    size_t L = ref.size();
    size_t n_pairs = static_cast<size_t>(std::round(coverage * static_cast<double>(L) / (2.0 * read_len)));
    std::normal_distribution<double> ins_dist(insert_mean, insert_std);
    std::uniform_real_distribution<double> u01(0.0, 1.0);
    std::uniform_int_distribution<size_t> pos_dist(0, L - 1);

    auto extract_sub = [&](size_t start, int len) -> std::string {
        std::string s;
        s.reserve(static_cast<size_t>(len));
        for (int i = 0; i < len; ++i) {
            size_t idx = circular ? ((start + static_cast<size_t>(i)) % L) : (start + static_cast<size_t>(i));
            s.push_back(ref[idx]);
        }
        return s;
    };

    auto apply_err = [&](std::string& s) {
        for (size_t i = 0; i < s.size(); ++i) {
            if (u01(rng) < err_rate) s[i] = mutate_base(s[i], rng);
        }
        if (inject_n && u01(rng) < 0.05 && s.size() > 80) {
            s[s.size() / 2] = 'N';
        }
    };

    std::string qual(static_cast<size_t>(read_len), 'I');
    const size_t max_ins_cap = std::max<size_t>(1500u, static_cast<size_t>(std::ceil(insert_mean + 5.0 * insert_std)));
    for (size_t i = 0; i < n_pairs; ++i) {
        int ins = static_cast<int>(std::round(ins_dist(rng)));
        ins = std::clamp(ins, read_len + 10, static_cast<int>(circular ? std::min<size_t>(L - 10, max_ins_cap) : std::min<size_t>(L, max_ins_cap)));
        size_t start = 0;
        if (circular) {
            start = pos_dist(rng);
        } else {
            if (L <= static_cast<size_t>(ins)) continue;
            std::uniform_int_distribution<size_t> lin_pos(0, L - static_cast<size_t>(ins));
            start = lin_pos(rng);
        }
        std::string frag = extract_sub(start, ins);
        std::string s1 = frag.substr(0, static_cast<size_t>(read_len));
        std::string s2 = rev_comp_str(frag.substr(static_cast<size_t>(ins - read_len), static_cast<size_t>(read_len)));
        apply_err(s1);
        apply_err(s2);
        // Randomly swap strand (standard Illumina)
        if (u01(rng) < 0.5) std::swap(s1, s2);
        size_t rid = ++id_counter;
        r1 << "@" << prefix << "_" << rid << "/1\n" << s1 << "\n+\n" << qual << "\n";
        r2 << "@" << prefix << "_" << rid << "/2\n" << s2 << "\n+\n" << qual << "\n";
    }
}

inline std::vector<FastaRec> read_fasta(const std::string& path) {
    std::vector<FastaRec> recs;
    std::ifstream ifs(path);
    std::string line;
    FastaRec cur;
    bool has = false;
    while (std::getline(ifs, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        if (line[0] == '>') {
            if (has) recs.push_back(std::move(cur));
            cur = FastaRec{};
            cur.header = line.substr(1);
            cur.circular = (cur.header.find("circular=true") != std::string::npos);
            has = true;
        } else if (has) {
            cur.seq += line;
        }
    }
    if (has) recs.push_back(std::move(cur));
    for (auto& r : recs) r.length = r.seq.size();
    return recs;
}

inline std::string read_text_file(const std::string& path) {
    std::ifstream ifs(path);
    std::ostringstream oss;
    oss << ifs.rdbuf();
    return oss.str();
}

inline bool exact_circular_match(const std::string& ref, const std::string& q) {
    if (ref.size() != q.size()) return false;
    std::string dbl = ref + ref;
    if (dbl.find(q) != std::string::npos) return true;
    std::string rq = rev_comp_str(q);
    return (dbl.find(rq) != std::string::npos);
}

inline bool is_exact_subseq_of(const std::string& contig, const std::string& ref, bool circular) {
    std::string hay = circular ? (ref + ref) : ref;
    if (hay.find(contig) != std::string::npos) return true;
    return hay.find(rev_comp_str(contig)) != std::string::npos;
}

inline double best_kmer_containment(const std::string& ref, const std::vector<FastaRec>& contigs, int k = 25) {
    KmerCodec<uint64_t> codec(k);
    FlatRobinHoodMap<uint64_t, uint8_t> kmset(16384, 0.72f);
    for (const auto& c : contigs) {
        std::string s = c.circular ? (c.seq + c.seq.substr(0, std::min<size_t>(c.seq.size(), k - 1))) : c.seq;
        for (size_t i = 0; i + k <= s.size(); ++i) {
            uint64_t km = 0;
            if (codec.encode(s, i, km)) kmset.set(codec.canonical(km), 1u);
        }
    }
    size_t tot = 0, hit = 0;
    for (size_t i = 0; i + k <= ref.size(); ++i) {
        uint64_t km = 0;
        if (codec.encode(ref, i, km)) {
            tot++;
            if (kmset.find(codec.canonical(km)) != nullptr) hit++;
        }
    }
    return tot == 0 ? 0.0 : static_cast<double>(hit) / static_cast<double>(tot);
}

// Compute fraction of unique 25-mers in ref_a (absent from ref_b) recovered in contigs
inline double unique_kmer_recovery(const std::string& ref_a, const std::string& ref_b, const std::vector<FastaRec>& contigs, int k = 25) {
    KmerCodec<uint64_t> codec(k);
    FlatRobinHoodMap<uint64_t, uint8_t> b_set(16384, 0.72f);
    for (size_t i = 0; i + k <= ref_b.size(); ++i) {
        uint64_t km = 0;
        if (codec.encode(ref_b, i, km)) b_set.set(codec.canonical(km), 1u);
    }
    FlatRobinHoodMap<uint64_t, uint8_t> c_set(16384, 0.72f);
    for (const auto& c : contigs) {
        std::string s = c.circular ? (c.seq + c.seq.substr(0, std::min<size_t>(c.seq.size(), k - 1))) : c.seq;
        for (size_t i = 0; i + k <= s.size(); ++i) {
            uint64_t km = 0;
            if (codec.encode(s, i, km)) c_set.set(codec.canonical(km), 1u);
        }
    }
    size_t tot = 0, hit = 0;
    for (size_t i = 0; i + k <= ref_a.size(); ++i) {
        uint64_t km = 0;
        if (codec.encode(ref_a, i, km)) {
            uint64_t ck = codec.canonical(km);
            if (b_set.find(ck) == nullptr) {
                tot++;
                if (c_set.find(ck) != nullptr) hit++;
            }
        }
    }
    return tot == 0 ? 0.0 : static_cast<double>(hit) / static_cast<double>(tot);
}

inline int run_engine(
    const std::string& r1,
    const std::string& r2,
    const std::string& out_fa,
    const std::string& k_tiers,
    const std::string& mode,
    const std::string& out_manifest,
    const std::string& out_repeat
) {
    std::string cmd = "\"" + ENGINE_BIN + "\" \"" + r1 + "\" \"" + r2 + "\" \"" + out_fa + "\" 8 0 \"" +
                      k_tiers + "\" \"" + mode + "\" \"" + out_manifest + "\" \"" + out_repeat + "\"";
    return std::system(cmd.c_str());
}

inline double parse_header_double(const std::string& header, const std::string& key) {
    std::string pat = key + "=";
    size_t pos = header.find(pat);
    assert(pos != std::string::npos);
    size_t start = pos + pat.size();
    size_t end = header.find_first_of(" \t\r\n", start);
    std::string val = header.substr(start, end == std::string::npos ? std::string::npos : (end - start));
    return std::stod(val);
}

inline double parse_json_double(const std::string& json, const std::string& key) {
    std::string pat = "\"" + key + "\":";
    size_t pos = json.find(pat);
    assert(pos != std::string::npos);
    size_t start = pos + pat.size();
    while (start < json.size() && (json[start] == ' ' || json[start] == '\t')) start++;
    size_t end = json.find_first_of(",\n\r}", start);
    std::string val = json.substr(start, end == std::string::npos ? std::string::npos : (end - start));
    return std::stod(val);
}


void test_0_codecs_and_snr();
void test_1_circular_plasmid();
void test_2_resolvable_repeat_200bp();
void test_3_unresolvable_repeat_800bp();
void test_4_dual_substrains_98_8();
void test_5_prophage_65_identity();
void test_6_fastq_n_and_no_trailing_nl();
void test_7_high_gc_72();
void test_8_high_depth_histogram_and_snr();
void test_9_ultra_high_depth_phage();
void test_10_contract_direction_and_perf();
void test_11_pop_bubbles_paralog_and_batch();
void test_12_packed_pool_and_bloom_filter();
void test_13_physical_depth_conversion();
void test_14_high_depth_phage_meta_06pct();
void test_15_multiround_pe_110bp_and_ik31_guard();
void test_16_low_depth_mercy_and_prior_cov();
void test_17_plasmid_spike_guard_and_high_k_skip();
void test_18_bloom_low_depth_snr_and_meta_inversion();
void test_19_prior_edge_projection_and_1x_deadend_mercy();
void test_20_meta_weak_bridge_and_safe_dedup();
void test_21_read_path_store_no_overlap_blindspot();
void test_22_haplotype_bubble_phasing_chain();
void test_23_exspander_imperfect_inverted_tandem_and_chimera_guard();
void test_24_deadend_local_assembly_and_pe_circularization();
void test_25_exspander_single_copy_and_unbalanced_haplotype_guard();
void test_26_bloom_1x_histogram_subtraction();
void test_27_pop_bubbles_physical_depth_k119();
void test_28_deadend_self_loop_and_negative_overlap();
void test_29_circularizer_overlap_and_high_depth_cap();
void test_30_uint512_and_shift_left_pair();
void test_31_read_ec_and_pe_overlap_merger();
void test_32_pop_superbubbles_direct_edge();
void test_33_exspander_independent_bwd_fwd_and_9bp_circular();
void test_34_contig_polisher_and_write_gfa();
void test_35_high_depth_isolate_noise_cleanup();
void test_36_unified_ml_circularization_0_3_9_and_linear();
void test_37_cross_scale_spectral_valley_poisson_3sigma();
void test_38_mercy_deadend_spectral_valley_guard();
void test_39_compound_deadend_subtree_clipping();
void test_40_superbubble_large_indel_error_and_guards();
void test_41_long_single_copy_backbone_and_direct_vote();
void test_42_repeat_report_diagnostics_populated();
void test_43_matepair_insert_dist_and_16_postings();
void test_44_contig_polisher_strand_bias_and_short_indel();
void test_45_ec_double_error_sys_error_and_indel_merge();
void test_46_integer_copy_flow_and_3copy_repeat();
void test_47_optional_pe_gap_scaffolding();
void test_48_merged_pe_k127_k141_repeat_resolution();
void test_49_low_merge_pe150_skips_dynamic_k127_k141();
void test_50_tandem_self_loop_ml_and_step1_seed_index();
void test_51_polisher_8bp_indel_and_merger_llr();
void test_52_readpool_2bit_n_bitmap_and_codec_shift_right();
void test_53_parallel_seed_index_and_incremental_rps();
void test_54_insert_area_and_exspander_cond_binomial_deep_hop();
void test_55_two_node_tandem_loop_resolution();
void test_56_composite_repeat_subgraph_and_chimera_guards();
void test_57_scaffold_repeat_mask_and_parallel_pool_io();
void test_58_uint192_and_ec_pigeonhole_skip25();
void test_59_merger_periodic_guard_and_rps_merged_slot();
void test_60_case1_no_false_sub3_and_shortcut_self_loop();
void test_61_phaser_mid_node_and_deg3_seam();
void test_62_circularizer_multi_plasmid_and_overhang_trim();
void test_63_cpp_polypolish_engine();
void test_64_merged_false_collapse_revert_guard();
void test_65_lossless_dual_view_deadend_and_2node_pe();
void test_66_stage_b_backbone_and_asymmetric_shared_llr();
void test_67_contig_polisher_circular_seam();
void test_68_polypolish_circular_pad_boundary_lowcov_paralog();
void test_69_internal_multi_chord_and_seam_symmetry_guard();
void test_70_meta_ec_strain_preservation_and_mercy_6x();
void test_71_phaser_dual_view_merged_and_ext_branch_guard();
void test_72_exspander_inverted_repeat_and_clone_evidence_sync();
void test_73_scaffolder_short_contig_midpoint_and_deadend_round2();
void test_74_polypolish_haplotype_guard_del_denom_circ_n();
void test_75_polypolish_edit_windows_incremental_equivalence();
void test_76_p05_adaptive_skip_and_unmerged_k_window_guard();
void test_77_adaptive_skip_and_pe250_dynamic_high_k();
void test_78_ec_local_lowq_indel_correction();
void test_79_deadend_local_dbg_extension();
void test_80_circularizer_stage3_gap_and_tail_reassembly();
void test_81_composite_mcmf_3x3_and_asymmetric();
void test_82_meta_consensus_dual_track_and_gfa();
void test_83_poisson_left_tail_min_cov_guard();
void test_84_mercy_low_peak_guard_and_high_depth_filter();
void test_85_low_cov_pe101_e2e_and_depth_scale();
void test_86_low_cov_and_sys_error_tip_clipping();
void test_87_anchor_walk_ec();
void test_88_spanning_read_deadend_bridge();
void test_89_clip_tips_merged_and_deadlocks();
void test_90_snr_low_expected_peak_guard();
void test_91_bilateral_weak_bridge_removal();
void test_92_spanning_raw_gap_mapped_and_exact_overlap();
void test_93_prior_projection_high_depth_chimera_seam_guard();
void test_wave16_local_read_graph_bridge();
void test_wave16_spanning_pe_dual_confirm();
void test_wave16_high_q_restore_and_polisher();
void test_wave16_next_k_resolvable_branch_gate();
void test_wave16_merged_pool_hist_refresh_and_mercy();
void test_wave16_deterministic_deadend_order();
void test_wave17_short_period_tandem_self_loop_decoupling();
void test_wave17_high_k_lw_net_gain_gate();
void test_wave17_contracted_cyclic_cluster_resolver();
void test_wave17_short_tip_mass_and_brush_deadend_bridging();
void test_wave17_closed_1in_1out_cyclic_cluster_ml();
void test_wave18_low_cov_1x_k21_purification();
void test_wave18_graph_guided_low_depth_ec();
void test_wave18_multiport_1loop_and_lowpeak_seam();
void test_wave19_merged_l1_tandem_spanning();
void test_wave19_2node_tandem_m0_and_guards();
void test_wave19_acyclic_composite_partial_decoupling();
void test_wave19_clone_origin_sub3_inheritance();
void test_wave19_pe_phasing_deadend_consensus();
void test_wave20_paralog_repeat_snp_bubble_protection();
void test_wave20_isolate_single_copy_vntr_bubble_convergence();
void test_wave20_composite_dag_direct_loop_port_and_guards();
void test_wave20_unanchored_repeat_sub3_and_high_copy_err_guards();

} // namespace ngcs_test

#endif // NGCS_TEST_COMMON_HPP
