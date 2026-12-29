// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

// TEST 100: Wave 17.1 short-period VNTR closed tandem self-loop connectivity vs copy-count decoupling
void test_wave17_short_period_tandem_self_loop_decoupling() {
    std::cout << "[TEST 100] Wave 17.1 short-period 6bp VNTR closed tandem self-loop decoupling & guards...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1); // 118
    std::mt19937_64 rng(170100);

    // 6-bp microsatellite unit ("GCAACA") repeated so that step_R = 6 bp << insert_sigma (64 bp).
    const std::string unit6 = "GCAACA";
    std::string rep_ol;
    while (rep_ol.size() < ol) rep_ol += unit6;
    rep_ol.resize(ol); // 118 bp periodic prefix/suffix (19*6 + 4)
    // Node R = rep_ol + unit6 shifted so head(118) == tail(118) == rep_ol and len(R) = 124 (step_R = 6)!
    std::string r_seq = rep_ol;
    for (size_t i = 0; i < 6u; ++i) r_seq.push_back(rep_ol[(ol + i) % 6u]);
    assert(r_seq.size() == ol + 6u);
    assert(r_seq.substr(0, ol) == rep_ol);
    assert(r_seq.substr(6, ol) == rep_ol);

    std::string flank_a = make_random_dna(4000, rng);
    std::string flank_b = make_random_dna(4000, rng);
    std::string nA = flank_a + rep_ol;
    std::string nB = rep_ol + flank_b;

    // Case A (Positive): m = 7 copies of 6-bp unit (total repeat 160 bp > 150 bp read length),
    // with companion shortcut edge A -> B and wide insert_std = 64 bp so adjacent LL(6) vs LL(7) < 4.0.
    {
        const int true_m = 7;
        std::string truth = flank_a + rep_ol;
        for (int c = 0; c < true_m; ++c) truth += r_seq.substr(ol, 6u);
        truth += flank_b;

        std::string r1p = TMP_DIR + "/t100a_r1.fq";
        std::string r2p = TMP_DIR + "/t100a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth, false, 60.0, 150, 335.0, 64.0, 0.0, rng, f1, f2, "t100a", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, nA, 60.0, false, true});
        g.nodes.push_back(Unitig{1, r_seq, 60.0 * static_cast<double>(true_m), false, true});
        g.nodes.push_back(Unitig{2, nB, 60.0, false, true});
        g.out_adj.assign(6, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({1, 0}, {1, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({0, 0}, {2, 0}); // companion shortcut A -> B

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        std::cout << "  Case A (closed 6bp VNTR m=7): active=" << active.size()
                  << " len=" << (active.empty() ? 0 : active[0].seq.size())
                  << " truth=" << truth.size() << "\n";
        assert(active.size() == 1u);
        size_t got_len = active[0].seq.size();
        size_t diff_bp = (got_len > truth.size()) ? (got_len - truth.size()) : (truth.size() - got_len);
        assert(diff_bp <= 18u); // within +/-3 6bp units while preserving exact unique flanks
        std::string out_s = active[0].seq;
        std::string out_rc = rev_comp_str(out_s);
        bool flanks_ok = (
            (out_s.find(flank_a.substr(0, 200)) != std::string::npos &&
             out_s.find(flank_b.substr(flank_b.size() - 200)) != std::string::npos) ||
            (out_rc.find(flank_a.substr(0, 200)) != std::string::npos &&
             out_rc.find(flank_b.substr(flank_b.size() - 200)) != std::string::npos)
        );
        assert(flanks_ok);
    }

    // Case B (Negative - disconnected flanks with ZERO spanning PE must NEVER be linked)
    {
        std::string r1p = TMP_DIR + "/t100b_r1.fq";
        std::string r2p = TMP_DIR + "/t100b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(nA, false, 60.0, 150, 335.0, 64.0, 0.0, rng, f1, f2, "t100ba", id);
            simulate_pe_reads(nB, false, 60.0, 150, 335.0, 64.0, 0.0, rng, f1, f2, "t100bb", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, nA, 60.0, false, true});
        g.nodes.push_back(Unitig{1, r_seq, 420.0, false, true});
        g.nodes.push_back(Unitig{2, nB, 60.0, false, true});
        g.out_adj.assign(6, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({1, 0}, {1, 0});
        g.add_edge({1, 0}, {2, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        std::cout << "  Case B (zero spanning PE guard): active=" << active.size() << "\n";
        assert(active.size() >= 2u);
    }

    // Case C (Negative - non-closed competing exit C on A must NOT allow blind decoupling into B)
    {
        std::string flank_c = make_random_dna(4000, rng);
        std::string nC = rep_ol + flank_c;
        std::string truth_ac = flank_a + rep_ol + flank_c;
        std::string r1p = TMP_DIR + "/t100c_r1.fq";
        std::string r2p = TMP_DIR + "/t100c_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth_ac, false, 60.0, 150, 335.0, 64.0, 0.0, rng, f1, f2, "t100cac", id);
            simulate_pe_reads(nB, false, 60.0, 150, 335.0, 64.0, 0.0, rng, f1, f2, "t100cb", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, nA, 60.0, false, true});
        g.nodes.push_back(Unitig{1, r_seq, 420.0, false, true});
        g.nodes.push_back(Unitig{2, nB, 60.0, false, true});
        g.nodes.push_back(Unitig{3, nC, 60.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({1, 0}, {1, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({0, 0}, {3, 0}); // competing true exit A -> C

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool fused_ab = false;
        for (const auto& u : active) {
            std::string urc = rev_comp_str(u.seq);
            bool has_a = (u.seq.find(flank_a.substr(0, 200)) != std::string::npos ||
                          urc.find(flank_a.substr(0, 200)) != std::string::npos);
            bool has_b = (u.seq.find(flank_b.substr(flank_b.size() - 200)) != std::string::npos ||
                          urc.find(flank_b.substr(flank_b.size() - 200)) != std::string::npos);
            if (has_a && has_b) fused_ab = true;
        }
        std::cout << "  Case C (competing branch guard): active=" << active.size() << " fused_ab=" << fused_ab << "\n";
        assert(!fused_ab);
    }

    std::cout << "  PASS (short-period closed VNTR unfolded cleanly; disconnected & competing branches blocked)\n";
}

// TEST 101: Wave 17.2 Lander-Waterman M/D/inf expected gap-cluster gate for raw high-k tiers
void test_wave17_high_k_lw_net_gain_gate() {
    std::cout << "[TEST 101] Wave 17.2 high-k Lander-Waterman M/D/inf net-gain gate...\n";
    std::mt19937_64 rng(170101);

    auto make_graph_with_branches = [&](size_t total_bp, size_t n_short_branches, int k_cur) {
        BidirectedUnitigGraph g(k_cur);
        size_t remain = total_bp;
        uint32_t nid = 0;
        // Main long single-copy backbone
        size_t main_len = (remain > n_short_branches * 1000u) ? (remain - n_short_branches * 1000u) : 10000u;
        g.nodes.push_back(Unitig{nid++, make_random_dna(main_len, rng), 10.0, false, true});
        // Add n_short_branches branching nodes shorter than 77 bp (len = 65 bp)
        for (size_t i = 0; i < n_short_branches; ++i) {
            uint32_t u_in1 = nid++;
            uint32_t u_in2 = nid++;
            uint32_t u_rep = nid++;
            uint32_t u_out1 = nid++;
            uint32_t u_out2 = nid++;
            g.nodes.push_back(Unitig{u_in1, make_random_dna(300, rng), 10.0, false, true});
            g.nodes.push_back(Unitig{u_in2, make_random_dna(300, rng), 10.0, false, true});
            g.nodes.push_back(Unitig{u_rep, make_random_dna(65, rng), 20.0, false, true});
            g.nodes.push_back(Unitig{u_out1, make_random_dna(300, rng), 10.0, false, true});
            g.nodes.push_back(Unitig{u_out2, make_random_dna(300, rng), 10.0, false, true});
            g.out_adj.resize(static_cast<size_t>(nid) * 2u);
            g.add_edge({u_in1, 0}, {u_rep, 0});
            g.add_edge({u_in2, 0}, {u_rep, 0});
            g.add_edge({u_rep, 0}, {u_out1, 0});
            g.add_edge({u_rep, 0}, {u_out2, 0});
        }
        g.out_adj.resize(static_cast<size_t>(nid) * 2u);
        return g;
    };

    auto make_mock_pool = [](size_t n_reads, size_t read_len) {
        ReadPairPool p;
        p.loaded = true;
        p.has_r2 = true;
        p.base_offsets.resize(n_reads + 1u);
        for (size_t i = 0; i <= n_reads; ++i) p.base_offsets[i] = i * read_len;
        p.total_bases = n_reads * read_len;
        return p;
    };

    MergeReport empty_merged;
    BidirectedUnitigGraph g55 = make_graph_with_branches(400000u, 15u, 55);

    // Case A: Low-depth ~18.5x PE101 evaluating k=77 (400 kb * 18.5 / 101 ~= 73,267 reads -> lambda(77) ~= 4.58)
    // M/D/inf expected gap clusters ~= (400000/25) * 4.58^2 * exp(-4.58) ~= 3440 >> 15 resolvable branches -> STOP!
    {
        ReadPairPool p_low = make_mock_pool(73267u, 101u);
        auto st = evaluate_next_k_support(77, g55, &p_low, empty_merged, 0.0, 2, false, 119);
        std::cout << "  Case A (18.5x PE101 -> k=77): lambda=" << st.lambda_eff
                  << " E_gap_clusters=" << st.expected_gap_clusters
                  << " res_k_br=" << st.resolvable_k_branches
                  << " net_ok=" << st.raw_ladder_net_gain_ok << "\n";
        assert(st.expected_gap_clusters > 500.0);
        assert(!st.raw_ladder_net_gain_ok);
    }

    // Case B: Moderate-depth 35x PE150 evaluating k=77 (400 kb * 35 / 150 ~= 93,333 reads -> lambda(77) ~= 17.3)
    // E_gap_clusters ~= (400000/74) * 17.3^2 * exp(-17.3) ~= 0.05 << 15 branches -> ALLOW!
    {
        ReadPairPool p_mid = make_mock_pool(93333u, 150u);
        auto st = evaluate_next_k_support(77, g55, &p_mid, empty_merged, 0.0, 2, false, 119);
        std::cout << "  Case B (35x PE150 -> k=77): lambda=" << st.lambda_eff
                  << " E_gap_clusters=" << st.expected_gap_clusters
                  << " net_ok=" << st.raw_ladder_net_gain_ok << "\n";
        assert(st.expected_gap_clusters < 1.0);
        assert(st.raw_ladder_net_gain_ok);
    }

    // Case C: High-depth 180x PE150 evaluating k=119 (lambda(119) ~= 38.4) -> ALLOW!
    {
        ReadPairPool p_hi = make_mock_pool(480000u, 150u);
        BidirectedUnitigGraph g99 = make_graph_with_branches(400000u, 10u, 99);
        auto st = evaluate_next_k_support(119, g99, &p_hi, empty_merged, 0.0, 9, false, 119);
        std::cout << "  Case C (180x PE150 -> k=119): lambda=" << st.lambda_eff
                  << " E_gap_clusters=" << st.expected_gap_clusters
                  << " net_ok=" << st.raw_ladder_net_gain_ok << "\n";
        assert(st.expected_gap_clusters < 0.01);
        assert(st.raw_ladder_net_gain_ok);
    }

    std::cout << "  PASS (LW M/D/inf gap-cluster gate blocks low-cov k=77 collapse and allows 35x/180x ladders)\n";
}

// TEST 102: Wave 17.3 Contracted Graph cyclic composite repeat cluster port resolution & anti-chimera guards
void test_wave17_contracted_cyclic_cluster_resolver() {
    std::cout << "[TEST 102] Wave 17.3 Contracted Graph cyclic composite repeat cluster resolver...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1); // 118
    std::mt19937_64 rng(170102);

    // Construct a cyclic composite repeat cluster mirroring 1_asm Gap2 (69->101->377->310->15 + cycle 101->153->64->101):
    //   Long ports: I0 (3.5kb), I1 (3.5kb) -> Cluster C -> O0 (3.5kb), O1 (3.5kb)
    //   Internal cluster C has a 3-node directed cycle: R1 -> C1 -> C2 -> R1
    //   Path 0 (true chromosome 1): I0 -> R1(step=12) -> M1(step=110) -> W1(step=22, low local cov=15x!) -> O0  (net=144bp)
    //   Path 1 (true chromosome 2): I1 -> R1(step=12) -> C1(step=100) -> O1                                      (net=112bp)
    //   Cycle back-edge:            C1 -> C2(step=18) -> R1  (creates internal cycle so DAG-only resolver skips it!)
    std::string s_i0 = make_random_dna(3500, rng);
    std::string s_i1 = make_random_dna(3500, rng);
    std::string r1_step = make_random_dna(12, rng);
    std::string m1_step = make_random_dna(110, rng);
    std::string w1_step = make_random_dna(22, rng);
    std::string c1_step = make_random_dna(100, rng);
    std::string c2_step = make_random_dna(18, rng);
    std::string s_o0_tail = make_random_dna(3500, rng);
    std::string s_o1_tail = make_random_dna(3500, rng);

    // Exact (k-1)=118 overlap construction so every graph edge satisfies suffix(118)==prefix(118)
    std::string ov_r1 = make_random_dna(ol, rng);
    std::string n_I0 = s_i0 + ov_r1;
    std::string n_I1 = s_i1 + ov_r1;
    std::string n_R1 = ov_r1 + r1_step;                            // len=130, head=ov_r1
    std::string ov_m1 = n_R1.substr(n_R1.size() - ol);
    std::string n_M1 = ov_m1 + m1_step;                            // len=228
    std::string ov_w1 = n_M1.substr(n_M1.size() - ol);
    std::string n_W1 = ov_w1 + w1_step;                            // len=140
    std::string ov_o0 = n_W1.substr(n_W1.size() - ol);
    std::string n_O0 = ov_o0 + s_o0_tail;

    std::string n_C1 = ov_m1 + c1_step;                            // len=218
    std::string ov_o1 = n_C1.substr(n_C1.size() - ol);
    std::string n_O1 = ov_o1 + s_o1_tail;
    // Cycle return node C2: head = ov_o1 (118bp), tail = ov_r1 (118bp) -> len = 118 + 18 + 118 = 254 (cyclic!)
    std::string n_C2 = ov_o1 + c2_step + ov_r1;

    std::string truth0 = s_i0 + ov_r1 + r1_step + m1_step + w1_step + s_o0_tail;
    std::string truth1 = s_i1 + ov_r1 + r1_step + c1_step + s_o1_tail;

    // Case A (Positive): PE reads span the cyclic cluster -> both paths resolved 0-N without misassembly
    {
        std::string r1p = TMP_DIR + "/t102a_r1.fq";
        std::string r2p = TMP_DIR + "/t102a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth0, false, 60.0, 150, 380.0, 40.0, 0.0, rng, f1, f2, "t102a0", id);
            simulate_pe_reads(truth1, false, 60.0, 150, 380.0, 40.0, 0.0, rng, f1, f2, "t102a1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        BidirectedUnitigGraph g(k);
        // 0:I0, 1:I1, 2:R1, 3:M1, 4:W1(low cov=15!), 5:C1, 6:C2(cycle back!), 7:O0, 8:O1
        g.nodes.push_back(Unitig{0, n_I0, 60.0, false, true});
        g.nodes.push_back(Unitig{1, n_I1, 60.0, false, true});
        g.nodes.push_back(Unitig{2, n_R1, 120.0, false, true});
        g.nodes.push_back(Unitig{3, n_M1, 55.0, false, true});
        g.nodes.push_back(Unitig{4, n_W1, 15.0, false, true}); // local coverage dip (0.25x of flank!)
        g.nodes.push_back(Unitig{5, n_C1, 75.0, false, true});
        g.nodes.push_back(Unitig{6, n_C2, 20.0, false, true});
        g.nodes.push_back(Unitig{7, n_O0, 60.0, false, true});
        g.nodes.push_back(Unitig{8, n_O1, 60.0, false, true});
        g.out_adj.assign(18, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({3, 0}, {4, 0});
        g.add_edge({4, 0}, {7, 0});
        g.add_edge({2, 0}, {5, 0});
        g.add_edge({5, 0}, {8, 0});
        g.add_edge({5, 0}, {6, 0}); // internal cycle R1 -> C1 -> C2 -> R1
        g.add_edge({6, 0}, {2, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool found0 = false, found1 = false;
        std::string t0_rc = rev_comp_str(truth0);
        std::string t1_rc = rev_comp_str(truth1);
        for (const auto& u : active) {
            if (u.seq == truth0 || u.seq == t0_rc) found0 = true;
            if (u.seq == truth1 || u.seq == t1_rc) found1 = true;
        }
        std::cout << "  Case A (cyclic cluster): active=" << active.size()
                  << " found0=" << found0 << " found1=" << found1 << "\n";
        assert(found0 && found1);
    }

    // Case B (Negative - ambiguous equal cross-support across cyclic cluster MUST NOT fuse chimeras)
    {
        std::string truth_x0 = s_i0 + ov_r1 + r1_step + c1_step + s_o1_tail; // crossed
        std::string truth_x1 = s_i1 + ov_r1 + r1_step + m1_step + w1_step + s_o0_tail; // crossed
        std::string r1p = TMP_DIR + "/t102b_r1.fq";
        std::string r2p = TMP_DIR + "/t102b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // Balanced 50/50 evidence for both pairings (unresolvable recombination)
            simulate_pe_reads(truth0, false, 30.0, 150, 380.0, 40.0, 0.0, rng, f1, f2, "t102b0", id);
            simulate_pe_reads(truth1, false, 30.0, 150, 380.0, 40.0, 0.0, rng, f1, f2, "t102b1", id);
            simulate_pe_reads(truth_x0, false, 30.0, 150, 380.0, 40.0, 0.0, rng, f1, f2, "t102b2", id);
            simulate_pe_reads(truth_x1, false, 30.0, 150, 380.0, 40.0, 0.0, rng, f1, f2, "t102b3", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, n_I0, 60.0, false, true});
        g.nodes.push_back(Unitig{1, n_I1, 60.0, false, true});
        g.nodes.push_back(Unitig{2, n_R1, 120.0, false, true});
        g.nodes.push_back(Unitig{3, n_M1, 60.0, false, true});
        g.nodes.push_back(Unitig{4, n_W1, 60.0, false, true});
        g.nodes.push_back(Unitig{5, n_C1, 60.0, false, true});
        g.nodes.push_back(Unitig{6, n_C2, 20.0, false, true});
        g.nodes.push_back(Unitig{7, n_O0, 60.0, false, true});
        g.nodes.push_back(Unitig{8, n_O1, 60.0, false, true});
        g.out_adj.assign(18, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({3, 0}, {4, 0});
        g.add_edge({4, 0}, {7, 0});
        g.add_edge({2, 0}, {5, 0});
        g.add_edge({5, 0}, {8, 0});
        g.add_edge({5, 0}, {6, 0});
        g.add_edge({6, 0}, {2, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool any_long_fusion = false;
        for (const auto& u : active) {
            if (u.seq.size() >= 6000u) any_long_fusion = true;
        }
        std::cout << "  Case B (balanced ambiguous guard): active=" << active.size()
                  << " any_long_fusion=" << any_long_fusion << "\n";
        assert(!any_long_fusion);
    }

    std::cout << "  PASS (cyclic cluster resolved both true paths & blocked ambiguous 50/50 chimera)\n";
}

// TEST 103: Wave 17.4 short systematic-error tip mass dominance & dead-end short-tip brush bridging
void test_wave17_short_tip_mass_and_brush_deadend_bridging() {
    std::cout << "[TEST 103] Wave 17.4 short sys-err tip mass dominance & dead-end brush bridging...\n";
    constexpr int k = 77;
    const size_t ol = static_cast<size_t>(k - 1); // 76
    std::mt19937_64 rng(170103);
    auto alt_base = [](char c) -> char {
        return (c == 'A') ? 'G' : ((c == 'G') ? 'C' : ((c == 'C') ? 'T' : 'A'));
    };

    // Part A: 1-bp systematic error dead-end tip (len=77, cov=7.0) blocking two long single-copy trunks
    // A(2000bp, 5.6x) -> B(2000bp, 6.2x) on non-repeat anchor B.
    {
        std::string trunk = make_random_dna(3924, rng);
        std::string sA = trunk.substr(0, 2000);
        std::string sB = trunk.substr(2000 - ol); // 2000 bp
        // 1-bp dead-end incoming tip into B: differs at first base before B's head(ol)
        std::string sTip = std::string(1u, alt_base(sA[2000 - ol - 1])) + sB.substr(0, ol);
        assert(sTip.size() == static_cast<size_t>(k));

        // A1 (Positive - isolate): must clip 1-bp systematic-error tip and contract to 1 trunk
        BidirectedUnitigGraph g_iso(k);
        g_iso.nodes.push_back(Unitig{0, sA, 5.6, false, true});
        g_iso.nodes.push_back(Unitig{1, sB, 6.2, false, true});
        g_iso.nodes.push_back(Unitig{2, sTip, 7.0, false, true});
        g_iso.out_adj.assign(6, {});
        g_iso.add_edge({0, 0}, {1, 0});
        g_iso.add_edge({2, 0}, {1, 0});
        size_t clipped = g_iso.clip_tips("isolate");
        g_iso.contract_linear_paths();
        auto act = g_iso.collect_active_unitigs();
        std::cout << "  Part A1 (isolate 1-bp sys-err tip): clipped=" << clipped << " active=" << act.size() << "\n";
        assert(clipped == 1u && act.size() == 1u && act[0].seq.size() == trunk.size());

        // A2 (Negative - metagenome): must NOT clip
        BidirectedUnitigGraph g_meta(k);
        g_meta.nodes.push_back(Unitig{0, sA, 5.6, false, true});
        g_meta.nodes.push_back(Unitig{1, sB, 6.2, false, true});
        g_meta.nodes.push_back(Unitig{2, sTip, 7.0, false, true});
        g_meta.out_adj.assign(6, {});
        g_meta.add_edge({0, 0}, {1, 0});
        g_meta.add_edge({2, 0}, {1, 0});
        assert(g_meta.clip_tips("metagenome") == 0u);

        // A3 (Negative - repeat anchor B at 2x coverage): must NOT clip even in isolate
        BidirectedUnitigGraph g_rep(k);
        g_rep.nodes.push_back(Unitig{0, sA, 6.0, false, true});
        g_rep.nodes.push_back(Unitig{1, sB, 12.5, false, true}); // 2x repeat anchor!
        g_rep.nodes.push_back(Unitig{2, sTip, 6.5, false, true});
        g_rep.out_adj.assign(6, {});
        g_rep.add_edge({0, 0}, {1, 0});
        g_rep.add_edge({2, 0}, {1, 0});
        assert(g_rep.clip_tips("isolate") == 0u);
    }

    // Part B: Dead-end short-tip brush (A -> {T1(84bp), T2(95bp)}) blocking bridge to B(1000bp)
    {
        std::string truth = make_random_dna(2020, rng);
        std::string sA = truth.substr(0, 1000);
        std::string sB = truth.substr(1012); // +12 bp gap between sA end and sB start
        // Two short dead-end tips hanging off sA tail (like ecoli #4/#5/#10):
        // T1 follows truth for 8 bp, T2 diverges at +1 bp for 15 bp -> equal coverage deadlocks clip_tips
        std::string tailA = sA.substr(sA.size() - ol);
        std::string sT1 = tailA + truth.substr(1000, 8);
        std::string sT2 = tailA + std::string(1u, alt_base(truth[1000])) + make_random_dna(14, rng);

        std::string r1p = TMP_DIR + "/t103b_r1.fq";
        std::string r2p = TMP_DIR + "/t103b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // Spanning reads directly covering sA[950..1051) across the +12 bp gap into sB
            for (int i = 0; i < 6; ++i) {
                size_t st = 945u + static_cast<size_t>(i * 2);
                std::string r1 = truth.substr(st, 101);
                std::string r2 = rev_comp_str(truth.substr(st + 60, 101));
                f1 << "@b" << id << "/1\n" << r1 << "\n+\n" << std::string(101, 'I') << "\n";
                f2 << "@b" << id << "/2\n" << r2 << "\n+\n" << std::string(101, 'I') << "\n";
                id++;
            }
            // Background reads on sA and sB for insert estimation
            simulate_pe_reads(sA, false, 20.0, 101, 180.0, 20.0, 0.0, rng, f1, f2, "t103ba", id);
            simulate_pe_reads(sB, false, 20.0, 101, 180.0, 20.0, 0.0, rng, f1, f2, "t103bb", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        // B1 (Positive): brush {T1, T2} has all dead-end short tips -> must bridge A -> B and deactivate T1/T2
        BidirectedUnitigGraph g_br(k);
        g_br.nodes.push_back(Unitig{0, sA, 6.0, false, true});
        g_br.nodes.push_back(Unitig{1, sB, 6.0, false, true});
        g_br.nodes.push_back(Unitig{2, sT1, 4.0, false, true});
        g_br.nodes.push_back(Unitig{3, sT2, 3.8, false, true});
        g_br.out_adj.assign(8, {});
        g_br.add_edge({0, 0}, {2, 0});
        g_br.add_edge({0, 0}, {3, 0});
        ReadPathStore rps;
        rps.build(g_br, r1p, r2p, 0, 2, &pool);
        size_t nb = DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(g_br, rps, &pool, nullptr, 2, "isolate");
        auto act = g_br.collect_active_unitigs();
        std::cout << "  Part B1 (brush dead-end bridge): bridged=" << nb << " active=" << act.size()
                  << " len=" << (act.empty() ? 0 : act[0].seq.size()) << " truth=" << truth.size() << "\n";
        assert(nb == 1u && act.size() == 1u);
        assert(act[0].seq == truth || act[0].seq == rev_comp_str(truth));

        // B2 (Negative): T2 connects onward to live node C(500bp) -> NOT a dead-end brush, MUST NOT bridge!
        BidirectedUnitigGraph g_live(k);
        std::string sC = sT2.substr(sT2.size() - ol) + make_random_dna(500, rng);
        g_live.nodes.push_back(Unitig{0, sA, 6.0, false, true});
        g_live.nodes.push_back(Unitig{1, sB, 6.0, false, true});
        g_live.nodes.push_back(Unitig{2, sT1, 4.0, false, true});
        g_live.nodes.push_back(Unitig{3, sT2, 3.8, false, true});
        g_live.nodes.push_back(Unitig{4, sC, 6.0, false, true});
        g_live.out_adj.assign(10, {});
        g_live.add_edge({0, 0}, {2, 0});
        g_live.add_edge({0, 0}, {3, 0});
        g_live.add_edge({3, 0}, {4, 0});
        ReadPathStore rps2;
        rps2.build(g_live, r1p, r2p, 0, 2, &pool);
        size_t nb2 = DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(g_live, rps2, &pool, nullptr, 2, "isolate");
        std::cout << "  Part B2 (live branch guard): bridged=" << nb2 << "\n";
        assert(nb2 == 0u);
    }

    std::cout << "  PASS (1-bp sys-err tip clipped safely & dead-end brush bridged cleanly with guards)\n";
}

// TEST 104: Wave 17.5 closed 1-in / 1-out cyclic repeat cluster (bounded revisit + 3-term joint ML)
void test_wave17_closed_1in_1out_cyclic_cluster_ml() {
    std::cout << "[TEST 104] Wave 17.5 closed 1-in/1-out cyclic cluster (1-loop traversal + shortcut guard)...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1); // 118
    std::mt19937_64 rng(170104);

    // Mirror GUI 1_asm BFS 2 (173 -> 78 -> 295 -> 120 -> 78 -> 285 -> 127 -> 32 -> 35, 412bp)
    // with two competing low-cov shortcut edges (285->226->35 and 295->224->32) that blocked simple-path resolution:
    //   I0 (4kb) -> R0(step=4) -> { L1(step=6) -> L2(step=126) -> R0 [1-loop],
    //                               M1(step=119) -> M2(step=22) -> M3(step=134) -> O0 (4kb) }
    //   Shortcut 1: M1 -> S1(step=22, low cov) -> O0   (0-loop shortcut = 145 bp)
    //   Shortcut 2: L1 -> S2(step=4,  low cov) -> M3   (0-loop shortcut = 148 bp)
    // True chromosome traverses the loop ONCE: I0 -> R0 -> L1 -> L2 -> R0 -> M1 -> M2 -> M3 -> O0 (net = 415 bp)
    std::string s_i0_pre = make_random_dna(4000, rng);
    std::string ov_r0 = make_random_dna(ol, rng);
    std::string st_r0 = make_random_dna(4, rng);
    std::string st_l1 = make_random_dna(6, rng);
    std::string st_l2 = make_random_dna(8, rng); // L2 = ov_l2 + st_l2 + ov_r0 (net = 8 + 118 = 126 bp)
    std::string st_m1 = make_random_dna(119, rng);
    std::string st_m2 = make_random_dna(22, rng);
    std::string st_m3 = make_random_dna(134, rng);
    std::string s_o0_suf = make_random_dna(4000, rng);

    std::string n_I0 = s_i0_pre + ov_r0;
    std::string n_R0 = ov_r0 + st_r0;
    std::string ov_after_r0 = n_R0.substr(n_R0.size() - ol);
    std::string n_L1 = ov_after_r0 + st_l1;
    std::string ov_after_l1 = n_L1.substr(n_L1.size() - ol);
    std::string n_L2 = ov_after_l1 + st_l2 + ov_r0; // closes cycle back to R0!

    std::string n_M1 = ov_after_r0 + st_m1;
    std::string ov_after_m1 = n_M1.substr(n_M1.size() - ol);
    std::string n_M2 = ov_after_m1 + st_m2;
    std::string ov_after_m2 = n_M2.substr(n_M2.size() - ol);
    std::string n_M3 = ov_after_m2 + st_m3;
    std::string ov_after_m3 = n_M3.substr(n_M3.size() - ol);
    std::string n_O0 = ov_after_m3 + s_o0_suf;

    // Companion low-coverage recombinant shortcut nodes S1 (M1 -> S1 -> O0) and S2 (L1 -> S2 -> M3)
    std::string n_S1 = ov_after_m1 + make_random_dna(22, rng) + ov_after_m3;
    std::string n_S2 = ov_after_l1 + make_random_dna(4, rng) + ov_after_m2;

    std::string truth = s_i0_pre + ov_r0 + st_r0 + st_l1 + st_l2 + ov_r0 + st_r0 + st_m1 + st_m2 + st_m3 + s_o0_suf;
    // Recombinant slippage variants (matching ~15-20% PCR/sub-population shortcut reads in GUI 1_asm)
    std::string var_s1 = s_i0_pre + ov_r0 + st_r0 + st_m1 + n_S1.substr(ol) + s_o0_suf;
    std::string var_s2 = s_i0_pre + ov_r0 + st_r0 + st_l1 + n_S2.substr(ol) + st_m3 + s_o0_suf;

    auto build_cluster_graph = [&]() {
        BidirectedUnitigGraph g(k);
        // 0:I0, 1:R0(2.1x), 2:L1(1.75x repeat like 295-), 3:L2(1.2x), 4:M1(0.9x), 5:M2(0.85x), 6:M3(0.9x), 7:O0, 8:S1(0.25x), 9:S2(0.30x)
        g.nodes.push_back(Unitig{0, n_I0, 60.0, false, true});
        g.nodes.push_back(Unitig{1, n_R0, 125.0, false, true});
        g.nodes.push_back(Unitig{2, n_L1, 105.0, false, true});
        g.nodes.push_back(Unitig{3, n_L2, 72.0, false, true});
        g.nodes.push_back(Unitig{4, n_M1, 56.0, false, true});
        g.nodes.push_back(Unitig{5, n_M2, 52.0, false, true});
        g.nodes.push_back(Unitig{6, n_M3, 55.0, false, true});
        g.nodes.push_back(Unitig{7, n_O0, 62.0, false, true});
        g.nodes.push_back(Unitig{8, n_S1, 15.0, false, true});
        g.nodes.push_back(Unitig{9, n_S2, 18.0, false, true});
        g.out_adj.assign(20, {});
        g.add_edge({0, 0}, {1, 0}); // I0 -> R0
        g.add_edge({1, 0}, {2, 0}); // R0 -> L1
        g.add_edge({2, 0}, {3, 0}); // L1 -> L2
        g.add_edge({3, 0}, {1, 0}); // L2 -> R0 (cycle!)
        g.add_edge({1, 0}, {4, 0}); // R0 -> M1
        g.add_edge({4, 0}, {5, 0}); // M1 -> M2
        g.add_edge({5, 0}, {6, 0}); // M2 -> M3
        g.add_edge({6, 0}, {7, 0}); // M3 -> O0
        g.add_edge({4, 0}, {8, 0}); // M1 -> S1 (shortcut 1)
        g.add_edge({8, 0}, {7, 0}); // S1 -> O0
        g.add_edge({2, 0}, {9, 0}); // L1 -> S2 (shortcut 2)
        g.add_edge({9, 0}, {6, 0}); // S2 -> M3
        return g;
    };

    // Case A (Positive - isolate): must traverse 1-loop true path via Wave 17.5 closed cyclic cluster ML
    // even with 15-20% recombinant shortcut reads present, outputting 1 exact contig (NO 0-loop collapse!).
    {
        std::string r1p = TMP_DIR + "/t104a_r1.fq";
        std::string r2p = TMP_DIR + "/t104a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth, false, 60.0, 150, 340.0, 64.0, 0.0, rng, f1, f2, "t104a", id);
            simulate_pe_reads(var_s1, false, 12.0, 150, 340.0, 64.0, 0.0, rng, f1, f2, "t104as1", id);
            simulate_pe_reads(var_s2, false, 10.0, 150, 340.0, 64.0, 0.0, rng, f1, f2, "t104as2", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g = build_cluster_graph();
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool exact = (active.size() == 1u &&
                      (active[0].seq == truth || active[0].seq == rev_comp_str(truth)));
        std::cout << "  Case A (closed 1-in/1-out 1-loop + slippage shortcuts): active=" << active.size()
                  << " got_len=" << (active.empty() ? 0 : active[0].seq.size())
                  << " truth=" << truth.size() << " exact=" << exact << "\n";
        assert(exact);
    }

    // Case B (Negative - zero cross-cluster PE): disconnected I0 and O0 must NEVER fuse
    {
        std::string r1p = TMP_DIR + "/t104b_r1.fq";
        std::string r2p = TMP_DIR + "/t104b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(n_I0, false, 60.0, 150, 340.0, 64.0, 0.0, rng, f1, f2, "t104bi", id);
            simulate_pe_reads(n_O0, false, 60.0, 150, 340.0, 64.0, 0.0, rng, f1, f2, "t104bo", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g = build_cluster_graph();
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool fused = false;
        for (const auto& u : active) {
            if (u.seq.size() >= 7000u) fused = true;
        }
        std::cout << "  Case B (zero-PE disconnect guard): active=" << active.size() << " fused=" << fused << "\n";
        assert(!fused);
    }

    // Case C (Negative - metagenome mode): must NOT collapse closed cyclic cluster shortcuts in metagenome
    {
        std::string r1p = TMP_DIR + "/t104a_r1.fq";
        std::string r2p = TMP_DIR + "/t104a_r2.fq";
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g = build_cluster_graph();
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "metagenome", 4);
        auto active = g.collect_active_unitigs();
        bool collapsed_to_one = (active.size() == 1u);
        std::cout << "  Case C (metagenome guard): active=" << active.size()
                  << " collapsed_to_one=" << collapsed_to_one << "\n";
        assert(!collapsed_to_one);
    }

    // Case D (Positive - cycle-throat 1.33x multi-copy node inside 2-copy SNP tandem cycle):
    // Mirrors GUI 1_asm BFS 1: I0 -> R(2.5x) -> T(len=k, 1.33x throat) -> {B1, B2} -> E(1.68x) -> R -> O0
    // True chromosome traverses B1 on loop 1 and B2 on loop 2 (sub4 distinguishes 258->R->T->B1 vs E->R->T->B2).
    {
        std::string d_i0_pre = make_random_dna(3500, rng);
        std::string d_ov_r = make_random_dna(ol, rng);
        std::string d_st_r = make_random_dna(8, rng);
        std::string d_st_t = make_random_dna(1, rng);
        std::string d_st_e = make_random_dna(38, rng);
        std::string d_o0_suf = make_random_dna(3500, rng);

        std::string dn_I0 = d_i0_pre + d_ov_r;
        std::string dn_R = d_ov_r + d_st_r;
        std::string d_ov_ar = dn_R.substr(dn_R.size() - ol);
        std::string dn_T = d_ov_ar + d_st_t; // len = k (119 bp), step = 1 bp!
        std::string d_ov_at = dn_T.substr(dn_T.size() - ol);
        char b1_ch = 'A', b2_ch = 'G';
        std::string d_b_tail = make_random_dna(ol, rng); // 118 bp shared tail before E
        std::string dn_B1 = d_ov_at + std::string(1u, b1_ch) + d_b_tail; // 237 bp
        std::string dn_B2 = d_ov_at + std::string(1u, b2_ch) + d_b_tail; // 237 bp (1-SNP paralog!)
        std::string dn_E = d_b_tail + d_st_e + d_ov_r;                   // closes cycle back to R!
        std::string dn_O0 = d_ov_ar + d_o0_suf;

        std::string d_truth = d_i0_pre + d_ov_r + d_st_r
                            + d_st_t + std::string(1u, b1_ch) + d_b_tail + d_st_e + d_ov_r + d_st_r
                            + d_st_t + std::string(1u, b2_ch) + d_b_tail + d_st_e + d_ov_r + d_st_r
                            + d_o0_suf;

        std::string r1p = TMP_DIR + "/t104d_r1.fq";
        std::string r2p = TMP_DIR + "/t104d_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(d_truth, false, 60.0, 150, 340.0, 64.0, 0.0, rng, f1, f2, "t104d", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        // T has attenuated 1.33x coverage (80.0 vs 60.0 base), mimicking hairpin read-truncation at len=k
        g.nodes.push_back(Unitig{0, dn_I0, 60.0, false, true});
        g.nodes.push_back(Unitig{1, dn_R, 152.0, false, true});
        g.nodes.push_back(Unitig{2, dn_T, 80.0, false, true});
        g.nodes.push_back(Unitig{3, dn_B1, 42.0, false, true});
        g.nodes.push_back(Unitig{4, dn_B2, 38.0, false, true});
        g.nodes.push_back(Unitig{5, dn_E, 102.0, false, true});
        g.nodes.push_back(Unitig{6, dn_O0, 62.0, false, true});
        g.out_adj.assign(14, {});
        g.add_edge({0, 0}, {1, 0}); // I0 -> R
        g.add_edge({1, 0}, {2, 0}); // R -> T
        g.add_edge({2, 0}, {3, 0}); // T -> B1
        g.add_edge({2, 0}, {4, 0}); // T -> B2
        g.add_edge({3, 0}, {5, 0}); // B1 -> E
        g.add_edge({4, 0}, {5, 0}); // B2 -> E
        g.add_edge({5, 0}, {1, 0}); // E -> R (cycle!)
        g.add_edge({1, 0}, {6, 0}); // R -> O0

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        (void)ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool exact = (active.size() == 1u &&
                      (active[0].seq == d_truth || active[0].seq == rev_comp_str(d_truth)));
        std::cout << "  Case D (1.33x cycle-throat + 2-copy SNP tandem cycle): active=" << active.size()
                  << " got_len=" << (active.empty() ? 0 : active[0].seq.size())
                  << " truth=" << d_truth.size() << " exact=" << exact << "\n";
        assert(exact);
    }

    std::cout << "  PASS (closed 1-in/1-out 1-loop + 1.33x cycle-throat exact; zero-PE & metagenome guards intact)\n";
}

} // namespace ngcs_test
