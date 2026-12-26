// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

void test_0_codecs_and_snr() {
    std::cout << "[TEST 0] Compact k-mer codecs (64/128/256) & Spectral SNR Estimator...\n";
    std::mt19937_64 rng(42);
    std::string dna = make_random_dna(200, rng, 0.50);

    // uint64_t k=31,32
    for (int k : {21, 31, 32}) {
        KmerCodec<uint64_t> c(k);
        uint64_t km = 0, km2 = 0;
        assert(c.encode(dna, 10, km));
        assert(c.decode(km) == dna.substr(10, k));
        assert(c.decode(c.rev_comp(km)) == rev_comp_str(dna.substr(10, k)));
        assert(c.encode(dna, 11, km2));
        assert(c.shift_left(km, char_to_2bit(dna[10 + k])) == km2);
        assert(c.shift_right(km2, char_to_2bit(dna[10])) == km);
        assert(c.rev_comp(c.rev_comp(km)) == km);
    }

    // uint128_kmer k=55,64
    for (int k : {55, 64}) {
        KmerCodec<uint128_kmer> c(k);
        uint128_kmer km, km2;
        assert(c.encode(dna, 10, km));
        assert(c.decode(km) == dna.substr(10, k));
        assert(c.decode(c.rev_comp(km)) == rev_comp_str(dna.substr(10, k)));
        assert(c.encode(dna, 11, km2));
        assert(c.shift_left(km, char_to_2bit(dna[10 + k])) == km2);
        assert(c.shift_right(km2, char_to_2bit(dna[10])) == km);
        assert(c.rev_comp(c.rev_comp(km)) == km);
    }

    // uint256_kmer k=99,128
    for (int k : {99, 128}) {
        KmerCodec<uint256_kmer> c(k);
        uint256_kmer km, km2;
        assert(c.encode(dna, 5, km));
        assert(c.decode(km) == dna.substr(5, k));
        assert(c.decode(c.rev_comp(km)) == rev_comp_str(dna.substr(5, k)));
        assert(c.encode(dna, 6, km2));
        assert(c.shift_left(km, char_to_2bit(dna[5 + k])) == km2);
        assert(c.shift_right(km2, char_to_2bit(dna[5])) == km);
        assert(c.rev_comp(c.rev_comp(km)) == km);
    }

    // Spectral SNR Valley Estimator check
    std::array<uint64_t, 256> hist{};
    hist[1] = 8000; hist[2] = 1200; hist[3] = 200; hist[4] = 80; hist[5] = 40;
    for (int c = 20; c <= 60; ++c) {
        double d = static_cast<double>(c - 40) / 6.0;
        hist[static_cast<size_t>(c)] = static_cast<uint64_t>(2000.0 * std::exp(-0.5 * d * d));
    }
    auto iso_snr = estimate_spectral_snr_valley(hist, "isolate");
    assert(iso_snr.has_clear_valley);
    assert(iso_snr.min_cov >= 2 && iso_snr.min_cov <= 10);
    auto meta_snr = estimate_spectral_snr_valley(hist, "metagenome");
    assert(meta_snr.min_cov >= 2 && meta_snr.min_cov <= 4);

    // Very low depth fallback
    std::array<uint64_t, 256> low_hist{};
    low_hist[1] = 1000; low_hist[2] = 400; low_hist[3] = 100;
    auto low_iso = estimate_spectral_snr_valley(low_hist, "isolate");
    assert(low_iso.min_cov == 2);

    std::cout << "  PASS (codecs k=21..128, iso_valley=" << iso_snr.min_cov
              << ", meta_floor=" << meta_snr.min_cov << ")\n";
}

void test_1_circular_plasmid() {
    std::cout << "[TEST 1] 10 kb circular plasmid (0.2% random error)...\n";
    std::mt19937_64 rng(1001);
    std::string ref = make_random_dna(10000, rng, 0.50);
    std::string r1p = TMP_DIR + "/t1_r1.fq";
    std::string r2p = TMP_DIR + "/t1_r2.fq";
    std::string fap = TMP_DIR + "/t1_out.fa";
    std::string manp = TMP_DIR + "/t1_man.json";
    std::string repp = TMP_DIR + "/t1_rep.json";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(ref, true, 40.0, 150, 400.0, 40.0, 0.002, rng, r1, r2, "t1", id);
    }
    int rc = run_engine(r1p, r2p, fap, "21,31,55,77", "isolate", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    assert(recs.size() == 1);
    assert(recs[0].circular);
    assert(exact_circular_match(ref, recs[0].seq));
    std::cout << "  PASS (1 circular contig, exact 10000 bp, 0 mismatch, 0 indel)\n";
}

void test_2_resolvable_repeat_200bp() {
    std::cout << "[TEST 2] Two-copy 200 bp repeat (PE150, 400 bp insert) -> FR unroll...\n";
    std::mt19937_64 rng(2002);
    std::string a = make_random_dna(3000, rng, 0.50);
    std::string r = make_random_dna(200, rng, 0.50);
    std::string b = make_random_dna(3000, rng, 0.50);
    std::string ref = a + r + b + r; // 6400 bp circular genome with 2 direct copies of 200 bp repeat
    std::string r1p = TMP_DIR + "/t2_r1.fq";
    std::string r2p = TMP_DIR + "/t2_r2.fq";
    std::string fap = TMP_DIR + "/t2_out.fa";
    std::string manp = TMP_DIR + "/t2_man.json";
    std::string repp = TMP_DIR + "/t2_rep.json";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(ref, true, 50.0, 150, 420.0, 35.0, 0.001, rng, r1, r2, "t2", id);
    }
    int rc = run_engine(r1p, r2p, fap, "31,55,77", "isolate", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    assert(!recs.empty());
    // Every contig must be an exact subsequence of ref (0 chimera)
    for (const auto& c : recs) {
        assert(is_exact_subseq_of(c.seq, ref, true));
    }
    // Check that the repeat was unrolled into a single exact circular chromosome!
    assert(recs.size() == 1);
    assert(exact_circular_match(ref, recs[0].seq));
    std::string rep_json = read_text_file(repp);
    assert(rep_json.find("FULLY_RESOLVABLE") != std::string::npos);
    std::cout << "  PASS (unrolled into 1 exact 6400 bp contig, circular="
              << (recs[0].circular ? "true" : "false") << ", 0 chimera)\n";
}

void test_3_unresolvable_repeat_800bp() {
    std::cout << "[TEST 3] Two-copy 800 bp repeat (exceeds 400 bp insert) -> honest break...\n";
    std::mt19937_64 rng(3003);
    std::string a = make_random_dna(3000, rng, 0.50);
    std::string r = make_random_dna(800, rng, 0.50);
    std::string b = make_random_dna(3000, rng, 0.50);
    std::string ref = a + r + b + r; // 7600 bp circular genome with 800 bp repeat > 400 bp insert
    std::string r1p = TMP_DIR + "/t3_r1.fq";
    std::string r2p = TMP_DIR + "/t3_r2.fq";
    std::string fap = TMP_DIR + "/t3_out.fa";
    std::string manp = TMP_DIR + "/t3_man.json";
    std::string repp = TMP_DIR + "/t3_rep.json";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(ref, true, 45.0, 150, 400.0, 35.0, 0.001, rng, r1, r2, "t3", id);
    }
    int rc = run_engine(r1p, r2p, fap, "31,55,77", "isolate", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    assert(recs.size() >= 3); // Must remain broken into A, B, R (not guessed!)
    for (const auto& c : recs) {
        assert(is_exact_subseq_of(c.seq, ref, true)); // 0 chimera
    }
    std::string rep_json = read_text_file(repp);
    assert(rep_json.find("IDENTIFIABILITY_LIMIT") != std::string::npos);
    std::cout << "  PASS (honestly kept broken into " << recs.size()
              << " contigs, status=IDENTIFIABILITY_LIMIT, 0 chimera)\n";
}

void test_4_dual_substrains_98_8() {
    std::cout << "[TEST 4] 98.8% homologous dual substrains (metagenome, 40x vs 15x)...\n";
    std::mt19937_64 rng(4004);
    std::string s1 = make_random_dna(8000, rng, 0.50);
    std::string s2 = s1;
    // Mutate 1.2% evenly (every ~83 bp -> 98.8% identity, classic SNP bubbles)
    for (size_t i = 40; i < s2.size(); i += 83) {
        s2[i] = mutate_base(s2[i], rng);
    }
    std::string r1p = TMP_DIR + "/t4_r1.fq";
    std::string r2p = TMP_DIR + "/t4_r2.fq";
    std::string fap = TMP_DIR + "/t4_out.fa";
    std::string manp = TMP_DIR + "/t4_man.json";
    std::string repp = TMP_DIR + "/t4_rep.json";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(s1, true, 40.0, 150, 400.0, 35.0, 0.001, rng, r1, r2, "s1", id);
        simulate_pe_reads(s2, true, 15.0, 150, 400.0, 35.0, 0.001, rng, r1, r2, "s2", id);
    }
    int rc = run_engine(r1p, r2p, fap, "31,55,77", "metagenome", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    double urec1 = unique_kmer_recovery(s1, s2, recs, 25);
    double urec2 = unique_kmer_recovery(s2, s1, recs, 25);
    std::cout << "  contigs=" << recs.size()
              << " unique_kmer_rec_s1=" << urec1
              << " unique_kmer_rec_s2=" << urec2 << "\n";
    assert(urec1 >= 0.95);
    assert(urec2 >= 0.95);
    std::cout << "  PASS (both 98.8% homologous substrains strictly preserved)\n";
}

void test_5_prophage_65_identity() {
    std::cout << "[TEST 5] 65% homologous prophage + host coexistence...\n";
    std::mt19937_64 rng(5005);
    std::string host = make_random_dna(15000, rng, 0.50);
    std::string phage = host.substr(3000, 4000);
    // Mutate 35% of phage positions -> ~65% homology with host
    std::uniform_real_distribution<double> u01(0.0, 1.0);
    for (size_t i = 0; i < phage.size(); ++i) {
        if (u01(rng) < 0.35) phage[i] = mutate_base(phage[i], rng);
    }
    std::string r1p = TMP_DIR + "/t5_r1.fq";
    std::string r2p = TMP_DIR + "/t5_r2.fq";
    std::string fap = TMP_DIR + "/t5_out.fa";
    std::string manp = TMP_DIR + "/t5_man.json";
    std::string repp = TMP_DIR + "/t5_rep.json";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(host, true, 40.0, 150, 400.0, 35.0, 0.001, rng, r1, r2, "h", id);
        simulate_pe_reads(phage, true, 20.0, 150, 400.0, 35.0, 0.001, rng, r1, r2, "p", id);
    }
    int rc = run_engine(r1p, r2p, fap, "31,55,77", "metagenome", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    double cov_h = best_kmer_containment(host, recs, 25);
    double cov_p = best_kmer_containment(phage, recs, 25);
    std::cout << "  contigs=" << recs.size() << " host_cov=" << cov_h << " phage_cov=" << cov_p << "\n";
    assert(cov_h >= 0.99);
    assert(cov_p >= 0.99);
    std::cout << "  PASS (65% homologous prophage completely preserved alongside host)\n";
}

void test_6_fastq_n_and_no_trailing_nl() {
    std::cout << "[TEST 6] FASTQ with N bases and missing trailing newline...\n";
    std::mt19937_64 rng(6006);
    std::string ref = make_random_dna(5000, rng, 0.50);
    std::string r1p = TMP_DIR + "/t6_r1.fq";
    std::string r2p = TMP_DIR + "/t6_r2.fq";
    std::string fap = TMP_DIR + "/t6_out.fa";
    std::string manp = TMP_DIR + "/t6_man.json";
    std::string repp = TMP_DIR + "/t6_rep.json";

    std::string buf1, buf2;
    {
        std::ostringstream o1, o2;
        std::string qual(150, 'I');
        for (size_t i = 0; i < 600; ++i) {
            size_t st = (i * 23) % ref.size();
            std::string s1, s2;
            for (int j = 0; j < 150; ++j) s1.push_back(ref[(st + j) % ref.size()]);
            for (int j = 0; j < 150; ++j) s2.push_back(ref[(st + 250 + j) % ref.size()]);
            s2 = rev_comp_str(s2);
            // Put N in middle of every read to verify splitting on N instead of dropping read!
            if (i % 2 == 0) { s1[75] = 'N'; s2[75] = 'N'; }
            o1 << "@t6_" << i << "/1\n" << s1 << "\n+\n" << qual << "\n";
            o2 << "@t6_" << i << "/2\n" << s2 << "\n+\n" << qual << "\n";
        }
        buf1 = o1.str();
        buf2 = o2.str();
        // Strip trailing newline!
        if (!buf1.empty() && buf1.back() == '\n') buf1.pop_back();
        if (!buf2.empty() && buf2.back() == '\n') buf2.pop_back();
    }
    {
        std::ofstream f1(r1p, std::ios::binary), f2(r2p, std::ios::binary);
        f1.write(buf1.data(), static_cast<std::streamsize>(buf1.size()));
        f2.write(buf2.data(), static_cast<std::streamsize>(buf2.size()));
    }

    // Verify direct reader counts exact 600 reads even without trailing newline
    FastqFileReader rd(r1p);
    std::string seq;
    size_t cnt = 0;
    while (rd.next_seq(seq)) cnt++;
    assert(cnt == 600);

    // Run engine (use k<=55 since N splits 150 bp read into 75 bp + 74 bp segments!)
    int rc = run_engine(r1p, r2p, fap, "21,31,55", "isolate", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    assert(recs.size() == 1);
    assert(recs[0].circular);
    assert(exact_circular_match(ref, recs[0].seq));
    std::cout << "  PASS (600/600 reads parsed with no trailing NL, N-split recovered 100% exact 5000 bp circle)\n";
}

void test_7_high_gc_72() {
    std::cout << "[TEST 7] High-GC (72%) 10 kb circular genome lossless recovery...\n";
    std::mt19937_64 rng(7007);
    std::string ref = make_random_dna(10000, rng, 0.72);
    double actual_gc = compute_gc_percent(ref);
    assert(actual_gc >= 70.0 && actual_gc <= 74.0);

    std::string r1p = TMP_DIR + "/t7_r1.fq";
    std::string r2p = TMP_DIR + "/t7_r2.fq";
    std::string fap = TMP_DIR + "/t7_out.fa";
    std::string manp = TMP_DIR + "/t7_man.json";
    std::string repp = TMP_DIR + "/t7_rep.json";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(ref, true, 40.0, 150, 400.0, 40.0, 0.002, rng, r1, r2, "t7", id);
    }
    int rc = run_engine(r1p, r2p, fap, "21,31,55,77", "isolate", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    assert(recs.size() == 1);
    assert(recs[0].circular);
    assert(exact_circular_match(ref, recs[0].seq));
    std::cout << "  PASS (GC=" << actual_gc << "%, exact 10000 bp circular recovery, 0 mismatch, 0 indel)\n";
}

void test_8_high_depth_histogram_and_snr() {
    std::cout << "[TEST 8] High-depth segmented/log histogram (15,000x main peak) & dynamic SNR...\n";
    CoverageHistogram hist;
    assert(CoverageHistogram::bucket_of(0) == 0);
    assert(CoverageHistogram::bucket_of(1) == 1);
    assert(CoverageHistogram::bucket_of(511) == 511);
    assert(CoverageHistogram::bucket_rep(40) == 40);
    assert(CoverageHistogram::bucket_rep(511) == 511);
    size_t b15k = CoverageHistogram::bucket_of(15000);
    assert(b15k >= 512 && b15k < CoverageHistogram::total_bins);
    uint32_t rep15k = CoverageHistogram::bucket_rep(b15k);
    assert(rep15k >= 14500 && rep15k <= 15500);

    // 模拟 15,000x 噬菌体下连续衰减的低深度错误云 (1x..150x) 与 15,000x 主峰
    hist.add(1, 50000);
    hist.add(2, 12000);
    for (uint32_t c = 3; c <= 150; ++c) {
        uint64_t err_cnt = static_cast<uint64_t>(std::max(10.0, 6000.0 * std::exp(-static_cast<double>(c) / 30.0)));
        hist.add(c, err_cnt);
    }
    // 151x..500x 谷底区域为极小值
    hist.add(250, 2);
    hist.add(300, 1);
    for (uint32_t c = 12500; c <= 17500; c += 50) {
        double d = (static_cast<double>(c) - 15000.0) / 800.0;
        uint64_t cnt = static_cast<uint64_t>(std::round(1200.0 * std::exp(-0.5 * d * d)));
        if (cnt > 0) hist.add(c, cnt);
    }

    auto iso_snr = estimate_spectral_snr_valley(hist, "isolate");
    assert(iso_snr.has_clear_valley);
    assert(iso_snr.main_peak >= 13500 && iso_snr.main_peak <= 16500);
    assert(iso_snr.min_cov >= 150 && iso_snr.min_cov <= 320);

    auto meta_snr = estimate_spectral_snr_valley(hist, "metagenome");
    assert(meta_snr.main_peak >= 13500 && meta_snr.main_peak <= 16500);
    assert(meta_snr.min_cov >= 2 && meta_snr.min_cov <= 4);

    // 200x 细菌主峰保护低拷贝质粒: 上限仍为 10
    CoverageHistogram bac_hist;
    bac_hist.add(1, 20000);
    for (uint32_t c = 2; c <= 20; ++c) {
        uint64_t err_cnt = static_cast<uint64_t>(std::max(5.0, 5000.0 * std::exp(-static_cast<double>(c) / 4.0)));
        bac_hist.add(c, err_cnt);
    }
    bac_hist.add(25, 2);
    for (uint32_t c = 150; c <= 250; ++c) {
        double d = (static_cast<double>(c) - 200.0) / 20.0;
        bac_hist.add(c, static_cast<uint64_t>(std::round(2500.0 * std::exp(-0.5 * d * d))));
    }
    auto bac_iso = estimate_spectral_snr_valley(bac_hist, "isolate");
    assert(bac_iso.main_peak >= 180 && bac_iso.main_peak <= 220);
    assert(bac_iso.min_cov >= 2 && bac_iso.min_cov <= 10);

    std::cout << "  PASS (15k peak=" << iso_snr.main_peak
              << ", iso_min_cov=" << iso_snr.min_cov
              << ", meta_min_cov=" << meta_snr.min_cov
              << ", bac200_min_cov=" << bac_iso.min_cov << ")\n";
}

void test_9_ultra_high_depth_phage() {
    std::cout << "[TEST 9] Ultra-high-depth 10 kb phage (1,500x, 0.5% error) isolate & metagenome...\n";
    std::mt19937_64 rng(9009);
    std::string ref = make_random_dna(10000, rng, 0.50);
    std::string r1p = TMP_DIR + "/t9_r1.fq";
    std::string r2p = TMP_DIR + "/t9_r2.fq";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(ref, true, 1500.0, 150, 400.0, 40.0, 0.005, rng, r1, r2, "t9", id);
    }

    for (const char* mode_c : {"isolate", "metagenome"}) {
        std::string mode = mode_c;
        std::string fap = TMP_DIR + "/t9_" + mode + "_out.fa";
        std::string manp = TMP_DIR + "/t9_" + mode + "_man.json";
        std::string repp = TMP_DIR + "/t9_" + mode + "_rep.json";
        int rc = run_engine(r1p, r2p, fap, "31,55,77", mode, manp, repp);
        assert(rc == 0);
        auto recs = read_fasta(fap);
        double rec_cov = best_kmer_containment(ref, recs, 25);
        std::cout << "  mode=" << mode << " contigs=" << recs.size()
                  << " circular=" << (recs.empty() ? false : recs[0].circular)
                  << " len=" << (recs.empty() ? 0 : recs[0].length)
                  << " rec=" << rec_cov << "\n";
        assert(recs.size() == 1);
        assert(recs[0].circular);
        assert(rec_cov >= 0.99);
        assert(exact_circular_match(ref, recs[0].seq));
    }
    std::cout << "  PASS (both isolate & metagenome recovered single exact 10 kb circular phage)\n";
}

void test_10_contract_direction_and_perf() {
    std::cout << "[TEST 10] Bidirectional contract_linear_paths() direction rewiring & 20k-node perf...\n";
    // Part A: 构造含 a -> b, b -> a 且 b -> c 的同向串联环路，且 a 以 du=1 参与合并
    {
        int k = 11;
        int ol = k - 1;
        std::mt19937_64 rng(10101);
        std::string sa = make_random_dna(50, rng, 0.50);
        std::string sb = sa.substr(sa.size() - ol) + make_random_dna(40, rng, 0.50);
        std::string sc = sb.substr(sb.size() - ol) + make_random_dna(40, rng, 0.50);

        BidirectedUnitigGraph g(k);
        // 节点 0 以反向存储 (rc(sa))，因此 a = (0, 1) 正是 sa!
        g.nodes.push_back({0, rev_comp_str(sa), 30.0, false, true});
        g.nodes.push_back({1, sb, 30.0, false, true});
        g.nodes.push_back({2, sc, 30.0, false, true});
        g.out_adj.assign(6, {});

        OrientNode a{0, 1};
        OrientNode b{1, 0};
        OrientNode c{2, 0};
        g.add_edge(a, b);
        g.add_edge(b, a);
        g.add_edge(b, c);

        g.contract_linear_paths();

        // 严禁任何发夹边 (u, 0) -> (u, 1) 或 (u, 1) -> (u, 0)
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode src{u, d};
                for (const auto& dst : g.outs(src)) {
                    assert(!(dst.u == u && dst.dir != d));
                    // 同时校验双向对偶不变量
                    assert(g.has_edge(dst.rc(), src.rc()));
                }
            }
        }
        // 验证串联后的序列语义: 活跃节点中应包含合并后的 ab (或其反向互补) 且保留 c
        std::string expect_ab = sa + sb.substr(static_cast<size_t>(ol));
        std::string expect_ab_rc = rev_comp_str(expect_ab);
        bool found_ab = false;
        bool found_c = false;
        for (const auto& nd : g.nodes) {
            if (!nd.active) continue;
            if (nd.seq == expect_ab || nd.seq == expect_ab_rc) {
                found_ab = true;
                OrientNode ab_n{nd.id, static_cast<uint8_t>(nd.seq == expect_ab ? 0 : 1)};
                // ab 应存在同向自环 ab -> ab 与出边 ab -> c
                assert(g.has_edge(ab_n, ab_n));
                assert(!g.has_edge(ab_n, ab_n.rc()));
            }
            if (nd.seq == sc || nd.seq == rev_comp_str(sc)) found_c = true;
        }
        assert(found_ab);
        assert(found_c);
    }

    // Part B: 20,000+ 短碎片单链线性收缩性能测试 (< 0.5s)
    {
        constexpr int k = 31;
        constexpr int ol = k - 1;
        constexpr size_t N = 20050;
        std::mt19937_64 rng(10102);
        std::string full = make_random_dna(N * 20 + ol, rng, 0.50);

        BidirectedUnitigGraph g(k);
        g.nodes.reserve(N);
        g.out_adj.assign(N * 2, {});
        for (size_t i = 0; i < N; ++i) {
            std::string seg = full.substr(i * 20, 20 + ol);
            g.nodes.push_back({static_cast<uint32_t>(i), std::move(seg), 40.0, false, true});
        }
        for (size_t i = 0; i + 1 < N; ++i) {
            g.add_edge({static_cast<uint32_t>(i), 0}, {static_cast<uint32_t>(i + 1), 0});
        }

        auto t0 = std::chrono::steady_clock::now();
        size_t merges = g.contract_linear_paths();
        auto t1 = std::chrono::steady_clock::now();
        double elapsed = std::chrono::duration<double>(t1 - t0).count();

        auto active = g.collect_active_unitigs();
        assert(active.size() == 1);
        assert(active[0].seq == full || active[0].seq == rev_comp_str(full));
        assert(merges >= N - 1);
        assert(elapsed < 0.5);
        std::cout << "  PASS (no hairpin edge, duality intact, 20050-node chain contracted in "
                  << elapsed << "s)\n";
    }
}

void test_11_pop_bubbles_paralog_and_batch() {
    std::cout << "[TEST 11] pop_bubbles() paralog protection & batch popping 500 error bubbles...\n";
    constexpr int k = 31;
    constexpr int ol = k - 1;

    // Part A: isolate 下 40x vs 38x 且存在 >5 bp 差异的双拷贝旁系分支不被强行弹除
    {
        std::mt19937_64 rng(11101);
        std::string src = make_random_dna(120, rng, 0.50);
        std::string dst = make_random_dna(120, rng, 0.50);
        std::string b1 = src.substr(src.size() - ol) + make_random_dna(120, rng, 0.50) + dst.substr(0, ol);
        std::string b2 = b1;
        // 制造 6 bp 错配 (差异 > 5 bp, identity ≈ 174/180 = 96.7%)
        for (int p : {45, 60, 75, 90, 105, 120}) {
            b2[static_cast<size_t>(p)] = mutate_base(b2[static_cast<size_t>(p)], rng);
        }

        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, src, 78.0, false, true});
        g.nodes.push_back({1, b1, 40.0, false, true});
        g.nodes.push_back({2, b2, 38.0, false, true});
        g.nodes.push_back({3, dst, 78.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0}); g.add_edge({1, 0}, {3, 0});
        g.add_edge({0, 0}, {2, 0}); g.add_edge({2, 0}, {3, 0});

        size_t popped = g.pop_bubbles("isolate");
        assert(popped == 0);
        assert(g.nodes[1].active && g.nodes[2].active);
    }

    // Part B: metagenome 下 100x vs 12x 分支因 lo_cov > max(4, 0.02*hi_cov) 不被误杀
    {
        std::mt19937_64 rng(11102);
        std::string src = make_random_dna(120, rng, 0.50);
        std::string dst = make_random_dna(120, rng, 0.50);
        std::string b1 = src.substr(src.size() - ol) + make_random_dna(100, rng, 0.50) + dst.substr(0, ol);
        std::string b2 = b1;
        b2[70] = mutate_base(b2[70], rng);
        b2[85] = mutate_base(b2[85], rng); // ed=2, ratio=0.12

        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, src, 112.0, false, true});
        g.nodes.push_back({1, b1, 100.0, false, true});
        g.nodes.push_back({2, b2, 12.0, false, true});
        g.nodes.push_back({3, dst, 112.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0}); g.add_edge({1, 0}, {3, 0});
        g.add_edge({0, 0}, {2, 0}); g.add_edge({2, 0}, {3, 0});

        size_t popped = g.pop_bubbles("metagenome");
        assert(popped == 0);
        assert(g.nodes[1].active && g.nodes[2].active);
    }

    // Part C: 批量弹出 500 个真实错误气泡必须在 0.5s 内收敛
    {
        constexpr size_t NB = 500;
        std::mt19937_64 rng(11103);
        BidirectedUnitigGraph g(k);
        g.nodes.reserve(NB * 3 + 1);
        g.out_adj.assign((NB * 3 + 1) * 2, {});

        std::string prev_anchor = make_random_dna(80, rng, 0.50);
        g.nodes.push_back({0, prev_anchor, 80.0, false, true});
        uint32_t prev_id = 0;

        for (size_t i = 0; i < NB; ++i) {
            std::string next_anchor = make_random_dna(80, rng, 0.50);
            std::string mid = prev_anchor.substr(prev_anchor.size() - ol)
                            + make_random_dna(60, rng, 0.50)
                            + next_anchor.substr(0, ol);
            std::string err_mid = mid;
            err_mid[mid.size() / 2] = mutate_base(err_mid[mid.size() / 2], rng);

            uint32_t hi_id = static_cast<uint32_t>(g.nodes.size());
            g.nodes.push_back({hi_id, mid, 78.0, false, true});
            uint32_t lo_id = static_cast<uint32_t>(g.nodes.size());
            g.nodes.push_back({lo_id, err_mid, 2.0, false, true});
            uint32_t nxt_id = static_cast<uint32_t>(g.nodes.size());
            g.nodes.push_back({nxt_id, next_anchor, 80.0, false, true});

            g.add_edge({prev_id, 0}, {hi_id, 0}); g.add_edge({hi_id, 0}, {nxt_id, 0});
            g.add_edge({prev_id, 0}, {lo_id, 0}); g.add_edge({lo_id, 0}, {nxt_id, 0});

            prev_anchor = next_anchor;
            prev_id = nxt_id;
        }

        auto t0 = std::chrono::steady_clock::now();
        size_t popped = g.pop_bubbles("isolate");
        auto t1 = std::chrono::steady_clock::now();
        double elapsed = std::chrono::duration<double>(t1 - t0).count();

        auto active = g.collect_active_unitigs();
        assert(popped == NB);
        assert(active.size() == 1);
        assert(elapsed < 0.5);
        std::cout << "  PASS (paralog & meta-100v12 preserved, 500 bubbles popped & contracted in "
                  << elapsed << "s)\n";
    }
}

void test_12_packed_pool_and_bloom_filter() {
    std::cout << "[TEST 12] 4-bit ReadPairPool lossless round-trip & Bloom Filter 1x pre-filter...\n";
    // Part A: 4-bit packed ReadPairPool round-trip & 2.4 Gbp default cap
    {
        static_assert(ReadPairPool::DEFAULT_MAX_TOTAL_BASES == 4000000000ULL);
        std::string fq1 = TMP_DIR + "/t12_r1.fq";
        std::string fq2 = TMP_DIR + "/t12_r2.fq";
        std::vector<std::string> seq1s = {
            "ACGTNacgtn",
            "aAcCgGtTnNACGTACGT",
            "g",
            "TTTnnnCCCgggAAA"
        };
        std::vector<std::string> seq2s = {
            "tgcaNACTG",
            "NNNNN",
            "acgtACGTacgtACGTa",
            "c"
        };
        auto to_upper_str = [](const std::string& s) {
            std::string u = s;
            for (char& c : u) {
                if (c >= 'a' && c <= 'z') c = static_cast<char>(c - 'a' + 'A');
            }
            return u;
        };
        {
            std::ofstream f1(fq1), f2(fq2);
            for (size_t i = 0; i < seq1s.size(); ++i) {
                std::string q1(seq1s[i].size(), 'I'); // Q40 -> tier 3
                std::string q2(seq2s[i].size(), '!'); // Q0  -> tier 1
                f1 << "@p" << i << "/1\n" << seq1s[i] << "\n+\n" << q1 << "\n";
                f2 << "@p" << i << "/2\n" << seq2s[i] << "\n+\n" << q2 << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, fq2);
        assert(pool.loaded);
        assert(pool.has_r2);
        assert(pool.pair_count() == seq1s.size());
        size_t expect_bases = 0;
        for (size_t i = 0; i < seq1s.size(); ++i) {
            expect_bases += seq1s[i].size() + seq2s[i].size();
            assert(pool.get_r1(i) == to_upper_str(seq1s[i]));
            assert(pool.get_r2(i) == to_upper_str(seq2s[i]));
        }
        // Check 4-bit quality tiers: r1[0] 'A' Q40 -> tier 3, 'N' -> tier 0; r2[0] 't' Q0 -> tier 1
        assert(pool.qual_tier_at(0) == 3u);
        assert(pool.qual_tier_at(4) == 0u);
        assert(pool.base_2bit_at(4) == 0xFFu);
        assert(pool.qual_tier_at(pool.base_offsets[1]) == 1u);
        // Check in-place update
        pool.set_base_2bit_at(0, 2u, 2u);
        assert(pool.base_2bit_at(0) == 2u);
        assert(pool.qual_tier_at(0) == 2u);
        assert(pool.total_bases == expect_bases);
        // 超过 max_total_bases 必须回退 loaded=false
        ReadPairPool small_pool = ReadPairPool::try_load(fq1, fq2, 0, expect_bases - 1);
        assert(!small_pool.loaded);
        // 恰好等于 max_total_bases 应成功加载
        ReadPairPool exact_pool = ReadPairPool::try_load(fq1, fq2, 0, expect_bases);
        assert(exact_pool.loaded);
    }

    // Part B: Bloom Filter 1x 预过滤精确计数校验
    {
        constexpr int k = 25;
        std::mt19937_64 rng(12102);
        KmerCodec<uint64_t> codec(k);

        std::vector<std::string> reads;
        // 构造 200 条独立唯一 1x 错误 k-mer 读段（每条长度 k，彼此几乎不重合）
        std::vector<uint64_t> err_cks;
        for (int i = 0; i < 200; ++i) {
            std::string s = make_random_dna(k, rng, 0.50);
            uint64_t km = 0;
            assert(codec.encode(s, 0, km));
            err_cks.push_back(codec.canonical(km));
            reads.push_back(std::move(s));
        }

        // 构造分别出现 2, 3, 5, 12 次的真实 k-mer
        std::vector<std::pair<uint64_t, uint32_t>> truth;
        for (uint32_t mult : {2u, 3u, 5u, 12u}) {
            for (int j = 0; j < 20; ++j) {
                std::string s = make_random_dna(k, rng, 0.50);
                uint64_t km = 0;
                assert(codec.encode(s, 0, km));
                uint64_t ck = codec.canonical(km);
                truth.emplace_back(ck, mult);
                for (uint32_t m = 0; m < mult; ++m) reads.push_back(s);
            }
        }

        CanonicalKmerTable<uint64_t> tbl(k, 4, 4096);
        tbl.ingest_batch(reads);

        // 出现 1 次的错误 k-mer 应当绝大多数/全部被拦截不入表
        size_t leaked_1x = 0;
        for (uint64_t ck : err_cks) {
            if (tbl.get_count(ck) != 0) leaked_1x++;
        }
        assert(leaked_1x <= 2); // 假阳性率 <= 1%

        // 出现 >= 2 次的真实 k-mer 必须零遗漏且计数精确一致
        for (const auto& kv : truth) {
            uint32_t got = tbl.get_count(kv.first);
            assert(got == kv.second);
        }
        std::cout << "  PASS (4-bit ACGTNacgtn lossless, 2.4Gbp cap, 1x_leaked=" << leaked_1x
                  << "/200, all >=2x exact)\n";
    }
}

void test_13_physical_depth_conversion() {
    std::cout << "[TEST 13] Physical depth conversion in FASTA header & manifest JSON...\n";
    std::mt19937_64 rng(13101);
    std::string ref = make_random_dna(10000, rng, 0.50);
    std::string r1p = TMP_DIR + "/t13_r1.fq";
    std::string r2p = TMP_DIR + "/t13_r2.fq";
    std::string fap = TMP_DIR + "/t13_out.fa";
    std::string manp = TMP_DIR + "/t13_man.json";
    std::string repp = TMP_DIR + "/t13_rep.json";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(ref, true, 60.0, 150, 400.0, 35.0, 0.001, rng, r1, r2, "t13", id);
    }
    int rc = run_engine(r1p, r2p, fap, "31,55,77", "isolate", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    assert(recs.size() == 1);
    double hdr_cov = parse_header_double(recs[0].header, "cov");
    double hdr_depth = parse_header_double(recs[0].header, "depth");
    double expect_factor = 150.0 / std::max(1.0, 150.0 - 77.0 + 1.0);
    double expect_depth = hdr_cov * expect_factor;
    assert(std::fabs(hdr_depth - expect_depth) <= 0.15);

    std::string man = read_text_file(manp);
    double avg_depth = parse_json_double(man, "avg_depth");
    double avg_kmer_depth = parse_json_double(man, "avg_kmer_depth");
    assert(std::fabs(avg_depth - avg_kmer_depth * expect_factor) <= 0.15);
    assert(std::fabs(avg_depth - hdr_depth) <= 0.15);
    std::cout << "  PASS (kmer_cov=" << hdr_cov << ", phys_depth=" << hdr_depth
              << ", factor=" << expect_factor << ")\n";
}

void test_14_high_depth_phage_meta_06pct() {
    std::cout << "[TEST 14] Ultra-high-depth 10 kb phage (1,500x, 0.6% error) metagenome + k=119...\n";
    std::mt19937_64 rng(14101);
    std::string ref = make_random_dna(10000, rng, 0.50);
    std::string r1p = TMP_DIR + "/t14_r1.fq";
    std::string r2p = TMP_DIR + "/t14_r2.fq";
    std::string fap = TMP_DIR + "/t14_out.fa";
    std::string manp = TMP_DIR + "/t14_man.json";
    std::string repp = TMP_DIR + "/t14_rep.json";
    {
        std::ofstream r1(r1p), r2(r2p);
        size_t id = 0;
        simulate_pe_reads(ref, true, 1500.0, 150, 400.0, 40.0, 0.006, rng, r1, r2, "t14", id);
    }
    int rc = run_engine(r1p, r2p, fap, "31,55,77,99,119", "metagenome", manp, repp);
    assert(rc == 0);
    auto recs = read_fasta(fap);
    std::string man = read_text_file(manp);
    double avg_depth = parse_json_double(man, "avg_depth");
    std::cout << "  contigs=" << recs.size()
              << " len=" << (recs.empty() ? 0 : recs[0].length)
              << " circular=" << (recs.empty() ? false : recs[0].circular)
              << " avg_depth=" << avg_depth << "\n";
    assert(recs.size() == 1);
    assert(recs[0].length == 10000);
    assert(recs[0].circular);
    assert(exact_circular_match(ref, recs[0].seq));
    // k=119 且 0.6% 随机错误率下无错 k-mer 理论物理深度约 1500*(1-0.006)^119 ~= 733x
    assert(avg_depth >= 600.0);

    // 确认 manifest 真正执行了 k=119 阶梯
    assert(man.find("\"k\": 119") != std::string::npos);

    // 再次校验 TEST 4（98.8% 双亚株 40x vs 15x）仍严格保留两株
    test_4_dual_substrains_98_8();
    std::cout << "  PASS (meta 1,500x 0.6%err -> 1 exact 10000bp circle, k=119 active, TEST 4 preserved)\n";
}

void test_15_multiround_pe_110bp_and_ik31_guard() {
    std::cout << "[TEST 15] Multi-round PE repeat resolution (tandem repeat, 110 bp repeat, IK=31 votes>=2)...\n";

    // Part A: 串联双重复结构（需要多轮 Phase A + Phase B 迭代解旋，严禁倒位/发夹嵌合）
    {
        std::mt19937_64 rng(15101);
        std::string a = make_random_dna(2500, rng, 0.50);
        std::string r1 = make_random_dna(160, rng, 0.50);
        std::string b = make_random_dna(250, rng, 0.50);
        std::string r2 = make_random_dna(160, rng, 0.50);
        std::string c = make_random_dna(2500, rng, 0.50);
        std::string d = make_random_dna(250, rng, 0.50);
        std::string ref = a + r1 + b + r2 + c + r1 + d + r2;
        std::string r1p = TMP_DIR + "/t15a_r1.fq";
        std::string r2p = TMP_DIR + "/t15a_r2.fq";
        std::string fap = TMP_DIR + "/t15a_out.fa";
        std::string manp = TMP_DIR + "/t15a_man.json";
        std::string repp = TMP_DIR + "/t15a_rep.json";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(ref, true, 55.0, 150, 480.0, 35.0, 0.001, rng, f1, f2, "t15a", id);
        }
        int rc = run_engine(r1p, r2p, fap, "31,55,77,99", "isolate", manp, repp);
        assert(rc == 0);
        auto recs = read_fasta(fap);
        assert(!recs.empty());
        for (const auto& rec : recs) {
            assert(is_exact_subseq_of(rec.seq, ref, true));
        }
        assert(recs.size() == 1);
        assert(recs[0].circular);
        assert(exact_circular_match(ref, recs[0].seq));
    }

    // Part B: 110 bp 重复区（> k=99 但 < PE150 读长），k=119 与 Read Threading 均应无损跨越
    {
        std::mt19937_64 rng(15102);
        std::string a = make_random_dna(2500, rng, 0.50);
        std::string r = make_random_dna(110, rng, 0.50);
        std::string b = make_random_dna(2500, rng, 0.50);
        std::string ref = a + r + b + r;
        std::string r1p = TMP_DIR + "/t15b_r1.fq";
        std::string r2p = TMP_DIR + "/t15b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(ref, true, 50.0, 150, 400.0, 35.0, 0.001, rng, f1, f2, "t15b", id);
        }
        // 开放 k=119
        {
            std::string fap = TMP_DIR + "/t15b_k119.fa";
            std::string manp = TMP_DIR + "/t15b_k119_man.json";
            std::string repp = TMP_DIR + "/t15b_k119_rep.json";
            int rc = run_engine(r1p, r2p, fap, "31,55,77,99,119", "isolate", manp, repp);
            assert(rc == 0);
            auto recs = read_fasta(fap);
            assert(recs.size() == 1);
            assert(recs[0].circular);
            assert(exact_circular_match(ref, recs[0].seq));
        }
        // 仅到 k=99 时验证 Read Threading + PE 能无损跨越 110 bp 重复
        {
            std::string fap = TMP_DIR + "/t15b_k99.fa";
            std::string manp = TMP_DIR + "/t15b_k99_man.json";
            std::string repp = TMP_DIR + "/t15b_k99_rep.json";
            int rc = run_engine(r1p, r2p, fap, "31,55,77,99", "isolate", manp, repp);
            assert(rc == 0);
            auto recs = read_fasta(fap);
            assert(recs.size() == 1);
            assert(recs[0].circular);
            assert(exact_circular_match(ref, recs[0].seq));
        }
    }

    // Part C: IK=31 + votes >= 2 防单 31-mer 错误碰撞误连成嵌合体
    {
        constexpr int k = 31;
        constexpr int ol = k - 1;
        std::mt19937_64 rng(15103);
        std::string in0 = make_random_dna(400, rng, 0.50);
        std::string in1 = make_random_dna(400, rng, 0.50);
        std::string rep_seq = make_random_dna(180, rng, 0.50);
        std::string out0 = rep_seq.substr(rep_seq.size() - ol) + make_random_dna(400, rng, 0.50);
        std::string out1 = rep_seq.substr(rep_seq.size() - ol) + make_random_dna(400, rng, 0.50);
        // 保证 in0/in1 的后缀与 rep_seq 前缀重叠 ol bp
        in0.replace(in0.size() - ol, ol, rep_seq.substr(0, ol));
        in1.replace(in1.size() - ol, ol, rep_seq.substr(0, ol));

        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, in0, 40.0, false, true});
        g.nodes.push_back({1, in1, 40.0, false, true});
        g.nodes.push_back({2, rep_seq, 80.0, false, true});
        g.nodes.push_back({3, out0, 40.0, false, true});
        g.nodes.push_back({4, out1, 40.0, false, true});
        g.out_adj.assign(10, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({2, 0}, {4, 0});

        // 制造 6 对假读段：R1 仅在末尾附近与 in0 共享恰好 1 个 31-mer，R2 仅与 out1 RC 共享恰好 1 个 31-mer
        std::string fq1 = TMP_DIR + "/t15c_r1.fq";
        std::string fq2 = TMP_DIR + "/t15c_r2.fq";
        {
            std::ofstream f1(fq1), f2(fq2);
            std::string hit_in0 = in0.substr(in0.size() - 80, 31);
            std::string hit_out1 = out1.substr(60, 31);
            std::string qual(150, 'I');
            for (int i = 0; i < 6; ++i) {
                std::string s1 = make_random_dna(150, rng, 0.50);
                // 确保替换前后不额外产生相邻匹配
                s1.replace(60, 31, hit_in0);
                std::string s2_fwd = make_random_dna(150, rng, 0.50);
                s2_fwd.replace(60, 31, hit_out1);
                std::string s2 = rev_comp_str(s2_fwd);
                f1 << "@c" << i << "/1\n" << s1 << "\n+\n" << qual << "\n";
                f2 << "@c" << i << "/2\n" << s2 << "\n+\n" << qual << "\n";
            }
        }
        RepeatReport rep = g.resolve_repeats_with_pe(fq1, fq2, 0, 4, nullptr, "isolate");
        assert(rep.n_mapped_pairs == 0);
        assert(rep.n_spanning_pairs == 0);
        assert(rep.n_resolved_repeats == 0);
        assert(g.nodes[2].active);
    }

    std::cout << "  PASS (tandem repeat unrolled, 110 bp repeat spanned at k=99 & k=119, IK=31 votes>=2 blocked collisions)\n";
}

void test_16_low_depth_mercy_and_prior_cov() {
    std::cout << "[TEST 16] Low-depth Mercy k-mer rescue (k>=55, 3-kmer anchors) & non-polluting prior floor...\n";
    constexpr int k = 55;
    std::mt19937_64 rng(16101);
    KmerCodec<uint128_kmer> codec(k);

    // Part A: 验证 inject_prior_unitigs 绝不篡改已 >= min_cov 的真实计数，仅安全抬升 < min_cov 缺口，
    //         且高主峰下拦截短相对错误岛 (< 400 bp && cov < 3% * cur_main_peak)
    {
        std::string prior_seq = make_random_dna(300, rng, 0.50);
        Unitig pu;
        pu.id = 0;
        pu.seq = prior_seq;
        pu.cov = 40.0;
        pu.is_circular = false;
        pu.active = true;

        CanonicalKmerTable<uint128_kmer> tbl(k, 2, 1024, 0, false);
        // 预置一个已 >= min_cov(5) 的真实 k-mer（计数 18）与一个亚阈值缺口 k-mer（计数 2）
        uint128_kmer km_solid, km_gap;
        assert(codec.encode(prior_seq, 50, km_solid));
        assert(codec.encode(prior_seq, 80, km_gap));
        uint128_kmer ck_solid = codec.canonical(km_solid);
        uint128_kmer ck_gap = codec.canonical(km_gap);
        std::vector<std::string> seed_reads;
        for (int i = 0; i < 18; ++i) seed_reads.push_back(prior_seq.substr(50, k));
        for (int i = 0; i < 2; ++i) seed_reads.push_back(prior_seq.substr(80, k));
        tbl.ingest_batch(seed_reads);
        assert(tbl.get_count(ck_solid) == 18u);
        assert(tbl.get_count(ck_gap) == 2u);

        size_t raised = tbl.inject_prior_unitigs({pu}, 31, 5u, 2.0, 150.0, 0);
        assert(raised > 0);
        // 已 >= min_cov 的真实计数必须原样保留为 18，绝不被覆盖污染
        assert(tbl.get_count(ck_solid) == 18u);
        // < min_cov 缺口按折算上限 clamp(eff_cov, min_cov=5, max(5, 10)=10) 抬升至 10
        assert(tbl.get_count(ck_gap) == 10u);

        // 高主峰 cur_main_peak=2000 下短错误岛 (300 bp < 400, cov=40 < 60) 必须被拦截
        CanonicalKmerTable<uint128_kmer> tbl_hi(k, 2, 1024, 0, false);
        assert(tbl_hi.inject_prior_unitigs({pu}, 31, 5u, 2.0, 150.0, 2000) == 0u);
    }

    // Part B: k=55、main_peak ~ 12x, min_cov = 5 时断点仅 2x 覆盖且两侧 >= 3 连续 solid 锚定 -> 无损缝合
    {
        std::string genome = make_random_dna(400, rng, 0.50);
        std::vector<std::string> reads;
        // 左侧 [0..215)（最后 solid 55-mer 起点 160），右侧 [185..400)（首个 solid 55-mer 起点 185）
        // 断点 55-mer 起点位于 [161..184]，gap_len = 24 <= k (55)
        for (int rep = 0; rep < 12; ++rep) {
            reads.push_back(genome.substr(0, 215));
            reads.push_back(genome.substr(185, 215));
        }
        // 仅有 2 条完整跨越断点区域的 read（断点处 k-mer count == 2 < min_cov == 5）
        reads.push_back(genome.substr(100, 200));
        reads.push_back(genome.substr(100, 200));

        // 添加 1 条独立 1x 噪声 read（绝不被放行）
        std::string noise = make_random_dna(150, rng, 0.50);
        reads.push_back(noise);

        std::string fq1 = TMP_DIR + "/t16_r1.fq";
        {
            std::ofstream f1(fq1);
            for (size_t i = 0; i < reads.size(); ++i) {
                f1 << "@r" << i << "\n" << reads[i] << "\n+\n" << std::string(reads[i].size(), 'I') << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, "");
        assert(pool.loaded);

        CanonicalKmerTable<uint128_kmer> tbl(k, 4, 2048);
        tbl.ingest_pool(pool);

        auto before_u = tbl.extract_compacted_unitigs(5u);
        assert(before_u.size() >= 2);
        tbl.clear_visited_bits();

        SnrEstimate low_snr;
        low_snr.has_clear_valley = true;
        low_snr.main_peak = 12;
        low_snr.min_cov = 5;

        size_t rescued = tbl.rescue_mercy_kmers(fq1, "", 0, 5u, low_snr, &pool);
        assert(rescued > 0);

        uint128_kmer nkm;
        assert(codec.encode(noise, 10, nkm));
        assert(tbl.get_count(codec.canonical(nkm)) == 0);

        auto after_u = tbl.extract_compacted_unitigs(5u);
        assert(after_u.size() == 1);
        assert(after_u[0].seq == genome || after_u[0].seq == rev_comp_str(genome));
    }

    // Part C: 验证两道硬闸门：k < 55（如 k=31）绝不启用；main_peak > 40（如 200）绝不启用
    {
        std::string genome = make_random_dna(300, rng, 0.50);
        std::vector<std::string> reads;
        for (int rep = 0; rep < 10; ++rep) {
            reads.push_back(genome.substr(0, 145));
            reads.push_back(genome.substr(155, 145));
        }
        reads.push_back(genome.substr(80, 150));
        reads.push_back(genome.substr(80, 150));

        std::string fq1 = TMP_DIR + "/t16c_r1.fq";
        {
            std::ofstream f1(fq1);
            for (size_t i = 0; i < reads.size(); ++i) {
                f1 << "@h" << i << "\n" << reads[i] << "\n+\n" << std::string(reads[i].size(), 'I') << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, "");

        // 闸门 1: k=31 即使 main_peak=12 也必须返回 0
        CanonicalKmerTable<uint64_t> tbl_k31(31, 4, 2048);
        tbl_k31.ingest_pool(pool);
        SnrEstimate low_snr;
        low_snr.has_clear_valley = true;
        low_snr.main_peak = 12;
        low_snr.min_cov = 5;
        assert(tbl_k31.rescue_mercy_kmers(fq1, "", 0, 5u, low_snr, &pool) == 0);

        // 闸门 2: k=55 但 main_peak=200 必须返回 0
        CanonicalKmerTable<uint128_kmer> tbl_k55(55, 4, 2048);
        tbl_k55.ingest_pool(pool);
        SnrEstimate high_snr;
        high_snr.has_clear_valley = true;
        high_snr.main_peak = 200;
        high_snr.min_cov = 8;
        assert(tbl_k55.rescue_mercy_kmers(fq1, "", 0, 8u, high_snr, &pool) == 0);
    }

    std::cout << "  PASS (no overwrite of >=min_cov, gap floor capped, k<55 & main_peak>40 blocked, k=55 gap stitched)\n";
}

void test_17_plasmid_spike_guard_and_high_k_skip() {
    std::cout << "[TEST 17] Small plasmid spike anti-hijack & depth-aware high-k skip gate...\n";

    // Part A: 构造宽分布细菌主峰（占非错误质量 ~99%）与高拷贝小质粒尖峰（c=700 单对数桶，质量仅 ~1% < 2%，
    //         但单桶高度 6,000 > 细菌主峰单桶高度 4,500，足以劫持旧算法）
    {
        CoverageHistogram mixed;
        mixed.add(1, 10000);
        mixed.add(2, 3000);
        mixed.add(3, 1000);
        mixed.add(4, 300);
        for (uint32_t c = 10; c <= 200; ++c) {
            double peak = 4500.0 * std::exp(-0.5 * std::pow((static_cast<double>(c) - 25.0) / 10.0, 2.0));
            double broad = 4200.0 * std::exp(-0.5 * std::pow((static_cast<double>(c) - 90.0) / 55.0, 2.0));
            mixed.add(c, static_cast<uint64_t>(std::round(std::max(peak, broad))));
        }
        mixed.add(700, 6000);
        auto snr_iso = estimate_spectral_snr_valley(mixed, "isolate");
        auto snr_meta = estimate_spectral_snr_valley(mixed, "metagenome");
        std::cout << "  mixed iso_main_peak=" << snr_iso.main_peak
                  << " meta_main_peak=" << snr_meta.main_peak << "\n";
        assert(snr_iso.main_peak >= 15 && snr_iso.main_peak <= 120);
        assert(snr_iso.main_peak < 300);
        assert(snr_meta.main_peak >= 15 && snr_meta.main_peak <= 120);
        assert(snr_meta.main_peak < 300);
    }

    // Part B: 深度感知高 k 早停函数 should_skip_high_k_tier 边界验证
    {
        assert(should_skip_high_k_tier(99, 119, 10, 150.0) == true);   // pred=6.15 < 8.0
        assert(should_skip_high_k_tier(99, 119, 60, 150.0) == false);  // pred=36.9 >= 8.0
        assert(should_skip_high_k_tier(77, 99, 10, 150.0) == false);   // next_k <= 99 绝不跳过
        assert(should_skip_high_k_tier(99, 119, 13, 150.0) == false);  // pred=8.0 >= 8.0
    }

    std::cout << "  PASS (small plasmid spike ignored, high-k skip gate exact)\n";
}

void test_18_bloom_low_depth_snr_and_meta_inversion() {
    std::cout << "[TEST 18] Bloom low-depth SNR anti-hijack, bucket-width density norm & meta inversion...\n";

    // Part A: 复现 s5 k=119：Bloom 导致 bins[1]==0，真实单拷贝峰位于 c=8，2x/4x 重复峰位于 c=36
    {
        CoverageHistogram h;
        // 模拟 Bloom 滤除 1x 后仅剩少量 2x 错误
        h.add(2, 18000);
        h.add(3, 8000);
        for (uint32_t c = 4; c <= 20; ++c) {
            double d = (static_cast<double>(c) - 8.0) / 3.2;
            h.add(c, static_cast<uint64_t>(std::round(120000.0 * std::exp(-0.5 * d * d))));
        }
        // 远端高拷贝小重复峰 (c=36)
        for (uint32_t c = 28; c <= 44; ++c) {
            double d = (static_cast<double>(c) - 36.0) / 3.0;
            h.add(c, static_cast<uint64_t>(std::round(15000.0 * std::exp(-0.5 * d * d))));
        }
        auto snr = estimate_spectral_snr_valley(h, "isolate", 8.5);
        std::cout << "  s5-like main_peak=" << snr.main_peak << " min_cov=" << snr.min_cov << "\n";
        assert(snr.main_peak >= 6 && snr.main_peak <= 12);
        assert(snr.min_cov >= 2 && snr.min_cov <= 4);
    }

    // Part B: 桶宽密度归一化（c=600 落在 bin>=512 桶宽 32，原始计数虚高但不应劫持 c=120 宽主峰）
    {
        CoverageHistogram h;
        h.add(1, 50000);
        h.add(2, 10000);
        h.add(3, 2000);
        for (uint32_t c = 70; c <= 170; ++c) {
            double d = (static_cast<double>(c) - 120.0) / 22.0;
            h.add(c, static_cast<uint64_t>(std::round(8000.0 * std::exp(-0.5 * d * d))));
        }
        // 宽 32 的 bin 中总计数 40000 -> 原始高度 40000 >> 8000，但密度 40000/32 = 1250 << 8000
        h.add(600, 40000);
        auto snr = estimate_spectral_snr_valley(h, "isolate");
        std::cout << "  density-norm main_peak=" << snr.main_peak << "\n";
        assert(snr.main_peak >= 95 && snr.main_peak <= 145);
    }

    // Part C: metagenome 高深清晰单主峰（valley=7, vv < 0.02*mv）不应因 valley>4 反退回 min_cov=2
    {
        CoverageHistogram h_meta_hi;
        h_meta_hi.add(1, 80000);
        h_meta_hi.add(2, 20000);
        h_meta_hi.add(3, 5000);
        h_meta_hi.add(4, 1500);
        h_meta_hi.add(5, 400);
        h_meta_hi.add(6, 120);
        h_meta_hi.add(7, 30);
        for (uint32_t c = 150; c <= 250; ++c) {
            double d = (static_cast<double>(c) - 200.0) / 20.0;
            h_meta_hi.add(c, static_cast<uint64_t>(std::round(15000.0 * std::exp(-0.5 * d * d))));
        }
        auto snr_hi = estimate_spectral_snr_valley(h_meta_hi, "metagenome");
        std::cout << "  meta-200x valley=" << snr_hi.valley << " min_cov=" << snr_hi.min_cov << "\n";
        assert(snr_hi.min_cov == 4u);

        // 双峰多物种连续谱（谷底相对较高 vv >= 0.08*mv）应保留 min_cov=2
        CoverageHistogram h_meta_multi;
        h_meta_multi.add(1, 50000);
        h_meta_multi.add(2, 10000);
        for (uint32_t c = 3; c <= 39; ++c) h_meta_multi.add(c, 2500);
        for (uint32_t c = 40; c <= 90; ++c) {
            double d = (static_cast<double>(c) - 65.0) / 12.0;
            h_meta_multi.add(c, static_cast<uint64_t>(std::round(15000.0 * std::exp(-0.5 * d * d))));
        }
        auto snr_m = estimate_spectral_snr_valley(h_meta_multi, "metagenome");
        assert(snr_m.min_cov == 2u);
    }

    // Part D: Bloom approx_1x_filtered 计入 build_histogram().bins[1]
    {
        std::mt19937_64 rng(18104);
        std::vector<std::string> reads;
        for (int i = 0; i < 60; ++i) reads.push_back(make_random_dna(25, rng, 0.50));
        CanonicalKmerTable<uint64_t> tbl(25, 2, 1024);
        tbl.ingest_batch(reads);
        auto h = tbl.build_histogram();
        assert(h.bins[1] >= 55);
    }

    // Part E: 15,000x 宽对数桶噬菌体主峰抗低位 55x 背景小噪声峰劫持
    {
        CoverageHistogram h_phage;
        h_phage.add(1, 200000);
        // 平滑衰减的测序错误云尾部（2..150x），模拟超高深度噬菌体真实谱形
        for (uint32_t c = 2; c <= 150; ++c) {
            uint64_t err_c = static_cast<uint64_t>(std::max(1.0, 20000.0 / std::pow(static_cast<double>(c), 1.6)));
            h_phage.add(c, err_c);
        }
        // 在 c=55 叠加一个小背景宿主噪声尖峰（~100 k-mer）
        h_phage.add(55, 80);
        // 在 [13000..17000] 分布 95,000 个主噬菌体 k-mer（跨越多个宽对数桶）
        for (uint32_t i = 0; i < 95u; ++i) {
            uint32_t c = 13000u + (i * 4000u) / 94u;
            h_phage.add(c, 1000u);
        }
        auto snr_iso = estimate_spectral_snr_valley(h_phage, "isolate");
        auto snr_meta = estimate_spectral_snr_valley(h_phage, "metagenome");
        std::cout << "  phage-15k iso_pk=" << snr_iso.main_peak << " iso_mc=" << snr_iso.min_cov
                  << " meta_pk=" << snr_meta.main_peak << " meta_mc=" << snr_meta.min_cov << "\n";
        assert(snr_iso.main_peak >= 10000);
        assert(snr_iso.has_clear_valley);
        assert(snr_iso.min_cov >= 50u);
        assert(snr_meta.main_peak >= 10000);
        assert(snr_meta.min_cov == 4u);
    }

    std::cout << "  PASS (s5-like SNR locked, density norm exact, meta 200x min_cov=4, bins[1] populated, phage-15k locked)\n";
}

void test_19_prior_edge_projection_and_1x_deadend_mercy() {
    std::cout << "[TEST 19] Prior graph seam projection & deadend-guided 1x mercy k-mer rescue...\n";
    // Part A: k=99 -> k=119 接缝 1x 覆盖验证投影 + metagenome 高主峰不误杀短低丰度 unitig
    {
        constexpr int prev_k = 99;
        constexpr int cur_k = 119;
        constexpr int prev_ol = prev_k - 1;
        std::mt19937_64 rng(19101);
        std::string full = make_random_dna(420, rng, 0.50);
        std::string s1 = full.substr(0, 250);
        std::string s2 = full.substr(250 - prev_ol); // 重叠 98 bp，总拼 full (420 bp)

        BidirectedUnitigGraph prev_g(prev_k);
        prev_g.nodes.push_back({0, s1, 15.0, false, true});
        prev_g.nodes.push_back({1, s2, 15.0, false, true});
        prev_g.out_adj.assign(4, {});
        prev_g.add_edge({0, 0}, {1, 0});

        // 构造 1 条跨越接缝的真实读段（只进 Bloom 1x，不达 count>=2）
        std::string bridge_read = full.substr(120, 150);
        std::string fq1 = TMP_DIR + "/t19a_r1.fq";
        {
            std::ofstream f1(fq1);
            // 两侧各放 6 次让主序列稳定，接缝区仅放 1 次 bridge_read
            for (int i = 0; i < 6; ++i) {
                f1 << "@l" << i << "\n" << full.substr(0, 150) << "\n+\n" << std::string(150, 'I') << "\n";
                f1 << "@r" << i << "\n" << full.substr(270, 150) << "\n+\n" << std::string(150, 'I') << "\n";
            }
            f1 << "@b0\n" << bridge_read << "\n+\n" << std::string(150, 'I') << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, "");
        assert(pool.loaded);

        CanonicalKmerTable<uint256_kmer> tbl(cur_k, 2, 1024, 16ULL * 1024 * 1024);
        tbl.ingest_pool(pool);
        size_t raised = inject_prior_graph(tbl, prev_g, prev_k, 4u, 2.0, 150.0, 300, "metagenome");
        assert(raised > 0);
        auto unitigs = tbl.extract_compacted_unitigs(4u);
        assert(unitigs.size() == 1);
        assert(unitigs[0].seq == full || unitigs[0].seq == rev_comp_str(full));
    }

    // Part B: 80x 模拟基因组中 18 bp GC dropout 处仅 1 条 read 覆盖（1x，被 Bloom 丢弃）
    {
        constexpr int k = 55;
        std::mt19937_64 rng(19102);
        std::string genome = make_random_dna(380, rng, 0.50);
        // 左侧 [0..205) 最后 solid 55-mer 起点 150; 右侧 [170..380) 首个 solid 55-mer 起点 170
        // 中间缺口 55-mer 起点 [151..169] 共 19 个 k-mer，仅 1 条跨越 read 覆盖
        std::string fq1 = TMP_DIR + "/t19b_r1.fq";
        std::string noise = make_random_dna(150, rng, 0.50);
        {
            std::ofstream f1(fq1);
            for (int rep = 0; rep < 40; ++rep) {
                f1 << "@l" << rep << "\n" << genome.substr(0, 205) << "\n+\n" << std::string(205, 'I') << "\n";
                f1 << "@r" << rep << "\n" << genome.substr(170, 210) << "\n+\n" << std::string(210, 'I') << "\n";
            }
            // 仅 1 条真实 1x 桥接读段
            f1 << "@m0\n" << genome.substr(90, 180) << "\n+\n" << std::string(180, 'I') << "\n";
            // 1 条随机 1x 错误读段
            f1 << "@n0\n" << noise << "\n+\n" << std::string(150, 'I') << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, "");
        assert(pool.loaded);
        CanonicalKmerTable<uint128_kmer> tbl(k, 4, 2048, 16ULL * 1024 * 1024);
        tbl.ingest_pool(pool);
        auto before_u = tbl.extract_compacted_unitigs(5u);
        assert(before_u.size() >= 2);
        tbl.clear_visited_bits();

        size_t rescued = tbl.rescue_deadend_1x_mercy_kmers(fq1, "", 0, 5u, "isolate", &pool);
        assert(rescued > 0);
        KmerCodec<uint128_kmer> codec(k);
        uint128_kmer nkm;
        assert(codec.encode(noise, 10, nkm));
        assert(tbl.get_count(codec.canonical(nkm)) == 0u);

        auto after_u = tbl.extract_compacted_unitigs(5u);
        assert(after_u.size() == 1);
        assert(after_u[0].seq == genome || after_u[0].seq == rev_comp_str(genome));
    }

    std::cout << "  PASS (seam edge projected via bloom_test_only, 80x 1x-dropout stitched, noise=0)\n";
}

void test_20_meta_weak_bridge_and_safe_dedup() {
    std::cout << "[TEST 20] Metagenome forked weak bridge cleanup (<100x) & safe containment dedup...\n";
    constexpr int k = 31;
    constexpr int ol = k - 1;
    std::mt19937_64 rng(20101);

    // Part A: ref_cov = 45.0 的分叉弱嵌合桥（c=2.0）必须被删，非分叉唯一桥（c=2.0）必须保留
    {
        std::string l1 = make_random_dna(150, rng, 0.50);
        std::string l2 = make_random_dna(150, rng, 0.50);
        std::string r1 = make_random_dna(150, rng, 0.50);
        std::string r2 = make_random_dna(150, rng, 0.50);
        std::string weak_fork = l1.substr(l1.size() - ol) + make_random_dna(20, rng, 0.50) + r1.substr(0, ol);
        std::string s_u1 = make_random_dna(150, rng, 0.50);
        std::string s_u2 = make_random_dna(150, rng, 0.50);
        std::string weak_sole = s_u1.substr(s_u1.size() - ol) + make_random_dna(20, rng, 0.50) + s_u2.substr(0, ol);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, l1, 45.0, false, true});
        g.nodes.push_back({1, l2, 45.0, false, true});
        g.nodes.push_back({2, r1, 45.0, false, true});
        g.nodes.push_back({3, r2, 45.0, false, true});
        g.nodes.push_back({4, weak_fork, 2.0, false, true});
        g.nodes.push_back({5, s_u1, 45.0, false, true});
        g.nodes.push_back({6, s_u2, 45.0, false, true});
        g.nodes.push_back({7, weak_sole, 2.0, false, true});
        g.out_adj.assign(16, {});
        // 左侧 l1 -> l2 (主), l1 -> weak_fork (弱); 右侧 r2 -> r1 (主), weak_fork -> r1 (弱)
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({3, 0}, {2, 0});
        g.add_edge({0, 0}, {4, 0});
        g.add_edge({4, 0}, {2, 0});
        // 唯一桥: s_u1 -> weak_sole -> s_u2
        g.add_edge({5, 0}, {7, 0});
        g.add_edge({7, 0}, {6, 0});

        size_t rem = g.remove_weak_bridges("metagenome");
        assert(rem == 1);
        assert(!g.nodes[4].active);
        assert(g.nodes[7].active);
    }

    // Part B: 237 bp 单 SNP 双亚株分支在主图 0.9995 去重下必须双双保留
    {
        std::string a = make_random_dna(237, rng, 0.50);
        std::string b = a;
        b[118] = mutate_base(b[118], rng);
        std::vector<Unitig> us = {
            {0, a, 40.0, false, true},
            {1, b, 15.0, false, true}
        };
        auto kept_strict = dedup_strict_containment(us, 0.9995);
        assert(kept_strict.size() == 2);
        // 回归确认旧阈值 0.995 确实会误删 237 bp 单 SNP
        auto kept_old = dedup_strict_containment(us, 0.995);
        assert(kept_old.size() == 1);
    }

    std::cout << "  PASS (forked weak bridge removed at 45x, sole bridge preserved, 237bp 1-SNP preserved)\n";
}

} // namespace ngcs_test
