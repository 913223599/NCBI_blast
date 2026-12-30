// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

// TEST 113: Wave 20.1a Paralogous repeat SNP bubble protection (prevents collapsing 2x imperfect repeats before ExSpander)
void test_wave20_paralog_repeat_snp_bubble_protection() {
    std::cout << "[TEST 113] Wave 20.1a paralogous repeat SNP bubble protection & E2E ExSpander resolution...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1); // 118
    std::mt19937_64 rng(200114);

    // Build a component with long 1x backbone (comp_med = 45.0) plus a 2x imperfect repeat containing 2 SNPs
    // spaced 12 bp apart (matching real bacterial paralogous copies):
    //   flank_A(1x, 45) -> R_pre(2x, 76) -> {b1(42), b2(26)} -> R_suf(2x, 76) -> flank_C(1x, 45)
    //   flank_B(1x, 45) -> R_pre(2x, 76)                         R_suf(2x, 76) -> flank_D(1x, 45)
    // ratio = 26 / 42 = 0.619 (< 0.65), ed = 2, identity = 247/249 = 99.2%.
    // Because src/dst are >= 1.35*comp_med, hi+lo >= 1.40*comp_med, and lo >= 0.45*comp_med,
    // neither pop_superbubbles(post_pe=true) nor pop_bubbles(post_pe=true) may collapse b2!
    std::string a_pre = make_random_dna(5000, rng);
    std::string b_pre = make_random_dna(5000, rng);
    std::string r_pre = make_random_dna(245, rng);   // len=245 (> ol)
    std::string b1_mid = make_random_dna(13, rng);   // 2 SNPs at offset 0 and 12 inside b1_mid
    std::string b2_mid = b1_mid;
    b2_mid[0] = mutate_base(b2_mid[0], rng);
    b2_mid[12] = mutate_base(b2_mid[12], rng);
    std::string r_suf = make_random_dna(200, rng);   // len=200 (> ol)
    std::string c_suf = make_random_dna(5000, rng);
    std::string d_suf = make_random_dna(5000, rng);

    std::string n_A = a_pre + r_pre.substr(0, ol);
    std::string n_B = b_pre + r_pre.substr(0, ol);
    std::string n_b1 = r_pre.substr(r_pre.size() - ol) + b1_mid + r_suf.substr(0, ol); // 118+13+118 = 249 bp
    std::string n_b2 = r_pre.substr(r_pre.size() - ol) + b2_mid + r_suf.substr(0, ol); // 249 bp, ed = 2
    std::string n_C = r_suf.substr(r_suf.size() - ol) + c_suf;
    std::string n_D = r_suf.substr(r_suf.size() - ol) + d_suf;

    auto make_paralog_graph = [&]() -> BidirectedUnitigGraph {
        BidirectedUnitigGraph g(k);
        // 0:A, 1:B, 2:R_pre(2x), 3:b1(1x), 4:b2(0.58x), 5:R_suf(2x), 6:C, 7:D
        g.nodes.push_back(Unitig{0, n_A, 45.0, false, true});
        g.nodes.push_back(Unitig{1, n_B, 45.0, false, true});
        g.nodes.push_back(Unitig{2, r_pre, 76.0, false, true});
        g.nodes.push_back(Unitig{3, n_b1, 42.0, false, true});
        g.nodes.push_back(Unitig{4, n_b2, 26.0, false, true});
        g.nodes.push_back(Unitig{5, r_suf, 76.0, false, true});
        g.nodes.push_back(Unitig{6, n_C, 45.0, false, true});
        g.nodes.push_back(Unitig{7, n_D, 45.0, false, true});
        g.out_adj.assign(16, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({2, 0}, {4, 0});
        g.add_edge({3, 0}, {5, 0});
        g.add_edge({4, 0}, {5, 0});
        g.add_edge({5, 0}, {6, 0});
        g.add_edge({5, 0}, {7, 0});
        return g;
    };

    // Part A: Both pop_superbubbles(post_pe=true) and pop_bubbles(post_pe=true) must preserve b1 & b2
    {
        auto g1 = make_paralog_graph();
        size_t p_sb = g1.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        auto g2 = make_paralog_graph();
        size_t p_b = g2.pop_bubbles("isolate", /*post_pe=*/true, 150.0);
        std::cout << "  Part A (2x paralog 2-SNP ratio=0.62): p_sb=" << p_sb << " p_b=" << p_b << "\n";
        assert(p_sb == 0u && g1.nodes[3].active && g1.nodes[4].active);
        assert(p_b == 0u && g2.nodes[3].active && g2.nodes[4].active);
    }

    // Part B: End-to-end resolution: total repeat span (245 + 13 + 200 = 458 bp) exceeds insert_mean (330 +/- 35),
    // so collapsing b2 would make the repeat unresolvable; preserving b1 & b2 allows ExSpander to resolve both paths
    // cleanly in two short hops (245 bp + 200 bp) with exact paralogous SNPs preserved!
    {
        std::string chr1 = a_pre + r_pre + b1_mid + r_suf + c_suf;
        std::string chr2 = b_pre + r_pre + b2_mid + r_suf + d_suf;
        std::string r1p = TMP_DIR + "/t114_r1.fq";
        std::string r2p = TMP_DIR + "/t114_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chr1, false, 60.0, 150, 330.0, 35.0, 0.0, rng, f1, f2, "t114a", id);
            simulate_pe_reads(chr2, false, 45.0, 150, 330.0, 35.0, 0.0, rng, f1, f2, "t114b", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        auto g = make_paralog_graph();
        size_t p_sb = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        assert(p_sb == 0u);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
        auto active = g.collect_active_unitigs();
        bool ok1 = false, ok2 = false;
        for (const auto& u : active) {
            if (u.seq == chr1 || u.seq == rev_comp_str(chr1)) ok1 = true;
            if (u.seq == chr2 || u.seq == rev_comp_str(chr2)) ok2 = true;
        }
        std::cout << "  Part B (E2E paralog SNP anchor resolution): active=" << active.size()
                  << " ok1=" << ok1 << " ok2=" << ok2 << "\n";
        assert(active.size() == 2u && ok1 && ok2);
    }

    // Part C (Negative guard): Genuine sequencing-error 2-SNP bubble on 1x single-copy trunk must STILL be popped
    {
        std::string s_l = make_random_dna(5000, rng);
        std::string s_r = make_random_dna(5000, rng);
        std::string b_hi = s_l.substr(s_l.size() - ol) + b1_mid + s_r.substr(0, ol);
        std::string b_lo = s_l.substr(s_l.size() - ol) + b2_mid + s_r.substr(0, ol);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, s_l, 45.0, false, true});
        g.nodes.push_back(Unitig{1, b_hi, 42.0, false, true});
        g.nodes.push_back(Unitig{2, b_lo, 4.0, false, true});
        g.nodes.push_back(Unitig{3, s_r, 45.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0}); g.add_edge({1, 0}, {3, 0});
        g.add_edge({0, 0}, {2, 0}); g.add_edge({2, 0}, {3, 0});
        size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        auto active = g.collect_active_unitigs();
        std::cout << "  Part C (1x error bubble still popped): popped=" << popped << " active=" << active.size() << "\n";
        assert(popped >= 1u && active.size() == 1u);
    }

    std::cout << "  PASS (2x paralogous SNP bubbles protected & resolved; 1x error bubbles still popped)\n";
}

// TEST 114: Wave 20.1b Isolate single-copy closed 2-arm structural indel/VNTR majority convergence & guards
void test_wave20_isolate_single_copy_vntr_bubble_convergence() {
    std::cout << "[TEST 114] Wave 20.1b single-copy closed 2-arm VNTR bubble majority convergence & guards...\n";
    constexpr int k = 141;
    const size_t ol = static_cast<size_t>(k - 1); // 140
    std::mt19937_64 rng(200115);

    std::string src = make_random_dna(12000, rng);
    std::string dst = make_random_dna(12000, rng);
    // Reproduce exact 43_asm u142 <-> {u116(164bp), u355(335bp)} <-> u81 VNTR structure:
    //   arm_lo: src_tail(140) + core24(24) = 164 bp
    //   arm_hi: src_tail(140) + spacer31(31) + src_tail(140) + core24(24) = 335 bp (171 bp tandem repeat unit!)
    std::string src_tail = src.substr(src.size() - ol);
    std::string core24 = make_random_dna(24, rng);
    std::string spacer31 = make_random_dna(31, rng);
    std::string vntr171 = spacer31 + src_tail; // 171 bp tandem unit ending with src_tail
    std::string arm_lo = src_tail + core24; // 164 bp
    // Ensure dst starts with arm_lo tail (140 bp = src_tail[24..140) + core24)
    dst.replace(0, ol, arm_lo.substr(arm_lo.size() - ol));
    std::string arm_hi = src_tail + vntr171 + core24; // 335 bp, shares exact 140bp prefix & 140bp suffix!
    assert(arm_hi.substr(0, ol) == src.substr(src.size() - ol));
    assert(arm_hi.substr(arm_hi.size() - ol) == dst.substr(0, ol));
    assert(arm_lo.substr(0, ol) == src.substr(src.size() - ol));
    assert(arm_lo.substr(arm_lo.size() - ol) == dst.substr(0, ol));

    std::string expected_major = src + vntr171 + core24 + dst.substr(ol);

    auto build_vntr_graph = [&](double flank_cov, double hi_cov, double lo_cov, bool add_1x_backbone = false) -> BidirectedUnitigGraph {
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, src, flank_cov, false, true});
        g.nodes.push_back(Unitig{1, arm_hi, hi_cov, false, true});
        g.nodes.push_back(Unitig{2, arm_lo, lo_cov, false, true});
        g.nodes.push_back(Unitig{3, dst, flank_cov, false, true});
        if (add_1x_backbone) {
            // Attach a long 1x chromosome trunk to src so comp_med = 140.0 while src/dst are 2x = 280.0
            std::string trunk1 = make_random_dna(30000, rng);
            std::string trunk2 = make_random_dna(30000, rng);
            trunk1.replace(trunk1.size() - ol, ol, src.substr(0, ol));
            trunk2.replace(trunk2.size() - ol, ol, src.substr(0, ol));
            g.nodes.push_back(Unitig{4, trunk1, 140.0, false, true});
            g.nodes.push_back(Unitig{5, trunk2, 140.0, false, true});
            g.out_adj.assign(12, {});
            g.add_edge({4, 0}, {0, 0});
            g.add_edge({5, 0}, {0, 0});
        } else {
            g.out_adj.assign(8, {});
        }
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {3, 0});
        g.add_edge({2, 0}, {3, 0});
        return g;
    };

    // Positive A: isolate post_pe, 1x flanks at k=141 (k-mer cov=35 -> phys~140x), hi=25 (68%), lo=11.6 (32%),
    // raw k-mer z=2.22 < 3.0, while conservative physical-read z >= 4.4 >= 3.0 -> must converge to major!
    {
        auto g = build_vntr_graph(35.0, 25.0, 11.6, false);
        size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        auto active = g.collect_active_unitigs();
        bool matches_major = (active.size() == 1u &&
                              (active[0].seq == expected_major || active[0].seq == rev_comp_str(expected_major)));
        std::cout << "  Positive A (k=141 68/32 single-copy VNTR): popped=" << popped
                  << " active=" << active.size() << " matches_major=" << matches_major << "\n";
        assert(popped >= 1u && matches_major);
    }

    // Negative B: Balanced 50/50 polymorphism (hi=72, lo=68, ratio=0.94, z=0.34) must NOT arbitrarily collapse
    {
        auto g = build_vntr_graph(140.0, 72.0, 68.0, false);
        size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        assert(popped == 0u && g.nodes[1].active && g.nodes[2].active);
    }

    // Negative C: 2x split repeat (comp_med=140, flanks=280, hi=185, lo=95 -> ratio=0.51, z=5.4, yet 2x!) must NOT collapse
    {
        auto g = build_vntr_graph(280.0, 185.0, 95.0, true);
        size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        std::cout << "  Negative C (2x repeat split guard): popped=" << popped << "\n";
        assert(popped == 0u && g.nodes[1].active && g.nodes[2].active);
    }

    // Negative D: Metagenome mode with identical 68/32 depths must preserve both substrain structural alleles
    {
        auto g = build_vntr_graph(140.0, 95.0, 45.0, false);
        size_t popped = g.pop_superbubbles("metagenome", /*post_pe=*/true, 150.0);
        assert(popped == 0u && g.nodes[1].active && g.nodes[2].active);
    }

    std::cout << "  PASS (single-copy VNTR majority converged; 50/50, 2x repeat split & metagenome guarded)\n";
}

// TEST 115: Wave 20.2 Composite acyclic repeat DAG with long single-copy direct-repeat loop port (U in both I and O)
void test_wave20_composite_dag_direct_loop_port_and_guards() {
    std::cout << "[TEST 115] Wave 20.2 composite DAG with long single-copy direct-loop port & guards...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1); // 118
    std::mt19937_64 rng(200116);

    // Exact 1_asm NODE_26 composite topology:
    //   C = {R1(2x, 124bp, step=6), R2(3x, 220bp, step=102), R3(2x, 180bp, step=62)} (strict DAG, max_net = 170bp < ins.p99)
    //   External ports:
    //     I_ports = {I1(3kb), I2(3kb), U(2.4kb)}
    //     O_ports = {O1(3kb), O2(3kb), U(2.4kb)}   <-- U is a long single-copy direct-repeat loop arm in BOTH I & O!
    //   True chromosomes:
    //     chr1 = I1 -> R1 -> R2 -> O1
    //     chr2 = I2 -> R1 -> R2 -> R3 -> U -> R2 -> R3 -> O2
    std::string i1_pre = make_random_dna(3000, rng);
    std::string i2_pre = make_random_dna(3000, rng);
    std::string ov_r1 = make_random_dna(ol, rng);
    std::string st_r1 = make_random_dna(6, rng);
    std::string st_r2 = make_random_dna(102, rng);
    std::string st_r3 = make_random_dna(62, rng);
    std::string u_mid = make_random_dna(2400, rng);
    std::string o1_suf = make_random_dna(3000, rng);
    std::string o2_suf = make_random_dna(3000, rng);

    std::string n_I1 = i1_pre + ov_r1;
    std::string n_I2 = i2_pre + ov_r1;
    std::string n_R1 = ov_r1 + st_r1;                     // 124 bp (step=6)
    std::string ov_r2 = n_R1.substr(n_R1.size() - ol);
    std::string n_R2 = ov_r2 + st_r2;                     // 220 bp (step=102)
    std::string ov_r3 = n_R2.substr(n_R2.size() - ol);
    std::string n_R3 = ov_r3 + st_r3;                     // 180 bp (step=62)
    std::string ov_after_r3 = n_R3.substr(n_R3.size() - ol);
    // U starts with ov_after_r3 (from R3) and ends with ov_r2 (into R2)
    std::string n_U = ov_after_r3 + u_mid + ov_r2;        // 2636 bp
    std::string n_O1 = ov_r3 + o1_suf;
    std::string n_O2 = ov_after_r3 + o2_suf;

    std::string chr1 = i1_pre + ov_r1 + st_r1 + st_r2 + o1_suf;
    std::string chr2 = i2_pre + ov_r1 + st_r1 + st_r2 + st_r3 + u_mid + ov_r2 + st_r2 + st_r3 + o2_suf;
    // Cross chimeras for negative guard
    std::string chim1 = i1_pre + ov_r1 + st_r1 + st_r2 + st_r3 + u_mid + ov_r2 + st_r2 + st_r3 + o2_suf;
    std::string chim2 = i2_pre + ov_r1 + st_r1 + st_r2 + o1_suf;

    auto make_graph = [&]() -> BidirectedUnitigGraph {
        BidirectedUnitigGraph g(k);
        // 0:I1, 1:I2, 2:R1(2x), 3:R2(3x), 4:R3(2x), 5:U(1x), 6:O1, 7:O2
        g.nodes.push_back(Unitig{0, n_I1, 45.0, false, true});
        g.nodes.push_back(Unitig{1, n_I2, 45.0, false, true});
        g.nodes.push_back(Unitig{2, n_R1, 90.0, false, true});
        g.nodes.push_back(Unitig{3, n_R2, 135.0, false, true});
        g.nodes.push_back(Unitig{4, n_R3, 90.0, false, true});
        g.nodes.push_back(Unitig{5, n_U, 45.0, false, true});
        g.nodes.push_back(Unitig{6, n_O1, 45.0, false, true});
        g.nodes.push_back(Unitig{7, n_O2, 45.0, false, true});
        g.out_adj.assign(16, {});
        g.add_edge({0, 0}, {2, 0}); // I1 -> R1
        g.add_edge({1, 0}, {2, 0}); // I2 -> R1
        g.add_edge({2, 0}, {3, 0}); // R1 -> R2
        g.add_edge({5, 0}, {3, 0}); // U  -> R2
        g.add_edge({3, 0}, {6, 0}); // R2 -> O1
        g.add_edge({3, 0}, {4, 0}); // R2 -> R3
        g.add_edge({4, 0}, {5, 0}); // R3 -> U
        g.add_edge({4, 0}, {7, 0}); // R3 -> O2
        return g;
    };

    // Case A (Positive): Clear PE support across 170 bp composite DAG with direct-loop port U
    {
        std::string r1p = TMP_DIR + "/t116a_r1.fq";
        std::string r2p = TMP_DIR + "/t116a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chr1, false, 50.0, 150, 380.0, 45.0, 0.0, rng, f1, f2, "t116a1", id);
            simulate_pe_reads(chr2, false, 50.0, 150, 380.0, 45.0, 0.0, rng, f1, f2, "t116a2", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        auto g = make_graph();
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
        auto active = g.collect_active_unitigs();
        bool ok1 = false, ok2 = false;
        for (const auto& u : active) {
            if (u.seq == chr1 || u.seq == rev_comp_str(chr1)) ok1 = true;
            if (u.seq == chr2 || u.seq == rev_comp_str(chr2)) ok2 = true;
        }
        std::cout << "  Case A (3x3 DAG with direct-loop port U): active=" << active.size()
                  << " ok1=" << ok1 << " ok2=" << ok2 << "\n";
        assert(active.size() == 2u && ok1 && ok2);
    }

    // Case B (Negative guard): 50/50 ambiguous phasing between I1 and I2 -> must NOT fabricate a chimera
    {
        std::string r1p = TMP_DIR + "/t116b_r1.fq";
        std::string r2p = TMP_DIR + "/t116b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chr1, false, 25.0, 150, 380.0, 45.0, 0.0, rng, f1, f2, "t116b1", id);
            simulate_pe_reads(chr2, false, 25.0, 150, 380.0, 45.0, 0.0, rng, f1, f2, "t116b2", id);
            simulate_pe_reads(chim1, false, 25.0, 150, 380.0, 45.0, 0.0, rng, f1, f2, "t116b3", id);
            simulate_pe_reads(chim2, false, 25.0, 150, 380.0, 45.0, 0.0, rng, f1, f2, "t116b4", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);
        auto g = make_graph();
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
        auto active = g.collect_active_unitigs();
        bool bad_chim = false;
        for (const auto& u : active) {
            if (u.seq == chim1 || u.seq == rev_comp_str(chim1) ||
                u.seq == chim2 || u.seq == rev_comp_str(chim2)) {
                bad_chim = true;
            }
        }
        std::cout << "  Case B (50/50 ambiguity guard): active=" << active.size()
                  << " bad_chim=" << bad_chim << "\n";
        assert(!bad_chim);
    }

    std::cout << "  PASS (direct-loop port U resolved cleanly; 50/50 ambiguity guarded)\n";
}

// TEST 116: Wave 20.3 guards:
//   (A) 10x high-copy repeat with 5% sequencing error bubble (lo >= 0.45*comp_med, ratio=0.05) MUST still pop;
//   (B) ExSpander decide_next MUST NOT consume unanchored sub3(REPEAT, REPEAT, cand) to bridge a wrong copy!
void test_wave20_unanchored_repeat_sub3_and_high_copy_err_guards() {
    std::cout << "[TEST 116] Wave 20.3 high-copy 5% error bubble pop & unanchored sub3(REP,REP,c) chimera guard...\n";
    constexpr int k = 77;
    const size_t ol = static_cast<size_t>(k - 1); // 76
    std::mt19937_64 rng(2001163);

    // Part A: 10x high-copy repeat (flank=350x, hi=330x, lo=20x vs 1x comp_med=35x -> lo>=0.45*35 yet ratio=0.06!)
    // Must STILL be popped so 10x repeats (like 5_asm u290) do not shatter into error fragments!
    {
        std::string trunk = make_random_dna(20000, rng);
        std::string r_in = make_random_dna(200, rng);
        std::string r_out = make_random_dna(200, rng);
        trunk.replace(trunk.size() - ol, ol, r_in.substr(0, ol));
        std::string b_hi = r_in.substr(r_in.size() - ol) + make_random_dna(15, rng) + r_out.substr(0, ol);
        std::string b_lo = b_hi;
        b_lo[ol + 7] = mutate_base(b_lo[ol + 7], rng);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, trunk, 35.0, false, true});
        g.nodes.push_back(Unitig{1, r_in, 350.0, false, true});
        g.nodes.push_back(Unitig{2, b_hi, 330.0, false, true});
        g.nodes.push_back(Unitig{3, b_lo, 20.0, false, true});
        g.nodes.push_back(Unitig{4, r_out, 350.0, false, true});
        g.out_adj.assign(10, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({1, 0}, {2, 0}); g.add_edge({2, 0}, {4, 0});
        g.add_edge({1, 0}, {3, 0}); g.add_edge({3, 0}, {4, 0});

        size_t p_sb = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        std::cout << "  Part A (10x repeat 5% err bubble): p_sb=" << p_sb
                  << " lo_active=" << g.nodes[3].active << "\n";
        assert(p_sb >= 1u && !g.nodes[3].active);
    }

    // Part B: Exact ecoli u50 anti-chimera motif:
    //   True Copy 1: A1(3kb) -> R1(2x, 120bp) -> R2(2x, 90bp) -> O1(dead/zero-PE arm, 500bp)
    //   True Copy 2: A2(3kb) -> R1(2x, 120bp) -> R2(2x, 90bp) -> O2(3kb)
    // Reads come from A2->R1->R2->O2 (giving strong sub3(R1, R2, O2)!) and A1->R1 (truncated before O1),
    // with insert=175bp too short to span R1+R2 (net=44+14=58? Make R1=210bp, R2=90bp so total net=148bp
    // with 101bp reads, insert=175 +/- 10bp: NO read or PE spans A1->O2, ONLY unanchored sub3(R1, R2, O2) exists!).
    // ExSpander MUST NOT fuse A1 to O2 using unanchored sub3(R1, R2, O2)!
    {
        std::string a1_pre = make_random_dna(3000, rng);
        std::string a2_pre = make_random_dna(3000, rng);
        std::string ov_r1 = make_random_dna(ol, rng);
        std::string st_r1 = make_random_dna(130, rng); // R1 len=206 (net=130)
        std::string st_r2 = make_random_dna(12, rng);  // R2 len=88 (net=12)
        std::string o1_suf = make_random_dna(1500, rng);
        std::string o2_suf = make_random_dna(3000, rng);

        std::string n_A1 = a1_pre + ov_r1;
        std::string n_A2 = a2_pre + ov_r1;
        std::string n_R1 = ov_r1 + st_r1;
        std::string ov_r2 = n_R1.substr(n_R1.size() - ol);
        std::string n_R2 = ov_r2 + st_r2;
        std::string ov_o = n_R2.substr(n_R2.size() - ol);
        std::string n_O1 = ov_o + o1_suf;
        std::string n_O2 = ov_o + o2_suf;

        // Copy 2 complete reads (creates strong sub3(R1, R2, O2) = ~15 reads)
        std::string seq_copy2 = a2_pre + ov_r1 + st_r1 + st_r2 + o2_suf;
        // Copy 1 only sequenced on A1+R1 and separately on O1 (simulating coverage gap at R2->O1)
        std::string seq_a1_only = a1_pre + ov_r1 + st_r1;
        std::string chim_a1_o2 = a1_pre + ov_r1 + st_r1 + st_r2 + o2_suf;

        std::string r1p = TMP_DIR + "/t116b_r1.fq";
        std::string r2p = TMP_DIR + "/t116b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(seq_copy2, false, 30.0, 101, 175.0, 10.0, 0.0, rng, f1, f2, "t116b2", id);
            simulate_pe_reads(seq_a1_only, false, 30.0, 101, 175.0, 10.0, 0.0, rng, f1, f2, "t116b1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mp = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015);

        BidirectedUnitigGraph g(k);
        // 0:A1, 1:A2, 2:R1(2x), 3:R2(2x), 4:O1, 5:O2
        g.nodes.push_back(Unitig{0, n_A1, 25.0, false, true});
        g.nodes.push_back(Unitig{1, n_A2, 25.0, false, true});
        g.nodes.push_back(Unitig{2, n_R1, 55.0, false, true});
        g.nodes.push_back(Unitig{3, n_R2, 55.0, false, true});
        g.nodes.push_back(Unitig{4, n_O1, 25.0, false, true});
        g.nodes.push_back(Unitig{5, n_O2, 25.0, false, true});
        g.out_adj.assign(12, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({3, 0}, {4, 0});
        g.add_edge({3, 0}, {5, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, &mp);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 2);
        auto active = g.collect_active_unitigs();
        bool fused_chimera = false;
        std::string a1_tag = a1_pre.substr(1000, 100);
        std::string o2_tag = o2_suf.substr(1000, 100);
        std::string a1_tag_rc = rev_comp_str(a1_tag);
        std::string o2_tag_rc = rev_comp_str(o2_tag);
        for (const auto& u : active) {
            bool has_a1 = (u.seq.find(a1_tag) != std::string::npos || u.seq.find(a1_tag_rc) != std::string::npos);
            bool has_o2 = (u.seq.find(o2_tag) != std::string::npos || u.seq.find(o2_tag_rc) != std::string::npos);
            if (has_a1 && has_o2) fused_chimera = true;
        }
        std::cout << "  Part B (unanchored sub3(R1,R2,O2) guard): active=" << active.size()
                  << " fused_chimera=" << fused_chimera << "\n";
        assert(!fused_chimera);
    }

    std::cout << "  PASS (high-copy 5% error popped & unanchored repeat-repeat sub3 chimera blocked)\n";
}

} // namespace ngcs_test
