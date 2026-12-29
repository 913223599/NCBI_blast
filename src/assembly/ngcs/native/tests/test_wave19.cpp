// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

// TEST 108: Wave 19.1 merged pseudo-long read L1 node index & tandem-loop spanning resolution
void test_wave19_merged_l1_tandem_spanning() {
    std::cout << "[TEST 108] Wave 19.1 merged-read L1 node index & 2-node tandem loop spanning...\n";
    constexpr int k = 77;
    const size_t ol = static_cast<size_t>(k - 1); // 76
    std::mt19937_64 rng(190108);

    // Build a 2-node tandem loop A -> R -> L -> R -> B (m=1) whose net bridge span exceeds a raw 101bp read
    // (step_R=19, step_L=49, total R+L+R interior = 19+49+19 = 87bp; with 25bp flanks needs ~137bp > 101bp),
    // while PE101 overlapping merged reads (165..185bp) span A -> R -> L -> R -> B cleanly in 1 read.
    std::string a_pre = make_random_dna(2500, rng);
    std::string ov_r = make_random_dna(ol, rng);
    std::string st_r = make_random_dna(19, rng);
    std::string st_l = make_random_dna(49, rng);
    std::string b_suf = make_random_dna(2500, rng);

    std::string n_A = a_pre + ov_r;
    std::string n_R = ov_r + st_r; // len = 95
    std::string ov_ar = n_R.substr(n_R.size() - ol);
    std::string n_L = ov_ar + st_l + ov_r; // len = 76 + 49 + 76 = 201? Wait: step_L = 49 => L = ov_ar + st_l (125) whose tail == ov_r!
    // Construct L strictly so L starts with ov_ar (76bp) and ends with ov_r (76bp), step_L = 49 (len_L = 125):
    // Since len_L = 125 < 2*76 = 152, ov_ar and ov_r overlap by 27bp inside L!
    // Cleanest exact construction: start from truth sequence and slice graph nodes from truth.
    std::string r_unit = make_random_dna(95, rng);   // len = 95, step_R = 19
    std::string l_core = make_random_dna(49, rng);   // extra bases between R copy 1 and R copy 2 -> period = 19 + 49 = 68? No:
    // In truth: A_pre + R(95) + l_core(49) + R(95) + B_suf
    // Wait: R ends with R[19..95) (76bp), then l_core(49) + R[0..76) = 125bp? Let's verify exact ol=76:
    //   n_A = a_pre + R[0..76)                   (ends with R[0..76))
    //   n_R = R                                  (len 95; starts with R[0..76), ends with R[19..95))
    //   n_L = R[19..95) + l_core(49) + R[0..76)  (len 201 -> step_L = 125; too long for 175bp!)
    // Instead choose step_L = 35 with overlapping suffix/prefix inside R:
    // Just take periodic tandem repeat: unit P of length 50 bp repeated twice + flanking overlap:
    // Actually: truth = a_pre + P + P + P[0..35] + b_suf (where P is 50bp -> R = P[0..35]+... len=85, L = len=115, step_R+step_L=50)!
    // Even simpler: in k=77 (ol=76), any tandem repeat with period T = 95 bp:
    //   truth = a_pre + U(95) + U(95) + b_suf
    //   overlap of U+U is U[0..95) appearing twice: R = U (len=95, step_R=19), wait R->R is 1-node self-loop!
    // For a 2-node loop R <-> L with period T = 105 bp (matching real ecoli u530/u3052/u1673: period 93-112 bp!):
    //   Take U of length 105 bp = R_body(85) + L_mid(20), where R = U[0..85) (len=85, step_R=9),
    //   and L = U[9..105) + U[0..76) (len = 96 + 76 = 172, step_L = 96 -> period = 9 + 96 = 105 bp).
    //   Check exact span of A -> R -> L -> R -> B:
    //     A = a_pre + U[0..76)
    //     R = U[0..85)                     (len 85, step_R = 9)
    //     L = U[9..105) + U[0..76)         (len 172, step_L = 96)
    //     B = U[9..85) + b_suf             (starts with R[9..85), len 76)
    //     truth(m=1) = a_pre + U(105) + U[0..85) + b_suf -> A ends at a_pre+76, B starts at a_pre+105+9 = a_pre+114!
    //     Distance from A_end to B_start = 114 - 76 = 38 bp!
    //     A merged read of length 175 bp starting 65 bp inside A reaches 65 + 38 + 72 inside B -> cleanly spans [A, R, L, R, B]!
    std::string U = make_random_dna(105, rng);
    n_A = a_pre + U.substr(0, ol);
    n_R = U.substr(0, 85);                        // len=85, step_R=9
    n_L = U.substr(9) + U.substr(0, ol);          // len=96+76=172, step_L=96
    std::string n_B = U.substr(9, ol) + b_suf;
    assert(n_A.substr(n_A.size() - ol) == n_R.substr(0, ol));
    assert(n_R.substr(n_R.size() - ol) == n_L.substr(0, ol));
    assert(n_L.substr(n_L.size() - ol) == n_R.substr(0, ol));
    assert(n_R.substr(n_R.size() - ol) == n_B.substr(0, ol));

    std::string truth_m1 = a_pre + U + U.substr(0, 85) + b_suf;

    std::string r1p = TMP_DIR + "/t108_r1.fq";
    std::string r2p = TMP_DIR + "/t108_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        // Tight insert 172 +/- 10 bp PE101 (matching SRR447693): ~90% pairs overlap & merge to ~172bp;
        // raw 101bp single reads CANNOT span A->R->L->R->B (requires >114bp), only merged reads can!
        simulate_pe_reads(truth_m1, false, 25.0, 101, 172.0, 10.0, 0.0, rng, f1, f2, "t108", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
    assert(mp.pairs_merged > 50u);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, n_A, 12.0, false, true});
    g.nodes.push_back(Unitig{1, n_R, 24.0, false, true});
    g.nodes.push_back(Unitig{2, n_L, 12.0, false, true});
    g.nodes.push_back(Unitig{3, n_B, 12.0, false, true});
    g.out_adj.assign(8, {});
    g.add_edge({0, 0}, {1, 0});
    g.add_edge({1, 0}, {2, 0});
    g.add_edge({2, 0}, {1, 0});
    g.add_edge({1, 0}, {3, 0});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 2, &pool, &mp);

    // Part A: merged_pairs_for_node must index clean multi-node merged reads crossing R (and exclude periodic merges)
    const auto& m_r = rps.merged_pairs_for_node(1u);
    assert(!m_r.empty());
    for (uint32_t pi : m_r) {
        assert(rps.has_clean_merged_pair(pi));
        assert(!rps.is_merged_periodic_pair(pi));
    }

    (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
    auto active = g.collect_active_unitigs();
    bool exact = false;
    for (const auto& u : active) {
        if (u.seq == truth_m1 || u.seq == rev_comp_str(truth_m1)) exact = true;
    }
    std::cout << "  Part A (2-node tandem m=1 via merged L1): merged_idx_on_R=" << m_r.size()
              << " active=" << active.size() << " exact=" << exact << "\n";
    assert(active.size() == 1u && exact);
    std::cout << "  PASS (merged L1 node index active & 2-node tandem loop resolved cleanly)\n";
}

// TEST 109: Wave 19.2 2-node tandem loop m=0 bypass elimination & m=1 / metagenome anti-collapse guards
void test_wave19_2node_tandem_m0_and_guards() {
    std::cout << "[TEST 109] Wave 19.2 2-node tandem loop m=0 elimination & anti-collapse guards...\n";
    constexpr int k = 77;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(190109);

    std::string a_pre = make_random_dna(2500, rng);
    std::string U = make_random_dna(105, rng);
    std::string b_suf = make_random_dna(2500, rng);
    std::string n_A = a_pre + U.substr(0, ol);
    std::string n_R = U.substr(0, 85);
    std::string n_L = U.substr(9) + U.substr(0, ol);
    std::string n_B = U.substr(9, ol) + b_suf;

    std::string truth_m0 = a_pre + U.substr(0, 85) + b_suf;
    std::string truth_m1 = a_pre + U + U.substr(0, 85) + b_suf;

    auto make_graph = [&](double cov_r, double cov_l) -> BidirectedUnitigGraph {
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, n_A, 15.0, false, true});
        g.nodes.push_back(Unitig{1, n_R, cov_r, false, true});
        g.nodes.push_back(Unitig{2, n_L, cov_l, false, true});
        g.nodes.push_back(Unitig{3, n_B, 15.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {1, 0});
        g.add_edge({1, 0}, {3, 0});
        return g;
    };

    // Case A (Positive): True sequence is m=0 (A->R->B), while L is a low-cov spurious bypass loop (4.0x vs 15.0x)
    {
        std::string r1p = TMP_DIR + "/t109a_r1.fq";
        std::string r2p = TMP_DIR + "/t109a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth_m0, false, 25.0, 101, 175.0, 14.0, 0.0, rng, f1, f2, "t109a", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        BidirectedUnitigGraph g = make_graph(18.0, 4.0);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
        auto active = g.collect_active_unitigs();
        bool exact0 = false;
        for (const auto& u : active) {
            if (u.seq == truth_m0 || u.seq == rev_comp_str(truth_m0)) exact0 = true;
        }
        std::cout << "  Case A (m=0 spurious 2-node bypass): active=" << active.size() << " exact0=" << exact0 << "\n";
        assert(active.size() == 1u && exact0);
    }

    // Case B (Negative - m=1 anti-collapse guard): True sequence is m=1 with normal single-copy L (15x);
    // must NEVER collapse to m=0 even if 1 stray read spans A->R->B!
    {
        std::string r1p = TMP_DIR + "/t109b_r1.fq";
        std::string r2p = TMP_DIR + "/t109b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth_m1, false, 25.0, 101, 175.0, 14.0, 0.0, rng, f1, f2, "t109b", id);
            // Inject 1 stray m=0 pair across A->R->B
            std::string stray1 = truth_m0.substr(2460, 101);
            std::string stray2 = rev_comp_str(truth_m0.substr(2520, 101));
            std::string q(101, 'I');
            f1 << "@stray/1\n" << stray1 << "\n+\n" << q << "\n";
            f2 << "@stray/2\n" << stray2 << "\n+\n" << q << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        BidirectedUnitigGraph g = make_graph(30.0, 15.0);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
        auto active = g.collect_active_unitigs();
        bool exact1 = false, bad0 = false;
        for (const auto& u : active) {
            if (u.seq == truth_m1 || u.seq == rev_comp_str(truth_m1)) exact1 = true;
            if (u.seq == truth_m0 || u.seq == rev_comp_str(truth_m0)) bad0 = true;
        }
        std::cout << "  Case B (m=1 anti-collapse guard): active=" << active.size()
                  << " exact1=" << exact1 << " bad0=" << bad0 << "\n";
        assert(active.size() == 1u && exact1 && !bad0);
    }

    // Case C (Negative - metagenome minor-strain loop protection):
    // In metagenome mode, minor-strain m=1 (25% abundance) coexists with major-strain m=0;
    // must NOT delete L purely by coverage-driven m=0 elimination!
    {
        std::string r1p = TMP_DIR + "/t109c_r1.fq";
        std::string r2p = TMP_DIR + "/t109c_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth_m0, false, 20.0, 101, 175.0, 14.0, 0.0, rng, f1, f2, "t109cm0", id);
            simulate_pe_reads(truth_m1, false, 8.0, 101, 175.0, 14.0, 0.0, rng, f1, f2, "t109cm1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        BidirectedUnitigGraph g = make_graph(22.0, 4.0);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "metagenome", 2);
        auto active = g.collect_active_unitigs();
        // L sequence core must NOT be wiped out in metagenome mode when minor m=1 strain is present
        bool kept_l_core = false;
        std::string l_sig = n_L.substr(ol, 20);
        std::string l_sig_rc = rev_comp_str(l_sig);
        for (const auto& u : active) {
            if (u.seq.find(l_sig) != std::string::npos || u.seq.find(l_sig_rc) != std::string::npos) {
                kept_l_core = true;
            }
        }
        std::cout << "  Case C (metagenome minor-strain loop guard): active=" << active.size()
                  << " kept_l_core=" << kept_l_core << "\n";
        assert(kept_l_core);
    }

    std::cout << "  PASS (2-node m=0 bypass resolved; m=1 & metagenome guards intact)\n";
}

// TEST 110: Wave 19.3 acyclic composite repeat partial port decoupling & 50/50 ambiguity guard
void test_wave19_acyclic_composite_partial_decoupling() {
    std::cout << "[TEST 110] Wave 19.3 acyclic composite repeat partial port decoupling & ambiguity guard...\n";
    constexpr int k = 77;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(190110);

    // Build a 3-in / 3-out acyclic 2-repeat composite cluster:
    //   Chr0 (strong): I0(2500bp) -> R1(90bp) -> M1(95bp) -> R2(90bp) -> O0(2500bp)
    //   Chr1 (strong): I1(2500bp) -> R1(90bp) -> M2(95bp) -> R2(90bp) -> O1(2500bp)
    //   Arm2 (broken): I2(200bp)  -> R1(90bp) -> M3(95bp) -> R2(90bp) -> O2(200bp)  (NO reads simulated across Arm2!)
    // Full 3x3 bijection MUST fail because Arm2 has 0 spanning support; partial decoupling must still
    // cleanly clone & resolve Chr0 and Chr1 without destroying R1/R2/M3/I2/O2!
    std::string i0_pre = make_random_dna(2500, rng);
    std::string i1_pre = make_random_dna(2500, rng);
    std::string i2_pre = make_random_dna(200, rng);
    std::string ov_r1 = make_random_dna(ol, rng);
    std::string st_r1 = make_random_dna(14, rng); // R1 len=90
    std::string st_m1 = make_random_dna(19, rng);
    std::string st_m2 = make_random_dna(19, rng);
    std::string st_m3 = make_random_dna(19, rng);
    std::string ov_r2 = make_random_dna(ol, rng);
    std::string st_r2 = make_random_dna(14, rng); // R2 len=90
    std::string o0_suf = make_random_dna(2500, rng);
    std::string o1_suf = make_random_dna(2500, rng);
    std::string o2_suf = make_random_dna(200, rng);

    std::string n_I0 = i0_pre + ov_r1;
    std::string n_I1 = i1_pre + ov_r1;
    std::string n_I2 = i2_pre + ov_r1;
    std::string n_R1 = ov_r1 + st_r1;
    std::string ov_ar1 = n_R1.substr(n_R1.size() - ol);
    std::string n_M1 = ov_ar1 + st_m1 + ov_r2;
    std::string n_M2 = ov_ar1 + st_m2 + ov_r2;
    std::string n_M3 = ov_ar1 + st_m3 + ov_r2;
    std::string n_R2 = ov_r2 + st_r2;
    std::string ov_ar2 = n_R2.substr(n_R2.size() - ol);
    std::string n_O0 = ov_ar2 + o0_suf;
    std::string n_O1 = ov_ar2 + o1_suf;
    std::string n_O2 = ov_ar2 + o2_suf;

    std::string chr0 = i0_pre + ov_r1 + st_r1 + st_m1 + ov_r2 + st_r2 + o0_suf;
    std::string chr1 = i1_pre + ov_r1 + st_r1 + st_m2 + ov_r2 + st_r2 + o1_suf;
    std::string chim01 = i0_pre + ov_r1 + st_r1 + st_m1 + ov_r2 + st_r2 + o1_suf;
    std::string chim10 = i1_pre + ov_r1 + st_r1 + st_m2 + ov_r2 + st_r2 + o0_suf;

    auto build_cluster_graph = [&]() -> BidirectedUnitigGraph {
        BidirectedUnitigGraph g(k);
        // 0:I0, 1:I1, 2:I2, 3:R1(3x), 4:M1, 5:M2, 6:M3, 7:R2(3x), 8:O0, 9:O1, 10:O2
        g.nodes.push_back(Unitig{0, n_I0, 40.0, false, true});
        g.nodes.push_back(Unitig{1, n_I1, 40.0, false, true});
        g.nodes.push_back(Unitig{2, n_I2, 40.0, false, true});
        g.nodes.push_back(Unitig{3, n_R1, 120.0, false, true});
        g.nodes.push_back(Unitig{4, n_M1, 40.0, false, true});
        g.nodes.push_back(Unitig{5, n_M2, 40.0, false, true});
        g.nodes.push_back(Unitig{6, n_M3, 40.0, false, true});
        g.nodes.push_back(Unitig{7, n_R2, 120.0, false, true});
        g.nodes.push_back(Unitig{8, n_O0, 40.0, false, true});
        g.nodes.push_back(Unitig{9, n_O1, 40.0, false, true});
        g.nodes.push_back(Unitig{10, n_O2, 40.0, false, true});
        g.out_adj.assign(22, {});
        for (uint32_t iu : {0u, 1u, 2u}) g.add_edge({iu, 0}, {3, 0});
        for (uint32_t mu : {4u, 5u, 6u}) {
            g.add_edge({3, 0}, {mu, 0});
            g.add_edge({mu, 0}, {7, 0});
        }
        for (uint32_t ou : {8u, 9u, 10u}) g.add_edge({7, 0}, {ou, 0});
        return g;
    };

    // Case A (Positive): Chr0 & Chr1 strongly supported, Arm2 has 0 spanning support
    {
        std::string r1p = TMP_DIR + "/t110a_r1.fq";
        std::string r2p = TMP_DIR + "/t110a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chr0, false, 40.0, 150, 380.0, 35.0, 0.0, rng, f1, f2, "t110a0", id);
            simulate_pe_reads(chr1, false, 40.0, 150, 380.0, 35.0, 0.0, rng, f1, f2, "t110a1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        BidirectedUnitigGraph g = build_cluster_graph();
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
        auto active = g.collect_active_unitigs();
        bool found0 = false, found1 = false;
        for (const auto& u : active) {
            if (u.seq == chr0 || u.seq == rev_comp_str(chr0)) found0 = true;
            if (u.seq == chr1 || u.seq == rev_comp_str(chr1)) found1 = true;
        }
        std::cout << "  Case A (3x3 acyclic with 1 dead arm): active=" << active.size()
                  << " found0=" << found0 << " found1=" << found1 << "\n";
        assert(found0 && found1);
    }

    // Case B (Negative - balanced 50/50 ambiguity guard): equal support for (I0->O0, I0->O1, I1->O0, I1->O1)
    // Partial decoupling must REFUSE to fuse any long arm!
    {
        std::string r1p = TMP_DIR + "/t110b_r1.fq";
        std::string r2p = TMP_DIR + "/t110b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chr0, false, 20.0, 150, 380.0, 35.0, 0.0, rng, f1, f2, "t110b0", id);
            simulate_pe_reads(chr1, false, 20.0, 150, 380.0, 35.0, 0.0, rng, f1, f2, "t110b1", id);
            simulate_pe_reads(chim01, false, 20.0, 150, 380.0, 35.0, 0.0, rng, f1, f2, "t110b2", id);
            simulate_pe_reads(chim10, false, 20.0, 150, 380.0, 35.0, 0.0, rng, f1, f2, "t110b3", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        BidirectedUnitigGraph g = build_cluster_graph();
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
        auto active = g.collect_active_unitigs();
        bool any_long_fusion = false;
        for (const auto& u : active) {
            if (u.seq.size() > 3500u) any_long_fusion = true;
        }
        std::cout << "  Case B (50/50 ambiguity guard): active=" << active.size()
                  << " any_long_fusion=" << any_long_fusion << "\n";
        assert(!any_long_fusion);
    }

    std::cout << "  PASS (acyclic partial decoupling resolved strong arms & blocked 50/50 ambiguity)\n";
}

// TEST 111: Wave 19.3b cloned-node original boundary sub3 inheritance (prevents u215-like post-clone walk blindspot)
void test_wave19_clone_origin_sub3_inheritance() {
    std::cout << "[TEST 111] Wave 19.3b cloned-node original boundary sub3 inheritance...\n";
    constexpr int k = 77;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(190111);

    // Reproduce exact u215 motif:
    //   Arm A (truth): I_a(2500) -> U1(77, step=1) -> R(88, step=12) -> O_a(2500)
    //   Arm B (cycle): U2(299)   -> R(88, step=12) -> U3(77, step=1) -> O_b(2500)
    //   Side branch  : I_b(2500) -> U1(77) (competing input to U1!)
    //   Cycle back   : U3(77)    -> U2(299)
    // When R is resolved by 2x2 bijection into clones {clone0: U2->R->U3, clone1: U1->R->O_a},
    // walking from O_a.rc -> clone1.rc -> U1.rc faces {I_a.rc, I_b.rc} and MUST inherit sub3(R.rc, U1.rc, I_a.rc)
    // so Arm A stays completely contiguous instead of breaking at U1!
    std::string ia_pre = make_random_dna(2500, rng);
    std::string ib_pre = make_random_dna(2500, rng);
    std::string ov_u1 = make_random_dna(ol, rng);
    std::string st_u1 = make_random_dna(1, rng); // U1 len=77
    std::string st_r = make_random_dna(12, rng); // R len=88
    std::string st_u3 = make_random_dna(1, rng); // U3 len=77
    std::string u2_mid = make_random_dna(299 - ol, rng);
    std::string oa_suf = make_random_dna(2500, rng);
    std::string ob_suf = make_random_dna(2500, rng);

    std::string n_Ia = ia_pre + ov_u1;
    std::string n_Ib = ib_pre + ov_u1;
    std::string n_U1 = ov_u1 + st_u1;
    std::string ov_r = n_U1.substr(1, ol);
    std::string n_R = ov_r + st_r;
    std::string ov_u3 = n_R.substr(12, ol);
    std::string n_U3 = ov_u3 + st_u3;
    std::string ov_after_u3 = n_U3.substr(1, ol);
    std::string n_Oa = ov_u3 + oa_suf;
    std::string n_Ob = ov_after_u3 + ob_suf;
    // U2 starts with ov_after_u3 (so U3 -> U2) and ends with ov_r (so U2 -> R)
    std::string n_U2 = ov_after_u3 + make_random_dna(150, rng) + ov_r;

    std::string truth_a = ia_pre + ov_u1 + st_u1 + st_r + oa_suf;
    std::string truth_b = n_U2 + st_r + st_u3 + ob_suf;

    std::string r1p = TMP_DIR + "/t111_r1.fq";
    std::string r2p = TMP_DIR + "/t111_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        // Short insert 175 +/- 15 bp PE101 (matching SRR447693)
        simulate_pe_reads(truth_a, false, 28.0, 101, 175.0, 15.0, 0.0, rng, f1, f2, "t111a", id);
        simulate_pe_reads(truth_b, false, 28.0, 101, 175.0, 15.0, 0.0, rng, f1, f2, "t111b", id);
        // Simulate Ib without crossing U1 into Oa (just normal coverage on Ib)
        simulate_pe_reads(n_Ib + st_u1 + make_random_dna(120, rng), false, 24.0, 101, 175.0, 15.0, 0.0, rng, f1, f2, "t111ib", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);

    BidirectedUnitigGraph g(k);
    // 0:Ia, 1:Ib, 2:U1, 3:R, 4:U2, 5:U3, 6:Oa, 7:Ob
    g.nodes.push_back(Unitig{0, n_Ia, 25.0, false, true});
    g.nodes.push_back(Unitig{1, n_Ib, 25.0, false, true});
    g.nodes.push_back(Unitig{2, n_U1, 25.0, false, true});
    g.nodes.push_back(Unitig{3, n_R, 50.0, false, true});
    g.nodes.push_back(Unitig{4, n_U2, 25.0, false, true});
    g.nodes.push_back(Unitig{5, n_U3, 25.0, false, true});
    g.nodes.push_back(Unitig{6, n_Oa, 25.0, false, true});
    g.nodes.push_back(Unitig{7, n_Ob, 25.0, false, true});
    g.out_adj.assign(16, {});
    g.add_edge({0, 0}, {2, 0});
    g.add_edge({1, 0}, {2, 0});
    g.add_edge({2, 0}, {3, 0});
    g.add_edge({4, 0}, {3, 0});
    g.add_edge({3, 0}, {6, 0});
    g.add_edge({3, 0}, {5, 0});
    g.add_edge({5, 0}, {7, 0});
    g.add_edge({5, 0}, {4, 0});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
    (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);

    auto active = g.collect_active_unitigs();
    bool found_a = false;
    for (const auto& u : active) {
        if (u.seq == truth_a || u.seq == rev_comp_str(truth_a)) found_a = true;
    }
    std::cout << "  u215-like post-clone walk: active=" << active.size() << " found_a=" << found_a << "\n";
    assert(found_a);
    std::cout << "  PASS (cloned node preserved original boundary sub3 & kept Arm A contiguous)\n";
}

// TEST 112: Wave 19.4 PE-anchored strand-specific phasing-tolerant dead-end overlap & pileup consensus closure
void test_wave19_pe_phasing_deadend_consensus() {
    std::cout << "[TEST 112] Wave 19.4 PE-anchored phasing-tolerant dead-end consensus closure...\n";
    constexpr int k = 55;
    std::mt19937_64 rng(190112);

    auto mutate_base = [](char c) -> char {
        switch (c) {
            case 'A': return 'C';
            case 'C': return 'G';
            case 'G': return 'T';
            default: return 'A';
        }
    };

    // Case A (Positive): Two 2500bp dead ends overlapping by 35bp, where s1 tail has 3 phasing errors
    // in its last 10bp AND s2 head has 3 phasing errors in its first 10bp (6 total mismatches ->
    // exact_overlap and ed<=1 both fail!). Reads crossing the hotspot suffer 3' strand-specific phasing errors
    // (6 errors in the 3' tail after the hotspot), while 5' halves remain clean.
    // The new closure must bridge A+B into 1 contig and restore the 100% error-free truth sequence (0 SNPs, 0 N)!
    {
        std::string truth = make_random_dna(5000, rng);
        const size_t cut_a_end = 2518;
        const size_t cut_b_beg = 2483; // overlap = 35 bp
        std::string n_A = truth.substr(0, cut_a_end);
        std::string n_B = truth.substr(cut_b_beg);
        // Inject 3' phasing tail errors on A (last 10bp) and 5' phasing head errors on B (first 10bp)
        for (size_t off : {1u, 4u, 8u}) {
            n_A[n_A.size() - off] = mutate_base(n_A[n_A.size() - off]);
        }
        for (size_t off : {0u, 3u, 7u}) {
            n_B[off] = mutate_base(n_B[off]);
        }

        std::string r1p = TMP_DIR + "/t112a_r1.fq";
        std::string r2p = TMP_DIR + "/t112a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            std::normal_distribution<double> ins_d(178.0, 15.0);
            std::uniform_int_distribution<size_t> pos_d(0, truth.size() - 220);
            const size_t n_pairs = 700; // ~28x
            std::string qual(101, 'I');
            for (size_t i = 0; i < n_pairs; ++i) {
                size_t frag = static_cast<size_t>(std::clamp(std::llround(ins_d(rng)), 135LL, 215LL));
                size_t st = pos_d(rng);
                if (st + frag > truth.size()) st = truth.size() - frag;
                std::string fseq = truth.substr(st, frag);
                std::string r1 = fseq.substr(0, 101);
                std::string r2_fwd = fseq.substr(frag - 101, 101);
                // Inject strand-specific 3' phasing errors (6 mismatches in 3' tail) whenever a read crosses the hotspot [2490..2510]
                if (st < 2495 && st + 101 > 2505) {
                    // Forward read R1 crosses hotspot: corrupt its 3' tail after pos (2505 - st)
                    size_t err_start = 2505 - st;
                    for (size_t ep = err_start; ep < 101 && ep < err_start + 18; ep += 3) {
                        r1[ep] = mutate_base(r1[ep]);
                    }
                }
                size_t r2_st = st + frag - 101;
                if (r2_st < 2495 && r2_st + 101 > 2505) {
                    // Reverse read R2 crosses hotspot moving left: corrupt its 3' tail (left side of r2_fwd) before (2495 - r2_st)
                    size_t err_end = 2495 - r2_st;
                    for (size_t ep = 0; ep < err_end && ep + 18 >= err_end; ep += 3) {
                        r2_fwd[ep] = mutate_base(r2_fwd[ep]);
                    }
                }
                std::string r2 = rev_comp_str(r2_fwd);
                f1 << "@t112a_" << i << "/1\n" << r1 << "\n+\n" << qual << "\n";
                f2 << "@t112a_" << i << "/2\n" << r2 << "\n+\n" << qual << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, n_A, 20.0, false, true});
        g.nodes.push_back(Unitig{1, n_B, 20.0, false, true});
        g.out_adj.assign(4, {});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_pe_phasing_consensus(
            g, rps, &pool, &mp, 2, "isolate"
        );
        auto active = g.collect_active_unitigs();
        bool exact = (active.size() == 1u && (active[0].seq == truth || active[0].seq == rev_comp_str(truth)));
        std::cout << "  Case A (35bp 6-mm phasing overlap): bridged=" << bridged
                  << " active=" << active.size() << " exact_truth=" << exact << "\n";
        assert(bridged == 1u && exact);
    }

    // Case B (Positive): Ultra-short 2bp overlap with strand-specific phasing crossing reads (matching ecoli u7|u80)
    {
        std::string truth = make_random_dna(5000, rng);
        std::string n_A = truth.substr(0, 2501);
        std::string n_B = truth.substr(2499); // overlap = 2 bp

        std::string r1p = TMP_DIR + "/t112b_r1.fq";
        std::string r2p = TMP_DIR + "/t112b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            std::normal_distribution<double> ins_d(178.0, 15.0);
            std::uniform_int_distribution<size_t> pos_d(0, truth.size() - 220);
            const size_t n_pairs = 700;
            std::string qual(101, 'I');
            for (size_t i = 0; i < n_pairs; ++i) {
                size_t frag = static_cast<size_t>(std::clamp(std::llround(ins_d(rng)), 135LL, 215LL));
                size_t st = pos_d(rng);
                if (st + frag > truth.size()) st = truth.size() - frag;
                std::string fseq = truth.substr(st, frag);
                std::string r1 = fseq.substr(0, 101);
                std::string r2_fwd = fseq.substr(frag - 101, 101);
                if (st < 2495 && st + 101 > 2505) {
                    size_t err_start = 2508 - st;
                    for (size_t ep = err_start; ep < 101 && ep < err_start + 12; ep += 4) {
                        r1[ep] = mutate_base(r1[ep]);
                    }
                }
                size_t r2_st = st + frag - 101;
                if (r2_st < 2495 && r2_st + 101 > 2505) {
                    size_t err_end = (2492 > r2_st) ? (2492 - r2_st) : 0u;
                    for (size_t ep = 0; ep < err_end && ep + 12 >= err_end; ep += 4) {
                        r2_fwd[ep] = mutate_base(r2_fwd[ep]);
                    }
                }
                std::string r2 = rev_comp_str(r2_fwd);
                f1 << "@t112b_" << i << "/1\n" << r1 << "\n+\n" << qual << "\n";
                f2 << "@t112b_" << i << "/2\n" << r2 << "\n+\n" << qual << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, n_A, 20.0, false, true});
        g.nodes.push_back(Unitig{1, n_B, 20.0, false, true});
        g.out_adj.assign(4, {});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_pe_phasing_consensus(
            g, rps, &pool, &mp, 2, "isolate"
        );
        auto active = g.collect_active_unitigs();
        bool exact = (active.size() == 1u && (active[0].seq == truth || active[0].seq == rev_comp_str(truth)));
        std::cout << "  Case B (2bp phasing overlap): bridged=" << bridged
                  << " active=" << active.size() << " exact_truth=" << exact << "\n";
        assert(bridged == 1u && exact);
    }

    // Case C (Negative - competing PE & coverage mismatch guard): A links 50/50 to B and C -> MUST NOT fuse!
    {
        std::string pre_a = make_random_dna(2500, rng);
        std::string shared_ov = make_random_dna(30, rng);
        std::string suf_b = make_random_dna(2500, rng);
        std::string suf_c = make_random_dna(2500, rng);
        std::string truth_ab = pre_a + shared_ov + suf_b;
        std::string truth_ac = pre_a + shared_ov + suf_c;
        std::string n_A = pre_a + shared_ov;
        std::string n_B = shared_ov + suf_b;
        std::string n_C = shared_ov + suf_c;
        n_B[2] = mutate_base(n_B[2]);
        n_C[2] = mutate_base(n_C[2]);

        std::string r1p = TMP_DIR + "/t112c_r1.fq";
        std::string r2p = TMP_DIR + "/t112c_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth_ab, false, 15.0, 101, 178.0, 15.0, 0.0, rng, f1, f2, "t112cab", id);
            simulate_pe_reads(truth_ac, false, 15.0, 101, 178.0, 15.0, 0.0, rng, f1, f2, "t112cac", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, n_A, 30.0, false, true});
        g.nodes.push_back(Unitig{1, n_B, 15.0, false, true});
        g.nodes.push_back(Unitig{2, n_C, 15.0, false, true});
        g.out_adj.assign(6, {});
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_pe_phasing_consensus(
            g, rps, &pool, &mp, 2, "isolate"
        );
        std::cout << "  Case C (50/50 competing PE guard): bridged=" << bridged << "\n";
        assert(bridged == 0u);
    }

    // Case D (Negative - self-loop / linear phage ITR guard): single contig must NEVER be self-circularized here
    {
        std::string body = make_random_dna(3000, rng);
        std::string itr = make_random_dna(35, rng);
        std::string circ_seq = itr + body;
        std::string lin_contig = itr + body + itr;
        lin_contig[lin_contig.size() - 3] = mutate_base(lin_contig[lin_contig.size() - 3]);
        std::string r1p = TMP_DIR + "/t112d_r1.fq";
        std::string r2p = TMP_DIR + "/t112d_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(circ_seq, true, 25.0, 101, 178.0, 15.0, 0.0, rng, f1, f2, "t112d", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, lin_contig, 25.0, false, true});
        g.out_adj.assign(2, {});
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_pe_phasing_consensus(
            g, rps, &pool, &mp, 2, "isolate"
        );
        std::cout << "  Case D (no-self-circularize ITR guard): bridged=" << bridged << "\n";
        assert(bridged == 0u);
    }

    std::cout << "  PASS (phasing-tolerant dead-end closure exact on 35bp/2bp overlaps & blocked chimeras/ITR)\n";
}

} // namespace ngcs_test
