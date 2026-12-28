// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

// TEST 94: Wave 16 global dead-end local k=21 read-graph bridging
void test_wave16_local_read_graph_bridge() {
    std::cout << "[TEST 94] Wave 16 local k=21 read-graph dead-end bridging...\n";
    auto mutate_diff = [](char c) -> char {
        switch (c) {
            case 'A': return 'G';
            case 'C': return 'T';
            case 'G': return 'C';
            default:  return 'A';
        }
    };
    auto write_pair = [](std::ofstream& f1, std::ofstream& f2, size_t id,
                         const std::string& s1, const std::string& s2) {
        f1 << "@r" << id << "/1\n" << s1 << "\n+\n" << std::string(s1.size(), '?') << "\n";
        f2 << "@r" << id << "/2\n" << s2 << "\n+\n" << std::string(s2.size(), '?') << "\n";
    };

    // (a) Positive 1 (isolate): 50 bp positive gap, 0 PE pairs, bridged by relay reads (each 80 bp < 200 bp span)
    {
        std::mt19937_64 rng(94001);
        std::string genome = make_random_dna(1500, rng);
        // u0 = [0, 600), gap = [600, 650) (50 bp), u1 = [650, 1300)
        std::string u0_seq = genome.substr(0, 600);
        std::string u1_seq = genome.substr(650, 650);
        std::string r1p = TMP_DIR + "/t94a_r1.fq";
        std::string r2p = TMP_DIR + "/t94a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // Relay reads across [550..710] with no single read spanning both u0 and u1
            for (int rep = 0; rep < 3; ++rep) {
                write_pair(f1, f2, id++, genome.substr(540, 80), rev_comp_str(genome.substr(50, 80)));
                write_pair(f1, f2, id++, genome.substr(580, 80), rev_comp_str(genome.substr(70, 80)));
                write_pair(f1, f2, id++, genome.substr(620, 80), rev_comp_str(genome.substr(90, 80)));
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        Unitig u0{0, u0_seq, 12.0, false, true};
        Unitig u1{1, u1_seq, 12.0, false, true};
        BidirectedUnitigGraph g(55);
        g.build_from_unitigs({u0, u1});
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, nullptr);

        size_t nb = DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
            g, rps, &pool, nullptr, 2, "isolate"
        );
        g.contract_linear_paths();
        auto act = g.collect_active_unitigs();
        std::cout << "  (a) relay gap=50bp bridged=" << nb << " active=" << act.size() << "\n";
        assert(nb == 1u);
        assert(act.size() == 1u);
        std::string exp_seq = genome.substr(0, 1300);
        assert(act[0].seq == exp_seq || rev_comp_str(act[0].seq) == exp_seq);
    }

    // (b) Positive 2 (isolate): 12 bp erroneous tail on u0 + relay reads, auto-trimmed and merged accurately
    {
        std::mt19937_64 rng(94002);
        std::string genome = make_random_dna(1500, rng);
        std::string bad_tail = genome.substr(600, 12);
        for (char& ch : bad_tail) ch = mutate_diff(ch);
        std::string u0_seq = genome.substr(0, 600) + bad_tail;
        std::string u1_seq = genome.substr(635, 650);
        std::string r1p = TMP_DIR + "/t94b_r1.fq";
        std::string r2p = TMP_DIR + "/t94b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            for (int rep = 0; rep < 4; ++rep) {
                write_pair(f1, f2, id++, genome.substr(530, 90), rev_comp_str(genome.substr(40, 80)));
                write_pair(f1, f2, id++, genome.substr(575, 90), rev_comp_str(genome.substr(60, 80)));
                write_pair(f1, f2, id++, genome.substr(605, 90), rev_comp_str(genome.substr(80, 80)));
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        Unitig u0{0, u0_seq, 12.0, false, true};
        Unitig u1{1, u1_seq, 12.0, false, true};
        BidirectedUnitigGraph g(55);
        g.build_from_unitigs({u0, u1});
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, nullptr);

        size_t nb = DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
            g, rps, &pool, nullptr, 2, "isolate"
        );
        g.contract_linear_paths();
        auto act = g.collect_active_unitigs();
        std::cout << "  (b) bad-tail trimmed bridged=" << nb << " active=" << act.size() << "\n";
        assert(nb == 1u);
        assert(act.size() == 1u);
        std::string exp_seq = genome.substr(0, 1285);
        assert(act[0].seq == exp_seq || rev_comp_str(act[0].seq) == exp_seq);
    }

    // (c) Negative 1: two dead ends linked only through a 3-copy repeat (k21_freq >= 3) must be rejected
    {
        std::mt19937_64 rng(94003);
        std::string rep_seq = make_random_dna(80, rng);
        std::string u0_seq = make_random_dna(500, rng) + rep_seq;
        std::string u1_seq = rep_seq + make_random_dna(500, rng);
        std::string u2_seq = make_random_dna(400, rng) + rep_seq + make_random_dna(400, rng);
        std::string r1p = TMP_DIR + "/t94c_r1.fq";
        std::string r2p = TMP_DIR + "/t94c_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            std::string bridge = u0_seq.substr(u0_seq.size() - 110) + u1_seq.substr(80, 30);
            for (int rep = 0; rep < 3; ++rep) {
                write_pair(f1, f2, id++, bridge, rev_comp_str(u2_seq.substr(0, 80)));
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        Unitig u0{0, u0_seq, 12.0, false, true};
        Unitig u1{1, u1_seq, 12.0, false, true};
        Unitig u2{2, u2_seq, 12.0, false, true};
        BidirectedUnitigGraph g(55);
        g.build_from_unitigs({u0, u1, u2});
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, nullptr);

        size_t nb = DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
            g, rps, &pool, nullptr, 2, "isolate"
        );
        std::cout << "  (c) repeat-only bridged=" << nb << " (expect 0)\n";
        assert(nb == 0u);
    }

    // (d) Negative 2 (metagenome): reject 1x path and reject coverage mismatch (30x vs 8x),
    //     while accepting >= 2x equal-abundance unique path
    {
        std::mt19937_64 rng(94004);
        std::string genome = make_random_dna(1500, rng);
        std::string u0_seq = genome.substr(0, 600);
        std::string u1_seq = genome.substr(640, 650);
        std::string r1p = TMP_DIR + "/t94d_r1.fq";
        std::string r2p = TMP_DIR + "/t94d_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // Only 1x relay coverage across gap
            write_pair(f1, f2, id++, genome.substr(550, 80), rev_comp_str(genome.substr(40, 80)));
            write_pair(f1, f2, id++, genome.substr(595, 80), rev_comp_str(genome.substr(60, 80)));
        }
        ReadPairPool pool1 = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g1(55);
        g1.build_from_unitigs({Unitig{0, u0_seq, 12.0, false, true}, Unitig{1, u1_seq, 12.0, false, true}});
        ReadPathStore rps1;
        rps1.build(g1, r1p, r2p, 0, 2, &pool1, nullptr);
        assert(DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
                   g1, rps1, &pool1, nullptr, 2, "metagenome") == 0u);

        std::string r1p2 = TMP_DIR + "/t94d2_r1.fq";
        std::string r2p2 = TMP_DIR + "/t94d2_r2.fq";
        {
            std::ofstream f1(r1p2), f2(r2p2);
            size_t id = 0;
            for (int rep = 0; rep < 3; ++rep) {
                write_pair(f1, f2, id++, genome.substr(550, 80), rev_comp_str(genome.substr(40, 80)));
                write_pair(f1, f2, id++, genome.substr(595, 80), rev_comp_str(genome.substr(60, 80)));
            }
        }
        ReadPairPool pool2 = ReadPairPool::try_load(r1p2, r2p2);
        // Coverage mismatch 30x vs 8x -> rejected in metagenome
        BidirectedUnitigGraph g_mis(55);
        g_mis.build_from_unitigs({Unitig{0, u0_seq, 30.0, false, true}, Unitig{1, u1_seq, 8.0, false, true}});
        ReadPathStore rps_mis;
        rps_mis.build(g_mis, r1p2, r2p2, 0, 2, &pool2, nullptr);
        assert(DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
                   g_mis, rps_mis, &pool2, nullptr, 2, "metagenome") == 0u);

        // Equal abundance 12x vs 12x with >= 2x relay path -> accepted in metagenome
        BidirectedUnitigGraph g_ok(55);
        g_ok.build_from_unitigs({Unitig{0, u0_seq, 12.0, false, true}, Unitig{1, u1_seq, 12.0, false, true}});
        ReadPathStore rps_ok;
        rps_ok.build(g_ok, r1p2, r2p2, 0, 2, &pool2, nullptr);
        size_t nb_ok = DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(
            g_ok, rps_ok, &pool2, nullptr, 2, "metagenome"
        );
        std::cout << "  (d) meta equal-cov bridged=" << nb_ok << "\n";
        assert(nb_ok == 1u);
    }
    std::cout << "  PASS\n";
}

// TEST 95: Wave 16 spanning-read + PE dual confirmation for isolate positive/short gaps
void test_wave16_spanning_pe_dual_confirm() {
    std::cout << "[TEST 95] Wave 16 spanning-read + PE dual confirmation...\n";
    std::mt19937_64 rng(95001);
    std::string genome = make_random_dna(3000, rng);
    // u0 = [0, 1300) (>=1000 bp for insert sampling), gap = 20 bp [1300, 1320), u1 = [1320, 2700)
    std::string u0_seq = genome.substr(0, 1300);
    std::string u1_seq = genome.substr(1320, 1380);

    auto run_case = [&](bool add_pe, const std::string& mode, const std::string& tag) -> size_t {
        std::string r1p = TMP_DIR + "/t95_" + tag + "_r1.fq";
        std::string r2p = TMP_DIR + "/t95_" + tag + "_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // Background PE pairs inside u0 & u1 to establish insert distribution ~300 bp
            for (int i = 0; i < 25; ++i) {
                size_t p = static_cast<size_t>(50 + i * 25);
                std::string s1 = genome.substr(p, 100);
                std::string s2 = rev_comp_str(genome.substr(p + 200, 100));
                f1 << "@bg" << id << "/1\n" << s1 << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@bg" << id << "/2\n" << s2 << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
            for (int i = 0; i < 25; ++i) {
                size_t p = static_cast<size_t>(1450 + i * 25);
                std::string s1 = genome.substr(p, 100);
                std::string s2 = rev_comp_str(genome.substr(p + 200, 100));
                f1 << "@bg" << id << "/1\n" << s1 << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@bg" << id << "/2\n" << s2 << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
            // Single 0-mm spanning read with >=25 bp flanks across gap=20 bp (raw_gap = +20 in (-12, +80])
            std::string span_r = genome.substr(1260, 100);
            f1 << "@span/1\n" << span_r << "\n+\n" << std::string(100, '?') << "\n";
            f2 << "@span/2\n" << rev_comp_str(genome.substr(50, 100)) << "\n+\n" << std::string(100, '?') << "\n";
            id++;
            if (add_pe) {
                // 1 compatible FR PE pair spanning u0 -> u1 with insert ~300 bp
                std::string p1 = genome.substr(1160, 100);
                std::string p2 = rev_comp_str(genome.substr(1360, 100));
                f1 << "@pe/1\n" << p1 << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@pe/2\n" << p2 << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        BidirectedUnitigGraph g(77);
        g.build_from_unitigs({Unitig{0, u0_seq, 12.0, false, true}, Unitig{1, u1_seq, 12.0, false, true}});
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 2, &pool, nullptr);
        return DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
            g, rps, &pool, nullptr, 2, mode
        );
    };

    size_t no_pe = run_case(false, "isolate", "nope");
    size_t with_pe = run_case(true, "isolate", "pe");
    size_t meta_pe = run_case(true, "metagenome", "meta");
    std::cout << "  iso_no_pe=" << no_pe << " iso_with_pe=" << with_pe << " meta_with_pe=" << meta_pe << "\n";
    assert(no_pe == 0u);
    assert(with_pe == 1u);
    assert(meta_pe == 0u);
    std::cout << "  PASS\n";
}

// TEST 96: Wave 16 EC high-Q original base restore + Polisher terminal, cluster-mm & strand-bias fixes
void test_wave16_high_q_restore_and_polisher() {
    std::cout << "[TEST 96] Wave 16 high-Q restore & Polisher (terminal, cluster-mm, Fisher strand-bias)...\n";
    auto mutate_diff = [](char c) -> char {
        switch (c) {
            case 'A': return 'G';
            case 'C': return 'T';
            case 'G': return 'C';
            default:  return 'A';
        }
    };

    // (a) High-Q orig base recording & safe restoration after shrink_to_2bit_after_ec (with indel_fixes)
    {
        std::mt19937_64 rng(96001);
        std::string ref = make_random_dna(1500, rng);
        std::string r1p = TMP_DIR + "/t96a_r1.fq";
        std::string r2p = TMP_DIR + "/t96a_r2.fq";
        size_t err_slot = 0u;
        size_t err_pos = 50u;
        char orig_ch = 'A';
        size_t indel_slot = 0u;
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // ~16x coverage Q30
            for (size_t pos = 0; pos + 101 <= 1300; pos += 6) {
                f1 << "@r" << id << "/1\n" << ref.substr(pos, 101) << "\n+\n" << std::string(101, '?') << "\n";
                f2 << "@r" << id << "/2\n" << rev_comp_str(ref.substr(pos + 90, 101)) << "\n+\n" << std::string(101, '?') << "\n";
                id++;
            }
            // Two Q30 reads sharing the same single-base error at pos 50 (orig_med_cov >= 2)
            err_slot = id * 2u;
            std::string es = ref.substr(500, 101);
            orig_ch = mutate_diff(es[err_pos]);
            es[err_pos] = orig_ch;
            f1 << "@err0/1\n" << es << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@err0/2\n" << rev_comp_str(ref.substr(600, 101)) << "\n+\n" << std::string(101, '?') << "\n";
            id++;
            f1 << "@err1/1\n" << es << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@err1/2\n" << rev_comp_str(ref.substr(605, 101)) << "\n+\n" << std::string(101, '?') << "\n";
            id++;
            // One dummy read whose length we will mutate via indel_fixes
            indel_slot = id * 2u;
            f1 << "@ind/1\n" << ref.substr(700, 101) << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@ind/2\n" << rev_comp_str(ref.substr(800, 101)) << "\n+\n" << std::string(101, '?') << "\n";
            id++;
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        auto ec_rep = LightweightReadCorrector::correct_pool(pool, 2, 64ULL * 1024 * 1024, "isolate");
        std::string after_ec;
        pool.decode_slot_into(err_slot, after_ec);
        // EC should fix the isolated Q30 error back to reference & record original base
        assert(after_ec[err_pos] == ref[500 + err_pos]);
        assert(!ec_rep.high_q_orig_bases.empty());

        // Inject synthetic indel_fix + an out-of-range/indel-slot record to verify skip safety
        std::string short_ind = ref.substr(700, 99);
        ec_rep.indel_fixes.emplace_back(static_cast<uint64_t>(indel_slot), short_ind);
        ec_rep.high_q_orig_bases.push_back(HighQOrigBase{static_cast<uint32_t>(indel_slot), 10u, char_to_2bit(mutate_diff(short_ind[10]))});
        pool.shrink_to_2bit_after_ec(2, &ec_rep.indel_fixes);
        assert(pool.packed_2bit);

        size_t restored = restore_high_q_orig_bases(pool, ec_rep);
        std::string after_res, after_ind;
        pool.decode_slot_into(err_slot, after_res);
        pool.decode_slot_into(indel_slot, after_ind);
        std::cout << "  (a) hq_recorded=" << ec_rep.high_q_orig_bases.size() << " restored=" << restored << "\n";
        assert(restored >= 1u);
        assert(after_res[err_pos] == orig_ch);
        assert(after_ind == short_ind); // indel-resized slot untouched
    }

    // (b1) Non-circular contig terminal SNP at pos=30 (within read length of contig start)
    {
        std::mt19937_64 rng(96002);
        std::string truth = make_random_dna(1000, rng);
        std::string draft = truth;
        draft[30] = mutate_diff(truth[30]);
        std::string r1p = TMP_DIR + "/t96b1_r1.fq";
        std::string r2p = TMP_DIR + "/t96b1_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // All reads start at pos 0 (full) plus simulate overhanging reads via extended draft prefix!
            // Build extended true genome so reads start before contig pos 0 (r_start < 0)
            std::string ext = make_random_dna(60, rng) + truth;
            for (int c = 0; c < 6; ++c) {
                std::string fwd = ext.substr(30, 100); // covers contig [-30, 70)
                std::string rev = rev_comp_str(ext.substr(35, 100)); // covers contig [-25, 75)
                f1 << "@e" << id << "/1\n" << fwd << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@e" << id << "/2\n" << rev << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> u = {Unitig{0, draft, 12.0, false, true}};
        auto prep = ContigPolisher::polish_contigs(u, pool, 2, 25, true, "isolate");
        std::cout << "  (b1) terminal overhanging snps_fixed=" << prep.snps_corrected << "\n";
        assert(prep.snps_corrected == 1u);
        assert(u[0].seq == truth);
    }

    // (b2) Clustered 3 SNPs within 10 bp (mm=3 on true reads) polished via relaxed max_mm + round 2
    {
        std::mt19937_64 rng(96003);
        std::string truth = make_random_dna(1000, rng);
        std::string draft = truth;
        for (size_t p : {500u, 505u, 509u}) draft[p] = mutate_diff(truth[p]);
        std::string r1p = TMP_DIR + "/t96b2_r1.fq";
        std::string r2p = TMP_DIR + "/t96b2_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            for (int c = 0; c < 6; ++c) {
                std::string fwd = truth.substr(450 + static_cast<size_t>(c), 100);
                std::string rev = rev_comp_str(truth.substr(452 + static_cast<size_t>(c), 100));
                f1 << "@c" << id << "/1\n" << fwd << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@c" << id << "/2\n" << rev << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> u = {Unitig{0, draft, 12.0, false, true}};
        auto prep = ContigPolisher::polish_contigs(u, pool, 2, 25, true, "isolate");
        std::cout << "  (b2) cluster-3 SNP fixed=" << prep.snps_corrected << "\n";
        assert(prep.snps_corrected == 3u);
        assert(u[0].seq == truth);
    }

    // (b3) Strand-biased systematic error: REF(draft)=0+/8-, TRUE=5+/4- (Fisher one-sided p=0.020 < 0.05)
    {
        std::mt19937_64 rng(96004);
        std::string truth = make_random_dna(1000, rng);
        std::string draft = truth;
        const size_t pos = 500u;
        draft[pos] = mutate_diff(truth[pos]);
        std::string r1p = TMP_DIR + "/t96b3_r1.fq";
        std::string r2p = TMP_DIR + "/t96b3_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // 5 fwd + 4 rev supporting truth
            for (int c = 0; c < 5; ++c) {
                std::string r = truth.substr(450 + static_cast<size_t>(c), 100);
                f1 << "@tf" << id << "/1\n" << r << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@tf" << id << "/2\n" << rev_comp_str(truth.substr(700, 100)) << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
            for (int c = 0; c < 4; ++c) {
                std::string r = rev_comp_str(truth.substr(450 + static_cast<size_t>(c), 100));
                f1 << "@tr" << id << "/1\n" << truth.substr(200, 100) << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@tr" << id << "/2\n" << r << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
            // 0 fwd + 8 rev supporting draft (erroneous reverse-strand motif)
            for (int c = 0; c < 8; ++c) {
                std::string r = rev_comp_str(draft.substr(450 + static_cast<size_t>(c), 100));
                f1 << "@dr" << id << "/1\n" << truth.substr(200, 100) << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@dr" << id << "/2\n" << r << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> u_iso = {Unitig{0, draft, 17.0, false, true}};
        auto p_iso = ContigPolisher::polish_contigs(u_iso, pool, 2, 25, true, "isolate");
        std::vector<Unitig> u_meta = {Unitig{0, draft, 17.0, false, true}};
        auto p_meta = ContigPolisher::polish_contigs(u_meta, pool, 2, 25, true, "metagenome");
        std::cout << "  (b3) strand-bias iso=" << p_iso.snps_corrected << " meta=" << p_meta.snps_corrected << "\n";
        assert(p_iso.snps_corrected == 1u && u_iso[0].seq == truth);
        assert(p_meta.snps_corrected == 0u && u_meta[0].seq == draft);

        // Balanced heterozygous control: REF(draft)=4+/4-, ALT=4+/4- must NEVER be rewritten in isolate
        std::string r1h = TMP_DIR + "/t96b3h_r1.fq";
        std::string r2h = TMP_DIR + "/t96b3h_r2.fq";
        {
            std::ofstream f1(r1h), f2(r2h);
            size_t id = 0;
            for (int c = 0; c < 4; ++c) {
                f1 << "@af" << id << "/1\n" << truth.substr(450 + static_cast<size_t>(c), 100) << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@af" << id << "/2\n" << rev_comp_str(truth.substr(450 + static_cast<size_t>(c), 100)) << "\n+\n" << std::string(100, '?') << "\n";
                id++;
                f1 << "@bf" << id << "/1\n" << draft.substr(450 + static_cast<size_t>(c), 100) << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@bf" << id << "/2\n" << rev_comp_str(draft.substr(450 + static_cast<size_t>(c), 100)) << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
        }
        ReadPairPool pool_h = ReadPairPool::try_load(r1h, r2h);
        std::vector<Unitig> u_het = {Unitig{0, draft, 16.0, false, true}};
        auto p_het = ContigPolisher::polish_contigs(u_het, pool_h, 2, 25, true, "isolate");
        assert(p_het.snps_corrected == 0u && u_het[0].seq == draft);
    }

    // (b4) Round-2 full-set DUP_KEY guard: paralogous 100 bp repeat differing by 1 bp across 2 contigs
    // must NOT be overwritten when contig 0 triggers a round-2 SNP rescan in its unique region.
    {
        std::mt19937_64 rng(96005);
        std::string rep100 = make_random_dna(100, rng);
        std::string rep100_par = rep100;
        rep100_par[50] = mutate_diff(rep100[50]); // paralog SNP inside shared repeat
        std::string c0_truth = make_random_dna(400, rng) + rep100 + make_random_dna(400, rng);
        std::string c0_draft = c0_truth;
        c0_draft[150] = mutate_diff(c0_truth[150]); // triggers pass-2 rescan on contig 0
        std::string c1_truth = make_random_dna(400, rng) + rep100_par + make_random_dna(400, rng);
        std::string r1p = TMP_DIR + "/t96b4_r1.fq";
        std::string r2p = TMP_DIR + "/t96b4_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // Strong coverage on c0 unique SNP (pos=150)
            for (int c = 0; c < 6; ++c) {
                f1 << "@u" << id << "/1\n" << c0_truth.substr(100 + static_cast<size_t>(c), 100) << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@u" << id << "/2\n" << rev_comp_str(c0_truth.substr(102 + static_cast<size_t>(c), 100)) << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
            // Overwhelming paralog reads from c1 covering the 100 bp repeat with rep100_par[50]
            for (int c = 0; c < 12; ++c) {
                f1 << "@p" << id << "/1\n" << c1_truth.substr(400, 100) << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@p" << id << "/2\n" << rev_comp_str(c1_truth.substr(400, 100)) << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> cs = {
            Unitig{0, c0_draft, 12.0, false, true},
            Unitig{1, c1_truth, 24.0, false, true}
        };
        auto prep = ContigPolisher::polish_contigs(cs, pool, 2, 25, true, "isolate", 2);
        std::cout << "  (b4) round-2 paralog guard snps_fixed=" << prep.snps_corrected << "\n";
        assert(prep.snps_corrected == 1u);
        assert(cs[0].seq == c0_truth);
        assert(cs[1].seq == c1_truth);
    }

    // (b5) Collapsed multi-copy paralog repeat site guard (>50 kb single-copy ~16x + 600 bp 2-copy repeat ~32x)
    // plus dispersed mm>=3 guard: paralog SNPs inside collapsed repeat must NOT be rewritten.
    {
        std::mt19937_64 rng(96006);
        std::string sc_ref = make_random_dna(52000, rng);
        std::string rep_a = make_random_dna(600, rng);
        std::string rep_b = rep_a;
        // 3 dispersed paralog SNPs (span > 30 bp)
        rep_b[200] = mutate_diff(rep_a[200]);
        rep_b[280] = mutate_diff(rep_a[280]);
        rep_b[360] = mutate_diff(rep_a[360]);
        std::string r1p = TMP_DIR + "/t96b5_r1.fq";
        std::string r2p = TMP_DIR + "/t96b5_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // ~16x single-copy coverage across 52 kb backbone
            for (size_t pos = 0; pos + 100 <= sc_ref.size(); pos += 12) {
                f1 << "@sc" << id << "/1\n" << sc_ref.substr(pos, 100) << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@sc" << id << "/2\n" << rev_comp_str(sc_ref.substr(pos, 100)) << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
            // Collapsed 2-copy repeat: 10x rep_a (rev-only error-like strand at SNP) + 22x rep_b (fwd+rev)
            // Total depth ~32x >= 1.65 * 16x -> collapsed_repeat_site blocks strand-bias & 0.80 rewrite!
            for (size_t pos = 150; pos <= 390; pos += 10) {
                std::string ra = rev_comp_str(rep_a.substr(pos, 100));
                f1 << "@ra" << id << "/1\n" << ra << "\n+\n" << std::string(100, '?') << "\n";
                f2 << "@ra" << id << "/2\n" << sc_ref.substr(1000, 100) << "\n+\n" << std::string(100, '?') << "\n";
                id++;
            }
            for (int copy = 0; copy < 2; ++copy) {
                for (size_t pos = 150; pos <= 390; pos += 9) {
                    f1 << "@rb" << id << "/1\n" << rep_b.substr(pos, 100) << "\n+\n" << std::string(100, '?') << "\n";
                    f2 << "@rb" << id << "/2\n" << rev_comp_str(rep_b.substr(pos, 100)) << "\n+\n" << std::string(100, '?') << "\n";
                    id++;
                }
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> cs = {
            Unitig{0, sc_ref, 16.0, false, true},
            Unitig{1, rep_a, 32.0, false, true}
        };
        auto prep = ContigPolisher::polish_contigs(cs, pool, 2, 25, true, "isolate", 2);
        std::cout << "  (b5) collapsed-repeat guard snps_fixed=" << prep.snps_corrected << "\n";
        assert(prep.snps_corrected == 0u);
        assert(cs[1].seq == rep_a);
    }
    std::cout << "  PASS\n";
}

// TEST 97: Wave 16 dynamic high-k resolvable_branches net-benefit gate
void test_wave16_next_k_resolvable_branch_gate() {
    std::cout << "[TEST 97] Wave 16 next_k resolvable_branches gate...\n";
    std::mt19937_64 rng(97001);

    auto make_merged = [](const std::vector<std::string>& seqs) -> MergeReport {
        MergeReport mr;
        for (const auto& s : seqs) {
            std::vector<uint8_t> nibs;
            nibs.reserve(s.size());
            for (char ch : s) {
                uint8_t b = char_to_2bit(ch);
                nibs.push_back(static_cast<uint8_t>((3u << 2) | (b & 3u)));
            }
            mr.append_packed_read(nibs, 0u);
        }
        return mr;
    };

    // (a) Graph has 10 long repeats (800 bp >= next_k=199), 0 short resolvable repeats -> MUST stop
    {
        BidirectedUnitigGraph g(165);
        g.nodes.clear();
        g.out_adj.clear();
        auto add_node = [&](size_t len) -> uint32_t {
            uint32_t id = static_cast<uint32_t>(g.nodes.size());
            g.nodes.push_back(Unitig{id, make_random_dna(len, rng), 20.0, false, true});
            g.out_adj.emplace_back();
            g.out_adj.emplace_back();
            return id;
        };
        uint32_t a1 = add_node(1000), a2 = add_node(1000), b1 = add_node(1000), b2 = add_node(1000);
        uint32_t rep_long = add_node(800);
        g.add_edge(OrientNode{a1, 0}, OrientNode{rep_long, 0});
        g.add_edge(OrientNode{a2, 0}, OrientNode{rep_long, 0});
        g.add_edge(OrientNode{rep_long, 0}, OrientNode{b1, 0});
        g.add_edge(OrientNode{rep_long, 0}, OrientNode{b2, 0});

        std::vector<std::string> ms;
        for (int i = 0; i < 1200; ++i) ms.push_back(make_random_dna(260, rng));
        MergeReport mr = make_merged(ms);

        auto st = evaluate_next_k_support(199, g, nullptr, mr, 0.5, 2, true);
        std::cout << "  (a) long-repeat branch_cnt=" << st.branch_cnt
                  << " resolvable=" << st.resolvable_branches
                  << " E_gaps=" << st.expected_gaps << " ok=" << st.ok << "\n";
        assert(st.resolvable_branches == 0u);
        assert(!st.ok);
    }

    // (b) Graph has 2 short repeats (175 bp < next_k=199) with abundant merged depth -> MUST allow
    {
        BidirectedUnitigGraph g(165);
        g.nodes.clear();
        g.out_adj.clear();
        auto add_node = [&](size_t len) -> uint32_t {
            uint32_t id = static_cast<uint32_t>(g.nodes.size());
            g.nodes.push_back(Unitig{id, make_random_dna(len, rng), 25.0, false, true});
            g.out_adj.emplace_back();
            g.out_adj.emplace_back();
            return id;
        };
        uint32_t u0 = add_node(600), u1 = add_node(600), u2 = add_node(600), u3 = add_node(600);
        uint32_t r1 = add_node(175), r2 = add_node(175);
        g.add_edge(OrientNode{u0, 0}, OrientNode{r1, 0});
        g.add_edge(OrientNode{u1, 0}, OrientNode{r1, 0});
        g.add_edge(OrientNode{r1, 0}, OrientNode{u2, 0});
        g.add_edge(OrientNode{r1, 0}, OrientNode{u3, 0});
        g.add_edge(OrientNode{u2, 0}, OrientNode{r2, 0});
        g.add_edge(OrientNode{u3, 0}, OrientNode{r2, 0});
        g.add_edge(OrientNode{r2, 0}, OrientNode{u0, 0});
        g.add_edge(OrientNode{r2, 0}, OrientNode{u1, 0});

        std::vector<std::string> ms;
        for (int i = 0; i < 1200; ++i) ms.push_back(make_random_dna(260, rng));
        MergeReport mr = make_merged(ms);

        auto st = evaluate_next_k_support(199, g, nullptr, mr, 0.5, 2, true);
        std::cout << "  (b) short-repeat branch_cnt=" << st.branch_cnt
                  << " resolvable=" << st.resolvable_branches
                  << " lam_eff=" << st.lambda_eff
                  << " E_gaps=" << st.expected_gaps << " ok=" << st.ok << "\n";
        assert(st.resolvable_branches >= 2u);
        assert(st.ok);
    }
    std::cout << "  PASS\n";
}

// TEST 98: Wave 16 merged_pool histogram refresh & k=55 mercy rescue via merged reads
void test_wave16_merged_pool_hist_refresh_and_mercy() {
    std::cout << "[TEST 98] Wave 16 merged_pool histogram refresh & k=55 mercy rescue...\n";
    std::mt19937_64 rng(98001);
    std::string genome = make_random_dna(800, rng);

    // Build k=55 CanonicalKmerTable leaving a +20 bp gap of 55-mers absent from raw reads
    CanonicalKmerTable<uint128_kmer> table(55, 2, 1024, 1024 * 1024, false);
    std::string r1p = TMP_DIR + "/t98_r1.fq";
    std::string r2p = TMP_DIR + "/t98_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        for (int c = 0; c < 6; ++c) {
            f1 << "@l" << id << "/1\n" << genome.substr(100, 101) << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@l" << id << "/2\n" << rev_comp_str(genome.substr(221, 101)) << "\n+\n" << std::string(101, '?') << "\n";
            id++;
        }
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    assert(pool.loaded);
    table.ingest_pool(pool);

    // Verify gap 55-mer at pos=160 is missing before mercy
    KmerCodec<uint128_kmer> codec(55);
    uint128_kmer gap_km{};
    assert(codec.encode(genome, 160, gap_km));
    assert(table.get_count(codec.canonical(gap_km)) == 0u);

    // Supply a merged pseudo-long read bridging [120, 300) (180 bp)
    MergeReport mr;
    std::vector<uint8_t> nibs;
    std::string mseq = genome.substr(120, 180);
    for (char ch : mseq) nibs.push_back(static_cast<uint8_t>((3u << 2) | (char_to_2bit(ch) & 3u)));
    mr.append_packed_read(nibs, 0u);

    size_t rescued = table.rescue_deadend_1x_mercy_kmers(
        r1p, r2p, 0, 2u, "isolate", &pool, 6, 101.0, nullptr, &mr
    );
    uint32_t after_c = table.get_count(codec.canonical(gap_km));
    std::cout << "  k=55 mercy rescued=" << rescued << " gap_km_cov=" << after_c << "\n";
    assert(rescued > 0u);
    assert(after_c >= 2u);

    // Also verify k=141 merged-dominant histogram refresh rejects low-depth noise
    CoverageHistogram h_m;
    for (uint32_t i = 0; i < 40000u; ++i) h_m.add(1u);
    for (uint32_t i = 0; i < 15000u; ++i) h_m.add(2u);
    for (uint32_t i = 0; i < 4000u; ++i) h_m.add(3u);
    for (uint32_t c = 15; c <= 25; ++c) {
        for (uint32_t i = 0; i < 2000u; ++i) h_m.add(c);
    }
    SnrEstimate snr = estimate_spectral_snr_valley(h_m, "isolate", 20.0);
    std::cout << "  k=141 refreshed snr min_cov=" << snr.min_cov << " main_peak=" << snr.main_peak << "\n";
    assert(snr.min_cov >= 4u);
    assert(snr.main_peak >= 15 && snr.main_peak <= 25);
    // Verify clip_tips preserves true 1x flank (140 bp, cov=6) attached to a 2x repeat anchor (cov=14, local_med=7)
    // while still clipping a genuine low-coverage error hair (cov=1.5)
    {
        std::mt19937_64 rng(98002);
        BidirectedUnitigGraph g(77);
        g.nodes.clear();
        g.out_adj.clear();
        auto add_n = [&](size_t len, double cov) -> uint32_t {
            uint32_t id = static_cast<uint32_t>(g.nodes.size());
            g.nodes.push_back(Unitig{id, make_random_dna(len, rng), cov, false, true});
            g.out_adj.emplace_back();
            g.out_adj.emplace_back();
            return id;
        };
        uint32_t rep = add_n(800, 14.0);
        uint32_t sc_long1 = add_n(5000, 7.0);
        uint32_t sc_long2 = add_n(5000, 7.0);
        uint32_t sc_flank = add_n(140, 6.0);
        uint32_t err_tip = add_n(120, 1.5);
        g.add_edge(OrientNode{sc_long1, 0}, OrientNode{rep, 0});
        g.add_edge(OrientNode{sc_long2, 0}, OrientNode{rep, 0});
        g.add_edge(OrientNode{rep, 0}, OrientNode{sc_flank, 0});
        g.add_edge(OrientNode{rep, 0}, OrientNode{err_tip, 0});
        g.clip_tips("isolate", 179.0);
        assert(g.nodes[sc_flank].active);
        assert(!g.nodes[err_tip].active);
        std::cout << "  clip_tips repeat-anchor guard: flank_kept=1 err_clipped=1\n";
    }
    // Verify PeOverlapMerger breaks equal-Q30 ties in favor of earlier 5' sequencing cycle (R2 over R1 3' tail)
    {
        std::mt19937_64 rng(98003);
        std::string frag = make_random_dna(140, rng); // PE101 overlap = 62 bp
        std::string r1 = frag.substr(0, 101);
        std::string r2_fwd = frag.substr(39, 101);
        const size_t err_i1 = 95u; // near R1 3' tail (cycle1=95 vs cycle2=6)
        auto flip_b = [](char c) -> char {
            return (c == 'A') ? 'C' : (c == 'C') ? 'G' : (c == 'G') ? 'T' : 'A';
        };
        r1[err_i1] = flip_b(r1[err_i1]);
        std::string r1p = TMP_DIR + "/t98_tie_r1.fq";
        std::string r2p = TMP_DIR + "/t98_tie_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            f1 << "@p0/1\n" << r1 << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@p0/2\n" << rev_comp_str(r2_fwd) << "\n+\n" << std::string(101, '?') << "\n";
        }
        ReadPairPool pool_t = ReadPairPool::try_load(r1p, r2p);
        assert(pool_t.loaded);
        MergeReport mp_t = PeOverlapMerger::merge_overlapping_pairs(pool_t, 1, 20, 0.05, 16ULL * 1024 * 1024);
        assert(mp_t.pairs_merged == 1u);
        std::string mseq_out;
        mp_t.decode_into(0u, mseq_out);
        assert(mseq_out.size() == frag.size());
        // Dual-Q>=28 mismatch keeps R1 haplotype phase (no midpoint switch) and stays non-ambig
        assert(!mp_t.is_periodic_or_indel(0u));
        assert(mseq_out[err_i1] == r1[err_i1]);
        std::cout << "  PeOverlapMerger dual-Q>=28 tie: kept R1 phase (non-ambig)\n";

        // Mid-quality tie (Q=20 '5', tier=2) keeps 5'-cycle tie-break and stays clean (non-ambig)
        {
            std::string r1m_p = TMP_DIR + "/t98_mid_r1.fq";
            std::string r2m_p = TMP_DIR + "/t98_mid_r2.fq";
            {
                std::ofstream f1(r1m_p), f2(r2m_p);
                f1 << "@pm/1\n" << r1 << "\n+\n" << std::string(101, '5') << "\n";
                f2 << "@pm/2\n" << rev_comp_str(r2_fwd) << "\n+\n" << std::string(101, '5') << "\n";
            }
            ReadPairPool pool_m = ReadPairPool::try_load(r1m_p, r2m_p);
            assert(pool_m.loaded);
            MergeReport mp_mid = PeOverlapMerger::merge_overlapping_pairs(pool_m, 1, 20, 0.05, 16ULL * 1024 * 1024);
            assert(mp_mid.pairs_merged == 1u);
            assert(!mp_mid.is_periodic_or_indel(0u));
            std::string mseq_mid;
            mp_mid.decode_into(0u, mseq_mid);
            assert(mseq_mid[err_i1] == frag[err_i1]);
            std::cout << "  PeOverlapMerger mid-Q tie-break: clean merge & chose R2 5' base\n";
        }

        // Dual high-Q (Q>=28) conflicts with 2 SNPs across 62 bp overlap (near-identical tandem copies) must reject merge
        {
            std::string r1_hh = frag.substr(0, 101);
            std::string r2_hh_fwd = frag.substr(39, 101);
            // pos=55 (r1[55], r2_hh_fwd[16]) and pos=95 (r1[95], r2_hh_fwd[56]) inside the 62 bp overlap [39..101)
            r1_hh[55] = flip_b(r1_hh[55]);
            r1_hh[95] = flip_b(r1_hh[95]);
            std::string r1h_p = TMP_DIR + "/t98_hh2_r1.fq";
            std::string r2h_p = TMP_DIR + "/t98_hh2_r2.fq";
            {
                std::ofstream f1(r1h_p), f2(r2h_p);
                f1 << "@ph/1\n" << r1_hh << "\n+\n" << std::string(101, '?') << "\n";
                f2 << "@ph/2\n" << rev_comp_str(r2_hh_fwd) << "\n+\n" << std::string(101, '?') << "\n";
            }
            ReadPairPool pool_h = ReadPairPool::try_load(r1h_p, r2h_p);
            assert(pool_h.loaded);
            MergeReport mp_hh2 = PeOverlapMerger::merge_overlapping_pairs(pool_h, 1, 20, 0.05, 16ULL * 1024 * 1024);
            assert(mp_hh2.pairs_merged == 0u);
            std::cout << "  PeOverlapMerger dual-Q>=28 2-mismatch tandem guard: rejected merge\n";
        }
    }

    // Verify pop_superbubbles Poisson left-tail sub-single-copy shortcut guard (k=119)
    {
        auto build_sb_graph = [](double trunk_cov, double src_cov, double exit_cov, double hi_cov, double lo_cov) {
            std::mt19937_64 lrng(98004);
            BidirectedUnitigGraph g(119);
            g.nodes.clear();
            g.out_adj.clear();
            auto add_u = [&](size_t len, double cov) -> uint32_t {
                uint32_t id = static_cast<uint32_t>(g.nodes.size());
                g.nodes.push_back(Unitig{id, make_random_dna(len, lrng), cov, false, true});
                g.out_adj.emplace_back();
                g.out_adj.emplace_back();
                return id;
            };
            uint32_t trunk = add_u(5000, trunk_cov);
            uint32_t src = add_u(214, src_cov);
            uint32_t hi = add_u(301, hi_cov);   // eff len = 183 bp
            uint32_t lo = add_u(135, lo_cov);   // eff len = 17 bp
            uint32_t ex = add_u(272, exit_cov);
            uint32_t tail = add_u(5000, trunk_cov);
            // Stitch exact 118-mer overlaps across trunk->src->{hi,lo}->ex->tail
            g.nodes[trunk].seq.replace(g.nodes[trunk].seq.size() - 118u, 118u, g.nodes[src].seq.substr(0u, 118u));
            const std::string ol_s = g.nodes[src].seq.substr(g.nodes[src].seq.size() - 118u);
            const std::string ol_e = g.nodes[ex].seq.substr(0u, 118u);
            g.nodes[hi].seq.replace(0u, 118u, ol_s);
            g.nodes[hi].seq.replace(g.nodes[hi].seq.size() - 118u, 118u, ol_e);
            g.nodes[lo].seq.replace(0u, 118u, ol_s);
            g.nodes[lo].seq.replace(g.nodes[lo].seq.size() - 118u, 118u, ol_e);
            g.nodes[tail].seq.replace(0u, 118u, g.nodes[ex].seq.substr(g.nodes[ex].seq.size() - 118u));
            g.add_edge(OrientNode{trunk, 0}, OrientNode{src, 0});
            g.add_edge(OrientNode{src, 0}, OrientNode{hi, 0});
            g.add_edge(OrientNode{src, 0}, OrientNode{lo, 0});
            g.add_edge(OrientNode{hi, 0}, OrientNode{ex, 0});
            g.add_edge(OrientNode{lo, 0}, OrientNode{ex, 0});
            g.add_edge(OrientNode{ex, 0}, OrientNode{tail, 0});
            return std::tuple<BidirectedUnitigGraph, uint32_t, uint32_t>(std::move(g), hi, lo);
        };

        // Positive: lo=12.0 vs hi=47.0 (ratio=0.255 >= 0.22, Poisson left-tail << 1e-4)
        {
            auto [g, hi_id, lo_id] = build_sb_graph(47.0, 43.0, 80.0, 47.0, 12.0);
            const std::string hi_seq = g.nodes[hi_id].seq;
            const std::string lo_seq = g.nodes[lo_id].seq;
            size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
            assert(popped >= 1u);
            auto active = g.collect_active_unitigs();
            // pop_superbubbles compacts linear path trunk->src->hi->ex->tail into 1 unitig
            assert(active.size() == 1u);
            assert(active[0].seq.size() == 10315u);
            const std::string hi_rc = rev_comp_str(hi_seq);
            const std::string lo_rc = rev_comp_str(lo_seq);
            const bool has_hi = (active[0].seq.find(hi_seq) != std::string::npos ||
                                 active[0].seq.find(hi_rc) != std::string::npos);
            const bool has_lo = (active[0].seq.find(lo_seq) != std::string::npos ||
                                 active[0].seq.find(lo_rc) != std::string::npos);
            assert(has_hi);
            assert(!has_lo);
        }
        // Negative 1: genuine 0.51x single-copy branch (lo=24.0) preserved
        {
            auto [g, hi_id, lo_id] = build_sb_graph(47.0, 43.0, 80.0, 47.0, 24.0);
            size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
            (void)hi_id;
            assert(popped == 0u);
            assert(g.nodes[lo_id].active);
        }
        // Negative 2: 2-copy repeat junction (src=exit=94.0, hi=47.0 < 0.70*94) preserved
        {
            auto [g, hi_id, lo_id] = build_sb_graph(47.0, 94.0, 94.0, 47.0, 12.0);
            size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
            (void)hi_id;
            assert(popped == 0u);
            assert(g.nodes[lo_id].active);
        }
        // Negative 3: low-depth genome (comp_med=6.0 < 15.0, ratio=0.267) preserved
        {
            auto [g, hi_id, lo_id] = build_sb_graph(6.0, 5.5, 10.0, 6.0, 1.6);
            size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
            (void)hi_id;
            assert(popped == 0u);
            assert(g.nodes[lo_id].active);
        }
        // Negative 4: metagenome mode preserves minor sub-strain branch
        {
            auto [g, hi_id, lo_id] = build_sb_graph(47.0, 43.0, 80.0, 47.0, 12.0);
            size_t popped = g.pop_superbubbles("metagenome", /*post_pe=*/true, 150.0);
            (void)hi_id;
            assert(popped == 0u);
            assert(g.nodes[lo_id].active);
        }
        std::cout << "  pop_superbubbles Poisson sub-single-copy guard: pos=popped neg1..4=kept\n";
    }
    std::cout << "  PASS\n";
}

// TEST 99: Wave 16 deterministic dead-end bridging output across repeated runs
void test_wave16_deterministic_deadend_order() {
    std::cout << "[TEST 99] Wave 16 deterministic dead-end bridging order...\n";
    std::mt19937_64 rng(99001);
    std::vector<std::string> gseqs;
    for (int i = 0; i < 6; ++i) gseqs.push_back(make_random_dna(1500, rng));

    std::string r1p = TMP_DIR + "/t99_r1.fq";
    std::string r2p = TMP_DIR + "/t99_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        for (int i = 0; i < 6; ++i) {
            const auto& gs = gseqs[static_cast<size_t>(i)];
            for (int rep = 0; rep < 3; ++rep) {
                f1 << "@sp" << id << "/1\n" << gs.substr(555, 110) << "\n+\n" << std::string(110, '?') << "\n";
                f2 << "@sp" << id << "/2\n" << rev_comp_str(gs.substr(50, 110)) << "\n+\n" << std::string(110, '?') << "\n";
                id++;
                f1 << "@rl" << id << "/1\n" << gs.substr(595, 80) << "\n+\n" << std::string(80, '?') << "\n";
                f2 << "@rl" << id << "/2\n" << rev_comp_str(gs.substr(70, 80)) << "\n+\n" << std::string(80, '?') << "\n";
                id++;
            }
        }
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    assert(pool.loaded);

    auto run_once = [&]() -> std::vector<std::string> {
        std::vector<Unitig> init_u;
        uint32_t uid = 0;
        for (int i = 0; i < 6; ++i) {
            init_u.push_back(Unitig{uid++, gseqs[static_cast<size_t>(i)].substr(0, 600), 12.0, false, true});
            init_u.push_back(Unitig{uid++, gseqs[static_cast<size_t>(i)].substr(620, 650), 12.0, false, true});
        }
        BidirectedUnitigGraph g(55);
        g.build_from_unitigs(init_u);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool, nullptr);
        DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(g, rps, &pool, nullptr, 4, "isolate");
        g.contract_linear_paths();
        ReadPathStore rps2;
        rps2.build(g, r1p, r2p, 0, 4, &pool, nullptr);
        DeadEndLocalAssembler::bridge_dead_ends_by_local_read_graph(g, rps2, &pool, nullptr, 4, "isolate");
        g.contract_linear_paths();
        std::vector<std::string> out;
        for (const auto& u : g.collect_active_unitigs()) out.push_back(u.seq);
        return out;
    };

    auto r_a = run_once();
    for (int iter = 0; iter < 3; ++iter) {
        auto r_b = run_once();
        assert(r_a == r_b);
    }
    assert(r_a.size() == 6u);
    std::cout << "  deterministic across 4 runs, contigs=" << r_a.size() << "\n";
    std::cout << "  PASS\n";
}

} // namespace ngcs_test
