// -*- coding: utf-8 -*-
#include "test_common.hpp"
#include "graph_guided_ec.hpp"

namespace ngcs_test {

// TEST 105: Wave 18.1 low-coverage tier-1 k=21 1x-retaining graph gate & topology purification
void test_wave18_low_cov_1x_k21_purification() {
    std::cout << "[TEST 105] Wave 18.1 low-cov k=21 1x-retaining gate & topology purification...\n";

    // Part A: Poisson-derived gate verification
    // 18.5x PE101 (85.6 Mbp, ec_peak_k25=12) -> MUST enable
    assert(should_use_low_cov_1x_k21("isolate", 21, false, 85600000ULL, 12u, 101.0) == true);
    // High-depth isolate (190x PE150, 1.04 Gbp, ec_peak_k25=160) -> MUST NOT enable
    assert(should_use_low_cov_1x_k21("isolate", 21, false, 1040000000ULL, 160u, 150.0) == false);
    // Moderate-high depth isolate (60x PE150, 300 Mbp, ec_peak_k25=50) -> MUST NOT enable
    assert(should_use_low_cov_1x_k21("isolate", 21, false, 300000000ULL, 50u, 150.0) == false);
    // Metagenome mode -> MUST NEVER enable
    assert(should_use_low_cov_1x_k21("metagenome", 21, false, 85600000ULL, 12u, 101.0) == false);
    // Higher k or has_prev_graph -> MUST NOT enable
    assert(should_use_low_cov_1x_k21("isolate", 31, true, 85600000ULL, 12u, 101.0) == false);

    // Part B: Topology purification on a 1x-retained k=21 graph
    // Ground truth: two 12x main trunks A(600bp) and B(600bp) connected ONLY by a 1x unique bridge U(45bp),
    // accompanied by:
    //   1) a 1x sequencing-error dead-end tip off A
    //   2) a 1x single-SNP error bubble on A -> {Main_mid(12x), Err_arm(1x)} -> A2
    //   3) a 1x isolated sequencing-error read island (101bp)
    //   4) a 1x chimeric cross-link between two high-coverage trunks with strong competing siblings on both ends
    constexpr int k = 21;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(180105);

    std::string seg_a1 = make_random_dna(300, rng);
    std::string ov_bub_l = seg_a1.substr(seg_a1.size() - ol);
    std::string mid_true = make_random_dna(25, rng);
    std::string mid_err = mid_true;
    mid_err[mid_err.size() / 2u] = mutate_base(mid_err[mid_err.size() / 2u], rng);
    std::string ov_bub_r = make_random_dna(ol, rng);
    std::string seg_a2 = ov_bub_r + make_random_dna(300, rng);
    std::string ov_br_l = seg_a2.substr(seg_a2.size() - ol);
    std::string br_body = make_random_dna(25, rng);
    std::string ov_br_r = make_random_dna(ol, rng);
    std::string seg_b = ov_br_r + make_random_dna(600, rng);

    std::string u_a1 = seg_a1;
    std::string u_mid_true = ov_bub_l + mid_true + ov_bub_r;
    std::string u_mid_err = ov_bub_l + mid_err + ov_bub_r;
    std::string u_a2 = seg_a2;
    std::string u_bridge_1x = ov_br_l + br_body + ov_br_r;
    std::string u_b = seg_b;
    std::string u_tip_1x = ov_br_l + make_random_dna(18, rng);
    std::string u_island_1x = make_random_dna(101, rng);

    // Second independent 12x chromosome C1 -> C2 plus a 1x chimeric cross-link from A1_end to C2_start
    std::string u_c1 = make_random_dna(500, rng);
    std::string ov_c = u_c1.substr(u_c1.size() - ol);
    std::string u_c2 = ov_c + make_random_dna(500, rng);
    std::string u_chimera_1x = ov_bub_l + make_random_dna(12, rng) + ov_c;

    std::string truth_ab = seg_a1 + mid_true + ov_bub_r + seg_a2.substr(ol) + br_body + ov_br_r + seg_b.substr(ol);
    std::string truth_c = u_c1 + u_c2.substr(ol);

    BidirectedUnitigGraph g(k);
    std::vector<Unitig> units = {
        Unitig{0, u_a1, 13.0, false, true},
        Unitig{1, u_mid_true, 12.0, false, true},
        Unitig{2, u_mid_err, 1.0, false, true},
        Unitig{3, u_a2, 13.0, false, true},
        Unitig{4, u_bridge_1x, 1.0, false, true},   // MUST survive & weld A <-> B!
        Unitig{5, u_b, 13.0, false, true},
        Unitig{6, u_tip_1x, 1.0, false, true},      // MUST be clipped
        Unitig{7, u_island_1x, 1.0, false, true},   // MUST be cleaned
        Unitig{8, u_c1, 13.0, false, true},
        Unitig{9, u_c2, 13.0, false, true},
        Unitig{10, u_chimera_1x, 1.0, false, true}, // MUST be removed (bilateral strong rivals)
    };
    g.build_from_unitigs(std::move(units));

    SnrEstimate snr;
    snr.min_cov = 3;
    snr.err_peak = 1;
    snr.main_peak = 13;
    snr.valley = 3;
    snr.has_clear_valley = true;

    size_t ops = g.purify_low_cov_1x_graph(snr, 101.0);
    g.compact_active_nodes();
    auto active = g.collect_active_unitigs();

    bool found_ab = false, found_c = false;
    for (const auto& u : active) {
        if (u.seq == truth_ab || u.seq == rev_comp_str(truth_ab)) found_ab = true;
        if (u.seq == truth_c || u.seq == rev_comp_str(truth_c)) found_c = true;
    }
    std::cout << "  purify ops=" << ops << " active=" << active.size()
              << " found_ab=" << found_ab << " found_c=" << found_c << "\n";
    assert(ops > 0u && active.size() == 2u && found_ab && found_c);
    std::cout << "  PASS (1x unique bridge preserved & welded; 1x tip/bubble/island/chimera purged)\n";
}

// TEST 106: Wave 18.2 graph-guided low-depth read error correction & dead-end gap bridging
void test_wave18_graph_guided_low_depth_ec() {
    std::cout << "[TEST 106] Wave 18.2 graph-guided low-depth EC & dead-end gap bridging...\n";
    constexpr int k = 21;
    std::mt19937_64 rng(180106);

    // Part A (Positive): Two 12x trunks A(500bp) and B(500bp) separated by a 10 bp gap.
    // The only 2 spanning reads across A..gap..B each have 2 mismatches (preventing k=21 assembly).
    // GraphGuidedCorrector must correct anchored mismatches AND emit the exact bridge sequence A_tail..B_head.
    std::string truth = make_random_dna(1010, rng);
    std::string sA = truth.substr(0, 500);
    std::string sB = truth.substr(510, 500);

    // Part B (Negative - repeat copy protection): Two identical 120bp paralog copies differing by 1 SNP at pos 60.
    // Reads from copy 2 must NEVER be overwritten to copy 1.
    std::string rep_base = make_random_dna(120, rng);
    std::string copy1 = make_random_dna(120, rng) + rep_base + make_random_dna(120, rng);
    std::string rep_alt = rep_base;
    rep_alt[60] = mutate_base(rep_alt[60], rng);
    std::string copy2 = make_random_dna(120, rng) + rep_alt + make_random_dna(120, rng);

    std::string r1p = TMP_DIR + "/t106_r1.fq";
    std::string r2p = TMP_DIR + "/t106_r2.fq";
    std::string noisy_read_on_a = sA.substr(150, 101);
    noisy_read_on_a[40] = mutate_base(noisy_read_on_a[40], rng);
    noisy_read_on_a[75] = mutate_base(noisy_read_on_a[75], rng);

    std::string span1 = truth.substr(455, 101);
    span1[15] = mutate_base(span1[15], rng); // mismatch inside A anchor flank
    std::string span2 = truth.substr(458, 101);
    span2[85] = mutate_base(span2[85], rng); // mismatch inside B anchor flank

    std::string sv_read = sA.substr(200, 101);
    for (int p : {20, 35, 50, 65, 80}) sv_read[static_cast<size_t>(p)] = mutate_base(sv_read[static_cast<size_t>(p)], rng);

    std::string rep_read = copy2.substr(125, 101); // entirely inside rep_alt (repeat region -> ambiguous 17-mers!)

    // Overlapping PE pair (50bp overlap on sA) whose R1 has 2 mismatches inside overlap:
    // fails PeOverlapMerger before graph-guided EC, succeeds cleanly after pool refresh.
    std::string ov_r1 = sA.substr(50, 101);
    ov_r1[65] = mutate_base(ov_r1[65], rng);
    ov_r1[85] = mutate_base(ov_r1[85], rng);
    std::string ov_r2 = rev_comp_str(sA.substr(101, 101));

    // Part C (Negative - collapsed multi-copy repeat & shared repeat flank protection):
    // 1) A collapsed 3x repeat node (cov=36 vs 12x single-copy) must never overwrite a 1-SNP paralog read.
    // 2) A read anchored on single-copy flank + extending into a 36bp shared repeat tail with 1 SNP
    //    must keep the repeat-tail SNP intact while still fixing errors inside the unique flank.
    std::string collapsed_rep = make_random_dna(180, rng);
    std::string collapsed_rep_read = collapsed_rep.substr(30, 101);
    collapsed_rep_read[50] = mutate_base(collapsed_rep_read[50], rng);

    std::string shared_rep36 = make_random_dna(36, rng);
    std::string s_flank_a = make_random_dna(220, rng) + shared_rep36;
    std::string s_flank_b = make_random_dna(220, rng) + shared_rep36;
    std::string flank_rep_read = s_flank_a.substr(s_flank_a.size() - 101, 101);
    // 1 error inside unique flank (pos 20) + 1 paralog SNP inside shared_rep36 (pos 85)
    flank_rep_read[20] = mutate_base(flank_rep_read[20], rng);
    const char rep_tail_snp = mutate_base(flank_rep_read[85], rng);
    flank_rep_read[85] = rep_tail_snp;

    {
        std::ofstream f1(r1p), f2(r2p);
        std::string q(101, 'I');
        auto write_pair = [&](int id, const std::string& r1, const std::string& r2) {
            f1 << "@r" << id << "/1\n" << r1 << "\n+\n" << q << "\n";
            f2 << "@r" << id << "/2\n" << r2 << "\n+\n" << q << "\n";
        };
        write_pair(0, noisy_read_on_a, rev_comp_str(sA.substr(280, 101)));
        write_pair(1, span1, rev_comp_str(sB.substr(150, 101)));
        write_pair(2, span2, rev_comp_str(sB.substr(180, 101)));
        write_pair(3, sv_read, rev_comp_str(sA.substr(330, 101)));
        write_pair(4, rep_read, rev_comp_str(copy2.substr(250, 101)));
        write_pair(5, ov_r1, ov_r2);
        write_pair(6, collapsed_rep_read, rev_comp_str(sA.substr(300, 101)));
        write_pair(7, flank_rep_read, rev_comp_str(s_flank_a.substr(20, 101)));
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    auto mp_before = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
    assert(mp_before.pair_to_merged[5] == UINT32_MAX);

    BidirectedUnitigGraph g(k);
    g.build_from_unitigs({
        Unitig{0, sA, 12.0, false, true},
        Unitig{1, sB, 12.0, false, true},
        Unitig{2, copy1, 12.0, false, true},
        Unitig{3, copy2, 12.0, false, true},
        Unitig{4, collapsed_rep, 36.0, false, true},
        Unitig{5, s_flank_a, 12.0, false, true},
        Unitig{6, s_flank_b, 12.0, false, true},
    });

    GraphEcReport rep = GraphGuidedCorrector::correct_and_bridge_from_graph(pool, g, 2, "isolate");
    std::string fixed0 = pool.decode_slot(0);
    std::string kept_sv = pool.decode_slot(6);
    std::string kept_rep = pool.decode_slot(8);
    std::string kept_collapsed = pool.decode_slot(12);
    std::string checked_flank_rep = pool.decode_slot(14);
    assert(kept_collapsed == collapsed_rep_read);
    assert(checked_flank_rep[20] == s_flank_a[s_flank_a.size() - 101 + 20]);
    assert(checked_flank_rep[85] == rep_tail_snp);
    auto mp_after = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
    assert(mp_after.pair_to_merged[5] != UINT32_MAX);
    std::string merged_ov;
    mp_after.decode_into(mp_after.pair_to_merged[5], merged_ov);
    assert(merged_ov == sA.substr(50, 152));
    pool.shrink_to_2bit_after_ec(2);

    bool bridge_matches_gap = false;
    std::string gap_sig = truth.substr(480, 50);
    std::string gap_sig_rc = rev_comp_str(gap_sig);
    for (const auto& bs : rep.bridge_seqs) {
        if (bs.find(gap_sig) != std::string::npos || bs.find(gap_sig_rc) != std::string::npos) {
            bridge_matches_gap = true;
            break;
        }
    }
    std::cout << "  bases_fixed=" << rep.bases_corrected << " reads_fixed=" << rep.reads_corrected
              << " bridges=" << rep.bridges_emitted << " gap_bridged=" << bridge_matches_gap << "\n";
    assert(fixed0 == sA.substr(150, 101));
    assert(bridge_matches_gap);
    assert(kept_sv == sv_read);
    assert(kept_rep == rep_read);

    // Negative: metagenome mode must be a complete no-op
    GraphEcReport rep_meta = GraphGuidedCorrector::correct_and_bridge_from_graph(pool, g, 2, "metagenome");
    assert(rep_meta.bases_corrected == 0u && rep_meta.bridges_emitted == 0u);
    std::cout << "  PASS (2-mm anchored read fixed, noisy dead-end gap bridged, repeat/SV/meta protected)\n";
}

// TEST 107: Wave 18.3 multi-port cyclic cluster 1-loop revisit & low-peak k=55->77 single-hop seam rescue
void test_wave18_multiport_1loop_and_lowpeak_seam() {
    std::cout << "[TEST 107] Wave 18.3 multi-port cyclic 1-loop revisit & low-peak single-hop seam rescue...\n";
    std::mt19937_64 rng(180107);

    // Part A: 2-in / 2-out composite repeat cluster with an internal 2-node short cycle
    // Chr0 traverses the cycle ONCE:  A0 -> R(2x) -> L(1x) -> R -> C0 -> B0
    // Chr1 takes a direct simple arm: A1 -> R -> B1
    // Original Wave 17.3 forbade revisiting R (!in_path), so Chr0's 1-loop path was missed!
    {
        constexpr int k = 77;
        const size_t ol = static_cast<size_t>(k - 1); // 76
        std::string a0_pre = make_random_dna(2500, rng);
        std::string a1_pre = make_random_dna(2500, rng);
        std::string ov_r = make_random_dna(ol, rng);
        std::string st_r = make_random_dna(24, rng);
        std::string st_l = make_random_dna(28, rng);
        std::string st_c0 = make_random_dna(40, rng);
        std::string b0_suf = make_random_dna(2500, rng);
        std::string b1_suf = make_random_dna(2500, rng);

        std::string n_A0 = a0_pre + ov_r;
        std::string n_A1 = a1_pre + ov_r;
        std::string n_R = ov_r + st_r;
        std::string ov_ar = n_R.substr(n_R.size() - ol);
        std::string n_L = ov_ar + st_l + ov_r;      // closes cycle R -> L -> R (step = 28 + 76 = 104 bp)
        std::string n_C0 = ov_ar + st_c0;
        std::string ov_ac0 = n_C0.substr(n_C0.size() - ol);
        std::string n_B0 = ov_ac0 + b0_suf;
        std::string n_B1 = ov_ar + b1_suf;

        std::string chr0 = a0_pre + ov_r + st_r + st_l + ov_r + st_r + st_c0 + b0_suf;
        std::string chr1 = a1_pre + ov_r + st_r + b1_suf;

        std::string r1p = TMP_DIR + "/t107a_r1.fq";
        std::string r2p = TMP_DIR + "/t107a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chr0, false, 50.0, 150, 380.0, 35.0, 0.0, rng, f1, f2, "t107c0", id);
            simulate_pe_reads(chr1, false, 50.0, 150, 380.0, 35.0, 0.0, rng, f1, f2, "t107c1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        // 0:A0, 1:A1, 2:R(3x), 3:L(1x), 4:C0(1x), 5:B0, 6:B1
        g.nodes.push_back(Unitig{0, n_A0, 50.0, false, true});
        g.nodes.push_back(Unitig{1, n_A1, 50.0, false, true});
        g.nodes.push_back(Unitig{2, n_R, 150.0, false, true});
        g.nodes.push_back(Unitig{3, n_L, 50.0, false, true});
        g.nodes.push_back(Unitig{4, n_C0, 50.0, false, true});
        g.nodes.push_back(Unitig{5, n_B0, 50.0, false, true});
        g.nodes.push_back(Unitig{6, n_B1, 50.0, false, true});
        g.out_adj.assign(14, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({3, 0}, {2, 0}); // short cycle!
        g.add_edge({2, 0}, {4, 0});
        g.add_edge({4, 0}, {5, 0});
        g.add_edge({2, 0}, {6, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool found0 = false, found1 = false;
        for (const auto& u : active) {
            if (u.seq == chr0 || u.seq == rev_comp_str(chr0)) found0 = true;
            if (u.seq == chr1 || u.seq == rev_comp_str(chr1)) found1 = true;
        }
        std::cout << "  Part A (2-in/2-out 1-loop): active=" << active.size()
                  << " found0=" << found0 << " found1=" << found1 << "\n";
        assert(found0 && found1);
    }

    // Part B: Low-peak k=55->77 direct 1-hop seam projection when sparse k=77 hits 40% of seam k-mers
    // (must rescue at cur_main_peak=5, while high-depth cur_main_peak=100 still enforces >=60% & req_min_c>=2)
    {
        constexpr int prev_k = 55;
        constexpr int cur_k = 77;
        const size_t prev_ol = static_cast<size_t>(prev_k - 1);
        std::string s_a = make_random_dna(300, rng);
        std::string s_b1 = s_a.substr(s_a.size() - prev_ol) + make_random_dna(250, rng);
        std::string s_b2 = s_a.substr(s_a.size() - prev_ol) + make_random_dna(250, rng);
        std::string seam_seq = s_a.substr(s_a.size() - (cur_k - 1)) + s_b1.substr(prev_ol, cur_k - prev_ol);

        BidirectedUnitigGraph prev_g(prev_k);
        prev_g.nodes.push_back(Unitig{0, s_a, 9.0, false, true});
        prev_g.nodes.push_back(Unitig{1, s_b1, 8.0, false, true});
        prev_g.nodes.push_back(Unitig{2, s_b2, 8.0, false, true});
        prev_g.out_adj.assign(6, {});
        prev_g.add_edge({0, 0}, {1, 0});
        prev_g.add_edge({0, 0}, {2, 0}); // bifurcating seam!

        // Seed only 45% (10 of 22) of seam_seq's 77-mers at 1x into k=77 table (sparse low-peak scenario)
        auto run_proj = [&](int peak, uint32_t min_c) -> size_t {
            CanonicalKmerTable<uint192_kmer> tbl(cur_k, 2, 1024, 1024 * 1024, /*enable_bloom=*/false, 4096);
            // Insert 10 of the 22 seam 77-mers (45.5% hit rate, 1x each)
            std::string sub_hit = seam_seq.substr(0, cur_k + 9); // 10 k-mers
            ReadPairPool dummy;
            std::string r1 = TMP_DIR + "/t107b_hit.fq";
            {
                std::ofstream f(r1);
                f << "@h1\n" << sub_hit << "\n+\n" << std::string(sub_hit.size(), 'I') << "\n";
            }
            tbl.ingest_fastq_files(r1, "", 0);
            size_t before_raised = inject_prior_graph(tbl, prev_g, prev_k, min_c, 2.0, 101.0, peak, "isolate");
            // Check whether a truly cross-seam unhit 77-mer (offset 15: spans s_a-only prefix & s_b1-only suffix,
            // outside both interior unitigs and outside sub_hit's first 10 k-mers) was raised
            uint192_kmer fk = tbl.codec.zero(), rk = tbl.codec.zero();
            tbl.codec.encode(seam_seq, 15u, fk);
            rk = tbl.codec.rev_comp(fk);
            uint192_kmer ck = (fk < rk) ? fk : rk;
            uint64_t h = KmerHasher<uint192_kmer>{}(ck);
            int p = CanonicalKmerTable<uint192_kmer>::part_of_hash(h);
            uint32_t* v = tbl.parts[static_cast<size_t>(p)].find_by_hash(ck, h);
            (void)before_raised;
            return (v != nullptr && (*v & CanonicalKmerTable<uint192_kmer>::COUNT_MASK) >= min_c) ? 1u : 0u;
        };
        size_t low_rescued = run_proj(/*peak=*/5, /*min_c=*/2u);
        size_t hi_blocked = run_proj(/*peak=*/100, /*min_c=*/6u);
        std::cout << "  Part B (low-peak 1-hop seam): low_peak_rescued=" << low_rescued
                  << " high_depth_blocked=" << (hi_blocked == 0u) << "\n" << std::flush;
        assert(low_rescued == 1u && hi_blocked == 0u);
    }

    std::cout << "  PASS (multi-port 1-loop resolved & low-peak 1-hop seam rescued with high-depth guard)\n";
}

} // namespace ngcs_test
