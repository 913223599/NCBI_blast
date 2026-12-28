// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

// TEST 76: Wave 12 p05 adaptive intermediate-tier skip & PE150 unmerged k=127 window guard
void test_76_p05_adaptive_skip_and_unmerged_k_window_guard() {
    std::cout << "[TEST 76] Wave 12 p05 adaptive tier skip & PE150 unmerged k=127 guard...\n";
    std::mt19937_64 rng(76076);
    // 1) High-depth uniform PE150 isolate (160x): skips redundant k=31 and k=77, must NOT promote k=127 without merged dominance
    std::string g_hi = make_random_dna(25000, rng);
    std::string r1p = TMP_DIR + "/t76_r1.fq";
    std::string r2p = TMP_DIR + "/t76_r2.fq";
    std::string out_fa = TMP_DIR + "/t76_out.fa";
    std::string man_p = TMP_DIR + "/t76_man.json";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(g_hi, true, 160.0, 150, 500.0, 40.0, 0.002, rng, f1, f2, "t76hi", id);
    }
    std::string cmd = "\"" + g_engine_bin + "\" \"" + r1p + "\" \"" + r2p + "\" \"" + out_fa + "\" 4 0 auto isolate \"" + man_p + "\" \"\" \"\"";
    assert(std::system(cmd.c_str()) == 0);
    {
        std::ifstream mf(man_p);
        std::string mtxt((std::istreambuf_iterator<char>(mf)), std::istreambuf_iterator<char>());
        assert(mtxt.find("\"circular_contigs\": 1") != std::string::npos);
        assert(mtxt.find("\"k\": 31") == std::string::npos || mtxt.find("\"k\": 77") == std::string::npos);
        assert(mtxt.find("\"k\": 127") == std::string::npos); // PE150 unmerged must not jump to k=127
    }
    // 2) Low-depth PE150 isolate (14x): must NOT skip intermediate k=31/k=77
    std::string r1l = TMP_DIR + "/t76l_r1.fq";
    std::string r2l = TMP_DIR + "/t76l_r2.fq";
    std::string out_l = TMP_DIR + "/t76l_out.fa";
    std::string man_l = TMP_DIR + "/t76l_man.json";
    {
        std::ofstream f1(r1l), f2(r2l);
        size_t id = 0;
        simulate_pe_reads(g_hi, true, 14.0, 150, 500.0, 40.0, 0.002, rng, f1, f2, "t76lo", id);
    }
    std::string cmd_l = "\"" + g_engine_bin + "\" \"" + r1l + "\" \"" + r2l + "\" \"" + out_l + "\" 4 0 auto isolate \"" + man_l + "\" \"\" \"\"";
    assert(std::system(cmd_l.c_str()) == 0);
    {
        std::ifstream mf(man_l);
        std::string mtxt((std::istreambuf_iterator<char>(mf)), std::istreambuf_iterator<char>());
        assert(mtxt.find("\"k\": 31") != std::string::npos && mtxt.find("\"k\": 77") != std::string::npos);
        assert(mtxt.find("\"total_contigs\": 1") != std::string::npos);
    }
    std::cout << "  PASS (high-depth skipped redundant tiers & blocked PE150 k=127; low-depth kept full ladder)\n";
}

// TEST 77: Wave 12A p05 adaptive tier skipping & PE250 dynamic k>=165 resolving 180 bp repeat
void test_77_adaptive_skip_and_pe250_dynamic_high_k() {
    std::cout << "[TEST 77] Wave 12 PE250 dynamic high-k (>=165) & p05 adaptive tier skip...\n";
    std::mt19937_64 rng(77077);
    std::string rep180 = make_random_dna(180, rng);
    std::string g = make_random_dna(12000, rng) + rep180 + make_random_dna(12000, rng) + rep180 + make_random_dna(12000, rng);
    std::string r1p = TMP_DIR + "/t77_r1.fq";
    std::string r2p = TMP_DIR + "/t77_r2.fq";
    std::string out_fa = TMP_DIR + "/t77_out.fa";
    std::string man_p = TMP_DIR + "/t77_man.json";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        // High-depth PE250 with large insert (no merging dominance needed for k=127..199!)
        simulate_pe_reads(g, true, 120.0, 250, 700.0, 40.0, 0.001, rng, f1, f2, "t77", id);
    }
    std::string cmd = "\"" + g_engine_bin + "\" \"" + r1p + "\" \"" + r2p + "\" \"" + out_fa + "\" 4 0 auto isolate \"" + man_p + "\" \"\" \"\"";
    int rc = std::system(cmd.c_str());
    assert(rc == 0);
    std::ifstream mf(man_p);
    std::string mtxt((std::istreambuf_iterator<char>(mf)), std::istreambuf_iterator<char>());
    // Must dynamically advance beyond k=141 for PE250 high-depth genome (k=165/185/199/215)
    assert(mtxt.find("\"k\": 165") != std::string::npos || mtxt.find("\"k\": 185") != std::string::npos ||
           mtxt.find("\"k\": 199") != std::string::npos || mtxt.find("\"k\": 215") != std::string::npos);
    assert(mtxt.find("\"circular_contigs\": 1") != std::string::npos);
    // High-depth isolate must skip at least one redundant intermediate tier (e.g. k=31 or k=77)
    size_t tier_cnt = 0;
    size_t pos = 0;
    while ((pos = mtxt.find("\"unique_canon_kmers\":", pos)) != std::string::npos) { tier_cnt++; pos += 20; }
    std::cout << "  t77_tiers=" << tier_cnt << "\n";
    assert(mtxt.find("\"k\": 31") == std::string::npos || mtxt.find("\"k\": 77") == std::string::npos);
    std::cout << "  PASS (PE250 auto-advanced to k>=165, closed single ring, skipped redundant intermediate tier)\n";
}

// TEST 78: Wave 12A low-Q local 1-2 bp Indel read error correction integrated into shrink_to_2bit
void test_78_ec_local_lowq_indel_correction() {
    std::cout << "[TEST 78] Wave 12 low-Q local 1-2 bp Indel read error correction...\n";
    std::mt19937_64 rng(78078);
    std::string ref = make_random_dna(15000, rng);
    std::string r1p = TMP_DIR + "/t78_r1.fq";
    std::string r2p = TMP_DIR + "/t78_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(ref, true, 40.0, 150, 400.0, 30.0, 0.0, rng, f1, f2, "t78", id);
        // Inject 1 read with a low-Q 1-bp insertion and 1 read with a low-Q 2-bp deletion near mid-read
        std::string ins_seq = ref.substr(1000, 75) + "T" + ref.substr(1075, 75);
        std::string ins_q = std::string(75, 'I') + "#" + std::string(75, 'I');
        f1 << "@t78_ins/1\n" << ins_seq << "\n+\n" << ins_q << "\n";
        f2 << "@t78_ins/2\n" << rev_comp_str(ref.substr(1250, 150)) << "\n+\n" << std::string(150, 'I') << "\n";

        std::string del_seq = ref.substr(2000, 75) + ref.substr(2077, 75); // 2-bp deletion
        std::string del_q = std::string(74, 'I') + "##" + std::string(74, 'I');
        f1 << "@t78_del/1\n" << del_seq << "\n+\n" << del_q << "\n";
        f2 << "@t78_del/2\n" << rev_comp_str(ref.substr(2250, 150)) << "\n+\n" << std::string(150, 'I') << "\n";
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    assert(pool.loaded);
    const size_t orig_slots = pool.slot_count();
    auto ec_rep = LightweightReadCorrector::correct_pool(pool, 4, 256ULL * 1024 * 1024, "isolate");
    std::cout << "  t78_indel_fixes=" << ec_rep.indel_fixes.size() << "\n";
    assert(ec_rep.indel_fixes.size() >= 2u);
    pool.shrink_to_2bit_after_ec(4, &ec_rep.indel_fixes);
    assert(pool.slot_count() == orig_slots);
    std::string dec_ins, dec_del;
    pool.decode_slot_into(orig_slots - 4u, dec_ins);
    pool.decode_slot_into(orig_slots - 2u, dec_del);
    assert(dec_ins == ref.substr(1000, 150));
    assert(dec_del == ref.substr(2000, 152));
    std::cout << "  PASS (1-bp insertion & 2-bp deletion corrected & merged into 2-bit pool with exact slot invariance)\n";
}

// TEST 79: Wave 12 Pack 2A DeadEndLocalAssembler iterative local mini-dBG extension (k=21->31)
void test_79_deadend_local_dbg_extension() {
    std::cout << "[TEST 79] Wave 12 DeadEndLocalAssembler local mini-dBG extension...\n";
    std::mt19937_64 rng(79079);
    constexpr int k = 119;
    std::string left = make_random_dna(3000, rng);
    std::string gap = make_random_dna(90, rng);
    std::string right = make_random_dna(3000, rng);
    std::string truth = left + gap + right;

    std::string r1p = TMP_DIR + "/t79_r1.fq";
    std::string r2p = TMP_DIR + "/t79_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(truth, false, 45.0, 150, 450.0, 35.0, 0.0, rng, f1, f2, "t79", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    assert(pool.loaded);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, left, 45.0, false, true});
    g.nodes.push_back(Unitig{1, right, 45.0, false, true});
    g.out_adj.assign(4, {});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    auto exts = DeadEndLocalAssembler::extend_dead_ends_local_dbg(g, rps, &pool, 20, "isolate");
    std::cout << "  t79_exts=" << exts.size() << "\n";
    assert(!exts.empty());
    bool spans_gap = false;
    for (const auto& s : exts) {
        if (s.find(gap) != std::string::npos) spans_gap = true;
    }
    assert(spans_gap);

    // Verify inject_extra_prior_sequences truly lifts Bloom-backed k-mers into the next tier dBG and ignores absent k-mers
    {
        std::string present_s = truth.substr(2900, 120); // real sequence in reads
        std::string bogus_s = make_random_dna(120, rng);
        CanonicalKmerTable<uint64_t> tab(25, 2, 64, 1ULL * 1024 * 1024, /*enable_bloom=*/true, 1024);
        tab.ingest_pool(pool);
        // Ensure a known existing k-mer from present_s gets raised when target > current, while bogus_s is ignored
        uint64_t fwd = 0ULL;
        assert(tab.codec.encode(present_s, 0, fwd));
        uint64_t ck_p = tab.codec.canonical(fwd);
        uint64_t h_p = KmerHasher<uint64_t>{}(ck_p);
        int pp = CanonicalKmerTable<uint64_t>::part_of_hash(h_p);
        const uint32_t* before_p = tab.parts[static_cast<size_t>(pp)].find_by_hash(ck_p, h_p);
        uint32_t old_cov = before_p ? (*before_p & CanonicalKmerTable<uint64_t>::COUNT_MASK) : 0u;

        uint64_t b_fwd = 0ULL;
        assert(tab.codec.encode(bogus_s, 0, b_fwd));
        uint64_t ck_b = tab.codec.canonical(b_fwd);
        uint64_t h_b = KmerHasher<uint64_t>{}(ck_b);
        int pb = CanonicalKmerTable<uint64_t>::part_of_hash(h_b);
        assert(!tab.bloom_test_only(pb, h_b));

        size_t lifted = inject_extra_prior_sequences(tab, {present_s, bogus_s}, old_cov + 5u);
        assert(lifted > 0u);
        const uint32_t* after_p = tab.parts[static_cast<size_t>(pp)].find_by_hash(ck_p, h_p);
        assert(after_p != nullptr && (*after_p & CanonicalKmerTable<uint64_t>::COUNT_MASK) >= old_cov + 5u);
        const uint32_t* after_b = tab.parts[static_cast<size_t>(pb)].find_by_hash(ck_b, h_b);
        assert(after_b == nullptr);
    }
    // Verify mapped opposite-node mate alone enables local dead-end extension (relaxed mate filter)
    {
        bool has_mapped_opp = false;
        for (size_t s = 0; s < rps.mappings.size(); ++s) {
            uint32_t m = static_cast<uint32_t>(s ^ 1u);
            if (rps.is_unique(s) && rps.is_mapped(m) && rps.path_size(m) > 0u &&
                rps.path_data(s)[0].u == 0u && rps.path_data(m)[0].u == 1u) {
                has_mapped_opp = true;
                break;
            }
        }
        assert(has_mapped_opp);
    }
    std::cout << "  PASS (local mini-dBG extended dead-end across 90 bp gap, mapped opp mate used, extra priors injected)\n";
}

// TEST 80: Wave 12 Pack 2B circularizer Stage 3 local seam reassembly across 40 bp gap + 25 bp false tails
void test_80_circularizer_stage3_gap_and_tail_reassembly() {
    std::cout << "[TEST 80] Wave 12 circularizer Stage 3 gap + false-tail reassembly...\n";
    std::mt19937_64 rng(80080);
    std::string ring = make_random_dna(20000, rng);
    std::string r1p = TMP_DIR + "/t80_r1.fq";
    std::string r2p = TMP_DIR + "/t80_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(ring, true, 50.0, 150, 450.0, 35.0, 0.0, rng, f1, f2, "t80", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    assert(pool.loaded);

    InsertDist ins;
    ins.estimated = true;
    ins.mu = 450.0;
    ins.sigma = 35.0;
    ins.p01 = 360.0;
    ins.p99 = 540.0;

    // Missing 40 bp [0..40) at the seam AND 25 bp random false glitch tails attached at both ends
    std::string false_head = make_random_dna(25, rng);
    std::string false_tail = make_random_dna(25, rng);
    std::vector<Unitig> unitigs;
    unitigs.push_back(Unitig{0, false_head + ring.substr(40) + false_tail, 50.0, false, true});

    size_t closed = verify_and_close_circular_contigs(unitigs, 119, &pool, r1p, r2p, 0, 4, ins);
    std::cout << "  t80_closed=" << closed << " len=" << unitigs[0].seq.size() << " circ=" << unitigs[0].is_circular << "\n";
    assert(closed == 1u);
    assert(unitigs[0].is_circular);
    assert(unitigs[0].seq.size() == ring.size());
    std::string dbl = unitigs[0].seq + unitigs[0].seq;
    assert(dbl.find(ring.substr(0, 200)) != std::string::npos);

    // Negative guard: linear contig flanked by shared repeat present in another contig must NOT be closed
    std::string is_rep = make_random_dna(400, rng);
    std::string lin_a = is_rep + make_random_dna(10000, rng) + is_rep;
    std::string lin_b = make_random_dna(5000, rng) + is_rep + make_random_dna(5000, rng);
    std::vector<Unitig> neg_u;
    neg_u.push_back(Unitig{0, lin_a, 50.0, false, true});
    neg_u.push_back(Unitig{1, lin_b, 50.0, false, true});
    size_t neg_closed = verify_and_close_circular_contigs(neg_u, 119, &pool, r1p, r2p, 0, 4, ins);
    assert(neg_closed == 0u);
    std::cout << "  PASS (Stage 3 trimmed 25 bp false tails, bridged 40 bp gap, closed ring; shared-repeat guard intact)\n";
}

// TEST 81: Wave 12 Pack 3 global integer copy-capacity repeat subgraph matching (MCMF)
void test_81_composite_mcmf_3x3_and_asymmetric() {
    std::cout << "[TEST 81] Wave 12 Pack 3 MCMF 3-copy hub, 3x3 entangled DAG, asymmetric 2x->{1x,1x} & long guard...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(81081);

    auto has_exact_seq = [](const std::vector<Unitig>& active, const std::string& s) -> bool {
        std::string rc = rev_comp_str(s);
        for (const auto& u : active) {
            if (u.seq == s || u.seq == rc) return true;
        }
        return false;
    };

    // Case A: 3-copy single-node repeat hub (|C|==1, d==3)
    {
        std::string R = make_random_dna(180, rng);
        std::string r_head = R.substr(0, ol), r_tail = R.substr(R.size() - ol);
        std::vector<std::string> I_pre(3), O_suf(3), truth(3);
        for (int i = 0; i < 3; ++i) {
            I_pre[i] = make_random_dna(3000, rng);
            O_suf[i] = make_random_dna(3000, rng);
            truth[i] = I_pre[i] + R + O_suf[i];
        }
        std::string r1p = TMP_DIR + "/t81a_r1.fq";
        std::string r2p = TMP_DIR + "/t81a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            for (int i = 0; i < 3; ++i) {
                simulate_pe_reads(truth[i], false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t81a" + std::to_string(i), id);
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, I_pre[0] + r_head, 45.0, false, true});
        g.nodes.push_back(Unitig{1, I_pre[1] + r_head, 45.0, false, true});
        g.nodes.push_back(Unitig{2, I_pre[2] + r_head, 45.0, false, true});
        g.nodes.push_back(Unitig{3, R, 135.0, false, true});
        g.nodes.push_back(Unitig{4, r_tail + O_suf[0], 45.0, false, true});
        g.nodes.push_back(Unitig{5, r_tail + O_suf[1], 45.0, false, true});
        g.nodes.push_back(Unitig{6, r_tail + O_suf[2], 45.0, false, true});
        g.out_adj.assign(14, {});
        for (uint32_t i = 0; i < 3; ++i) {
            g.add_edge({i, 0}, {3, 0});
            g.add_edge({3, 0}, {4 + i, 0});
        }
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool all_ok = (active.size() == 3u) &&
                      has_exact_seq(active, truth[0]) &&
                      has_exact_seq(active, truth[1]) &&
                      has_exact_seq(active, truth[2]);
        std::cout << "  caseA_3copy_hub active=" << active.size() << " ok=" << all_ok << "\n";
        assert(all_ok);
    }

    // Case B: 3x3 entangled composite DAG (|C|==3, d==3):
    //   m0: I0 -> R1 -> R2 -> O0
    //   m1: I1 -> R1 -> R2 -> R3 -> O1
    //   m2: I2 -> R2 -> R3 -> O2
    {
        std::string R1 = make_random_dna(ol + 26, rng);
        std::string R2 = R1.substr(R1.size() - ol) + make_random_dna(26, rng);
        std::string R3 = R2.substr(R2.size() - ol) + make_random_dna(26, rng);
        std::string I0_p = make_random_dna(3000, rng);
        std::string I1_p = make_random_dna(3000, rng);
        std::string I2_p = make_random_dna(3000, rng);
        std::string O0_s = make_random_dna(3000, rng);
        std::string O1_s = make_random_dna(3000, rng);
        std::string O2_s = make_random_dna(3000, rng);

        std::string m0 = I0_p + R1 + R2.substr(ol) + O0_s;
        std::string m1 = I1_p + R1 + R2.substr(ol) + R3.substr(ol) + O1_s;
        std::string m2 = I2_p + R2 + R3.substr(ol) + O2_s;

        std::string r1p = TMP_DIR + "/t81b_r1.fq";
        std::string r2p = TMP_DIR + "/t81b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(m0, false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t81b0", id);
            simulate_pe_reads(m1, false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t81b1", id);
            simulate_pe_reads(m2, false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t81b2", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, I0_p + R1.substr(0, ol), 45.0, false, true});
        g.nodes.push_back(Unitig{1, I1_p + R1.substr(0, ol), 45.0, false, true});
        g.nodes.push_back(Unitig{2, I2_p + R2.substr(0, ol), 45.0, false, true});
        g.nodes.push_back(Unitig{3, R1, 90.0, false, true});
        g.nodes.push_back(Unitig{4, R2, 135.0, false, true});
        g.nodes.push_back(Unitig{5, R3, 90.0, false, true});
        g.nodes.push_back(Unitig{6, R2.substr(R2.size() - ol) + O0_s, 45.0, false, true});
        g.nodes.push_back(Unitig{7, R3.substr(R3.size() - ol) + O1_s, 45.0, false, true});
        g.nodes.push_back(Unitig{8, R3.substr(R3.size() - ol) + O2_s, 45.0, false, true});
        g.out_adj.assign(18, {});
        g.add_edge({0, 0}, {3, 0});
        g.add_edge({1, 0}, {3, 0});
        g.add_edge({2, 0}, {4, 0});
        g.add_edge({3, 0}, {4, 0});
        g.add_edge({4, 0}, {5, 0});
        g.add_edge({4, 0}, {6, 0});
        g.add_edge({5, 0}, {7, 0});
        g.add_edge({5, 0}, {8, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool all_ok = (active.size() == 3u) &&
                      has_exact_seq(active, m0) &&
                      has_exact_seq(active, m1) &&
                      has_exact_seq(active, m2);
        std::cout << "  caseB_3x3_entangled active=" << active.size() << " ok=" << all_ok << "\n";
        assert(all_ok);
    }

    // Case C: Asymmetric integer copy-capacity matching: {I0(2x), I1(1x)} -> R(180bp, 3x) -> {O0(1x), O1(1x), O2(1x)}
    // Truth: I0->R->O0, I0->R->O1, I1->R->O2 (requires cap_in={2,1}, cap_out={1,1,1})
    {
        std::string R = make_random_dna(180, rng);
        std::string r_head = R.substr(0, ol), r_tail = R.substr(R.size() - ol);
        std::string I0_p = make_random_dna(3000, rng);
        std::string I1_p = make_random_dna(3000, rng);
        std::string O0_s = make_random_dna(3000, rng);
        std::string O1_s = make_random_dna(3000, rng);
        std::string O2_s = make_random_dna(3000, rng);
        std::string m0 = I0_p + R + O0_s;
        std::string m1 = I0_p + R + O1_s;
        std::string m2 = I1_p + R + O2_s;

        std::string r1p = TMP_DIR + "/t81c_r1.fq";
        std::string r2p = TMP_DIR + "/t81c_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(m0, false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t81c0", id);
            simulate_pe_reads(m1, false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t81c1", id);
            simulate_pe_reads(m2, false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t81c2", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, I0_p + r_head, 90.0, false, true}); // 2x port
        g.nodes.push_back(Unitig{1, I1_p + r_head, 45.0, false, true}); // 1x port
        g.nodes.push_back(Unitig{2, R, 135.0, false, true});            // 3x hub
        g.nodes.push_back(Unitig{3, r_tail + O0_s, 45.0, false, true}); // 1x
        g.nodes.push_back(Unitig{4, r_tail + O1_s, 45.0, false, true}); // 1x
        g.nodes.push_back(Unitig{5, r_tail + O2_s, 45.0, false, true}); // 1x
        g.out_adj.assign(12, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({2, 0}, {4, 0});
        g.add_edge({2, 0}, {5, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool has_m2 = has_exact_seq(active, m2);
        bool has_ro0 = has_exact_seq(active, R + O0_s);
        bool has_ro1 = has_exact_seq(active, R + O1_s);
        bool has_i0 = has_exact_seq(active, I0_p + r_head);
        bool has_r_hub = has_exact_seq(active, R);
        bool has_chim = false;
        std::string i1_tail = I1_p.substr(I1_p.size() - 200);
        std::string i0_tail = I0_p.substr(I0_p.size() - 200);
        std::string o0_head = O0_s.substr(0, 200), o1_head = O1_s.substr(0, 200), o2_head = O2_s.substr(0, 200);
        for (const auto& u : active) {
            for (const std::string& cand : {u.seq, rev_comp_str(u.seq)}) {
                if (cand.find(i1_tail) != std::string::npos &&
                    (cand.find(o0_head) != std::string::npos || cand.find(o1_head) != std::string::npos)) has_chim = true;
                if (cand.find(i0_tail) != std::string::npos && cand.find(o2_head) != std::string::npos) has_chim = true;
            }
        }
        std::cout << "  caseC_asym_2x_1x active=" << active.size() << " r_hub=" << has_r_hub
                  << " has_m2=" << has_m2 << " ro0=" << has_ro0 << " ro1=" << has_ro1
                  << " i0=" << has_i0 << " chim=" << has_chim << "\n";
        assert(active.size() == 4u && !has_r_hub && has_m2 && has_ro0 && has_ro1 && has_i0 && !has_chim);
    }

    // Case D: Unidentifiable long 3-copy repeat (700 bp > p99, 0 spanning evidence) must NOT be split
    {
        std::string R = make_random_dna(700, rng);
        std::string r_head = R.substr(0, ol), r_tail = R.substr(R.size() - ol);
        std::vector<std::string> I_pre(3), O_suf(3), truth(3);
        for (int i = 0; i < 3; ++i) {
            I_pre[i] = make_random_dna(3000, rng);
            O_suf[i] = make_random_dna(3000, rng);
            truth[i] = I_pre[i] + R + O_suf[i];
        }
        std::string r1p = TMP_DIR + "/t81d_r1.fq";
        std::string r2p = TMP_DIR + "/t81d_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            for (int i = 0; i < 3; ++i) {
                simulate_pe_reads(truth[i], false, 45.0, 150, 420.0, 20.0, 0.0, rng, f1, f2, "t81d" + std::to_string(i), id);
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, I_pre[0] + r_head, 45.0, false, true});
        g.nodes.push_back(Unitig{1, I_pre[1] + r_head, 45.0, false, true});
        g.nodes.push_back(Unitig{2, I_pre[2] + r_head, 45.0, false, true});
        g.nodes.push_back(Unitig{3, R, 135.0, false, true});
        g.nodes.push_back(Unitig{4, r_tail + O_suf[0], 45.0, false, true});
        g.nodes.push_back(Unitig{5, r_tail + O_suf[1], 45.0, false, true});
        g.nodes.push_back(Unitig{6, r_tail + O_suf[2], 45.0, false, true});
        g.out_adj.assign(14, {});
        for (uint32_t i = 0; i < 3; ++i) {
            g.add_edge({i, 0}, {3, 0});
            g.add_edge({3, 0}, {4 + i, 0});
        }
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto active = g.collect_active_unitigs();
        bool flanks_ok = true;
        for (int i = 0; i < 3; ++i) {
            if (!has_exact_seq(active, I_pre[i] + r_head)) flanks_ok = false;
            if (!has_exact_seq(active, r_tail + O_suf[i])) flanks_ok = false;
        }
        bool r_intact = has_exact_seq(active, R);
        std::cout << "  caseD_long_guard active=" << active.size()
                  << " r_intact=" << r_intact << " flanks_ok=" << flanks_ok << "\n";
        assert(active.size() == 7u && r_intact && flanks_ok);
    }
    std::cout << "  PASS (MCMF resolved 3-copy hub, 3x3 DAG & asymmetric 2x->{1x,1x}; long repeat unsplit)\n";
}

// TEST 82: Wave 12 Pack 4 metagenome dual-track (strict strain separation vs consensus backbone + strain_variants.gfa)
void test_82_meta_consensus_dual_track_and_gfa() {
    std::cout << "[TEST 82] Wave 12 Pack 4 meta consensus bubble collapse & strain_variants.gfa...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(82082);

    auto mut_base = [](char c) -> char {
        switch (c) {
            case 'A': return 'C';
            case 'C': return 'G';
            case 'G': return 'T';
            default: return 'A';
        }
    };

    // Part A: graph-level unit test:
    //   1) simple high-similarity bubble (>=98.5%)
    //   2) immediately adjacent chained simple high-similarity bubble (>=98.5%)
    //   3) 2-hop bounded high-similarity superbubble (>=98.5%, 0% len diff)
    //   4) diverged SV simple bubble (<92%) -> MUST be kept
    //   5) length-diverged (>10%) superbubble -> MUST be kept
    {
        std::string f0 = make_random_dna(500, rng);
        std::string f1 = make_random_dna(500, rng);
        std::string f1b = make_random_dna(500, rng);
        std::string f1c = make_random_dna(500, rng);
        std::string f2 = make_random_dna(500, rng);
        std::string f3 = make_random_dna(500, rng);

        // Bubble 1: 1 SNP in middle of 268 bp arms (~99.6% identical)
        std::string b1_mid = make_random_dna(50, rng);
        std::string b1_arm1 = f0.substr(f0.size() - ol) + b1_mid + f1.substr(0, ol);
        std::string b1_arm2 = b1_arm1;
        b1_arm2[ol + 25] = mut_base(b1_arm2[ol + 25]);

        // Bubble 1b (immediately adjacent after f1): 1 SNP in middle of 268 bp arms
        std::string b1b_mid = make_random_dna(50, rng);
        std::string b1b_arm1 = f1.substr(f1.size() - ol) + b1b_mid + f1b.substr(0, ol);
        std::string b1b_arm2 = b1b_arm1;
        b1b_arm2[ol + 20] = mut_base(b1b_arm2[ol + 20]);

        // 2-hop high-similarity superbubble between f1b and f1c (2 internal nodes per arm, 2 SNPs total, 0% len diff)
        std::string sb_seg = make_random_dna(180, rng);
        std::string sb_mid_a = sb_seg.substr(0, 90);
        std::string sb_mid_b = sb_seg.substr(90, 90);
        std::string sb_a1 = f1b.substr(f1b.size() - ol) + sb_mid_a;
        std::string sb_a2 = sb_a1.substr(sb_a1.size() - ol) + sb_mid_b + f1c.substr(0, ol);
        std::string sb_b1 = sb_a1;
        sb_b1[ol + 15] = mut_base(sb_b1[ol + 15]);
        std::string sb_b2 = sb_b1.substr(sb_b1.size() - ol) + sb_mid_b + f1c.substr(0, ol);
        sb_b2[ol + 40] = mut_base(sb_b2[ol + 40]);

        // Bubble 2: 40 bp completely diverged SV in middle (~85% identical < 95%)
        std::string b2_mid1 = make_random_dna(50, rng);
        std::string b2_mid2 = make_random_dna(50, rng);
        for (size_t i = 5; i < 45; ++i) b2_mid2[i] = mut_base(b2_mid1[i]);
        std::string b2_arm1 = f1c.substr(f1c.size() - ol) + b2_mid1 + f2.substr(0, ol);
        std::string b2_arm2 = f1c.substr(f1c.size() - ol) + b2_mid2 + f2.substr(0, ol);

        // Superbubble negative control: >10% length difference between arms (must NOT collapse)
        std::string lsv_short = make_random_dna(60, rng);
        std::string lsv_long = lsv_short + make_random_dna(55, rng);
        std::string lsv_a1 = f2.substr(f2.size() - ol) + lsv_short.substr(0, 30);
        std::string lsv_a2 = lsv_a1.substr(lsv_a1.size() - ol) + lsv_short.substr(30) + f3.substr(0, ol);
        std::string lsv_b1 = f2.substr(f2.size() - ol) + lsv_long.substr(0, 60);
        std::string lsv_b2 = lsv_b1.substr(lsv_b1.size() - ol) + lsv_long.substr(60) + f3.substr(0, ol);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, f0, 65.0, false, true});
        g.nodes.push_back(Unitig{1, b1_arm1, 40.0, false, true});
        g.nodes.push_back(Unitig{2, b1_arm2, 25.0, false, true});
        g.nodes.push_back(Unitig{3, f1, 65.0, false, true});
        g.nodes.push_back(Unitig{4, b1b_arm1, 40.0, false, true});
        g.nodes.push_back(Unitig{5, b1b_arm2, 25.0, false, true});
        g.nodes.push_back(Unitig{6, f1b, 65.0, false, true});
        g.nodes.push_back(Unitig{7, sb_a1, 40.0, false, true});
        g.nodes.push_back(Unitig{8, sb_a2, 40.0, false, true});
        g.nodes.push_back(Unitig{9, sb_b1, 25.0, false, true});
        g.nodes.push_back(Unitig{10, sb_b2, 25.0, false, true});
        g.nodes.push_back(Unitig{11, f1c, 65.0, false, true});
        g.nodes.push_back(Unitig{12, b2_arm1, 35.0, false, true});
        g.nodes.push_back(Unitig{13, b2_arm2, 30.0, false, true});
        g.nodes.push_back(Unitig{14, f2, 65.0, false, true});
        g.nodes.push_back(Unitig{15, lsv_a1, 35.0, false, true});
        g.nodes.push_back(Unitig{16, lsv_a2, 35.0, false, true});
        g.nodes.push_back(Unitig{17, lsv_b1, 30.0, false, true});
        g.nodes.push_back(Unitig{18, lsv_b2, 30.0, false, true});
        g.nodes.push_back(Unitig{19, f3, 65.0, false, true});
        g.out_adj.assign(40, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {3, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({3, 0}, {4, 0});
        g.add_edge({3, 0}, {5, 0});
        g.add_edge({4, 0}, {6, 0});
        g.add_edge({5, 0}, {6, 0});
        g.add_edge({6, 0}, {7, 0});
        g.add_edge({7, 0}, {8, 0});
        g.add_edge({8, 0}, {11, 0});
        g.add_edge({6, 0}, {9, 0});
        g.add_edge({9, 0}, {10, 0});
        g.add_edge({10, 0}, {11, 0});
        g.add_edge({11, 0}, {12, 0});
        g.add_edge({11, 0}, {13, 0});
        g.add_edge({12, 0}, {14, 0});
        g.add_edge({13, 0}, {14, 0});
        g.add_edge({14, 0}, {15, 0});
        g.add_edge({15, 0}, {16, 0});
        g.add_edge({16, 0}, {19, 0});
        g.add_edge({14, 0}, {17, 0});
        g.add_edge({17, 0}, {18, 0});
        g.add_edge({18, 0}, {19, 0});

        std::string gfa_p = TMP_DIR + "/t82a_strain_variants.gfa";
        size_t collapsed = HaplotypeBubblePhaser::collapse_unphasable_meta_bubbles(g, gfa_p, 150.0);
        std::cout << "  partA collapsed=" << collapsed << "\n";
        assert(collapsed == 3u);

        // Verify GFA written losslessly BEFORE collapsing contains minor arms b1_arm2, b1b_arm2 & sb_b1
        std::ifstream gfs(gfa_p);
        std::string gtxt((std::istreambuf_iterator<char>(gfs)), std::istreambuf_iterator<char>());
        assert(gtxt.find("H\tVN:Z:1.0") != std::string::npos);
        assert(gtxt.find(b1_arm2) != std::string::npos || gtxt.find(rev_comp_str(b1_arm2)) != std::string::npos);
        assert(gtxt.find(b1b_arm2) != std::string::npos || gtxt.find(rev_comp_str(b1b_arm2)) != std::string::npos);
        assert(gtxt.find(sb_b1) != std::string::npos || gtxt.find(rev_comp_str(sb_b1)) != std::string::npos);

        // Verify SV simple bubble AND length-diverged superbubble BOTH survived intact,
        // while all 3 high-similarity bubbles (2 chained simple + 1 2-hop superbubble) collapsed cleanly
        auto active = g.collect_active_unitigs();
        bool has_b2_1 = false, has_b2_2 = false;
        bool has_b1_2 = false, has_b1b_2 = false, has_sb_b1 = false;
        bool has_lsv_1 = false, has_lsv_2 = false;
        for (const auto& u : active) {
            for (const std::string& cand : {u.seq, rev_comp_str(u.seq)}) {
                if (cand.find(b2_mid1) != std::string::npos) has_b2_1 = true;
                if (cand.find(b2_mid2) != std::string::npos) has_b2_2 = true;
                if (cand.find(b1_arm2) != std::string::npos) has_b1_2 = true;
                if (cand.find(b1b_arm2) != std::string::npos) has_b1b_2 = true;
                if (cand.find(sb_b1) != std::string::npos) has_sb_b1 = true;
                if (cand.find(lsv_short) != std::string::npos) has_lsv_1 = true;
                if (cand.find(lsv_long) != std::string::npos) has_lsv_2 = true;
            }
        }
        assert(has_b2_1 && has_b2_2 && has_lsv_1 && has_lsv_2);
        assert(!has_b1_2 && !has_b1b_2 && !has_sb_b1);
        bool has_merged_cov = false;
        for (const auto& u : active) {
            if (u.seq.size() > 1500u && u.cov >= 60.0) has_merged_cov = true;
        }
        assert(has_merged_cov);
    }

    // Part B: CLI end-to-end dual-track test (isolated unphasable 1-SNP bubble, 40x vs 25x)
    {
        std::string fl = make_random_dna(2000, rng);
        std::string fr = make_random_dna(2000, rng);
        std::string s1 = fl + "A" + fr;
        std::string s2 = fl + "C" + fr;
        std::string sig1 = fl.substr(fl.size() - 12) + "A" + fr.substr(0, 12);
        std::string sig2 = fl.substr(fl.size() - 12) + "C" + fr.substr(0, 12);
        std::string r1p = TMP_DIR + "/t82b_r1.fq";
        std::string r2p = TMP_DIR + "/t82b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(s1, false, 40.0, 150, 420.0, 30.0, 0.0, rng, f1, f2, "t82s1", id);
            simulate_pe_reads(s2, false, 25.0, 150, 420.0, 30.0, 0.0, rng, f1, f2, "t82s2", id);
        }

        auto load_fa_concat = [](const std::string& p) -> std::pair<size_t, std::string> {
            std::ifstream f(p);
            std::string ln, cur, all;
            size_t cnt = 0;
            while (std::getline(f, ln)) {
                if (!ln.empty() && ln.back() == '\r') ln.pop_back();
                if (ln.empty()) continue;
                if (ln[0] == '>') {
                    if (!cur.empty()) { all += cur + "\n" + rev_comp_str(cur) + "\n"; cur.clear(); }
                    cnt++;
                } else {
                    cur += ln;
                }
            }
            if (!cur.empty()) all += cur + "\n" + rev_comp_str(cur) + "\n";
            return {cnt, all};
        };

        // Track 1: default strict strain separation (NO --meta-consensus)
        std::string out_strict = TMP_DIR + "/t82b_strict.fa";
        std::string man_strict = TMP_DIR + "/t82b_strict.json";
        std::string cmd_s = "\"" + g_engine_bin + "\" \"" + r1p + "\" \"" + r2p + "\" \"" + out_strict +
                            "\" 4 0 auto metagenome \"" + man_strict + "\" \"\" \"\"";
        assert(std::system(cmd_s.c_str()) == 0);
        auto [c_strict, seq_strict] = load_fa_concat(out_strict);
        assert(c_strict >= 2u);
        assert(seq_strict.find(sig1) != std::string::npos && seq_strict.find(sig2) != std::string::npos);

        // Track 2: consensus backbone with lossless strain_variants.gfa
        std::string out_cons = TMP_DIR + "/t82b_cons.fa";
        std::string man_cons = TMP_DIR + "/t82b_cons.json";
        std::string gfa_cons = TMP_DIR + "/t82b_variants.gfa";
        std::string cmd_c = "\"" + g_engine_bin + "\" \"" + r1p + "\" \"" + r2p + "\" \"" + out_cons +
                            "\" 4 0 auto metagenome \"" + man_cons + "\" \"\" \"\" --meta-consensus --strain-variants-gfa \"" +
                            gfa_cons + "\"";
        assert(std::system(cmd_c.c_str()) == 0);
        auto [c_cons, seq_cons] = load_fa_concat(out_cons);
        std::ifstream mfs(man_cons);
        std::string mtxt((std::istreambuf_iterator<char>(mfs)), std::istreambuf_iterator<char>());
        std::ifstream gfs(gfa_cons);
        std::string gtxt((std::istreambuf_iterator<char>(gfs)), std::istreambuf_iterator<char>());
        std::cout << "  partB strict_contigs=" << c_strict << " cons_contigs=" << c_cons << "\n";
        assert(c_cons == 1u);
        assert(mtxt.find("\"meta_consensus\": true") != std::string::npos);
        assert(mtxt.find("\"meta_bubbles_collapsed\": 1") != std::string::npos);
        assert(gtxt.find("H\tVN:Z:1.0") != std::string::npos);
        assert(gtxt.find(sig2) != std::string::npos || gtxt.find(rev_comp_str(sig2)) != std::string::npos);
        (void)seq_cons;
    }
    std::cout << "  PASS (strict strain preserved by default; consensus collapsed SNP bubble, kept SV & wrote lossless GFA)\n";
}

} // namespace ngcs_test
