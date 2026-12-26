// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

// TEST 83: Wave 14 Poisson left-tail single-copy protection in estimate_spectral_snr_valley
void test_83_poisson_left_tail_min_cov_guard() {
    std::cout << "[TEST 83] Wave 14 Poisson left-tail single-copy protection...\n";
    // Case A: Weak coverage main_peak=11 with apparent valley=4 (e.g. PE101 ~18x k=21)
    // P(X < 4 | lambda=11) = 0.0049 > 1e-3, P(X < 3 | lambda=11) = 0.0012 > 1e-3 -> must cap min_cov at 2
    {
        CoverageHistogram h;
        h.add(1, 200000);
        h.add(2, 25000);
        h.add(3, 6000);
        h.add(4, 3000);
        h.add(5, 5000);
        h.add(6, 9000);
        h.add(8, 22000);
        h.add(10, 42000);
        h.add(11, 50000);
        h.add(12, 42000);
        h.add(14, 22000);
        h.add(16, 8000);
        auto est = estimate_spectral_snr_valley(h, "isolate", 0.0);
        assert(est.has_clear_valley);
        assert(est.main_peak >= 10 && est.main_peak <= 12);
        assert(est.min_cov == 2u);
    }

    // Case B: Moderate/high coverage main_peak=60 with valley=6 -> P(X < 6 | lambda=60) << 1e-3 -> keeps valley=6
    {
        CoverageHistogram h;
        h.add(1, 200000);
        h.add(2, 20000);
        h.add(3, 5000);
        h.add(4, 2000);
        h.add(5, 1000);
        h.add(6, 500);
        h.add(8, 800);
        for (int c = 40; c <= 80; ++c) {
            double z = (static_cast<double>(c) - 60.0) / 8.0;
            uint64_t cnt = static_cast<uint64_t>(std::max(100.0, 40000.0 * std::exp(-0.5 * z * z)));
            h.add(static_cast<uint32_t>(c), cnt);
        }
        auto est = estimate_spectral_snr_valley(h, "isolate", 0.0);
        assert(est.has_clear_valley);
        assert(est.min_cov >= 5u && est.min_cov <= 10u);
    }

    // Case C: Very high coverage main_peak=300 with valley=12 -> unchanged high-depth cutoff
    {
        CoverageHistogram h;
        h.add(1, 300000);
        h.add(2, 30000);
        h.add(3, 8000);
        for (uint32_t c = 4; c <= 20; ++c) {
            h.add(c, c == 12 ? 200ULL : (c < 12 ? (5000ULL / c) : (200ULL + (c - 12) * 300ULL)));
        }
        for (int c = 250; c <= 350; ++c) {
            double z = (static_cast<double>(c) - 300.0) / 20.0;
            uint64_t cnt = static_cast<uint64_t>(std::max(100.0, 50000.0 * std::exp(-0.5 * z * z)));
            h.add(static_cast<uint32_t>(c), cnt);
        }
        auto est = estimate_spectral_snr_valley(h, "isolate", 0.0);
        assert(est.has_clear_valley);
        assert(est.min_cov >= 6u);
    }
    std::cout << "  PASS (weak peak capped to min_cov=2; moderate/high peaks retain exact valley)\n";
}

// TEST 84: Wave 14 rescue_deadend_1x_mercy_kmers low-peak valley guard & high-depth error rejection
void test_84_mercy_low_peak_guard_and_high_depth_filter() {
    std::cout << "[TEST 84] Wave 14 dead-end 1x mercy low-peak rescue & high-depth guard...\n";
    std::mt19937_64 rng(84084);
    std::string ref = make_random_dna(300, rng);
    std::string r1p = TMP_DIR + "/t84_r1.fq";
    std::string r2p = TMP_DIR + "/t84_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        // Two solid 2x flanks separated by a single 1x bridging k-mer gap at k=55:
        // left ends at 120 (last 55-mer starts at 65), right starts at 122 (first 55-mer starts at 122);
        // bridge [50, 190) spans both anchor 55-mers (65 and 122) and fills gap 66..121 at 1x.
        std::string left = ref.substr(0, 120);
        std::string right = ref.substr(122, 120);
        std::string bridge = ref.substr(50, 140);
        for (int i = 0; i < 2; ++i) {
            f1 << "@l" << i << "\n" << left << "\n+\n" << std::string(left.size(), 'I') << "\n";
            f1 << "@r" << i << "\n" << right << "\n+\n" << std::string(right.size(), 'I') << "\n";
        }
        f1 << "@b0\n" << bridge << "\n+\n" << std::string(bridge.size(), 'I') << "\n";
        (void)f2;
    }

    // Low-peak scenario: main_peak=6, valley=3, min_cov=2 -> valley is NOT pure error, must rescue 2x dead ends
    {
        CanonicalKmerTable<uint128_kmer> tbl(55, 2, 1024, 1024 * 1024, false);
        tbl.ingest_fastq_files(r1p, "", 0);
        SnrEstimate snr;
        snr.has_clear_valley = true;
        snr.main_peak = 6;
        snr.valley = 3;
        snr.min_cov = 2;
        size_t rescued = tbl.rescue_deadend_1x_mercy_kmers(r1p, "", 0, 2, "isolate", nullptr, 6, 120.0, &snr, nullptr);
        std::cout << "  low_peak rescued=" << rescued << "\n";
        assert(rescued >= 1u);
    }

    // High-depth scenario: main_peak=80, valley=8, min_cov=2 -> valley IS pure error, must reject 2x dead ends
    {
        CanonicalKmerTable<uint128_kmer> tbl(55, 2, 1024, 1024 * 1024, false);
        tbl.ingest_fastq_files(r1p, "", 0);
        SnrEstimate snr;
        snr.has_clear_valley = true;
        snr.main_peak = 80;
        snr.valley = 8;
        snr.min_cov = 2;
        size_t rescued = tbl.rescue_deadend_1x_mercy_kmers(r1p, "", 0, 2, "isolate", nullptr, 80, 120.0, &snr, nullptr);
        std::cout << "  high_peak rescued=" << rescued << "\n";
        assert(rescued == 0u);
    }
    std::cout << "  PASS (low-peak 2x dead ends bridged; high-depth 2x error dead ends blocked)\n";
}

// TEST 85: Wave 14 low-coverage PE101 end-to-end continuity, no k=99/119 overrun, accurate avg_depth
void test_85_low_cov_pe101_e2e_and_depth_scale() {
    std::cout << "[TEST 85] Wave 14 ~18x PE101 continuity, k-ladder stop & accurate avg_depth...\n";
    std::mt19937_64 rng(85085);
    std::string genome = make_random_dna(25000, rng);
    std::string r1p = TMP_DIR + "/t85_r1.fq";
    std::string r2p = TMP_DIR + "/t85_r2.fq";
    std::string out_fa = TMP_DIR + "/t85_out.fa";
    std::string man_p = TMP_DIR + "/t85_man.json";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(genome, true, 18.5, 101, 350.0, 40.0, 0.004, rng, f1, f2, "t85", id);
    }
    std::string cmd = "\"" + g_engine_bin + "\" \"" + r1p + "\" \"" + r2p + "\" \"" + out_fa + "\" 4 0 auto isolate \"" + man_p + "\" \"\" \"\"";
    assert(std::system(cmd.c_str()) == 0);

    std::ifstream mf(man_p);
    std::string mtxt((std::istreambuf_iterator<char>(mf)), std::istreambuf_iterator<char>());
    double avg_depth = parse_json_double(mtxt, "avg_depth");
    double n50 = parse_json_double(mtxt, "n50");
    double total_bp = parse_json_double(mtxt, "total_length_bp");
    double contigs = parse_json_double(mtxt, "total_contigs");
    std::cout << "  t85 contigs=" << contigs << " total_bp=" << total_bp << " n50=" << n50 << " avg_depth=" << avg_depth << "\n";
    assert(mtxt.find("\"k\": 99") == std::string::npos);
    assert(mtxt.find("\"k\": 119") == std::string::npos);
    assert(avg_depth >= 8.0 && avg_depth <= 40.0);
    assert(total_bp >= 24000.0 && total_bp <= 26500.0);
    assert(contigs <= 3.0);
    assert(n50 >= 20000.0);
    std::cout << "  PASS (~18.5x PE101 stayed within valid k-ladder, high continuity, accurate avg_depth)\n";
}

// TEST 86: Wave 14 clip_tips low-cov hair, Illumina 2-node systematic-error subtree, symmetric deadlock & meta safety
void test_86_low_cov_and_sys_error_tip_clipping() {
    std::cout << "[TEST 86] Wave 14 clip_tips low-cov, 2-node sys-err subtree & deadlock...\n";
    std::mt19937_64 rng(86086);
    auto alt_base = [](char c) -> char {
        return (c == 'A') ? 'G' : ((c == 'G') ? 'C' : ((c == 'C') ? 'T' : 'A'));
    };
    const int k = 77;
    const size_t ol = static_cast<size_t>(k - 1);

    // Case A: Weak coverage short hair (80 bp, 2.0x) hanging off A(400, 5.0x) -> B(1000, 4.8x)
    {
        std::string trunk = make_random_dna(1324, rng); // A=400, B=1000, ol=76
        std::string a_seq = trunk.substr(0, 400);
        std::string b_seq = trunk.substr(400 - ol);
        std::string tip_seq = a_seq.substr(400 - ol, ol);
        tip_seq.push_back(alt_base(b_seq[ol]));
        tip_seq += "ACG"; // len=80
        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, a_seq, 5.0, false, true});
        g.nodes.push_back({1, b_seq, 4.8, false, true});
        g.nodes.push_back({2, tip_seq, 2.0, false, true});
        g.out_adj.assign(6, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        size_t clipped = g.clip_tips("isolate");
        assert(clipped >= 1u);
        g.contract_linear_paths();
        auto act = g.collect_active_unitigs();
        assert(act.size() == 1u);
        assert(act[0].seq.size() == trunk.size());
    }

    // Case B: Illumina systematic-error 2-node closed dead-end subtree:
    //   A(400, 6.5x) -> { B(990, 6.1x), T1(77, 4.0x) -> T2(77, 2.0x) }
    {
        std::string trunk = make_random_dna(1314, rng);
        std::string a_seq = trunk.substr(0, 400);
        std::string b_seq = trunk.substr(400 - ol);
        std::string t1_seq = a_seq.substr(400 - ol, ol);
        t1_seq.push_back(alt_base(b_seq[ol])); // len=77
        std::string t2_seq = t1_seq.substr(1, ol);
        t2_seq.push_back(alt_base(b_seq[ol + 1])); // len=77
        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, a_seq, 6.5, false, true});
        g.nodes.push_back({1, b_seq, 6.1, false, true});
        g.nodes.push_back({2, t1_seq, 4.0, false, true});
        g.nodes.push_back({3, t2_seq, 2.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        size_t clipped = g.clip_tips("isolate");
        assert(clipped >= 2u);
        g.contract_linear_paths();
        auto act = g.collect_active_unitigs();
        assert(act.size() == 1u);
        assert(act[0].seq.size() == trunk.size());
    }

    // Case B2: Metagenome must preserve longer/higher-cov secondary branch; closed SNP bubble untouched by clip_tips
    {
        std::string trunk = make_random_dna(1314, rng);
        std::string a_seq = trunk.substr(0, 400);
        std::string b_seq = trunk.substr(400 - ol);
        std::string m_seq = a_seq.substr(400 - ol, ol);
        m_seq.push_back(alt_base(b_seq[ol]));
        m_seq += make_random_dna(140, rng); // len=217 > k+20
        BidirectedUnitigGraph gm(k);
        gm.nodes.push_back({0, a_seq, 8.0, false, true});
        gm.nodes.push_back({1, b_seq, 6.0, false, true});
        gm.nodes.push_back({2, m_seq, 2.0, false, true});
        gm.out_adj.assign(6, {});
        gm.add_edge({0, 0}, {1, 0});
        gm.add_edge({0, 0}, {2, 0});
        assert(gm.clip_tips("metagenome") == 0u);

        BidirectedUnitigGraph gb(k);
        std::string c_seq = make_random_dna(400, rng);
        std::string p1 = a_seq.substr(400 - ol, ol) + "A" + c_seq.substr(0, ol);
        std::string p2 = a_seq.substr(400 - ol, ol) + "G" + c_seq.substr(0, ol);
        gb.nodes.push_back({0, a_seq, 6.0, false, true});
        gb.nodes.push_back({1, p1, 4.0, false, true});
        gb.nodes.push_back({2, p2, 2.0, false, true});
        gb.nodes.push_back({3, c_seq, 6.0, false, true});
        gb.out_adj.assign(8, {});
        gb.add_edge({0, 0}, {1, 0});
        gb.add_edge({0, 0}, {2, 0});
        gb.add_edge({1, 0}, {3, 0});
        gb.add_edge({2, 0}, {3, 0});
        assert(gb.clip_tips("isolate") == 0u);
    }

    // Case C: Symmetric 2x short error tips deadlock broken on isolate
    {
        std::string a_seq = make_random_dna(600, rng);
        std::string t1 = a_seq.substr(600 - ol, ol) + make_random_dna(9, rng);  // len=85
        std::string t2 = a_seq.substr(600 - ol, ol) + make_random_dna(12, rng); // len=88
        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, a_seq, 5.5, false, true});
        g.nodes.push_back({1, t1, 2.0, false, true});
        g.nodes.push_back({2, t2, 2.0, false, true});
        g.out_adj.assign(6, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        size_t clipped = g.clip_tips("isolate");
        assert(clipped >= 1u);
        g.contract_linear_paths();
        auto act = g.collect_active_unitigs();
        assert(act.size() == 1u);
    }
    std::cout << "  PASS (weak-cov hair, 2-node sys-err subtree & deadlock clipped; meta & bubbles protected)\n";
}

} // namespace ngcs_test
