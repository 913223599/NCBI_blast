// -*- coding: utf-8 -*-
// NGCS v2/v3/v4 C++20 Unit & Integration Test Runner (modularized under tests/)
#include "tests/test_common.hpp"

namespace ngcs_test {
std::string g_engine_bin;
} // namespace ngcs_test

int main(int argc, char* argv[]) {
    ngcs_test::g_engine_bin = ngcs_test::resolve_engine_bin(argc > 0 ? argv[0] : "./test_unitig_engine");
    fs::create_directories(ngcs_test::TMP_DIR);
    ngcs_test::test_0_codecs_and_snr();
    ngcs_test::test_1_circular_plasmid();
    ngcs_test::test_2_resolvable_repeat_200bp();
    ngcs_test::test_3_unresolvable_repeat_800bp();
    ngcs_test::test_4_dual_substrains_98_8();
    ngcs_test::test_5_prophage_65_identity();
    ngcs_test::test_6_fastq_n_and_no_trailing_nl();
    ngcs_test::test_7_high_gc_72();
    ngcs_test::test_8_high_depth_histogram_and_snr();
    ngcs_test::test_9_ultra_high_depth_phage();
    ngcs_test::test_10_contract_direction_and_perf();
    ngcs_test::test_11_pop_bubbles_paralog_and_batch();
    ngcs_test::test_12_packed_pool_and_bloom_filter();
    ngcs_test::test_13_physical_depth_conversion();
    ngcs_test::test_14_high_depth_phage_meta_06pct();
    ngcs_test::test_15_multiround_pe_110bp_and_ik31_guard();
    ngcs_test::test_16_low_depth_mercy_and_prior_cov();
    ngcs_test::test_17_plasmid_spike_guard_and_high_k_skip();
    ngcs_test::test_18_bloom_low_depth_snr_and_meta_inversion();
    ngcs_test::test_19_prior_edge_projection_and_1x_deadend_mercy();
    ngcs_test::test_20_meta_weak_bridge_and_safe_dedup();
    ngcs_test::test_21_read_path_store_no_overlap_blindspot();
    ngcs_test::test_22_haplotype_bubble_phasing_chain();
    ngcs_test::test_23_exspander_imperfect_inverted_tandem_and_chimera_guard();
    ngcs_test::test_24_deadend_local_assembly_and_pe_circularization();
    ngcs_test::test_25_exspander_single_copy_and_unbalanced_haplotype_guard();
    ngcs_test::test_26_bloom_1x_histogram_subtraction();
    ngcs_test::test_27_pop_bubbles_physical_depth_k119();
    ngcs_test::test_28_deadend_self_loop_and_negative_overlap();
    ngcs_test::test_29_circularizer_overlap_and_high_depth_cap();
    ngcs_test::test_30_uint512_and_shift_left_pair();
    ngcs_test::test_31_read_ec_and_pe_overlap_merger();
    ngcs_test::test_32_pop_superbubbles_direct_edge();
    ngcs_test::test_33_exspander_independent_bwd_fwd_and_9bp_circular();
    ngcs_test::test_34_contig_polisher_and_write_gfa();
    ngcs_test::test_35_high_depth_isolate_noise_cleanup();
    ngcs_test::test_36_unified_ml_circularization_0_3_9_and_linear();
    ngcs_test::test_37_cross_scale_spectral_valley_poisson_3sigma();
    ngcs_test::test_38_mercy_deadend_spectral_valley_guard();
    ngcs_test::test_39_compound_deadend_subtree_clipping();
    ngcs_test::test_40_superbubble_large_indel_error_and_guards();
    ngcs_test::test_41_long_single_copy_backbone_and_direct_vote();
    ngcs_test::test_42_repeat_report_diagnostics_populated();
    ngcs_test::test_43_matepair_insert_dist_and_16_postings();
    ngcs_test::test_44_contig_polisher_strand_bias_and_short_indel();
    ngcs_test::test_45_ec_double_error_sys_error_and_indel_merge();
    ngcs_test::test_46_integer_copy_flow_and_3copy_repeat();
    ngcs_test::test_47_optional_pe_gap_scaffolding();
    ngcs_test::test_48_merged_pe_k127_k141_repeat_resolution();
    ngcs_test::test_49_low_merge_pe150_skips_dynamic_k127_k141();
    ngcs_test::test_50_tandem_self_loop_ml_and_step1_seed_index();
    ngcs_test::test_51_polisher_8bp_indel_and_merger_llr();
    ngcs_test::test_52_readpool_2bit_n_bitmap_and_codec_shift_right();
    ngcs_test::test_53_parallel_seed_index_and_incremental_rps();
    ngcs_test::test_54_insert_area_and_exspander_cond_binomial_deep_hop();
    ngcs_test::test_55_two_node_tandem_loop_resolution();
    ngcs_test::test_56_composite_repeat_subgraph_and_chimera_guards();
    ngcs_test::test_57_scaffold_repeat_mask_and_parallel_pool_io();
    ngcs_test::test_58_uint192_and_ec_pigeonhole_skip25();
    ngcs_test::test_59_merger_periodic_guard_and_rps_merged_slot();
    ngcs_test::test_60_case1_no_false_sub3_and_shortcut_self_loop();
    ngcs_test::test_61_phaser_mid_node_and_deg3_seam();
    ngcs_test::test_62_circularizer_multi_plasmid_and_overhang_trim();
    ngcs_test::test_63_cpp_polypolish_engine();
    ngcs_test::test_64_merged_false_collapse_revert_guard();
    ngcs_test::test_65_lossless_dual_view_deadend_and_2node_pe();
    ngcs_test::test_66_stage_b_backbone_and_asymmetric_shared_llr();
    ngcs_test::test_67_contig_polisher_circular_seam();
    ngcs_test::test_68_polypolish_circular_pad_boundary_lowcov_paralog();
    ngcs_test::test_69_internal_multi_chord_and_seam_symmetry_guard();
    ngcs_test::test_70_meta_ec_strain_preservation_and_mercy_6x();
    ngcs_test::test_71_phaser_dual_view_merged_and_ext_branch_guard();
    ngcs_test::test_72_exspander_inverted_repeat_and_clone_evidence_sync();
    ngcs_test::test_73_scaffolder_short_contig_midpoint_and_deadend_round2();
    ngcs_test::test_74_polypolish_haplotype_guard_del_denom_circ_n();
    ngcs_test::test_75_polypolish_edit_windows_incremental_equivalence();
    ngcs_test::test_76_p05_adaptive_skip_and_unmerged_k_window_guard();
    ngcs_test::test_77_adaptive_skip_and_pe250_dynamic_high_k();
    ngcs_test::test_78_ec_local_lowq_indel_correction();
    ngcs_test::test_79_deadend_local_dbg_extension();
    ngcs_test::test_80_circularizer_stage3_gap_and_tail_reassembly();
    ngcs_test::test_81_composite_mcmf_3x3_and_asymmetric();
    ngcs_test::test_82_meta_consensus_dual_track_and_gfa();
    std::cout << "\n[ALL 83 TEST SUITES PASSED]\n";
    return 0;
}
