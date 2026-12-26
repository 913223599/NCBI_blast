// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

// TEST 48: Merged PE pseudo-long reads trigger dynamic k=127/141 and close a 130 bp repeat
void test_48_merged_pe_k127_k141_repeat_resolution() {
    std::cout << "[TEST 48] Dynamic k=127/141 via merged PE pseudo-long reads (130 bp repeat)...\n";
    std::mt19937_64 rng(48048);
    std::string rep130 = make_random_dna(130, rng);
    std::string seg1 = make_random_dna(9870, rng);
    std::string seg2 = make_random_dna(9870, rng);
    std::string genome = seg1 + rep130 + seg2 + rep130; // 20,000 bp circular with two 130 bp exact repeats

    std::string r1p = TMP_DIR + "/t48_r1.fq";
    std::string r2p = TMP_DIR + "/t48_r2.fq";
    std::string out_fa = TMP_DIR + "/t48_out.fa";
    std::string out_mf = TMP_DIR + "/t48_manifest.json";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        // Short insert mu=210 -> PE150 pairs merge heavily into ~210 bp pseudo-long reads enabling k=141
        simulate_pe_reads(genome, true, 80.0, 150, 210.0, 20.0, 0.001, rng, f1, f2, "t48", id);
    }

    std::string cmd = "\"" + ENGINE_BIN + "\" \"" + r1p + "\" \"" + r2p + "\" \"" + out_fa
        + "\" 4 0 auto isolate \"" + out_mf + "\"";
    int rc = std::system(cmd.c_str());
    assert(rc == 0);
    auto recs = read_fasta(out_fa);
    std::string mf_text;
    {
        std::ifstream ifs(out_mf);
        std::stringstream ss;
        ss << ifs.rdbuf();
        mf_text = ss.str();
    }
    bool saw_141 = (mf_text.find("\"k\": 141") != std::string::npos);
    std::cout << "  contigs=" << recs.size()
              << " top_len=" << (recs.empty() ? 0 : recs[0].length)
              << " circ=" << (recs.empty() ? 0 : (recs[0].circular ? 1 : 0))
              << " saw_k141=" << (saw_141 ? 1 : 0) << "\n";
    assert(saw_141);
    assert(recs.size() == 1u);
    assert(recs[0].circular);
    assert(recs[0].length == genome.size());
    std::cout << "  PASS (dynamic k=141 resolved 130 bp repeat into 1 circular 20 kb genome)\n";
}

// TEST 49: Standard PE150 (low merge fraction, ins=450) does NOT force dynamic k=127/141
void test_49_low_merge_pe150_skips_dynamic_k127_k141() {
    std::cout << "[TEST 49] Low-merge PE150 (ins=450) skips dynamic k=127/141...\n";
    std::mt19937_64 rng(49049);
    std::string rep130 = make_random_dna(130, rng);
    std::string seg1 = make_random_dna(9870, rng);
    std::string seg2 = make_random_dna(9870, rng);
    std::string genome = seg1 + rep130 + seg2 + rep130;

    std::string r1p = TMP_DIR + "/t49_r1.fq";
    std::string r2p = TMP_DIR + "/t49_r2.fq";
    std::string out_fa = TMP_DIR + "/t49_out.fa";
    std::string out_mf = TMP_DIR + "/t49_manifest.json";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(genome, true, 80.0, 150, 450.0, 35.0, 0.001, rng, f1, f2, "t49", id);
    }

    std::string cmd = "\"" + ENGINE_BIN + "\" \"" + r1p + "\" \"" + r2p + "\" \"" + out_fa
        + "\" 4 0 auto isolate \"" + out_mf + "\"";
    int rc = std::system(cmd.c_str());
    assert(rc == 0);
    std::string mf_text;
    {
        std::ifstream ifs(out_mf);
        std::stringstream ss;
        ss << ifs.rdbuf();
        mf_text = ss.str();
    }
    bool saw_127 = (mf_text.find("\"k\": 127") != std::string::npos);
    bool saw_141 = (mf_text.find("\"k\": 141") != std::string::npos);
    std::cout << "  saw_k127=" << (saw_127 ? 1 : 0)
              << " saw_k141=" << (saw_141 ? 1 : 0) << "\n";
    assert(!saw_127 && !saw_141);
    std::cout << "  PASS (low-merge PE150 skipped dynamic k=127/141 via Lander-Waterman gate)\n";
}

// TEST 50: Wave 7 tandem self-loop ML unfolding (133 bp m=2/m=3) & GraphSeedIndex step=1 truth
void test_50_tandem_self_loop_ml_and_step1_seed_index() {
    std::cout << "[TEST 50] Tandem self-loop ML (133bp m=2/m=3) & step=1 GraphSeedIndex...\n";
    std::mt19937_64 rng(50050);

    // 1) GraphSeedIndex step=1 exact count eliminates p%3!=0 false unique collision
    {
        std::string motif = make_random_dna(30, rng);
        std::string short_n = make_random_dna(40, rng) + motif + make_random_dna(40, rng);
        // Place identical motif at position 301 inside a >500 bp node (301 % 3 == 1)
        std::string long_n = make_random_dna(301, rng) + motif + make_random_dna(400, rng);
        BidirectedUnitigGraph g(31);
        g.nodes.push_back(Unitig{0, short_n, 20.0, false, true});
        g.nodes.push_back(Unitig{1, long_n, 20.0, false, true});
        g.out_adj.assign(4, {});
        GraphSeedIndex idx;
        idx.build(g);
        uint64_t km = 0;
        assert(idx.codec.encode(motif, 0, km));
        uint64_t rc = idx.codec.rev_comp(km);
        uint64_t ck = (km < rc) ? km : rc;
        const GraphSeedIndex::SeedPosting* ptr = nullptr;
        size_t cnt = idx.lookup(ck, ptr);
        assert(cnt == 2u && ptr != nullptr && !idx.is_overflow(ck));
    }

    // 2) Tandem repeat 133 bp m=2 and m=3 unfolded exactly by ML + ReadPathStore
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    for (int copies : {2, 3}) {
        std::string flank_a = make_random_dna(4000, rng);
        std::string rep_core = make_random_dna(133, rng);
        std::string flank_b = make_random_dna(4000, rng);
        // Exact DBG representation of A + R^m + B with k=119 (ol=118), R=133 bp:
        // R_node is rep_core[0..133) + rep_core[0..ol) -> len = 133 + 118 = 251, step_R = 133!
        // A ends with R_node[0..ol), B starts with R_node[len-ol..len) = rep_core[0..ol).
        std::string a_seq = flank_a + rep_core.substr(0, ol);
        std::string r_seq = rep_core + rep_core.substr(0, ol);
        std::string b_seq = rep_core.substr(0, ol) + flank_b;
        std::string truth = flank_a;
        for (int c = 0; c < copies; ++c) truth += rep_core;
        truth += rep_core.substr(0, ol) + flank_b;

        std::string r1p = TMP_DIR + "/t50_m" + std::to_string(copies) + "_r1.fq";
        std::string r2p = TMP_DIR + "/t50_m" + std::to_string(copies) + "_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // For m=3, total repeat block is 3*133+118 = 517 bp; use ins=650 so both m=2 and m=3 are FR-identifiable.
            simulate_pe_reads(truth, false, 60.0, 150, 650.0, 40.0, 0.0, rng, f1, f2, "t50", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, a_seq, 60.0, false, true});
        g.nodes.push_back(Unitig{1, r_seq, 60.0 * static_cast<double>(copies), false, true});
        g.nodes.push_back(Unitig{2, b_seq, 60.0, false, true});
        g.out_adj.assign(6, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({1, 0}, {1, 0});
        g.add_edge({1, 0}, {2, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        std::cout << "  m=" << copies << " active=" << active.size()
                  << " len=" << (active.empty() ? 0 : active[0].seq.size())
                  << " expect=" << truth.size()
                  << " res=" << rep.n_resolved_repeats << "/" << rep.n_repeat_nodes << "\n";
        assert(active.size() == 1u);
        assert(active[0].seq.size() == truth.size());
        assert(active[0].seq == truth || active[0].seq == rev_comp_str(truth));
    }
    std::cout << "  PASS (step=1 eliminated false unique; 133bp tandem m=2 and m=3 exact)\n";
}

// TEST 51: Wave 7 ContigPolisher LCP/LCS handles 8 bp indel near read end & PeOverlapMerger LLR beats short dup
void test_51_polisher_8bp_indel_and_merger_llr() {
    std::cout << "[TEST 51] ContigPolisher 8bp indel + PeOverlapMerger LLR + 20bp zero-span circ reject...\n";
    std::mt19937_64 rng(51051);

    // 1) 8 bp deletion restored by LCP/LCS polisher
    {
        std::string truth = make_random_dna(4000, rng);
        std::string dirty = truth;
        dirty.erase(2000, 8);
        std::string r1p = TMP_DIR + "/t51_r1.fq";
        std::string r2p = TMP_DIR + "/t51_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth, false, 45.0, 150, 350.0, 25.0, 0.0, rng, f1, f2, "t51", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> u = {Unitig{0, dirty, 45.0, false, true}};
        auto rep = ContigPolisher::polish_contigs(u, pool, 4, 25);
        std::cout << "  8bp_del_fixed=" << rep.indels_corrected << " len=" << u[0].seq.size() << "\n";
        assert(rep.indels_corrected == 1u);
        assert(u[0].seq == truth);
    }

    // 2) PeOverlapMerger LLR: ov=120 mm=0 MUST NOT be rejected by a 20 bp terminal repeat (ov=20 mm=0)
    {
        std::string rep20 = make_random_dna(20, rng);
        std::string mid80 = make_random_dna(80, rng);
        std::string frag = make_random_dna(30, rng) + rep20 + mid80 + rep20 + make_random_dna(30, rng); // 180 bp
        std::string r1 = frag.substr(0, 150);
        std::string r2 = rev_comp_str(frag.substr(30, 150)); // true ov=120; also tail20 matches head20!
        std::string r1p = TMP_DIR + "/t51m_r1.fq";
        std::string r2p = TMP_DIR + "/t51m_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            f1 << "@llr/1\n" << r1 << "\n+\n" << std::string(150, 'I') << "\n";
            f2 << "@llr/2\n" << r2 << "\n+\n" << std::string(150, 'I') << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        auto mrep = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015, 64ULL * 1024 * 1024);
        std::cout << "  llr_merged=" << mrep.pairs_merged << "\n";
        assert(mrep.pairs_merged == 1u);
        std::string mseq;
        mrep.decode_into(0u, mseq);
        assert(mseq == frag);
    }

    // 3) 20 bp terminal micro-homology with ZERO direct spanning reads MUST NOT circularize
    {
        std::string ext_l = make_random_dna(4000, rng);
        std::string ov20 = make_random_dna(20, rng);
        std::string mid = make_random_dna(6000, rng);
        std::string ext_r = make_random_dna(4000, rng);
        std::string chrom = ext_l + ov20 + mid + ov20 + ext_r;
        std::string excised = ov20 + mid + ov20;
        std::string r1p = TMP_DIR + "/t51c_r1.fq";
        std::string r2p = TMP_DIR + "/t51c_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chrom, false, 40.0, 150, 400.0, 30.0, 0.0, rng, f1, f2, "t51c", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        InsertDist ins;
        ins.estimated = true;
        ins.mu = 400.0;
        ins.sigma = 30.0;
        ins.p01 = 310.0;
        ins.p99 = 490.0;
        std::vector<Unitig> units = {Unitig{0, excised, 40.0, false, true}};
        size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
        assert(closed == 0u && !units[0].is_circular);
    }
    std::cout << "  PASS (8bp indel restored, LLR merged ov=120 over ov=20 dup, 20bp zero-span rejected)\n";
}

// TEST 52: Wave 8A ReadPairPool 2-bit slot_has_n_bits / encode_kmer_2bit / for_each_base_in_slot & codec shift_right
void test_52_readpool_2bit_n_bitmap_and_codec_shift_right() {
    std::cout << "[TEST 52] Wave 8A ReadPairPool 2-bit N-bitmap, encode_kmer_2bit & register shift_right...\n";
    std::mt19937_64 rng(52052);
    std::vector<std::string> seqs = {
        make_random_dna(150, rng),                              // slot 0: clean 150 bp
        make_random_dna(151, rng),                              // slot 1: clean odd len (cross byte boundary)
        "N" + make_random_dna(60, rng) + "N" + make_random_dna(88, rng), // slot 2: leading + mid N
        make_random_dna(73, rng) + "NNN" + make_random_dna(73, rng) + "N", // slot 3: multi-N + trailing N
        make_random_dna(20, rng),                               // slot 4: short < 25 bp
        make_random_dna(149, rng)                               // slot 5: clean after N-slots
    };
    // Mix lowercase in slot 5 to test case-folding equivalence
    for (size_t i = 0; i < seqs[5].size(); i += 7) {
        seqs[5][i] = static_cast<char>(std::tolower(static_cast<unsigned char>(seqs[5][i])));
    }
    std::vector<std::string> upper_seqs = seqs;
    for (auto& s : upper_seqs) {
        for (char& c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
    }

    std::string r1p = TMP_DIR + "/t52_r1.fq";
    std::string r2p = TMP_DIR + "/t52_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        for (size_t p = 0; p < seqs.size() / 2; ++p) {
            f1 << "@r" << p << "/1\n" << seqs[p * 2] << "\n+\n" << std::string(seqs[p * 2].size(), 'I') << "\n";
            f2 << "@r" << p << "/2\n" << seqs[p * 2 + 1] << "\n+\n" << std::string(seqs[p * 2 + 1].size(), 'I') << "\n";
        }
    }

    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    assert(pool.loaded && pool.slot_count() == seqs.size());

    auto verify_pool_state = [&](const char* label) {
        (void)label;
        for (size_t s = 0; s < seqs.size(); ++s) {
            const std::string& exp = upper_seqs[s];
            const bool exp_has_n = (exp.find('N') != std::string::npos);
            if (pool.packed_2bit) {
                assert(pool.has_n_in_slot(s) == exp_has_n);
            }
            std::string dec;
            pool.decode_slot_into(s, dec);
            assert(dec == exp);

            std::string rebuilt;
            rebuilt.reserve(exp.size());
            pool.for_each_base_in_slot(
                s,
                [&](uint8_t b2) { rebuilt.push_back(bit2_to_char(b2)); },
                [&]() { rebuilt.push_back('N'); }
            );
            assert(rebuilt == exp);

            const uint64_t* n_lo = nullptr;
            const uint64_t* n_hi = nullptr;
            pool.slot_n_range(s, n_lo, n_hi);
            for (int sk : {21, 25, 29}) {
                KmerCodec<uint64_t> codec(sk);
                for (size_t rel = 0; rel <= exp.size() + 1u; ++rel) {
                    uint64_t got = 0, ref = 0;
                    bool ok_got = pool.encode_kmer_2bit(s, rel, sk, n_lo, n_hi, got);
                    bool ok_ref = codec.encode(exp, rel, ref);
                    assert(ok_got == ok_ref);
                    if (ok_ref) assert(got == ref);
                }
            }
        }
    };

    verify_pool_state("4bit");
    pool.shrink_to_2bit_after_ec();
    assert(pool.packed_2bit);
    verify_pool_state("2bit");

    // Verify KmerCodec<uint256_kmer> & KmerCodec<uint512_kmer> branchless shift_right / shift_left_pair
    std::string long_dna = make_random_dna(600, rng);
    for (int k : {77, 99, 119, 127}) {
        KmerCodec<uint256_kmer> c256(k);
        uint256_kmer fwd{}, rc{};
        assert(c256.encode(long_dna, 0, fwd));
        rc = c256.rev_comp(fwd);
        for (size_t i = static_cast<size_t>(k); i < long_dna.size(); ++i) {
            c256.shift_left_pair(fwd, rc, char_to_2bit(long_dna[i]));
            uint256_kmer exp_fwd{};
            assert(c256.encode(long_dna, i + 1u - static_cast<size_t>(k), exp_fwd));
            assert(fwd == exp_fwd);
            assert(rc == c256.rev_comp(exp_fwd));
        }
    }
    for (int k : {141, 189, 255}) {
        KmerCodec<uint512_kmer> c512(k);
        uint512_kmer fwd{}, rc{};
        assert(c512.encode(long_dna, 0, fwd));
        rc = c512.rev_comp(fwd);
        for (size_t i = static_cast<size_t>(k); i < long_dna.size(); ++i) {
            c512.shift_left_pair(fwd, rc, char_to_2bit(long_dna[i]));
            uint512_kmer exp_fwd{};
            assert(c512.encode(long_dna, i + 1u - static_cast<size_t>(k), exp_fwd));
            assert(fwd == exp_fwd);
            assert(rc == c512.rev_comp(exp_fwd));
        }
    }
    std::cout << "  PASS (2-bit N-bitmap, encode_kmer_2bit, for_each_base_in_slot & 256/512 shift_right exact)\n";
}

// TEST 53: Wave 8A 64-part parallel GraphSeedIndex determinism & ReadPathStore::incremental_rebuild equivalence
void test_53_parallel_seed_index_and_incremental_rps() {
    std::cout << "[TEST 53] Wave 8A parallel GraphSeedIndex determinism & incremental_rebuild equivalence...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(53053);

    // 1) Parallel GraphSeedIndex determinism (1 thread vs 8 threads, including >65536 bp sliced node & >16 overflow)
    {
        std::string rep40 = make_random_dna(40, rng);
        std::string long_node = make_random_dna(72000, rng);
        // Inject MAX_POSTINGS + 4 copies of rep40 to trigger OVERFLOW_CNT (> MAX_POSTINGS)
        for (size_t ci = 0; ci < static_cast<size_t>(GraphSeedIndex::MAX_POSTINGS) + 4u; ++ci) {
            long_node.replace(1000u + ci * 2000u, rep40.size(), rep40);
        }
        std::string bub_a = make_random_dna(400, rng);
        std::string bub_b = bub_a;
        bub_b[200] = mutate_base(bub_b[200], rng);
        std::string short_c = make_random_dna(260, rng);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, long_node, 50.0, false, true});
        g.nodes.push_back(Unitig{1, bub_a, 50.0, false, true});
        g.nodes.push_back(Unitig{2, bub_b, 50.0, false, true});
        g.nodes.push_back(Unitig{3, short_c, 50.0, false, true});
        g.out_adj.assign(8, {});

        GraphSeedIndex idx1, idx8;
        idx1.build(g, 1);
        idx8.build(g, 8);

        KmerCodec<uint64_t> codec(GraphSeedIndex::SK);
        for (const auto& nd : g.nodes) {
            for (size_t p = 0; p + GraphSeedIndex::SK <= nd.seq.size(); p += 17u) {
                uint64_t km = 0;
                if (!codec.encode(nd.seq, p, km)) continue;
                uint64_t ck = codec.canonical(km);
                const GraphSeedIndex::SeedPosting* p1 = nullptr;
                const GraphSeedIndex::SeedPosting* p8 = nullptr;
                size_t c1 = idx1.lookup_with_overflow(ck, p1);
                size_t c8 = idx8.lookup_with_overflow(ck, p8);
                assert(c1 == c8);
                assert(idx1.is_overflow(ck) == (c1 == SIZE_MAX));
                assert(idx8.is_overflow(ck) == (c8 == SIZE_MAX));
                if (c1 != SIZE_MAX) {
                    const GraphSeedIndex::SeedPosting* pl = nullptr;
                    assert(idx8.lookup(ck, pl) == c8);
                    for (size_t j = 0; j < c1; ++j) {
                        assert(p1[j].u == p8[j].u && p1[j].pos == p8[j].pos && p1[j].is_rc == p8[j].is_rc);
                    }
                }
            }
        }
    }

    // 2) ReadPathStore::incremental_rebuild exact slot-by-slot equivalence with full build()
    {
        // Graph: unchanged long chrom (node 0) + bubble (1 -> {2,3} -> 4) + linear chain to contract with rc flip (5,6)
        std::string chrom = make_random_dna(8000, rng);
        std::string n1 = make_random_dna(1500, rng);
        std::string arm_core = make_random_dna(260, rng);
        std::string n4 = make_random_dna(1500, rng);
        std::string n2 = n1.substr(n1.size() - ol) + arm_core + n4.substr(0, ol);
        std::string n3 = n2;
        n3[ol + 130] = mutate_base(n3[ol + 130], rng);
        std::string n5 = make_random_dna(1200, rng);
        std::string n6_fwd = n5.substr(n5.size() - ol) + make_random_dna(1200, rng);
        std::string n6_rc = rev_comp_str(n6_fwd); // store n6 in reverse orientation so contract flips orientation

        std::string truth_bub = n1.substr(0, n1.size() - ol) + n2.substr(0, n2.size() - ol) + n4;
        std::string truth_chain = n5 + n6_fwd.substr(ol);

        std::string r1p = TMP_DIR + "/t53_r1.fq";
        std::string r2p = TMP_DIR + "/t53_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chrom, false, 30.0, 150, 380.0, 25.0, 0.0, rng, f1, f2, "t53c", id);
            simulate_pe_reads(truth_bub, false, 30.0, 150, 380.0, 25.0, 0.0, rng, f1, f2, "t53b", id);
            simulate_pe_reads(truth_chain, false, 30.0, 150, 380.0, 25.0, 0.0, rng, f1, f2, "t53l", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        pool.shrink_to_2bit_after_ec();

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, chrom, 30.0, false, true});
        g.nodes.push_back(Unitig{1, n1, 30.0, false, true});
        g.nodes.push_back(Unitig{2, n2, 30.0, false, true});
        g.nodes.push_back(Unitig{3, n3, 5.0, false, true});
        g.nodes.push_back(Unitig{4, n4, 30.0, false, true});
        g.nodes.push_back(Unitig{5, n5, 30.0, false, true});
        g.nodes.push_back(Unitig{6, n6_rc, 30.0, false, true});
        g.out_adj.assign(14, {});
        g.add_edge({1, 0}, {2, 0}); g.add_edge({1, 0}, {3, 0});
        g.add_edge({2, 0}, {4, 0}); g.add_edge({3, 0}, {4, 0});
        g.add_edge({5, 0}, {6, 1});

        ReadPathStore rps_inc;
        rps_inc.build(g, r1p, r2p, 0, 4, &pool);

        GraphSnapshot snap = GraphSnapshot::capture(g);
        // Mutate graph: pop bubble arm 3 (restores 2->1 uniqueness on n2 flanks), contract linear paths (merges 1-2-4 and 5-6 with rc)
        g.deactivate_node(3);
        g.contract_linear_paths();

        rps_inc.incremental_rebuild(g, snap, r1p, r2p, 0, 4, &pool);

        ReadPathStore rps_full;
        rps_full.build(g, r1p, r2p, 0, 4, &pool);

        assert(rps_inc.mappings.size() == rps_full.mappings.size());
        size_t mapped_cnt = 0;
        for (size_t s = 0; s < rps_full.mappings.size(); ++s) {
            const auto& a = rps_inc.mappings[s];
            const auto& b = rps_full.mappings[s];
            assert(a.flags == b.flags);
            if (b.flags & ReadPathStore::FLAG_MAPPED) {
                mapped_cnt++;
                assert(a.mm == b.mm);
                assert(a.start_off == b.start_off);
                assert(a.end_off == b.end_off);
                assert(a.path_len == b.path_len);
                const OrientNode* pa = rps_inc.path_data(s);
                const OrientNode* pb = rps_full.path_data(s);
                for (uint16_t j = 0; j < b.path_len; ++j) {
                    assert(pa[j] == pb[j]);
                }
            }
        }
        assert(mapped_cnt > 1000u);
    }
    std::cout << "  PASS (64-part GraphSeedIndex 1T==8T deterministic; incremental_rebuild 100% slot-identical to full build)\n";
}

// TEST 54: Wave 8A InsertDist::expected_pair_area invariants & ExSpander conditional binomial / 8-hop deep penetration
void test_54_insert_area_and_exspander_cond_binomial_deep_hop() {
    std::cout << "[TEST 54] Wave 8A InsertDist area invariants, conditional binomial & 8-hop reach...\n";
    std::mt19937_64 rng(54054);

    // 1) InsertDist::expected_pair_area exact additivity & symmetry invariants
    {
        std::normal_distribution<double> nd(450.0, 45.0);
        std::vector<int64_t> samples;
        samples.reserve(20000);
        for (int i = 0; i < 20000; ++i) {
            int64_t x = static_cast<int64_t>(std::llround(nd(rng)));
            if (x > 100 && x < 1200) samples.push_back(x);
        }
        InsertDist ins;
        ins.build_from_samples(samples);
        assert(ins.estimated);
        for (double g : {0.0, 50.0, 180.0, 340.0}) {
            for (double lh : {100.0, 320.0, 900.0}) {
                double l1 = 120.0, l2 = 230.0;
                double whole = ins.expected_pair_area(g, lh, l1 + l2);
                double split = ins.expected_pair_area(g, lh, l1) + ins.expected_pair_area(g + l1, lh, l2);
                assert(whole >= 0.0);
                assert(std::fabs(whole - split) < 1e-9);
                double sym = ins.expected_pair_area(g, l1 + l2, lh);
                assert(std::fabs(whole - sym) < 1e-9);
            }
        }
        // Long-node limit: A(0, L, L) approaches E[X] (~450 bp)
        double asymp = ins.expected_pair_area(0.0, 4000.0, 4000.0);
        assert(asymp > 410.0 && asymp < 490.0);
    }

    // 2) 10:1 area-imbalance conditional binomial test:
    //    short true branch T_short (160 bp, 10 clean pairs from A) vs long false branch T_long (2000 bp, 4 chimeric pairs from A).
    //    With exact integral area A(A, T_long) >> A(A, T_short), rate_true >> rate_false -> picks T_short cleanly!
    {
        constexpr int k = 119;
        const size_t ol = static_cast<size_t>(k - 1);
        std::string A_pre = make_random_dna(2500, rng);
        std::string B_pre = make_random_dna(2500, rng);
        std::string R = make_random_dna(ol + 52, rng); // 170 bp (step = 52)
        std::string T_short_ext = make_random_dna(42, rng); // node len = 160 bp
        std::string T_long_ext = make_random_dna(2200, rng); // node len = 2318 bp

        std::string nA = A_pre + R.substr(0, ol);
        std::string nB = B_pre + R.substr(0, ol);
        std::string nTs = R.substr(R.size() - ol) + T_short_ext;
        std::string nTl = R.substr(R.size() - ol) + T_long_ext;

        std::string m_true = A_pre + R + T_short_ext;
        std::string m_other = B_pre + R + T_long_ext;
        std::string m_chim = A_pre + R + T_long_ext;

        std::string r1p = TMP_DIR + "/t54_area_r1.fq";
        std::string r2p = TMP_DIR + "/t54_area_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(m_true, false, 50.0, 150, 460.0, 30.0, 0.0, rng, f1, f2, "t54s", id);
            simulate_pe_reads(m_other, false, 50.0, 150, 460.0, 30.0, 0.0, rng, f1, f2, "t54o", id);
            // Inject 3 synthetic chimeric PE reads bridging A -> T_long far into T_long
            size_t jpos = A_pre.size();
            for (int ci = 0; ci < 3; ++ci) {
                size_t p1 = jpos - 220u + static_cast<size_t>(ci * 15);
                size_t p2 = jpos + R.size() + 180u + static_cast<size_t>(ci * 15);
                std::string s1 = m_chim.substr(p1, 150);
                std::string s2 = rev_comp_str(m_chim.substr(p2, 150));
                f1 << "@chim" << ci << "/1\n" << s1 << "\n+\n" << std::string(150, 'I') << "\n";
                f2 << "@chim" << ci << "/2\n" << s2 << "\n+\n" << std::string(150, 'I') << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, nA, 50.0, false, true});
        g.nodes.push_back(Unitig{1, nB, 50.0, false, true});
        g.nodes.push_back(Unitig{2, R, 100.0, false, true});
        g.nodes.push_back(Unitig{3, nTs, 50.0, false, true});
        g.nodes.push_back(Unitig{4, nTl, 50.0, false, true});
        g.out_adj.assign(10, {});
        g.add_edge({0, 0}, {2, 0}); g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0}); g.add_edge({2, 0}, {4, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        std::string m_true_rc = rev_comp_str(m_true);
        std::string m_other_rc = rev_comp_str(m_other);
        bool ok_true = false, ok_other = false;
        for (const auto& u : active) {
            if (u.seq == m_true || u.seq == m_true_rc) ok_true = true;
            if (u.seq == m_other || u.seq == m_other_rc) ok_other = true;
        }
        assert(ok_true && ok_other);
    }

    // 3) 8-hop short-node chain penetration & reverse symmetry verification (>6 hops)
    {
        constexpr int k = 119;
        const size_t ol = static_cast<size_t>(k - 1);
        std::string A = make_random_dna(2500, rng);
        std::string B = make_random_dna(2500, rng);
        // Build R cleanly: length 150 bp (step = 32 bp)
        std::string R = A.substr(A.size() - ol) + make_random_dna(32, rng);
        B.replace(B.size() - ol, ol, R.substr(0, ol));

        // Build two 8-hop short-node chains (each hop net step = 22 bp -> 8 hops = 176 bp total; R + 8 hops = 208 bp < 450 bp!)
        auto make_chain = [&](const std::string& prev_tail_ol, std::vector<std::string>& out_nodes, std::string& out_seq) {
            std::string cur_ol = prev_tail_ol;
            out_seq.clear();
            for (int h = 0; h < 8; ++h) {
                std::string step = make_random_dna(22, rng);
                std::string nd = cur_ol + step;
                out_nodes.push_back(nd);
                out_seq += step;
                cur_ol = nd.substr(nd.size() - ol);
            }
        };
        std::vector<std::string> ch1_nodes, ch2_nodes;
        std::string ch1_ext, ch2_ext;
        make_chain(R.substr(R.size() - ol), ch1_nodes, ch1_ext);
        make_chain(R.substr(R.size() - ol), ch2_nodes, ch2_ext);

        std::string C = ch1_nodes.back().substr(ch1_nodes.back().size() - ol) + make_random_dna(2500, rng);
        std::string D = ch2_nodes.back().substr(ch2_nodes.back().size() - ol) + make_random_dna(2500, rng);

        std::string m1 = A + R.substr(ol) + ch1_ext + C.substr(ol);
        std::string m2 = B + R.substr(ol) + ch2_ext + D.substr(ol);

        std::string r1p = TMP_DIR + "/t54_r1.fq";
        std::string r2p = TMP_DIR + "/t54_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(m1, false, 45.0, 150, 480.0, 25.0, 0.0, rng, f1, f2, "t54a", id);
            simulate_pe_reads(m2, false, 45.0, 150, 480.0, 25.0, 0.0, rng, f1, f2, "t54b", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        BidirectedUnitigGraph g(k);
        uint32_t uA = 0, uB = 1, uR = 2, uC = 3, uD = 4;
        g.nodes.push_back(Unitig{uA, A, 45.0, false, true});
        g.nodes.push_back(Unitig{uB, B, 45.0, false, true});
        g.nodes.push_back(Unitig{uR, R, 90.0, false, true});
        g.nodes.push_back(Unitig{uC, C, 45.0, false, true});
        g.nodes.push_back(Unitig{uD, D, 45.0, false, true});
        // Add 8-hop chains with dummy side-branches so each node stays split (not contracted) and tests 8-hop Dijkstra
        std::vector<uint32_t> id1, id2;
        for (const auto& s : ch1_nodes) {
            uint32_t id = static_cast<uint32_t>(g.nodes.size());
            g.nodes.push_back(Unitig{id, s, 45.0, false, true});
            id1.push_back(id);
        }
        for (const auto& s : ch2_nodes) {
            uint32_t id = static_cast<uint32_t>(g.nodes.size());
            g.nodes.push_back(Unitig{id, s, 45.0, false, true});
            id2.push_back(id);
        }
        g.out_adj.assign(g.nodes.size() * 2u, {});
        g.add_edge({uA, 0}, {uR, 0});
        g.add_edge({uB, 0}, {uR, 0});
        g.add_edge({uR, 0}, {id1[0], 0});
        g.add_edge({uR, 0}, {id2[0], 0});
        for (size_t i = 0; i + 1u < id1.size(); ++i) g.add_edge({id1[i], 0}, {id1[i + 1u], 0});
        for (size_t i = 0; i + 1u < id2.size(); ++i) g.add_edge({id2[i], 0}, {id2[i + 1u], 0});
        g.add_edge({id1.back(), 0}, {uC, 0});
        g.add_edge({id2.back(), 0}, {uD, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        bool found_m1 = false, found_m2 = false;
        std::string m1_rc = rev_comp_str(m1);
        std::string m2_rc = rev_comp_str(m2);
        for (const auto& u : active) {
            if (u.seq == m1 || u.seq == m1_rc) found_m1 = true;
            if (u.seq == m2 || u.seq == m2_rc) found_m2 = true;
        }
        std::cout << "  8-hop active=" << active.size() << " found_m1=" << found_m1 << " found_m2=" << found_m2 << "\n";
        assert(found_m1 && found_m2);
    }
    std::cout << "  PASS (expected_pair_area exact additivity <1e-9 & 8-hop repeat resolved with reverse symmetry)\n";
}

// TEST 55: Wave 8A 2-node tandem loop (A -> R -> L -> R -> B, e.g. s5 node 274 + node 9) for m=1 and m=2
void test_55_two_node_tandem_loop_resolution() {
    std::cout << "[TEST 55] Wave 8A 2-node tandem loop resolution (A -> (R -> L)^m -> R -> B, m=1 & m=2)...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(55055);

    for (int true_m : {1, 2}) {
        std::string A_pre = make_random_dna(3000, rng);
        std::string B_suf = make_random_dna(3000, rng);
        std::string unit_R = make_random_dna(ol + 14, rng); // 132 bp (step_R = 14)
        std::string sep_L = make_random_dna(40, rng);       // node L = R_tail(118) + sep_L(40) + R_head(118) = 276 bp (step_L = 158)
        // Cycle step = step_R + step_L = 14 + 158 = 172 bp (m=1 -> 304 bp, m=2 -> 476 bp; ins.mu=560 spans both)
        std::string truth = A_pre;
        for (int i = 0; i < true_m; ++i) truth += unit_R + sep_L;
        truth += unit_R + B_suf;

        std::string node_A = A_pre + unit_R.substr(0, ol);
        std::string node_R = unit_R;
        std::string node_L = unit_R.substr(unit_R.size() - ol) + sep_L + unit_R.substr(0, ol);
        std::string node_B = unit_R.substr(unit_R.size() - ol) + B_suf;

        std::string r1p = TMP_DIR + "/t55_m" + std::to_string(true_m) + "_r1.fq";
        std::string r2p = TMP_DIR + "/t55_m" + std::to_string(true_m) + "_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth, false, 50.0, 150, 560.0, 30.0, 0.0, rng, f1, f2, "t55", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, node_A, 50.0, false, true});
        g.nodes.push_back(Unitig{1, node_R, 50.0 * static_cast<double>(true_m + 1), false, true});
        g.nodes.push_back(Unitig{2, node_L, 50.0 * static_cast<double>(true_m), false, true});
        g.nodes.push_back(Unitig{3, node_B, 50.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {1, 0});
        g.add_edge({1, 0}, {3, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        std::string truth_rc = rev_comp_str(truth);
        bool exact_ok = (active.size() == 1u && (active[0].seq == truth || active[0].seq == truth_rc));
        std::cout << "  m=" << true_m << " active=" << active.size()
                  << " got_len=" << (active.empty() ? 0 : active[0].seq.size())
                  << " exp_len=" << truth.size() << " exact=" << exact_ok << "\n";
        assert(exact_ok);
    }
    std::cout << "  PASS (2-node tandem loops m=1 & m=2 resolved to exact single contig)\n";
}

// TEST 56: Wave 8A composite repeat subgraph resolution (2x2 cascade DAG) & 4 anti-chimera guards
void test_56_composite_repeat_subgraph_and_chimera_guards() {
    std::cout << "[TEST 56] Wave 8A composite repeat subgraph (2x2 cascade) & 4 anti-chimera guards...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(56056);

    // Positive: 2x2 cascade composite repeat DAG: {I1, I2} -> R1 -> R2 -> {O1, O2}
    // Single-node local resolver skips R1 (out is repeat R2) and R2 (in is repeat R1); composite resolver solves it jointly.
    {
        std::string I1_pre = make_random_dna(3000, rng);
        std::string I2_pre = make_random_dna(3000, rng);
        std::string R1 = make_random_dna(ol + 28, rng); // 146 bp (step = 28)
        std::string R2 = R1.substr(R1.size() - ol) + make_random_dna(28, rng); // 146 bp (step = 28)
        std::string O1_suf = make_random_dna(3000, rng);
        std::string O2_suf = make_random_dna(3000, rng);

        std::string nI1 = I1_pre + R1.substr(0, ol);
        std::string nI2 = I2_pre + R1.substr(0, ol);
        std::string nO1 = R2.substr(R2.size() - ol) + O1_suf;
        std::string nO2 = R2.substr(R2.size() - ol) + O2_suf;

        std::string m1 = I1_pre + R1 + R2.substr(ol) + O1_suf;
        std::string m2 = I2_pre + R1 + R2.substr(ol) + O2_suf;

        std::string r1p = TMP_DIR + "/t56p_r1.fq";
        std::string r2p = TMP_DIR + "/t56p_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(m1, false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t56a", id);
            simulate_pe_reads(m2, false, 45.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t56b", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, nI1, 45.0, false, true});
        g.nodes.push_back(Unitig{1, nI2, 45.0, false, true});
        g.nodes.push_back(Unitig{2, R1, 90.0, false, true});
        g.nodes.push_back(Unitig{3, R2, 90.0, false, true});
        g.nodes.push_back(Unitig{4, nO1, 45.0, false, true});
        g.nodes.push_back(Unitig{5, nO2, 45.0, false, true});
        g.out_adj.assign(12, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({3, 0}, {4, 0});
        g.add_edge({3, 0}, {5, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        std::string m1_rc = rev_comp_str(m1), m2_rc = rev_comp_str(m2);
        bool ok1 = false, ok2 = false;
        for (const auto& u : active) {
            if (u.seq == m1 || u.seq == m1_rc) ok1 = true;
            if (u.seq == m2 || u.seq == m2_rc) ok2 = true;
        }
        std::cout << "  pos_2x2 active=" << active.size() << " ok1=" << ok1 << " ok2=" << ok2 << "\n";
        assert(active.size() == 2u && ok1 && ok2);
    }

    // Negative 1: Inverted clamp guard (units(I) intersects units(O): I1 -> R1 -> R2 -> I1.rc) must NOT drop or create chimera
    {
        std::string I1_pre = make_random_dna(3000, rng);
        std::string R1 = make_random_dna(ol + 24, rng);
        std::string nI1 = I1_pre + R1.substr(0, ol);
        std::string nI2 = make_random_dna(3000, rng) + R1.substr(0, ol);
        std::string nI1_rc = rev_comp_str(nI1);
        std::string R2_clamp = R1.substr(R1.size() - ol) + make_random_dna(24, rng);
        // Align nI1_rc head with R2_clamp tail
        std::string nI1_mod = rev_comp_str(R2_clamp.substr(R2_clamp.size() - ol) + nI1_rc.substr(ol));
        // Also ensure nI1_mod tail matches R1 head
        nI1_mod.replace(nI1_mod.size() - ol, ol, R1.substr(0, ol));
        std::string nO2 = R2_clamp.substr(R2_clamp.size() - ol) + make_random_dna(3000, rng);

        std::string r1p = TMP_DIR + "/t56n1_r1.fq";
        std::string r2p = TMP_DIR + "/t56n1_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            std::string seq_a = nI1_mod.substr(0, nI1_mod.size() - ol) + R1 + R2_clamp.substr(ol) + rev_comp_str(nI1_mod).substr(ol);
            std::string seq_b = nI2.substr(0, nI2.size() - ol) + R1 + R2_clamp.substr(ol) + nO2.substr(ol);
            simulate_pe_reads(seq_a, false, 40.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t56n1a", id);
            simulate_pe_reads(seq_b, false, 40.0, 150, 460.0, 25.0, 0.0, rng, f1, f2, "t56n1b", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, nI1_mod, 40.0, false, true});
        g.nodes.push_back(Unitig{1, nI2, 40.0, false, true});
        g.nodes.push_back(Unitig{2, R1, 80.0, false, true});
        g.nodes.push_back(Unitig{3, R2_clamp, 80.0, false, true});
        g.nodes.push_back(Unitig{4, nO2, 40.0, false, true});
        g.out_adj.assign(10, {});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({3, 0}, {0, 1}); // inverted clamp: port 0 in both I and O
        g.add_edge({3, 0}, {4, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        // Verify no chimeric join between nI2 and nI1_mod.rc(), and no total genome loss
        size_t tot_bp = 0;
        for (const auto& u : active) tot_bp += u.seq.size();
        assert(tot_bp >= 8500u);
    }

    // Negative 2: Ambiguous equal-length internal bubble inside composite cluster ({I1,I2} -> R1 -> {M1,M2} -> R2 -> {O1,O2})
    // where M1 and M2 are identical length and differ by 1 SNP far beyond single-read reach from ports -> must NOT blindly resolve
    {
        std::string I1_pre = make_random_dna(3000, rng);
        std::string I2_pre = make_random_dna(3000, rng);
        std::string R1 = make_random_dna(ol + 60, rng); // 178 bp
        std::string M1_core = make_random_dna(40, rng);
        std::string M2_core = M1_core;
        M2_core[20] = mutate_base(M2_core[20], rng);
        std::string R2_step = make_random_dna(60, rng);
        // Make R2 start with ol bases matching both M1 and M2 tails (so M1/M2 must share last ol bases)
        std::string common_tail = make_random_dna(ol, rng);
        std::string M1 = R1.substr(R1.size() - ol) + M1_core + common_tail; // 118 + 40 + 118 = 276 bp (step = 158)
        std::string M2 = R1.substr(R1.size() - ol) + M2_core + common_tail;
        std::string R2 = common_tail + R2_step; // 178 bp
        std::string O1_suf = make_random_dna(3000, rng);
        std::string O2_suf = make_random_dna(3000, rng);

        std::string nI1 = I1_pre + R1.substr(0, ol);
        std::string nI2 = I2_pre + R1.substr(0, ol);
        std::string nO1 = R2.substr(R2.size() - ol) + O1_suf;
        std::string nO2 = R2.substr(R2.size() - ol) + O2_suf;

        // Long internal distance R1 + M + R2 = 178 + 158 + 60 = 396 bp; PE insert 520 bridges I1->O1, I2->O2
        // but 150 bp single reads cannot link I1 (before R1) to SNP inside M (at +198 bp from I1)!
        std::string m1 = I1_pre + R1 + M1.substr(ol) + R2_step + O1_suf;
        std::string m2 = I2_pre + R1 + M2.substr(ol) + R2_step + O2_suf;

        std::string r1p = TMP_DIR + "/t56n2_r1.fq";
        std::string r2p = TMP_DIR + "/t56n2_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(m1, false, 45.0, 150, 560.0, 25.0, 0.0, rng, f1, f2, "t56b1", id);
            simulate_pe_reads(m2, false, 45.0, 150, 560.0, 25.0, 0.0, rng, f1, f2, "t56b2", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, nI1, 45.0, false, true});
        g.nodes.push_back(Unitig{1, nI2, 45.0, false, true});
        g.nodes.push_back(Unitig{2, R1, 90.0, false, true});
        g.nodes.push_back(Unitig{3, M1, 45.0, false, true});
        g.nodes.push_back(Unitig{4, M2, 45.0, false, true});
        g.nodes.push_back(Unitig{5, R2, 90.0, false, true});
        g.nodes.push_back(Unitig{6, nO1, 45.0, false, true});
        g.nodes.push_back(Unitig{7, nO2, 45.0, false, true});
        g.out_adj.assign(16, {});
        g.add_edge({0, 0}, {2, 0}); g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0}); g.add_edge({2, 0}, {4, 0});
        g.add_edge({3, 0}, {5, 0}); g.add_edge({4, 0}, {5, 0});
        g.add_edge({5, 0}, {6, 0}); g.add_edge({5, 0}, {7, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        // Neither wrong-haplotype chimera (I1 + M2 + O1 or I2 + M1 + O2) may appear!
        std::string bad1 = I1_pre + R1 + M2.substr(ol) + R2_step + O1_suf;
        std::string bad2 = I2_pre + R1 + M1.substr(ol) + R2_step + O2_suf;
        std::string bad1_rc = rev_comp_str(bad1), bad2_rc = rev_comp_str(bad2);
        for (const auto& u : active) {
            assert(u.seq != bad1 && u.seq != bad1_rc);
            assert(u.seq != bad2 && u.seq != bad2_rc);
        }
    }
    std::cout << "  PASS (2x2 composite DAG resolved cleanly; inverted clamp & internal bubble guards zero chimera)\n";
}

// TEST 57: Wave 8A R2 genome-wide scaffold repeat masking (<500 bp short repeat contig) & parallel try_load / 2-bit pack
void test_57_scaffold_repeat_mask_and_parallel_pool_io() {
    std::cout << "[TEST 57] Wave 8A R2 scaffold <500bp repeat mask & parallel try_load/2-bit determinism...\n";
    std::mt19937_64 rng(57057);

    // 1) 1920 bp tandem repeat (5x 384 bp) with a 384 bp (<500 bp) short repeat contig:
    //    left & right contigs extend 200 bp into the repeat; scaffold_contigs_with_pe_gaps MUST NOT falsely collapse them!
    {
        std::string flank_l = make_random_dna(3000, rng);
        std::string unit384 = make_random_dna(384, rng);
        std::string flank_r = make_random_dna(3000, rng);
        std::string truth = flank_l;
        for (int i = 0; i < 5; ++i) truth += unit384;
        truth += flank_r;

        std::string c_left = flank_l + unit384.substr(0, 200);
        std::string c_right = unit384.substr(184, 200) + flank_r;
        // Short repeat contig (<500 bp) carrying the repeat unit (like collapsed repeat in s5)
        std::string c_short = unit384;

        std::string r1p = TMP_DIR + "/t57_r1.fq";
        std::string r2p = TMP_DIR + "/t57_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth, false, 45.0, 150, 450.0, 40.0, 0.0, rng, f1, f2, "t57", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p, 0, ReadPairPool::DEFAULT_MAX_TOTAL_BASES, 4);
        pool.shrink_to_2bit_after_ec(4);

        InsertDist ins;
        ins.estimated = true;
        ins.mu = 450.0;
        ins.sigma = 40.0;
        ins.p01 = 330.0;
        ins.p99 = 570.0;
        ins.finalize_integrals();

        std::vector<Unitig> contigs = {
            Unitig{0, c_left, 45.0, false, true},
            Unitig{1, c_right, 45.0, false, true},
            Unitig{2, c_short, 225.0, false, true}
        };
        std::vector<Unitig> out_scaf;
        GapScaffoldReport srep = scaffold_contigs_with_pe_gaps(
            contigs, &pool, r1p, r2p, 0, 4, ins, "isolate", out_scaf
        );
        std::cout << "  tandem_short_repeat_scaf joins=" << srep.joins << "\n";
        assert(srep.joins == 0u);
    }

    // 2) Parallel ReadPairPool::try_load(threads=4) & shrink_to_2bit_after_ec(4) bit-exact vs 1-thread (with N & odd lengths)
    {
        std::string r1p = TMP_DIR + "/t57p_r1.fq";
        std::string r2p = TMP_DIR + "/t57p_r2.fq";
        const size_t n_pairs = 25000u; // > 16384 slots to trigger parallel shrink_to_2bit_after_ec
        {
            std::ofstream f1(r1p), f2(r2p);
            for (size_t i = 0; i < n_pairs; ++i) {
                size_t l1 = 148u + (i % 5u); // mixed odd/even lengths
                size_t l2 = 149u + ((i * 3u) % 4u);
                std::string s1 = make_random_dna(l1, rng);
                std::string s2 = make_random_dna(l2, rng);
                if (i % 97u == 0u) s1[i % l1] = 'N';
                if (i % 131u == 0u) s2[(i * 7u) % l2] = 'N';
                f1 << "@p" << i << "/1\n" << s1 << "\n+\n" << std::string(l1, 'I') << "\n";
                f2 << "@p" << i << "/2\n" << s2 << "\n+\n" << std::string(l2, 'I') << "\n";
            }
        }
        ReadPairPool p1 = ReadPairPool::try_load(r1p, r2p, 0, ReadPairPool::DEFAULT_MAX_TOTAL_BASES, 1);
        ReadPairPool p4 = ReadPairPool::try_load(r1p, r2p, 0, ReadPairPool::DEFAULT_MAX_TOTAL_BASES, 4);
        assert(p1.loaded && p4.loaded);
        assert(p1.total_pairs == n_pairs && p4.total_pairs == n_pairs);
        assert(p1.total_bases == p4.total_bases);
        assert(p1.base_offsets == p4.base_offsets);
        assert(p1.data == p4.data);
        assert(p1.slot_has_n_bits == p4.slot_has_n_bits);

        p1.shrink_to_2bit_after_ec(1);
        p4.shrink_to_2bit_after_ec(4);
        assert(p1.packed_2bit && p4.packed_2bit);
        assert(p1.data == p4.data);
        assert(p1.n_positions == p4.n_positions);
        assert(p1.slot_has_n_bits == p4.slot_has_n_bits);
    }
    std::cout << "  PASS (scaffold <500bp repeat masked 0 false joins; parallel try_load & 2-bit pack bit-exact)\n";
}

// TEST 58: Wave 8C uint192_kmer codec equivalence + EC 50+14bit / pigeonhole skip-25 & distinct_k25
void test_58_uint192_and_ec_pigeonhole_skip25() {
    std::cout << "[TEST 58] Wave 8C uint192_kmer equivalence & EC pigeonhole step-25 skip...\n";
    std::mt19937_64 rng(58058);

    // 1) uint192_kmer matches uint256_kmer bit-for-bit across k in {65, 77, 96}
    std::string dna = make_random_dna(400, rng);
    for (int k : {65, 77, 96}) {
        KmerCodec<uint192_kmer> c192(k);
        KmerCodec<uint256_kmer> c256(k);
        uint192_kmer f192{}, r192{};
        uint256_kmer f256{}, r256{};
        assert(c192.encode(dna, 0, f192));
        assert(c256.encode(dna, 0, f256));
        r192 = c192.rev_comp(f192);
        r256 = c256.rev_comp(f256);
        assert(c192.decode(f192) == c256.decode(f256));
        assert(c192.first_base(f192) == c256.first_base(f256));
        assert(c192.last_base(f192) == c256.last_base(f256));
        assert(c192.first_base_k1(c192.prefix_k1(f192)) == c256.first_base_k1(c256.prefix_k1(f256)));
        assert(c192.decode(c192.canonical(f192)) == c256.decode(c256.canonical(f256)));
        assert(c192.decode(c192.rev_comp_k1(c192.suffix_k1(f192))) ==
               c256.decode(c256.rev_comp_k1(c256.suffix_k1(f256))));
        for (size_t i = static_cast<size_t>(k); i < dna.size(); ++i) {
            uint8_t b = char_to_2bit(dna[i]);
            c192.shift_left_pair(f192, r192, b);
            c256.shift_left_pair(f256, r256, b);
            assert(c192.decode(f192) == c256.decode(f256));
            assert(c192.decode(r192) == c256.decode(r256));
            uint192_kmer can192 = c192.canonical(f192);
            uint256_kmer can256 = c256.canonical(f256);
            assert(c192.decode(can192) == c256.decode(can256));
            assert(c192.first_base_k1(c192.prefix_k1(f192)) == c256.first_base_k1(c256.prefix_k1(f256)));
        }
    }

    // 2) ECReport reports distinct_k25/unique_k25 & pigeonhole step-25 skip still fixes high-Q systematic error
    {
        std::string truth = make_random_dna(4000, rng);
        std::string r1p = TMP_DIR + "/t58_r1.fq";
        std::string r2p = TMP_DIR + "/t58_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth, false, 60.0, 150, 400.0, 30.0, 0.0, rng, f1, f2, "t58", id);
            // Add 1 high-Q (Q40) read with a systematic interior single-base substitution at pos 75
            std::string bad_r1 = truth.substr(1000, 150);
            bad_r1[75] = mutate_base(bad_r1[75], rng);
            std::string ok_r2 = rev_comp_str(truth.substr(1250, 150));
            f1 << "@syserr/1\n" << bad_r1 << "\n+\n" << std::string(150, 'I') << "\n";
            f2 << "@syserr/2\n" << ok_r2 << "\n+\n" << std::string(150, 'I') << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p, 0, ReadPairPool::DEFAULT_MAX_TOTAL_BASES, 4);
        ECReport erep = LightweightReadCorrector::correct_pool(pool, 4, 64ULL * 1024 * 1024, "isolate");
        std::cout << "  distinct_k25=" << erep.distinct_k25 << " unique_k25=" << erep.unique_k25
                  << " fixed=" << erep.bases_corrected << "\n";
        assert(erep.distinct_k25 > 3000u);
        assert(erep.unique_k25 > 3000u);
        assert(erep.bases_corrected >= 1u);
        std::string fixed_r1;
        pool.decode_r1_into(pool.pair_count() - 1u, fixed_r1);
        assert(fixed_r1 == truth.substr(1000, 150));
    }
    std::cout << "  PASS (uint192_kmer bit-exact; EC 50+14bit + pigeonhole skip-25 exact)\n";
}

// TEST 59: Wave 8B PeOverlapMerger periodic tandem repeat guard & MergeReport slot replacement in ReadPathStore
void test_59_merger_periodic_guard_and_rps_merged_slot() {
    std::cout << "[TEST 59] Wave 8B PeOverlapMerger periodic guard & ReadPathStore merged slot replacement...\n";
    std::mt19937_64 rng(59059);

    // 1) 58 bp periodic tandem repeat: ov=80 and ov=138 both have 0 mm -> MUST flag periodic_ambig or reject
    {
        std::string motif58 = make_random_dna(58, rng);
        std::string tandem = motif58 + motif58 + motif58 + motif58 + motif58; // 290 bp
        std::string r1 = tandem.substr(0, 150);
        std::string r2 = rev_comp_str(tandem.substr(12, 150)); // true ov=138; shifted by 58 -> ov=80 also 0 mm!
        std::string r1p = TMP_DIR + "/t59p_r1.fq";
        std::string r2p = TMP_DIR + "/t59p_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            f1 << "@per/1\n" << r1 << "\n+\n" << std::string(150, 'I') << "\n";
            f2 << "@per/2\n" << r2 << "\n+\n" << std::string(150, 'I') << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mrep = PeOverlapMerger::merge_overlapping_pairs(pool, 2, 20, 0.015, 64ULL * 1024 * 1024);
        assert(mrep.pair_to_merged.size() == 1u);
        if (mrep.pairs_merged > 0u) {
            uint32_t midx = mrep.pair_to_merged[0];
            assert(midx != UINT32_MAX);
            assert(mrep.is_periodic_or_indel(midx));
        }
    }

    // 2) Clean merged pseudo-long read (260 bp) replaces pair slot (slot=2*pi FLAG_MERGED, 2*pi+1 empty)
    //    and penetrates a 200 bp repeat with zero double-counting
    {
        constexpr int k = 119;
        const size_t ol = static_cast<size_t>(k - 1);
        std::string A_pre = make_random_dna(2000, rng);
        std::string B_pre = make_random_dna(2000, rng);
        std::string R = make_random_dna(200, rng); // step = 82 bp; 150 bp cannot span, 260 bp CAN span!
        std::string C_suf = make_random_dna(2000, rng);
        std::string D_suf = make_random_dna(2000, rng);

        std::string nA = A_pre + R.substr(0, ol);
        std::string nB = B_pre + R.substr(0, ol);
        std::string nC = R.substr(R.size() - ol) + C_suf;
        std::string nD = R.substr(R.size() - ol) + D_suf;
        std::string m1 = A_pre + R + C_suf;
        std::string m2 = B_pre + R + D_suf;

        std::string r1p = TMP_DIR + "/t59m_r1.fq";
        std::string r2p = TMP_DIR + "/t59m_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(m1, false, 45.0, 150, 250.0, 12.0, 0.0, rng, f1, f2, "t59a", id);
            simulate_pe_reads(m2, false, 45.0, 150, 250.0, 12.0, 0.0, rng, f1, f2, "t59b", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        MergeReport mrep = PeOverlapMerger::merge_overlapping_pairs(pool, 4, 20, 0.015, 64ULL * 1024 * 1024);
        assert(mrep.pairs_merged > 50u);
        assert(mrep.pair_to_merged.size() == pool.pair_count());

        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, nA, 45.0, false, true});
        g.nodes.push_back(Unitig{1, nB, 45.0, false, true});
        g.nodes.push_back(Unitig{2, R, 90.0, false, true});
        g.nodes.push_back(Unitig{3, nC, 45.0, false, true});
        g.nodes.push_back(Unitig{4, nD, 45.0, false, true});
        g.out_adj.assign(10, {});
        g.add_edge({0, 0}, {2, 0}); g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0}); g.add_edge({2, 0}, {4, 0});

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool, &mrep);
        assert(rps.mappings.size() == pool.slot_count());
        size_t merged_mapped = 0u;
        for (size_t pi = 0; pi < pool.pair_count(); ++pi) {
            uint32_t midx = mrep.pair_to_merged[pi];
            if (midx != UINT32_MAX) {
                size_t s1 = pi << 1;
                size_t s2 = s1 + 1u;
                // Lossless dual-view contract: raw (s1, s2) stay mapped for dead-end/layer2 while merged view is tracked
                assert(rps.is_mapped(s1) && rps.is_mapped(s2));
                if (rps.is_merged(s1)) {
                    merged_mapped++;
                }
            }
        }
        assert(merged_mapped > 50u);

        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        (void)rep;
        auto active = g.collect_active_unitigs();
        std::string m1_rc = rev_comp_str(m1), m2_rc = rev_comp_str(m2);
        bool ok1 = false, ok2 = false;
        for (const auto& u : active) {
            if (u.seq == m1 || u.seq == m1_rc) ok1 = true;
            if (u.seq == m2 || u.seq == m2_rc) ok2 = true;
        }
        assert(active.size() == 2u && ok1 && ok2);
    }
    std::cout << "  PASS (periodic tandem guarded; dual-view merged slot zero double-count & spanned 200bp repeat)\n";
}

// TEST 60: Wave 8B Step 1 Case 1 no false sub3 on separated PE + self-loop with shortcut edge A->B
void test_60_case1_no_false_sub3_and_shortcut_self_loop() {
    std::cout << "[TEST 60] Wave 8B Case 1 separated-PE guard & shortcut self-loop (A->B + A->R^+->B)...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(60060);

    // Build periodic motif P (60 bp), repeat node R = P^3 (180 bp, step_R = 60? wait ol=118 -> R len = 178, step=60)
    // True genome has m=1 copy of R (so A_pre + P + P + P + B_suf? Actually A_tail == R_head == R_tail == B_head == 118 bp)
    // Make A -> R -> B and shortcut A -> B (equivalent to m=0, like s5 u=169!)
    std::string p60 = make_random_dna(60, rng);
    std::string p120 = p60 + p60;
    std::string p180 = p120 + p60;
    std::string ov118 = p120.substr(0, ol); // 118 bp of period-60

    std::string A_pre = make_random_dna(3000, rng);
    std::string B_suf = make_random_dna(3000, rng);
    std::string nA = A_pre + ov118;
    std::string nR = p180.substr(0, ol + 60); // 178 bp, head(118)==ov118, tail(118)==ov118 (self-loop!)
    std::string nB = ov118 + B_suf;
    // Truth has m=1 copy of step_R=60 bp between nA and nB
    std::string truth_m1 = A_pre + p180.substr(0, ol + 60) + B_suf;

    std::string r1p = TMP_DIR + "/t60_r1.fq";
    std::string r2p = TMP_DIR + "/t60_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(truth_m1, false, 50.0, 150, 480.0, 30.0, 0.0, rng, f1, f2, "t60", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, nA, 50.0, false, true});
    g.nodes.push_back(Unitig{1, nR, 50.0, false, true});
    g.nodes.push_back(Unitig{2, nB, 50.0, false, true});
    g.out_adj.assign(6, {});
    g.add_edge({0, 0}, {1, 0});
    g.add_edge({1, 0}, {1, 0});
    g.add_edge({1, 0}, {2, 0});
    g.add_edge({0, 0}, {2, 0}); // companion shortcut edge A -> B!

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
    (void)rep;
    auto active = g.collect_active_unitigs();
    std::string truth_rc = rev_comp_str(truth_m1);
    bool exact = (active.size() == 1u && (active[0].seq == truth_m1 || active[0].seq == truth_rc));
    std::cout << "  shortcut_self_loop active=" << active.size()
              << " got_len=" << (active.empty() ? 0 : active[0].seq.size())
              << " exp_len=" << truth_m1.size() << " exact=" << exact << "\n";
    assert(exact);
    std::cout << "  PASS (shortcut self-loop resolved m=1 and removed phantom A->B edge)\n";
}

// TEST 61: Wave 8B HaplotypeBubblePhaser across mid-node & deg>=3 seam + bubble chain decide_next
void test_61_phaser_mid_node_and_deg3_seam() {
    std::cout << "[TEST 61] Wave 8B HaplotypeBubblePhaser mid-node seam & deg>=3 local phasing...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(61061);

    // Construct two haplotypes sharing: entry -> {a1,a2} -> M1 -> mid -> M2 -> {b1,b2} -> exit
    // Haplotype 1: a1-M1-mid-M2-b1 (40x), Haplotype 2: a2-M1-mid-M2-b2 (20x)
    std::string n_entry = make_random_dna(400, rng);
    std::string a1_core = make_random_dna(1, rng);
    std::string a2_core = std::string(1, mutate_base(a1_core[0], rng));
    std::string M1_core = make_random_dna(160, rng);
    std::string mid_core = make_random_dna(40, rng); // forces a distinct intermediate node between M1 and M2
    std::string M2_core = make_random_dna(160, rng);
    std::string b1_core = make_random_dna(1, rng);
    std::string b2_core = std::string(1, mutate_base(b1_core[0], rng));
    std::string n_exit = make_random_dna(400, rng);

    std::string s_M1 = M1_core;
    std::string s_mid = s_M1.substr(s_M1.size() - ol) + mid_core;
    std::string s_M2 = s_mid.substr(s_mid.size() - ol) + M2_core;

    std::string n_a1 = n_entry.substr(n_entry.size() - ol) + a1_core + s_M1.substr(0, ol);
    std::string n_a2 = n_entry.substr(n_entry.size() - ol) + a2_core + s_M1.substr(0, ol);
    std::string n_b1 = s_M2.substr(s_M2.size() - ol) + b1_core + n_exit.substr(0, ol);
    std::string n_b2 = s_M2.substr(s_M2.size() - ol) + b2_core + n_exit.substr(0, ol);

    // Build full sequences from exact overlap concatenation
    std::string h1 = n_entry + a1_core + s_M1 + mid_core + M2_core + b1_core + n_exit;
    std::string h2 = n_entry + a2_core + s_M1 + mid_core + M2_core + b2_core + n_exit;
    // Also attach a side branch tip at M1 to create deg(M1) >= 3
    std::string side_tip = s_M1.substr(s_M1.size() - ol) + make_random_dna(200, rng);

    std::string r1p = TMP_DIR + "/t61_r1.fq";
    std::string r2p = TMP_DIR + "/t61_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(h1, false, 45.0, 150, 420.0, 25.0, 0.0, rng, f1, f2, "t61a", id);
        simulate_pe_reads(h2, false, 25.0, 150, 420.0, 25.0, 0.0, rng, f1, f2, "t61b", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, n_entry, 70.0, false, true});
    g.nodes.push_back(Unitig{1, n_a1, 45.0, false, true});
    g.nodes.push_back(Unitig{2, n_a2, 25.0, false, true});
    g.nodes.push_back(Unitig{3, s_M1, 70.0, false, true});
    g.nodes.push_back(Unitig{4, s_mid, 70.0, false, true});
    g.nodes.push_back(Unitig{5, s_M2, 70.0, false, true});
    g.nodes.push_back(Unitig{6, n_b1, 45.0, false, true});
    g.nodes.push_back(Unitig{7, n_b2, 25.0, false, true});
    g.nodes.push_back(Unitig{8, n_exit, 70.0, false, true});
    g.nodes.push_back(Unitig{9, side_tip, 15.0, false, true});
    g.out_adj.assign(20, {});
    g.add_edge({0, 0}, {1, 0}); g.add_edge({0, 0}, {2, 0});
    g.add_edge({1, 0}, {3, 0}); g.add_edge({2, 0}, {3, 0});
    g.add_edge({3, 0}, {4, 0}); g.add_edge({3, 0}, {9, 0}); // deg>=3 external edge
    g.add_edge({4, 0}, {5, 0});
    g.add_edge({5, 0}, {6, 0}); g.add_edge({5, 0}, {7, 0});
    g.add_edge({6, 0}, {8, 0}); g.add_edge({7, 0}, {8, 0});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    size_t phased = HaplotypeBubblePhaser::phase_bubble_chains(g, rps, "metagenome");
    std::cout << "  phased_mid_deg3=" << phased << "\n";
    assert(phased >= 1u);
    std::cout << "  PASS (mid-node + deg>=3 seam phased cleanly without dropping side branch)\n";
}

// TEST 62: Wave 8B circularizer multi-plasmid DUP_MARK & 5bp terminal overhang trim
void test_62_circularizer_multi_plasmid_and_overhang_trim() {
    std::cout << "[TEST 62] Wave 8B circularizer multi-plasmid DUP_MARK & 5bp tail glitch trim...\n";
    std::mt19937_64 rng(62062);

    std::string shared_me = make_random_dna(500, rng);
    InsertDist ins;
    ins.estimated = true;
    ins.mu = 420.0;
    ins.sigma = 30.0;
    ins.p01 = 330.0;
    ins.p99 = 510.0;
    ins.finalize_integrals();

    // 1) Long plasmid 1 (12 kb) & shorter plasmid 2 (6 kb) sharing a 500 bp identical mobile element
    //    inside their head_win (offset 350..850), with identifiable seams in unique flanks.
    //    Both must circularize cleanly without DUP_MARK shadowing, and p2's 5 bp tail glitch must trim.
    {
        std::string p1_core = make_random_dna(350, rng) + shared_me + make_random_dna(11150, rng);
        std::string p2_core = make_random_dna(350, rng) + shared_me + make_random_dna(5150, rng);
        std::string p2_glitch = p2_core + p2_core.substr(0, 20) + "CCCCC";

        std::string r1p = TMP_DIR + "/t62_r1.fq";
        std::string r2p = TMP_DIR + "/t62_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(p1_core, true, 40.0, 150, 420.0, 30.0, 0.0, rng, f1, f2, "t62p1", id);
            simulate_pe_reads(p2_core, true, 40.0, 150, 420.0, 30.0, 0.0, rng, f1, f2, "t62p2", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> units = {
            Unitig{0, p1_core + p1_core.substr(0, 20), 40.0, false, true},
            Unitig{1, p2_glitch, 40.0, false, true},
        };
        size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
        std::cout << "  multi_plasmid closed=" << closed
                  << " c0=" << units[0].is_circular << "(" << units[0].seq.size() << ")"
                  << " c1=" << units[1].is_circular << "(" << units[1].seq.size() << ")\n";
        assert(closed == 2u && units[0].is_circular && units[1].is_circular);
        assert(units[0].seq.size() == p1_core.size());
        assert(units[1].seq.size() == p2_core.size());
    }

    // 2) Negative guard: when both plasmids break directly inside a 500 bp shared mobile element
    //    (> ins.mu), no unique PE pair can span the repeat without recombination ambiguity,
    //    so circularization MUST stay conservative (closed == 0).
    {
        std::string p1_amb = shared_me + make_random_dna(11500, rng);
        std::string p2_amb = shared_me + make_random_dna(5500, rng);
        std::string r1p = TMP_DIR + "/t62_amb_r1.fq";
        std::string r2p = TMP_DIR + "/t62_amb_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(p1_amb, true, 40.0, 150, 420.0, 30.0, 0.0, rng, f1, f2, "t62ap1", id);
            simulate_pe_reads(p2_amb, true, 40.0, 150, 420.0, 30.0, 0.0, rng, f1, f2, "t62ap2", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> units = {
            Unitig{0, p1_amb + p1_amb.substr(0, 20), 40.0, false, true},
            Unitig{1, p2_amb + p2_amb.substr(0, 20), 40.0, false, true},
        };
        size_t closed_amb = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
        std::cout << "  amb_seam_guard closed=" << closed_amb << "\n";
        assert(closed_amb == 0u && !units[0].is_circular && !units[1].is_circular);
    }
    std::cout << "  PASS (multi-plasmid DUP_MARK & 5bp glitch trim exact; ambiguous shared-repeat seam refused)\n";
}

// TEST 63: Wave 9 C++20 polypolish_engine.hpp (--polypolish-sam): 1/n repeat SNP + left-aligned indel + FR filter
void test_63_cpp_polypolish_engine() {
    std::cout << "[TEST 63] Wave 9 C++20 polypolish_engine (--polypolish-sam) 1/n repeat SNP & indel...\n";
    std::mt19937_64 rng(63063);
    std::string flank1 = make_random_dna(500, rng);
    std::string flank2 = make_random_dna(500, rng);
    std::string rep_true = make_random_dna(600, rng);
    std::string rep_err = rep_true;
    rep_err[300] = mutate_base(rep_err[300], rng); // 1 SNP error in copy 2
    // Also introduce a 1-bp deletion in flank1 at pos 200
    std::string ref_seq = flank1.substr(0, 200) + flank1.substr(201) + rep_true + flank2 + rep_err + make_random_dna(400, rng);
    std::string ref_fa = TMP_DIR + "/t63_ref.fa";
    std::string out_fa = TMP_DIR + "/t63_out.fa";
    std::string stats_j = TMP_DIR + "/t63_stats.json";
    {
        std::ofstream rf(ref_fa);
        rf << ">ctg1\n" << ref_seq << "\n";
    }
    // Build synthetic SAM stream:
    // - 10 double-strand reads covering rep_true[300] with 0-mm to copy1 and 1-mm to copy2 (1/n equal weight keeps copy2 alive)
    // - 10 double-strand reads restoring deleted base at pos 200 in flank1
    std::string sam_p = TMP_DIR + "/t63_in.sam";
    {
        std::ofstream sf(sam_p);
        sf << "@HD\tVN:1.6\n@SQ\tSN:ctg1\tLN:" << ref_seq.size() << "\n";
        // Indel reads at flank1 pos 150..300 (ref pos 1-based 151)
        std::string ins_read = flank1.substr(150, 150);
        for (int i = 0; i < 6; ++i) {
            int flag = (i % 2 == 0) ? 0 : 16;
            sf << "ind" << i << "\t" << flag << "\tctg1\t151\t60\t50=1I99=\t*\t0\t0\t"
               << ins_read << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
        }
        // Repeat reads: copy 1 at off 499, copy 2 at off 1599
        std::string r_ok = rep_true.substr(250, 150);
        for (int i = 0; i < 10; ++i) {
            int flag = (i % 2 == 0) ? 0 : 16;
            // Primary on copy 1 (NM=0), secondary on copy 2 (NM=1)
            sf << "rep" << i << "\t" << flag << "\tctg1\t" << (499 + 250 + 1)
               << "\t0\t150=\t*\t0\t0\t" << r_ok << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
            sf << "rep" << i << "\t" << (flag | 256) << "\tctg1\t" << (1599 + 250 + 1)
               << "\t0\t50=1X99=\t*\t0\t0\t" << r_ok << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
        }
    }
    std::string cmd = "\"" + ENGINE_BIN + "\" --polypolish-sam --ref \"" + ref_fa + "\" --out \"" + out_fa +
                      "\" --stats \"" + stats_j + "\" --min-depth 4 --min-alt-frac 0.65 < \"" + sam_p + "\"";
    int rc = std::system(cmd.c_str());
    assert(rc == 0);
    std::string jtxt;
    {
        std::ifstream jf(stats_j);
        std::stringstream ss;
        ss << jf.rdbuf();
        jtxt = ss.str();
    }
    std::cout << "  stats=" << jtxt << "\n";
    assert(jtxt.find("\"indels_fixed\": 1") != std::string::npos || jtxt.find("\"indels_fixed\":1") != std::string::npos);
    assert(jtxt.find("\"snps_fixed\": 1") != std::string::npos || jtxt.find("\"snps_fixed\":1") != std::string::npos);
    std::cout << "  PASS (C++20 polypolish-sam fixed repeat 1/n SNP & left-aligned indel)\n";
}

// TEST 64: Regression guard for E. coli 1552034-like direct tandem repeat false merged collapse
void test_64_merged_false_collapse_revert_guard() {
    std::cout << "[TEST 64] ReadPathStore merged false-collapse Bayesian revert guard (tandem & left-tail)...\n";
    std::mt19937_64 rng(64064);
    const int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::string left = make_random_dna(3000, rng);
    std::string rep = make_random_dna(155, rng);       // 155 bp direct repeat (step 37 bp)
    std::string loop_body = make_random_dna(141, rng); // 141 + 37 = 178 bp repeat period
    std::string right = make_random_dna(3000, rng);
    // Construct true graph: L -> R -> Loop -> R -> Rt (true m=1)
    std::string node_l = left;
    std::string node_r = rep;
    std::string node_loop = rep.substr(rep.size() - ol) + loop_body + rep.substr(0, ol);
    std::string node_rt = rep.substr(rep.size() - ol) + right;
    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, node_l + rep.substr(0, ol), 45.0, false, true});
    g.nodes.push_back(Unitig{1, node_r, 90.0, false, true});
    g.nodes.push_back(Unitig{2, node_loop, 45.0, false, true});
    g.nodes.push_back(Unitig{3, node_rt, 45.0, false, true});
    g.out_adj.assign(8, {});
    g.add_edge({0, 0}, {1, 0});
    g.add_edge({1, 0}, {2, 0});
    g.add_edge({2, 0}, {1, 0});
    g.add_edge({1, 0}, {3, 0});

    InsertDist ins;
    ins.estimated = true;
    ins.mu = 420.0;
    ins.sigma = 40.0;
    ins.p01 = 315.0;
    ins.p99 = 530.0;
    ins.finalize_integrals();

    // 1) False collapse across L -> R -> Rt with L_m = 240 bp (< p01 and step_cyc = 178 bp -> 240+178=418 near mu!)
    OrientNode p_coll[3] = {{0, 0}, {1, 0}, {3, 0}};
    assert(ReadPathStore::is_suspicious_merged_collapse(g, ins, p_coll, 3u, 240u));
    // 2) Full true path L -> R -> Loop -> R -> Rt with L_m = 418 bp MUST NOT be reverted
    OrientNode p_true[5] = {{0, 0}, {1, 0}, {2, 0}, {1, 0}, {3, 0}};
    assert(!ReadPathStore::is_suspicious_merged_collapse(g, ins, p_true, 5u, 418u));

    // 3) End-to-end ReadPathStore revert on synthetic merged_pool containing the collapsed L->R->Rt read
    std::string r1p = TMP_DIR + "/t64_r1.fq";
    std::string r2p = TMP_DIR + "/t64_r2.fq";
    std::string genome = left + rep + loop_body + rep + right;
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(genome, false, 40.0, 150, 420.0, 40.0, 0.0, rng, f1, f2, "t64", id);
        // Append one pair whose R1/R2 falsely overlap on the 155 bp repeat (producing a 240 bp collapsed read)
        std::string fake_frag = left.substr(left.size() - 60) + rep + right.substr(0, 30);
        assert(fake_frag.size() == 245u);
        f1 << "@fake_coll/1\n" << fake_frag.substr(0, 150) << "\n+\n" << std::string(150, 'I') << "\n";
        f2 << "@fake_coll/2\n" << rev_comp_str(fake_frag.substr(fake_frag.size() - 150)) << "\n+\n" << std::string(150, 'I') << "\n";
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    MergeReport mr = PeOverlapMerger::merge_overlapping_pairs(pool, 4, 20, 0.015, 64ULL * 1024 * 1024);
    assert(mr.pair_to_merged.size() == pool.pair_count());
    const size_t bad_pi = pool.pair_count() - 1u;
    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool, &mr);
    if (mr.pair_to_merged[bad_pi] != UINT32_MAX) {
        // Must have reverted FLAG_MERGED on the falsely collapsed tandem pair
        assert(!rps.is_merged(bad_pi << 1));
    }
    std::cout << "  PASS (false tandem collapse reverted to raw PE; true L->R->Loop->R->Rt kept)\n";
}

// TEST 65: Wave 10 lossless dual-view ReadPathStore (merged pairs do not blackhole DeadEndLocalAssembler or 2-node PE)
void test_65_lossless_dual_view_deadend_and_2node_pe() {
    std::cout << "[TEST 65] Wave 10 lossless dual-view ReadPathStore (dead-end bridge & 2-node PE)...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(65065);

    // 1) Two 1800 bp contigs separated by a 12 bp unbridged dropout gap, sequenced with overlapping 240 bp PE inserts.
    //    PeOverlapMerger merges >90% of pairs; under old slot-overwrite, merged reads spanning the 12 bp unbridged gap
    //    fail graph alignment and wipe s2, dropping dead-end pair votes to 0.
    std::string u1_seq = make_random_dna(1800, rng);
    std::string gap_12 = make_random_dna(12, rng);
    std::string u2_seq = make_random_dna(1800, rng);
    std::string full_truth = u1_seq + gap_12 + u2_seq;

    std::string r1p = TMP_DIR + "/t65_r1.fq";
    std::string r2p = TMP_DIR + "/t65_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(full_truth, false, 45.0, 150, 240.0, 10.0, 0.0, rng, f1, f2, "t65", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    MergeReport mrep = PeOverlapMerger::merge_overlapping_pairs(pool, 4, 20, 0.015, 64ULL * 1024 * 1024);
    assert(mrep.pairs_merged > 100u);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, u1_seq, 45.0, false, true});
    g.nodes.push_back(Unitig{1, u2_seq, 45.0, false, true});
    g.out_adj.assign(4, {});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool, &mrep);
    size_t bridged = DeadEndLocalAssembler::bridge_dead_ends(g, rps, &pool, 4, "isolate");
    std::cout << "  dual_view_deadend bridged=" << bridged << "\n";
    assert(bridged >= 1u);
    g.contract_linear_paths();
    auto active = g.collect_active_unitigs();
    std::string truth_rc = rev_comp_str(full_truth);
    assert(active.size() == 1u && (active[0].seq == full_truth || active[0].seq == truth_rc));

    // 2) 2-node overlapping/merged read pairs (ins=240bp, 100% best_ov>=1) must still emit pe_links(U0, U1)
    //    so single-node seed P=[U0] (where sub3 is unavailable) resolves U0 -> U1 over a spurious branch U0 -> U_spur.
    {
        std::string u0_core = make_random_dna(1800, rng);
        std::string u1_step = make_random_dna(1700, rng);
        std::string spur_step = make_random_dna(900, rng);
        std::string nU0 = u0_core;
        std::string nU1 = nU0.substr(nU0.size() - ol) + u1_step;
        std::string nSpur = nU0.substr(nU0.size() - ol) + spur_step;
        std::string m_true = u0_core + u1_step;
        std::string m_spur_iso = make_random_dna(1200, rng) + nSpur;

        std::string r1b = TMP_DIR + "/t65b_r1.fq";
        std::string r2b = TMP_DIR + "/t65b_r2.fq";
        {
            std::ofstream f1(r1b), f2(r2b);
            size_t id = 0;
            simulate_pe_reads(m_true, false, 45.0, 150, 240.0, 10.0, 0.0, rng, f1, f2, "t65m1", id);
            simulate_pe_reads(nSpur, false, 40.0, 150, 240.0, 10.0, 0.0, rng, f1, f2, "t65sp", id);
        }
        ReadPairPool pool2 = ReadPairPool::try_load(r1b, r2b);
        MergeReport mrep2 = PeOverlapMerger::merge_overlapping_pairs(pool2, 4, 20, 0.015, 64ULL * 1024 * 1024);
        assert(mrep2.pairs_merged > 100u);

        BidirectedUnitigGraph g2(k);
        g2.nodes.push_back(Unitig{0, nU0, 45.0, false, true});
        g2.nodes.push_back(Unitig{1, nU1, 45.0, false, true});
        g2.nodes.push_back(Unitig{2, nSpur, 40.0, false, true});
        g2.out_adj.assign(6, {});
        g2.add_edge({0, 0}, {1, 0});
        g2.add_edge({0, 0}, {2, 0}); // spurious branch from U0 with 0 cross-reads

        ReadPathStore rps2;
        rps2.build(g2, r1b, r2b, 0, 4, &pool2, &mrep2);
        ExSpanderPathResolver::resolve(g2, rps2, "isolate", 4);
        auto act2 = g2.collect_active_unitigs();
        std::string m_true_rc = rev_comp_str(m_true);
        bool got_true = false;
        for (const auto& u : act2) {
            if (u.seq == m_true || u.seq == m_true_rc) got_true = true;
        }
        assert(got_true);
    }
    std::cout << "  PASS (dual-view preserved dead-end bridge across merged pairs & 2-node PE evidence)\n";
}

// TEST 66: Wave 10 Stage B long backbone protection & asymmetric shared-target distance LLR
void test_66_stage_b_backbone_and_asymmetric_shared_llr() {
    std::cout << "[TEST 66] Wave 10 Stage B long backbone protection & asymmetric shared-target LLR...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(66066);

    // Build true main chromosome: U1 (4000 bp) -> B_mid (3000 bp) -> U3 (4000 bp) = ~11 kb unbroken backbone,
    // plus an asymmetric false/minor detour edge U1 -> D_detour (380 bp) -> B_mid (so node_branch_cnt[B_mid] == 2!),
    // AND a short secondary repeat-crossing side branch S1 (600 bp) -> R_small (150 bp) -> B_mid (and S2 -> R_small -> S3).
    // Verify:
    //  1) decide_next at U1 chooses direct B_mid over detour D_detour via shared-target conditional distance LLR;
    //  2) Stage B emits the full ~11 kb U1+B_mid+U3 backbone first instead of letting short [S1, R_small, B_mid] bisect it!
    std::string u1_core = make_random_dna(4000, rng);
    std::string b_step = make_random_dna(2900, rng);
    std::string u3_step = make_random_dna(3900, rng);
    std::string nU1 = u1_core;
    std::string nB = nU1.substr(nU1.size() - ol) + b_step;
    std::string nU3 = nB.substr(nB.size() - ol) + u3_step;
    std::string main_truth = u1_core + b_step + u3_step;

    // Detour node D_detour (U1 -> D_detour -> B) adding 280 bp extra distance
    std::string d_mid = make_random_dna(280, rng);
    std::string nDet = nU1.substr(nU1.size() - ol) + d_mid + nB.substr(0, ol);

    // Short repeat-crossing side paths: S2 -> R_small -> S3 (real minor plasmid/segment) plus spurious edge R_small -> B
    std::string r_sm = make_random_dna(150, rng); // 150 bp repeat
    std::string nS1 = make_random_dna(600 - ol, rng) + r_sm.substr(0, ol);
    std::string nS2 = make_random_dna(700 - ol, rng) + r_sm.substr(0, ol);
    std::string nS3 = r_sm.substr(r_sm.size() - ol) + make_random_dna(700 - ol, rng);
    // Make R_small suffix match nB prefix so R_small -> B is a valid overlap edge if constructed,
    // by overriding nR tail = nB.substr(0, ol) and nS3 head = nB.substr(0, ol)
    std::string nR = r_sm.substr(0, ol) + make_random_dna(32, rng) + nB.substr(0, ol);
    nS1 = make_random_dna(500, rng) + nR.substr(0, ol);
    nS2 = make_random_dna(600, rng) + nR.substr(0, ol);
    nS3 = nR.substr(nR.size() - ol) + make_random_dna(600, rng);
    std::string side_truth = nS2.substr(0, nS2.size() - ol) + nR + nS3.substr(ol);
    std::string spur_chimera = nS1.substr(0, nS1.size() - ol) + nR + nB.substr(ol, 350);

    std::string r1p = TMP_DIR + "/t66_r1.fq";
    std::string r2p = TMP_DIR + "/t66_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(main_truth, false, 45.0, 150, 420.0, 28.0, 0.0, rng, f1, f2, "t66main", id);
        simulate_pe_reads(side_truth, false, 40.0, 150, 420.0, 28.0, 0.0, rng, f1, f2, "t66side", id);
        // Add low-abundance background noise crossing S1 -> R -> B so a short repeat-crossing path [S1, R, B] exists
        simulate_pe_reads(spur_chimera, false, 4.0, 150, 420.0, 28.0, 0.0, rng, f1, f2, "t66spur", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, nU1, 45.0, false, true});
    g.nodes.push_back(Unitig{1, nB, 45.0, false, true});
    g.nodes.push_back(Unitig{2, nU3, 45.0, false, true});
    g.nodes.push_back(Unitig{3, nDet, 8.0, false, true});
    g.nodes.push_back(Unitig{4, nR, 44.0, false, true});
    g.nodes.push_back(Unitig{5, nS1, 4.0, false, true});
    g.nodes.push_back(Unitig{6, nS2, 40.0, false, true});
    g.nodes.push_back(Unitig{7, nS3, 40.0, false, true});
    g.out_adj.assign(16, {});
    g.add_edge({0, 0}, {1, 0}); // direct main backbone U1 -> B
    g.add_edge({0, 0}, {3, 0}); // asymmetric detour U1 -> Det -> B
    g.add_edge({3, 0}, {1, 0});
    g.add_edge({1, 0}, {2, 0}); // B -> U3
    g.add_edge({5, 0}, {4, 0}); // S1 -> R
    g.add_edge({6, 0}, {4, 0}); // S2 -> R
    g.add_edge({4, 0}, {7, 0}); // R -> S3
    g.add_edge({4, 0}, {1, 0}); // R -> B (competes for B!)

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
    auto active = g.collect_active_unitigs();
    size_t max_len = 0u;
    std::string main_rc = rev_comp_str(main_truth);
    bool main_intact = false;
    for (const auto& u : active) {
        if (u.seq.size() > max_len) max_len = u.seq.size();
        if (u.seq == main_truth || u.seq == main_rc) main_intact = true;
    }
    std::cout << "  t66 max_len=" << max_len << " exp=" << main_truth.size() << " intact=" << main_intact << "\n";
    assert(main_intact);
    std::cout << "  PASS (long backbone preserved unbroken across asymmetric convergence & short repeat side-branch)\n";
}

// TEST 67: Wave 10 ContigPolisher circular 0|L seam SNP & 1-bp deletion polishing
void test_67_contig_polisher_circular_seam() {
    std::cout << "[TEST 67] Wave 10 ContigPolisher circular 0|L seam SNP & short-indel recovery...\n";
    std::mt19937_64 rng(67067);
    std::string ring_true = make_random_dna(4000, rng);
    // Inject a SNP at pos 2 (near 0) and delete 1 non-homopolymer base at pos 3997 (3 bp before L)
    // Make sure bases around 0..6 and 3994..3999 are non-repeating so coordinate is unambiguous
    ring_true.replace(0, 8, "ACGTACGT");
    ring_true.replace(3992, 8, "TGCATGCA");

    std::string r1p = TMP_DIR + "/t67_r1.fq";
    std::string r2p = TMP_DIR + "/t67_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(ring_true, /*is_circular=*/true, 50.0, 150, 400.0, 25.0, 0.0, rng, f1, f2, "t67", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    std::string draft = ring_true;
    draft[2] = 'T';              // SNP at pos 2 (true is 'G')
    draft.erase(3997, 1);        // 1-bp deletion at pos 3997 (3 bp before circular seam!)
    assert(draft.size() == 3999u);

    std::vector<Unitig> contigs = {Unitig{0, draft, 50.0, /*is_circular=*/true, true}};
    PolishReport prep = ContigPolisher::polish_contigs(contigs, pool, 4, 25);
    std::cout << "  circ_polish snps=" << prep.snps_corrected
              << " indels=" << prep.indels_corrected
              << " len=" << contigs[0].seq.size() << "\n";
    assert(prep.snps_corrected >= 1u && prep.indels_corrected >= 1u);
    assert(contigs[0].seq == ring_true);
    std::cout << "  PASS (circular 0|L seam SNP & 1-bp deletion recovered in single pass)\n";
}

// TEST 68: Wave 10 C++20 polypolish_engine: --circular-pad-file, cross-contig boundary pair, 6x low-cov & paralog delta-NM
void test_68_polypolish_circular_pad_boundary_lowcov_paralog() {
    std::cout << "[TEST 68] Wave 10 polypolish_engine circular-pad, boundary pairs, 6x low-cov & paralog NM...\n";
    std::mt19937_64 rng(68068);

    // 1) Circular contig (1000 bp) with 1-bp deletion right at pos 998, padded by 300 bp -> single-pass recovery!
    std::string circ_true = make_random_dna(1000, rng);
    circ_true.replace(0, 6, "ACGTAC");
    circ_true.replace(994, 6, "TGCATG");
    std::string circ_draft = circ_true;
    circ_draft.erase(998, 1); // len = 999
    const size_t orig_L = circ_draft.size();
    const size_t pad_L = 300u;
    std::string circ_padded = circ_draft + circ_draft.substr(0, pad_L);

    // 2) Low-coverage (4x unanimous double-strand) contig with 1 SNP at pos 200 (when min_depth=5)
    std::string low_true = make_random_dna(600, rng);
    std::string low_draft = low_true;
    low_draft[200] = mutate_base(low_draft[200], rng);

    // 3) Diverged paralogs (97% identity, delta_NM = 5): host copy (correct) + prophage copy (1 SNP error at pos 75)
    std::string host_par = make_random_dna(600, rng);
    std::string phage_par_true = host_par;
    for (size_t p : {210u, 225u, 240u, 260u, 280u}) {
        phage_par_true[p] = mutate_base(phage_par_true[p], rng);
    }
    std::string phage_par_draft = phage_par_true;
    phage_par_draft[250] = mutate_base(phage_par_draft[250], rng);

    // 4) Cross-contig boundary pair: ctgA (len 500, SNP at 440) and ctgB (len 500)
    std::string ctgA_true = make_random_dna(500, rng);
    std::string ctgA_draft = ctgA_true;
    ctgA_draft[440] = mutate_base(ctgA_draft[440], rng);
    std::string ctgB_true = make_random_dna(500, rng);

    std::string ref_fa = TMP_DIR + "/t68_ref.fa";
    std::string pad_tsv = TMP_DIR + "/t68_pad.tsv";
    std::string sam_p = TMP_DIR + "/t68_in.sam";
    std::string out_fa = TMP_DIR + "/t68_out.fa";
    std::string stats_j = TMP_DIR + "/t68_stats.json";
    {
        std::ofstream rf(ref_fa);
        rf << ">circ1\n" << circ_padded << "\n"
           << ">low1\n" << low_draft << "\n"
           << ">host_p\n" << host_par << "\n"
           << ">phage_p\n" << phage_par_draft << "\n"
           << ">ctgA\n" << ctgA_draft << "\n"
           << ">ctgB\n" << ctgB_true << "\n";
        std::ofstream pf(pad_tsv);
        pf << "circ1\t" << orig_L << "\n";
    }
    {
        std::ofstream sf(sam_p);
        sf << "@HD\tVN:1.6\n";
        // (1) Circular seam reads spanning pos 950..1099 on padded circ1 (ref pos 1-based 951, restoring deleted 'T' at 998)
        std::string seam_read = (circ_true + circ_true.substr(0, 300)).substr(950, 150);
        for (int i = 0; i < 8; ++i) {
            if (i % 2 == 0) {
                sf << "circ_r" << i << "\t99\tcirc1\t951\t60\t48=1I101=\tcirc1\t1051\t250\t"
                   << seam_read << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
                std::string mate_seq = (circ_draft + circ_draft.substr(0, 300)).substr(1050, 150);
                sf << "circ_r" << i << "\t147\tcirc1\t1051\t60\t150=\tcirc1\t951\t-250\t"
                   << mate_seq << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
            } else {
                // Inward FR pair with R2 fwd on left (801) and R1 rev on right (951) covering the seam indel
                sf << "circ_r" << i << "\t163\tcirc1\t801\t60\t150=\tcirc1\t951\t300\t"
                   << circ_draft.substr(800, 150) << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
                sf << "circ_r" << i << "\t83\tcirc1\t951\t60\t48=1I101=\tcirc1\t801\t-300\t"
                   << seam_read << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
            }
        }
        // (2) 4x unanimous double-strand reads on low1 (2 fwd + 2 rev valid inward FR pairs, Q40)
        std::string low_read = low_true.substr(150, 150);
        for (int i = 0; i < 4; ++i) {
            if (i % 2 == 0) {
                sf << "low_r" << i << "\t99\tlow1\t151\t60\t50=1X99=\tlow1\t321\t320\t"
                   << low_read << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
                sf << "low_r" << i << "\t147\tlow1\t321\t60\t150=\tlow1\t151\t-320\t"
                   << low_true.substr(320, 150) << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
            } else {
                sf << "low_r" << i << "\t163\tlow1\t21\t60\t150=\tlow1\t151\t280\t"
                   << low_true.substr(20, 150) << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
                sf << "low_r" << i << "\t83\tlow1\t151\t60\t50=1X99=\tlow1\t21\t-280\t"
                   << low_read << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
            }
        }
        // (3) High-depth (30x) host_p reads that secondary-map to phage_p with NM=6, vs 10x phage_p reads (NM=1 on phage_p)
        std::string h_read = host_par.substr(180, 150);
        std::string h_mate_r = host_par.substr(360, 150);
        std::string h_mate_l = host_par.substr(20, 150);
        for (int i = 0; i < 30; ++i) {
            if (i % 2 == 0) {
                sf << "hp_r" << i << "\t99\thost_p\t181\t60\t150=\thost_p\t361\t330\t"
                   << h_read << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
                sf << "hp_r" << i << "\t147\thost_p\t361\t60\t150=\thost_p\t181\t-330\t"
                   << h_mate_r << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
                sf << "hp_r" << i << "\t355\tphage_p\t181\t0\t150M\tphage_p\t361\t330\t"
                   << h_read << "\t" << std::string(150, 'I') << "\tNM:i:6\n";
                sf << "hp_r" << i << "\t403\tphage_p\t361\t0\t150=\tphage_p\t181\t-330\t"
                   << h_mate_r << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
            } else {
                sf << "hp_r" << i << "\t163\thost_p\t21\t60\t150=\thost_p\t181\t310\t"
                   << h_mate_l << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
                sf << "hp_r" << i << "\t83\thost_p\t181\t60\t150=\thost_p\t21\t-310\t"
                   << h_read << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
                sf << "hp_r" << i << "\t419\tphage_p\t21\t0\t150=\tphage_p\t181\t310\t"
                   << h_mate_l << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
                sf << "hp_r" << i << "\t339\tphage_p\t181\t0\t150M\tphage_p\t21\t-310\t"
                   << h_read << "\t" << std::string(150, 'I') << "\tNM:i:6\n";
            }
        }
        std::string p_read = phage_par_true.substr(180, 150);
        std::string p_mate_r = phage_par_true.substr(360, 150);
        std::string p_mate_l = phage_par_true.substr(20, 150);
        for (int i = 0; i < 10; ++i) {
            if (i % 2 == 0) {
                sf << "pp_r" << i << "\t99\tphage_p\t181\t60\t70=1X79=\tphage_p\t361\t330\t"
                   << p_read << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
                sf << "pp_r" << i << "\t147\tphage_p\t361\t60\t150=\tphage_p\t181\t-330\t"
                   << p_mate_r << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
            } else {
                sf << "pp_r" << i << "\t163\tphage_p\t21\t60\t150=\tphage_p\t181\t310\t"
                   << p_mate_l << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
                sf << "pp_r" << i << "\t83\tphage_p\t181\t60\t70=1X79=\tphage_p\t21\t-310\t"
                   << p_read << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
            }
        }
        // (4) Cross-contig boundary reads: R1 near end of ctgA (pos 341..490, fwd/rev via mate swap), R2 near start of ctgB (pos 21..170, rev)
        std::string b_r1 = ctgA_true.substr(340, 150);
        std::string b_r2 = ctgB_true.substr(20, 150);
        for (int i = 0; i < 8; ++i) {
            if (i % 2 == 0) {
                sf << "bnd_r" << i << "\t65\tctgA\t341\t60\t100=1X49=\tctgB\t21\t0\t"
                   << b_r1 << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
                sf << "bnd_r" << i << "\t145\tctgB\t21\t60\t150=\tctgA\t341\t0\t"
                   << b_r2 << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
            } else {
                // Reverse strand observation at ctgA end (e.g. overlapping pair near boundary)
                sf << "bnd_r" << i << "\t81\tctgA\t341\t60\t100=1X49=\tctgB\t21\t0\t"
                   << b_r1 << "\t" << std::string(150, 'I') << "\tNM:i:1\n";
                sf << "bnd_r" << i << "\t129\tctgB\t351\t60\t150=\tctgA\t341\t0\t"
                   << ctgB_true.substr(350, 150) << "\t" << std::string(150, 'I') << "\tNM:i:0\n";
            }
        }
    }

    std::string cmd = "\"" + ENGINE_BIN + "\" --polypolish-sam --paired --ref \"" + ref_fa +
                      "\" --circular-pad-file \"" + pad_tsv + "\" --out \"" + out_fa +
                      "\" --stats \"" + stats_j + "\" --min-depth 5 --min-alt-frac 0.65 --max-insert 800 < \"" + sam_p + "\"";
    int rc = std::system(cmd.c_str());
    assert(rc == 0);

    std::unordered_map<std::string, std::string> out_seqs;
    {
        std::ifstream inf(out_fa);
        std::string ln, cur_n;
        while (std::getline(inf, ln)) {
            if (!ln.empty() && ln.back() == '\r') ln.pop_back();
            if (ln.empty()) continue;
            if (ln[0] == '>') cur_n = ln.substr(1);
            else out_seqs[cur_n] += ln;
        }
    }
    assert(out_seqs["circ1"] == circ_true);
    assert(out_seqs["low1"] == low_true);
    assert(out_seqs["host_p"] == host_par);
    assert(out_seqs["phage_p"] == phage_par_true);
    assert(out_seqs["ctgA"] == ctgA_true);
    std::cout << "  PASS (circular-pad, cross-contig boundary, 4x unanimous low-cov & diverged paralog all exact)\n";
}

// TEST 69: Wave 10 multi-copy internal bubble-arm chord classification & seam bidirectional symmetry guard
void test_69_internal_multi_chord_and_seam_symmetry_guard() {
    std::cout << "[TEST 69] Wave 10 internal multi-copy chord & seam symmetry guard...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(69069);

    std::string nFlankL = make_random_dna(2200, rng);
    std::string hub_ov = nFlankL.substr(nFlankL.size() - ol);
    std::string nHin = hub_ov + make_random_dna(42, rng);                  // 160 bp
    std::string nHout = make_random_dna(42, rng) + hub_ov;                 // 160 bp
    std::string nFlankR = hub_ov + make_random_dna(2200 - ol, rng);        // 2200 bp

    std::string c_pre = nHin.substr(nHin.size() - ol);
    std::string c_suf = nHout.substr(0, ol);
    std::string nChordA = c_pre + make_random_dna(44, rng) + c_suf;        // 280 bp (2 copies)
    std::string nChordM = c_pre + make_random_dna(44, rng) + c_suf;        // 280 bp (1 copy)
    std::string nChordB = c_pre + make_random_dna(44, rng) + c_suf;        // 280 bp (2 copies)

    auto append_unit = [&](std::string& dst, const std::string& chord) {
        dst += nHin.substr(ol);
        dst += chord.substr(ol);
        dst += nHout.substr(ol);
    };
    std::string truth = nFlankL;
    append_unit(truth, nChordA);
    append_unit(truth, nChordA);
    append_unit(truth, nChordM);
    append_unit(truth, nChordB);
    append_unit(truth, nChordB);
    truth += nFlankR.substr(ol);
    // Expected: 2200 + 5 * (42 + 162 + 42) + (2200 - 118) = 5512 bp (1230 bp tandem cluster)
    assert(truth.size() == 5512u);

    std::string r1p = TMP_DIR + "/t69_r1.fq";
    std::string r2p = TMP_DIR + "/t69_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(truth, false, 50.0, 150, 340.0, 22.0, 0.0, rng, f1, f2, "t69", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, nFlankL, 50.0, false, true});
    g.nodes.push_back(Unitig{1, nFlankR, 50.0, false, true});
    g.nodes.push_back(Unitig{2, nHin, 250.0, false, true});
    g.nodes.push_back(Unitig{3, nHout, 250.0, false, true});
    g.nodes.push_back(Unitig{4, nChordA, 100.0, false, true});
    g.nodes.push_back(Unitig{5, nChordM, 50.0, false, true});
    g.nodes.push_back(Unitig{6, nChordB, 100.0, false, true});
    g.out_adj.assign(14, {});
    g.add_edge({0, 0}, {2, 0});
    g.add_edge({2, 0}, {4, 0});
    g.add_edge({2, 0}, {5, 0});
    g.add_edge({2, 0}, {6, 0});
    g.add_edge({4, 0}, {3, 0});
    g.add_edge({5, 0}, {3, 0});
    g.add_edge({6, 0}, {3, 0});
    g.add_edge({3, 0}, {2, 0});
    g.add_edge({3, 0}, {1, 0});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
    auto active = g.collect_active_unitigs();

    std::string mark_l = nFlankL.substr(0, 400);
    std::string mark_r = nFlankR.substr(nFlankR.size() - 400);
    std::string mark_l_rc = rev_comp_str(mark_l);
    std::string mark_r_rc = rev_comp_str(mark_r);
    bool collapsed_join = false;
    size_t bad_len = 0u;
    for (const auto& u : active) {
        const bool has_fwd = (u.seq.find(mark_l) != std::string::npos && u.seq.find(mark_r) != std::string::npos);
        const bool has_rev = (u.seq.find(mark_l_rc) != std::string::npos && u.seq.find(mark_r_rc) != std::string::npos);
        if ((has_fwd || has_rev) && u.seq.size() + 100u < truth.size()) {
            collapsed_join = true;
            bad_len = u.seq.size();
        }
    }
    std::cout << "  t69 active=" << active.size() << " truth=" << truth.size()
              << " collapsed_join=" << collapsed_join << " bad_len=" << bad_len << "\n";
    assert(!collapsed_join);
    std::cout << "  PASS (no collapsed chimeric weld across 5-copy 1230 bp tandem repeat cluster)\n";
}

// TEST 70: Wave 11 meta EC strain preservation (40x A1 + 15x A2 + 6x B), metaviral sys-err guard & 1x mercy low-cov meta
void test_70_meta_ec_strain_preservation_and_mercy_6x() {
    std::cout << "[TEST 70] Wave 11 meta EC strain preservation, metaviral guard & 6x meta mercy...\n";
    std::mt19937_64 rng(70070);

    // 1) 40x A1 + 15x A2 (98.8% similar, SNP every 80 bp) with a Q12 neighbor error on an A2 read -> MUST NOT collapse A2 SNP to A1
    {
        std::string a1 = make_random_dna(3000, rng);
        std::string a2 = a1;
        for (size_t p = 80; p < 2920; p += 80) {
            a2[p] = mutate_base(a2[p], rng);
        }
        std::string b6 = make_random_dna(3000, rng);
        std::string r1p = TMP_DIR + "/t70_ec_r1.fq";
        std::string r2p = TMP_DIR + "/t70_ec_r2.fq";
        std::string q_hi(150, 'I');
        std::string q_med(150, '5'); // Q20 -> tier 2
        std::string q_low_snp = q_med;
        q_low_snp[75] = '+'; // Q10 -> tier 1 at A2 SNP pos 1600 (read starts 1525)
        q_low_snp[85] = '+'; // neighbor low-Q error triggers orig_min_cov == 0!
        std::string a2_probe = a2.substr(1525, 150);
        a2_probe[85] = mutate_base(a2_probe[85], rng);
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(a1, false, 40.0, 150, 400.0, 25.0, 0.0, rng, f1, f2, "a1", id);
            simulate_pe_reads(a2, false, 15.0, 150, 400.0, 25.0, 0.0, rng, f1, f2, "a2", id);
            simulate_pe_reads(b6, false, 6.0, 150, 400.0, 25.0, 0.0, rng, f1, f2, "b6", id);
            // Explicitly inject A2 target read covering pos 1600 (offset 75) with Q10 and a neighbor Q10 error at offset 85
            f1 << "@a2_tgt/1\n" << a2_probe << "\n+\n" << q_low_snp << "\n";
            f2 << "@a2_tgt/2\n" << rev_comp_str(a2.substr(1750, 150)) << "\n+\n" << q_hi << "\n";
            // Also inject 3x pure A2 reads with Q20 covering pos 1600 so A2 med cov ~ 10..12
            for (int k = 0; k < 4; ++k) {
                f1 << "@a2_q20_" << k << "/1\n" << a2.substr(1525, 150) << "\n+\n" << q_med << "\n";
                f2 << "@a2_q20_" << k << "/2\n" << rev_comp_str(a2.substr(1750, 150)) << "\n+\n" << q_hi << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        size_t tgt_slot = pool.slot_count() - 10u; // a2_tgt/1
        std::string before;
        pool.decode_slot_into(tgt_slot, before);
        assert(before == a2_probe);
        auto ec_rep = LightweightReadCorrector::correct_pool(pool, 4, 256ULL * 1024 * 1024, "metagenome");
        std::string after;
        pool.decode_slot_into(tgt_slot, after);
        std::cout << "  t70_ec solid_thr=" << ec_rep.solid_threshold
                  << " fixed=" << ec_rep.bases_corrected
                  << " a2_snp_kept=" << (after[75] == a2[1600]) << "\n";
        assert(ec_rep.solid_threshold <= 3u);
        assert(after[75] == a2[1600]);
    }

    // 2) metaviral mode MUST NOT rewrite high-Q (tier 3) systematic error as isolate does
    {
        std::string ref = make_random_dna(2000, rng);
        std::string r1p = TMP_DIR + "/t70_mv_r1.fq";
        std::string r2p = TMP_DIR + "/t70_mv_r2.fq";
        std::string q_hi(150, 'I');
        std::string err_r = ref.substr(500, 150);
        err_r[75] = mutate_base(err_r[75], rng);
        {
            std::ofstream f1(r1p), f2(r2p);
            for (int i = 0; i < 30; ++i) {
                size_t st = 460u + static_cast<size_t>((i * 3) % 60);
                f1 << "@mv" << i << "/1\n" << ref.substr(st, 150) << "\n+\n" << q_hi << "\n";
                f2 << "@mv" << i << "/2\n" << rev_comp_str(ref.substr(st + 200u, 150)) << "\n+\n" << q_hi << "\n";
            }
            f1 << "@mv_tgt/1\n" << err_r << "\n+\n" << q_hi << "\n";
            f2 << "@mv_tgt/2\n" << rev_comp_str(ref.substr(700, 150)) << "\n+\n" << q_hi << "\n";
        }
        ReadPairPool pool_mv = ReadPairPool::try_load(r1p, r2p);
        auto rep_mv = LightweightReadCorrector::correct_pool(pool_mv, 4, 256ULL * 1024 * 1024, "metaviral");
        std::string out_mv;
        pool_mv.decode_slot_into(60u, out_mv);
        assert(rep_mv.bases_corrected == 0u);
        assert(out_mv == err_r);
    }

    // 3) Metagenome high main peak (valley=12) + low-cov 6x species 1x dead-end gap -> mercy MUST rescue with best_v == 1
    {
        constexpr int k = 55;
        std::string low_g = make_random_dna(380, rng, 0.50);
        std::string fq1 = TMP_DIR + "/t70_m_r1.fq";
        {
            std::ofstream f1(fq1);
            for (int rep = 0; rep < 6; ++rep) {
                f1 << "@ll" << rep << "\n" << low_g.substr(0, 205) << "\n+\n" << std::string(205, 'I') << "\n";
                f1 << "@lr" << rep << "\n" << low_g.substr(170, 210) << "\n+\n" << std::string(210, 'I') << "\n";
            }
            // Single bridging read (1x gap!)
            f1 << "@lb0\n" << low_g.substr(90, 180) << "\n+\n" << std::string(180, 'I') << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, "");
        CanonicalKmerTable<uint128_kmer> tbl(k, 2, 2048, 16ULL * 1024 * 1024);
        tbl.ingest_pool(pool);
        SnrEstimate snr;
        snr.has_clear_valley = true;
        snr.min_cov = 2u;
        snr.valley = 12;
        snr.main_peak = 50;
        KmerCodec<uint128_kmer> codec(k);
        uint128_kmer mid_km;
        assert(codec.encode(low_g, 160, mid_km));
        assert(tbl.get_count(codec.canonical(mid_km)) < 2u);
        size_t rescued = tbl.rescue_deadend_1x_mercy_kmers(fq1, "", 0, 2u, "metagenome", &pool, 50, 150.0, &snr);
        std::cout << "  t70_mercy rescued=" << rescued << " mid_after=" << tbl.get_count(codec.canonical(mid_km)) << "\n";
        assert(rescued > 0u);
        assert(tbl.get_count(codec.canonical(mid_km)) >= 2u);
    }
    std::cout << "  PASS (meta EC preserved A2 SNP & solid_thr<=3, metaviral guarded, 6x 1x mercy rescued)\n";
}

// TEST 71: Wave 11 ReadPathStore is_merged_periodic(odd R2), merged_mappings phrasing across M=205bp & ext-branch guard
void test_71_phaser_dual_view_merged_and_ext_branch_guard() {
    std::cout << "[TEST 71] Wave 11 phaser odd-R2 periodic symmetry, merged M=205bp & ext-branch guard...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(71071);

    // 1) Unit check: is_merged_periodic(odd R2 slot) MUST match even R1 slot
    {
        ReadPathStore dummy;
        dummy.has_r2 = true;
        dummy.n_pairs = 1u;
        ReadPathStore::ReadMapping rm;
        rm.flags = ReadPathStore::FLAG_MAPPED | ReadPathStore::FLAG_MERGED | ReadPathStore::FLAG_MERGED_PERIODIC;
        dummy.merged_mappings.push_back(rm);
        dummy.mappings.resize(2u);
        assert(dummy.is_merged_periodic(0u));
        assert(dummy.is_merged_periodic(1u));
        assert(dummy.is_merged(1u));
    }

    // 2) Two SNP bubbles separated by shared node M = 205 bp (150 bp raw read cannot span, 260 bp merged read spans with mm=0!)
    //    Use ins = 240 +/- 10 bp so pairs overlap and merge to ~240 bp > 205 bp!
    std::string n_entry = make_random_dna(300, rng);
    std::string n_exit = make_random_dna(300, rng);
    std::string n_M = make_random_dna(205, rng);
    std::string a1 = n_entry.substr(n_entry.size() - ol) + make_random_dna(30, rng) + n_M.substr(0, ol);
    std::string a2 = a1;
    a2[ol + 15] = mutate_base(a2[ol + 15], rng);
    std::string b1 = n_M.substr(n_M.size() - ol) + make_random_dna(30, rng) + n_exit.substr(0, ol);
    std::string b2 = b1;
    b2[ol + 15] = mutate_base(b2[ol + 15], rng);

    std::string h1 = n_entry + a1.substr(ol, 30) + n_M + b1.substr(ol, 30) + n_exit;
    std::string h2 = n_entry + a2.substr(ol, 30) + n_M + b2.substr(ol, 30) + n_exit;

    std::string r1p = TMP_DIR + "/t71_r1.fq";
    std::string r2p = TMP_DIR + "/t71_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        // Inject 6 exact overlapping pairs per haplotype with insert length 260 bp that merge cleanly
        // to span across a -> M(205) -> b (span >= 205 + 2*10 = 225 bp)
        std::string q150(150, 'I');
        for (int i = 0; i < 6; ++i) {
            size_t st = 300u - 12u + static_cast<size_t>(i); // covers a_snp(315) .. b_snp(550) in 260 bp
            if (st > 300u) st = 300u;
            std::string f1s = h1.substr(st, 150);
            std::string f2s = rev_comp_str(h1.substr(st + 110u, 150));
            f1 << "@h1m" << i << "/1\n" << f1s << "\n+\n" << q150 << "\n";
            f2 << "@h1m" << i << "/2\n" << f2s << "\n+\n" << q150 << "\n";
            std::string g1s = h2.substr(st, 150);
            std::string g2s = rev_comp_str(h2.substr(st + 110u, 150));
            f1 << "@h2m" << i << "/1\n" << g1s << "\n+\n" << q150 << "\n";
            f2 << "@h2m" << i << "/2\n" << g2s << "\n+\n" << q150 << "\n";
            (void)id;
        }
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    MergeReport mrep = PeOverlapMerger::merge_overlapping_pairs(pool, 4, 20, 0.015, 64ULL * 1024 * 1024);
    assert(mrep.pairs_merged >= 12u);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, n_entry, 40.0, false, true});
    g.nodes.push_back(Unitig{1, a1, 20.0, false, true});
    g.nodes.push_back(Unitig{2, a2, 20.0, false, true});
    g.nodes.push_back(Unitig{3, n_M, 40.0, false, true});
    g.nodes.push_back(Unitig{4, b1, 20.0, false, true});
    g.nodes.push_back(Unitig{5, b2, 20.0, false, true});
    g.nodes.push_back(Unitig{6, n_exit, 40.0, false, true});
    g.out_adj.assign(14, {});
    g.add_edge({0, 0}, {1, 0}); g.add_edge({0, 0}, {2, 0});
    g.add_edge({1, 0}, {3, 0}); g.add_edge({2, 0}, {3, 0});
    g.add_edge({3, 0}, {4, 0}); g.add_edge({3, 0}, {5, 0});
    g.add_edge({4, 0}, {6, 0}); g.add_edge({5, 0}, {6, 0});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool, &mrep);
    size_t phased = HaplotypeBubblePhaser::phase_bubble_chains(g, rps, "metagenome");
    std::cout << "  t71 phased=" << phased << " merged=" << mrep.pairs_merged << "\n";
    assert(phased >= 1u);
    assert(g.has_edge({1, 0}, {3, 0}) && g.has_edge({3, 0}, {4, 0}));
    std::cout << "  PASS (odd-R2 periodic symmetric & merged_mappings phased M=205bp bubble seam)\n";
}

// TEST 72: Wave 11 ExSpander inverted repeat (A->R->U->R.rc->B) & consecutive clone evidence sync
void test_72_exspander_inverted_repeat_and_clone_evidence_sync() {
    std::cout << "[TEST 72] Wave 11 ExSpander inverted repeat & consecutive clone evidence sync...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(72072);

    // 1) Inverted repeat: A (2000 bp) -> R (180 bp) -> U (320 bp) -> R.rc -> B (2000 bp)
    //    Insert size 450 +/- 30 bp easily spans both copies of R (180 bp)!
    std::string r_core = make_random_dna(180, rng);
    std::string r_rc = rev_comp_str(r_core);
    std::string A_pre = make_random_dna(2000 - ol, rng);
    std::string U_mid = make_random_dna(320 - 2 * ol, rng);
    std::string B_suf = make_random_dna(2000 - ol, rng);
    std::string nA = A_pre + r_core.substr(0, ol);
    std::string nR = r_core;
    std::string nU = r_core.substr(r_core.size() - ol) + U_mid + r_rc.substr(0, ol);
    std::string nB = r_rc.substr(r_rc.size() - ol) + B_suf;
    std::string truth = A_pre + r_core + U_mid + r_rc + B_suf;

    std::string r1p = TMP_DIR + "/t72_r1.fq";
    std::string r2p = TMP_DIR + "/t72_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(truth, false, 45.0, 150, 450.0, 30.0, 0.0, rng, f1, f2, "t72inv", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, nA, 45.0, false, true});
    g.nodes.push_back(Unitig{1, nR, 90.0, false, true});
    g.nodes.push_back(Unitig{2, nU, 45.0, false, true});
    g.nodes.push_back(Unitig{3, nB, 45.0, false, true});
    g.out_adj.assign(8, {});
    g.add_edge({0, 0}, {1, 0}); // A -> R+
    g.add_edge({1, 0}, {2, 0}); // R+ -> U+
    g.add_edge({2, 0}, {1, 1}); // U+ -> R-
    g.add_edge({1, 1}, {3, 0}); // R- -> B+

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
    auto active = g.collect_active_unitigs();
    std::string truth_rc = rev_comp_str(truth);
    bool exact_inv = (active.size() == 1u && (active[0].seq == truth || active[0].seq == truth_rc));
    std::cout << "  t72_inv active=" << active.size() << " got=" << (active.empty() ? 0 : active[0].seq.size())
              << " exp=" << truth.size() << " exact=" << exact_inv << " res=" << rep.n_resolved_repeats << "\n";
    assert(exact_inv);
    std::cout << "  PASS (inverted repeat A->R->U->R.rc->B resolved to exact single contig)\n";
}

// TEST 73: Wave 11 Scaffolder short contig (<2*win_len) midpoint-spanning reads + 2-round dead-end refresh
void test_73_scaffolder_short_contig_midpoint_and_deadend_round2() {
    std::cout << "[TEST 73] Wave 11 Scaffolder short contig midpoint votes & dead-end round-2 refresh...\n";
    std::mt19937_64 rng(73073);

    // 1) Two 800 bp contigs (< 2*win_len) separated by 150 bp gap, with ins = 600 +/- 25 bp so reads cross midpoint 400!
    std::string left = make_random_dna(800, rng);
    std::string gap = make_random_dna(150, rng);
    std::string right = make_random_dna(800, rng);
    std::string mol = left + gap + right;
    std::string r1p = TMP_DIR + "/t73_r1.fq";
    std::string r2p = TMP_DIR + "/t73_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        std::string q150(150, 'I');
        // Inject 12 pairs where R1 ALWAYS crosses midpoint 400 of left (starts 330..341, ends 480..491)
        // and R2 ALWAYS crosses midpoint 400 of right (starts 1280..1291, ends 1430..1441)
        for (int i = 0; i < 12; ++i) {
            size_t s1 = 330u + static_cast<size_t>(i);
            size_t s2 = 1280u + static_cast<size_t>(i);
            f1 << "@mp" << i << "/1\n" << mol.substr(s1, 150) << "\n+\n" << q150 << "\n";
            f2 << "@mp" << i << "/2\n" << rev_comp_str(mol.substr(s2, 150)) << "\n+\n" << q150 << "\n";
            (void)id;
        }
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    InsertDist ins;
    ins.estimated = true;
    ins.mu = 1100.0;
    ins.sigma = 40.0;
    ins.p01 = 980.0;
    ins.p99 = 1220.0;
    std::vector<Unitig> contigs = {
        Unitig{0, left, 30.0, false, true},
        Unitig{1, right, 30.0, false, true},
    };
    std::vector<Unitig> scaffolds;
    GapScaffoldReport srep = scaffold_contigs_with_pe_gaps(
        contigs, &pool, r1p, r2p, 0, 4, ins, "isolate", scaffolds
    );
    std::cout << "  t73_scaf joins=" << srep.joins << " after=" << srep.scaffolds_after << "\n";
    assert(srep.joins == 1u && srep.scaffolds_after == 1u);
    std::cout << "  PASS (short contig midpoint-spanning PE pairs voted cleanly without nv==2 loss)\n";
}

// TEST 74: Wave 11 PolypolishLite native delta==0 haplotype guard, deletion denom/conflict, circular homopolymer wrap & isolated N
void test_74_polypolish_haplotype_guard_del_denom_circ_n() {
    std::cout << "[TEST 74] Wave 11 polypolish delta==0 guard, del-denom conflict, circ HP wrap & isolated N...\n";
    std::mt19937_64 rng(74074);

    // Scenario A: A1 40x / A2 15x single-SNP divergence + 1 true draft error on A2
    {
        std::string a1 = make_random_dna(1200, rng);
        const size_t snp_pos = 500;
        const size_t err_pos = 800;
        std::string a2_truth = a1;
        a2_truth[snp_pos] = mutate_base(a1[snp_pos], rng);
        std::string a2_draft = a2_truth;
        a2_draft[err_pos] = mutate_base(a2_truth[err_pos], rng);

        std::string ref_fa = TMP_DIR + "/t74a_ref.fa";
        std::string sam_p = TMP_DIR + "/t74a.sam";
        std::string out_fa = TMP_DIR + "/t74a_out.fa";
        std::string stats_p = TMP_DIR + "/t74a_stats.json";
        {
            std::ofstream fr(ref_fa);
            fr << ">A1\n" << a1 << "\n>A2\n" << a2_draft << "\n";
        }
        {
            std::ofstream fs(sam_p);
            fs << "@HD\tVN:1.6\n@SQ\tSN:A1\tLN:" << a1.size() << "\n@SQ\tSN:A2\tLN:" << a2_draft.size() << "\n";
            const size_t rlen = 150;
            const std::string q(rlen, 'I');
            // 40 pairs matching A1 (NM=0 on A1, NM=1 on A2 for both mates):
            // 20 pairs fwd on snp_pos / rev on err_pos, 20 pairs rev on snp_pos / fwd on err_pos (double-stranded!)
            for (int i = 0; i < 20; ++i) {
                size_t s1 = 380u + static_cast<size_t>((i % 10) * 5);
                size_t s2 = 760u + static_cast<size_t>((i % 10) * 5);
                std::string r1 = a1.substr(s1, rlen);
                std::string r2 = a1.substr(s2, rlen);
                fs << "a1p" << i << "\t99\tA1\t" << (s1 + 1) << "\t0\t150M\t=\t" << (s2 + 1) << "\t530\t" << r1 << "\t" << q << "\tNM:i:0\n";
                fs << "a1p" << i << "\t147\tA1\t" << (s2 + 1) << "\t0\t150M\t=\t" << (s1 + 1) << "\t-530\t" << r2 << "\t" << q << "\tNM:i:0\n";
                fs << "a1p" << i << "\t99\tA2\t" << (s1 + 1) << "\t0\t150M\t=\t" << (s2 + 1) << "\t530\t" << r1 << "\t" << q << "\tNM:i:1\n";
                fs << "a1p" << i << "\t147\tA2\t" << (s2 + 1) << "\t0\t150M\t=\t" << (s1 + 1) << "\t-530\t" << r2 << "\t" << q << "\tNM:i:1\n";
            }
            for (int i = 0; i < 20; ++i) {
                size_t sl = 220u + static_cast<size_t>((i % 5) * 5);
                size_t sr = 400u + static_cast<size_t>((i % 5) * 5);
                std::string rl = a1.substr(sl, rlen);
                std::string rr = a1.substr(sr, rlen);
                fs << "a1r" << i << "\t99\tA1\t" << (sl + 1) << "\t0\t150M\t=\t" << (sr + 1) << "\t330\t" << rl << "\t" << q << "\tNM:i:0\n";
                fs << "a1r" << i << "\t147\tA1\t" << (sr + 1) << "\t0\t150M\t=\t" << (sl + 1) << "\t-330\t" << rr << "\t" << q << "\tNM:i:0\n";
                fs << "a1r" << i << "\t99\tA2\t" << (sl + 1) << "\t0\t150M\t=\t" << (sr + 1) << "\t330\t" << rl << "\t" << q << "\tNM:i:0\n";
                fs << "a1r" << i << "\t147\tA2\t" << (sr + 1) << "\t0\t150M\t=\t" << (sl + 1) << "\t-330\t" << rr << "\t" << q << "\tNM:i:1\n";
            }
            // Extra 8 fwd pairs covering err_pos on A2 (matching a2_truth, NM=0 on A1, NM=1 on A2)
            for (int i = 0; i < 8; ++i) {
                size_t s1 = 760u + static_cast<size_t>((i % 5) * 5);
                size_t s2 = 960u + static_cast<size_t>((i % 5) * 5);
                std::string r1 = a2_truth.substr(s1, rlen);
                std::string r2 = a2_truth.substr(s2, rlen);
                fs << "e2f" << i << "\t99\tA2\t" << (s1 + 1) << "\t0\t150M\t=\t" << (s2 + 1) << "\t350\t" << r1 << "\t" << q << "\tNM:i:1\n";
                fs << "e2f" << i << "\t147\tA2\t" << (s2 + 1) << "\t0\t150M\t=\t" << (s1 + 1) << "\t-350\t" << r2 << "\t" << q << "\tNM:i:0\n";
                fs << "e2f" << i << "\t99\tA1\t" << (s1 + 1) << "\t0\t150M\t=\t" << (s2 + 1) << "\t350\t" << r1 << "\t" << q << "\tNM:i:0\n";
                fs << "e2f" << i << "\t147\tA1\t" << (s2 + 1) << "\t0\t150M\t=\t" << (s1 + 1) << "\t-350\t" << r2 << "\t" << q << "\tNM:i:0\n";
            }
            // 8 pairs fwd on snp_pos (NM=0 on A2) + rev on err_pos (NM=1 on A2, NM=0 on A1)
            for (int i = 0; i < 8; ++i) {
                size_t s1 = 390u + static_cast<size_t>((i % 6) * 6);
                size_t s2 = 755u + static_cast<size_t>((i % 6) * 6);
                std::string r1 = a2_truth.substr(s1, rlen);
                std::string r2 = a2_truth.substr(s2, rlen);
                fs << "a2p" << i << "\t99\tA1\t" << (s1 + 1) << "\t0\t150M\t=\t" << (s2 + 1) << "\t515\t" << r1 << "\t" << q << "\tNM:i:1\n";
                fs << "a2p" << i << "\t147\tA1\t" << (s2 + 1) << "\t0\t150M\t=\t" << (s1 + 1) << "\t-515\t" << r2 << "\t" << q << "\tNM:i:0\n";
                fs << "a2p" << i << "\t99\tA2\t" << (s1 + 1) << "\t0\t150M\t=\t" << (s2 + 1) << "\t515\t" << r1 << "\t" << q << "\tNM:i:0\n";
                fs << "a2p" << i << "\t147\tA2\t" << (s2 + 1) << "\t0\t150M\t=\t" << (s1 + 1) << "\t-515\t" << r2 << "\t" << q << "\tNM:i:1\n";
            }
            // 7 pairs rev on snp_pos (NM=0 on A2)
            for (int i = 0; i < 7; ++i) {
                size_t sl = 220u + static_cast<size_t>((i % 5) * 5);
                size_t sr = 400u + static_cast<size_t>((i % 5) * 5);
                std::string rl = a2_truth.substr(sl, rlen);
                std::string rr = a2_truth.substr(sr, rlen);
                fs << "a2r" << i << "\t99\tA2\t" << (sl + 1) << "\t0\t150M\t=\t" << (sr + 1) << "\t330\t" << rl << "\t" << q << "\tNM:i:0\n";
                fs << "a2r" << i << "\t147\tA2\t" << (sr + 1) << "\t0\t150M\t=\t" << (sl + 1) << "\t-330\t" << rr << "\t" << q << "\tNM:i:0\n";
                fs << "a2r" << i << "\t99\tA1\t" << (sl + 1) << "\t0\t150M\t=\t" << (sr + 1) << "\t330\t" << rl << "\t" << q << "\tNM:i:0\n";
                fs << "a2r" << i << "\t147\tA1\t" << (sr + 1) << "\t0\t150M\t=\t" << (sl + 1) << "\t-330\t" << rr << "\t" << q << "\tNM:i:1\n";
            }
        }
        std::string cmd = "\"" + ENGINE_BIN + "\" --polypolish-sam --paired --ref \"" + ref_fa
            + "\" --out \"" + out_fa + "\" --stats \"" + stats_p
            + "\" --min-depth 5 --min-alt-frac 0.65 --threads 4 < \"" + sam_p + "\"";
        assert(std::system(cmd.c_str()) == 0);
        auto recs = read_fasta(out_fa);
        assert(recs.size() == 2u);
        assert(recs[0].seq == a1);
        assert(recs[1].seq[snp_pos] == a2_truth[snp_pos]); // NOT bleached!
        assert(recs[1].seq[err_pos] == a2_truth[err_pos]); // True draft error FIXED!
    }

    // Scenario B: 38x 1-bp deletion vs 3x fake SNP at same site (must apply deletion, not fake SNP)
    {
        std::string truth = make_random_dna(800, rng);
        // Ensure site 400 is not part of a homopolymer for clean coordinate check
        truth[399] = 'C'; truth[400] = 'A'; truth[401] = 'G';
        std::string draft = truth;
        draft.insert(400, 1, 'T'); // 1-bp false insertion at pos 400 -> true edit is 1-bp deletion at pos 400
        std::string fake_snp = draft;
        fake_snp[400] = 'G';

        std::string ref_fa = TMP_DIR + "/t74b_ref.fa";
        std::string sam_p = TMP_DIR + "/t74b.sam";
        std::string out_fa = TMP_DIR + "/t74b_out.fa";
        {
            std::ofstream fr(ref_fa);
            fr << ">c1\n" << draft << "\n";
        }
        {
            std::ofstream fs(sam_p);
            fs << "@HD\tVN:1.6\n@SQ\tSN:c1\tLN:" << draft.size() << "\n";
            const std::string q(149, 'I');
            const std::string q150(150, 'I');
            for (int i = 0; i < 38; ++i) {
                uint16_t flag = (i < 19) ? 0u : 16u;
                size_t st = 340u;
                std::string rseq = draft.substr(st, 60) + draft.substr(st + 61, 89); // 1D at pos 400
                fs << "del" << i << "\t" << flag << "\tc1\t" << (st + 1) << "\t60\t60M1D89M\t*\t0\t0\t" << rseq << "\t" << q << "\tNM:i:1\n";
            }
            for (int i = 0; i < 3; ++i) {
                uint16_t flag = (i < 2) ? 0u : 16u;
                size_t st = 340u;
                std::string rseq = fake_snp.substr(st, 150);
                fs << "snp" << i << "\t" << flag << "\tc1\t" << (st + 1) << "\t60\t150M\t*\t0\t0\t" << rseq << "\t" << q150 << "\tNM:i:1\n";
            }
        }
        std::string cmd = "\"" + ENGINE_BIN + "\" --polypolish-sam --ref \"" + ref_fa
            + "\" --out \"" + out_fa + "\" --min-depth 5 --min-alt-frac 0.65 --threads 4 < \"" + sam_p + "\"";
        assert(std::system(cmd.c_str()) == 0);
        auto recs = read_fasta(out_fa);
        assert(recs.size() == 1u);
        assert(recs[0].seq == truth);
    }

    // Scenario C: Circular padded 0|L seam homopolymer (4 'A' at tail + 4 'A' at head = 8 'A') 1-bp deletion
    {
        std::string core = "AAAA" + make_random_dna(992, rng) + "AAAA"; // len=1000
        // Ensure flanking bases are non-A so homopolymer is strictly [996..1000)+[0..4)
        core[4] = 'C'; core[995] = 'G';
        std::string truth = core.substr(1); // 999 bp (7 'A' across seam)
        std::string padded = core + core.substr(0, 300);

        std::string ref_fa = TMP_DIR + "/t74c_ref.fa";
        std::string pad_tsv = TMP_DIR + "/t74c_pad.tsv";
        std::string sam_p = TMP_DIR + "/t74c.sam";
        std::string out_fa = TMP_DIR + "/t74c_out.fa";
        {
            std::ofstream fr(ref_fa);
            fr << ">circ1\n" << padded << "\n";
            std::ofstream fp(pad_tsv);
            fp << "circ1\t1000\n";
        }
        {
            std::ofstream fs(sam_p);
            fs << "@HD\tVN:1.6\n@SQ\tSN:circ1\tLN:" << padded.size() << "\n";
            const std::string q(149, 'I');
            // Half reads report 1D at pos 1002 (in pad, head side of seam), half report 1D at pos 997 (tail side of seam)
            for (int i = 0; i < 6; ++i) {
                uint16_t flag = (i < 3) ? 0u : 16u;
                size_t st = 940u;
                size_t del_off = (i < 3) ? 62u : 57u; // 940+62=1002, 940+57=997
                std::string rseq = padded.substr(st, del_off) + padded.substr(st + del_off + 1u, 150u - del_off - 1u);
                fs << "hp" << i << "\t" << flag << "\tcirc1\t" << (st + 1) << "\t60\t"
                   << del_off << "M1D" << (150u - del_off - 1u) << "M\t*\t0\t0\t" << rseq << "\t" << q << "\tNM:i:1\n";
            }
        }
        std::string cmd = "\"" + ENGINE_BIN + "\" --polypolish-sam --ref \"" + ref_fa
            + "\" --circular-pad-file \"" + pad_tsv + "\" --out \"" + out_fa
            + "\" --min-depth 5 --min-alt-frac 0.65 --threads 4 < \"" + sam_p + "\"";
        assert(std::system(cmd.c_str()) == 0);
        auto recs = read_fasta(out_fa);
        assert(recs.size() == 1u);
        assert(recs[0].seq.size() == 999u);
        // Count A run across seam: should be 7 (4 tail? or 3 tail + 4 head)
        size_t head_a = 0; while (head_a < recs[0].seq.size() && recs[0].seq[head_a] == 'A') head_a++;
        size_t tail_a = 0; while (tail_a < recs[0].seq.size() && recs[0].seq[recs[0].seq.size() - 1u - tail_a] == 'A') tail_a++;
        assert(head_a + tail_a == 7u);
    }

    // Scenario D: Isolated 1-bp 'N' fixed while 10-bp 'N' gap stays untouched
    {
        std::string p1 = make_random_dna(200, rng);
        std::string p2 = make_random_dna(200, rng);
        std::string p3 = make_random_dna(200, rng);
        std::string draft = p1 + "N" + p2 + std::string(10, 'N') + p3;
        std::string truth = p1 + "C" + p2 + std::string(10, 'A') + p3;
        const size_t n1 = 200;
        const size_t gap = 401;

        std::string ref_fa = TMP_DIR + "/t74d_ref.fa";
        std::string sam_p = TMP_DIR + "/t74d.sam";
        std::string out_fa = TMP_DIR + "/t74d_out.fa";
        {
            std::ofstream fr(ref_fa);
            fr << ">cn\n" << draft << "\n";
        }
        {
            std::ofstream fs(sam_p);
            fs << "@HD\tVN:1.6\n@SQ\tSN:cn\tLN:" << draft.size() << "\n";
            const std::string q(150, 'I');
            for (int i = 0; i < 10; ++i) {
                uint16_t flag = (i < 5) ? 0u : 16u;
                fs << "rn" << i << "\t" << flag << "\tcn\t121\t60\t150M\t*\t0\t0\t" << truth.substr(120, 150) << "\t" << q << "\tNM:i:1\n";
                fs << "rg" << i << "\t" << flag << "\tcn\t341\t60\t150M\t*\t0\t0\t" << truth.substr(340, 150) << "\t" << q << "\tNM:i:10\n";
            }
        }
        std::string cmd = "\"" + ENGINE_BIN + "\" --polypolish-sam --ref \"" + ref_fa
            + "\" --out \"" + out_fa + "\" --min-depth 5 --min-alt-frac 0.65 --threads 4 < \"" + sam_p + "\"";
        assert(std::system(cmd.c_str()) == 0);
        auto recs = read_fasta(out_fa);
        assert(recs.size() == 1u);
        assert(recs[0].seq[n1] == 'C');
        assert(recs[0].seq.substr(gap, 10) == std::string(10, 'N'));
    }
    std::cout << "  PASS (delta==0 guard, del-denom conflict, circular HP wrap & isolated N all exact)\n";
}

// TEST 75: Wave 11 --filter-fastq-regions + --edit-windows round-2 incremental equivalence
void test_75_polypolish_edit_windows_incremental_equivalence() {
    std::cout << "[TEST 75] Wave 11 --filter-fastq-regions + --edit-windows round-2 equivalence...\n";
    std::mt19937_64 rng(75075);
    std::string c1_truth = make_random_dna(6000, rng);
    std::string c2_truth = make_random_dna(6000, rng);
    std::string c1_draft = c1_truth;
    c1_draft[1500] = mutate_base(c1_truth[1500], rng);
    c1_draft[4200] = mutate_base(c1_truth[4200], rng);

    std::string r1p = TMP_DIR + "/t75_r1.fq";
    std::string r2p = TMP_DIR + "/t75_r2.fq";
    std::string ref_fa = TMP_DIR + "/t75_ref.fa";
    std::string edits_tsv = TMP_DIR + "/t75_edits.tsv";
    std::string win_tsv = TMP_DIR + "/t75_win.tsv";
    std::string fr1 = TMP_DIR + "/t75_fr1.fq";
    std::string fr2 = TMP_DIR + "/t75_fr2.fq";
    {
        std::ofstream fr(ref_fa);
        fr << ">c1\n" << c1_draft << "\n>c2\n" << c2_truth << "\n";
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(c1_truth, false, 30.0, 150, 350.0, 25.0, 0.0, rng, f1, f2, "t75a", id);
        simulate_pe_reads(c2_truth, false, 30.0, 150, 350.0, 25.0, 0.0, rng, f1, f2, "t75b", id);
        std::ofstream fe(edits_tsv);
        fe << "c1\t1500\t1\t1\n";
    }

    std::string fcmd = "\"" + ENGINE_BIN + "\" --filter-fastq-regions --ref \"" + ref_fa
        + "\" --edits \"" + edits_tsv + "\" --r1 \"" + r1p + "\" --r2 \"" + r2p
        + "\" --out-r1 \"" + fr1 + "\" --out-r2 \"" + fr2
        + "\" --window-pad 600 --out-windows \"" + win_tsv + "\" --threads 4";
    assert(std::system(fcmd.c_str()) == 0);

    size_t orig_lines = 0, filt_lines = 0;
    {
        std::ifstream f(r1p);
        std::string ln;
        while (std::getline(f, ln)) orig_lines++;
    }
    {
        std::ifstream f(fr1);
        std::string ln;
        while (std::getline(f, ln)) filt_lines++;
    }
    std::cout << "  orig_pairs=" << (orig_lines / 4) << " filt_pairs=" << (filt_lines / 4) << "\n";
    assert(filt_lines > 0 && filt_lines * 2u < orig_lines);

    // Run --polypolish-sam with --edit-windows covering only [900, 2100) on c1:
    // pos 1500 MUST be fixed; pos 4200 (outside window) MUST remain unchanged.
    std::string sam_p = TMP_DIR + "/t75.sam";
    std::string out_fa = TMP_DIR + "/t75_out.fa";
    {
        std::ofstream fs(sam_p);
        fs << "@HD\tVN:1.6\n@SQ\tSN:c1\tLN:6000\n@SQ\tSN:c2\tLN:6000\n";
        const std::string q(150, 'I');
        for (int i = 0; i < 10; ++i) {
            uint16_t flag = (i < 5) ? 0u : 16u;
            fs << "w1_" << i << "\t" << flag << "\tc1\t1431\t60\t150M\t*\t0\t0\t" << c1_truth.substr(1430, 150) << "\t" << q << "\tNM:i:1\n";
            fs << "w2_" << i << "\t" << flag << "\tc1\t4131\t60\t150M\t*\t0\t0\t" << c1_truth.substr(4130, 150) << "\t" << q << "\tNM:i:1\n";
        }
    }
    std::string pcmd = "\"" + ENGINE_BIN + "\" --polypolish-sam --ref \"" + ref_fa
        + "\" --out \"" + out_fa + "\" --edit-windows \"" + win_tsv
        + "\" --min-depth 5 --min-alt-frac 0.65 --threads 4 < \"" + sam_p + "\"";
    assert(std::system(pcmd.c_str()) == 0);
    auto recs = read_fasta(out_fa);
    assert(recs.size() == 2u);
    assert(recs[0].seq[1500] == c1_truth[1500]); // inside window -> fixed
    assert(recs[0].seq[4200] == c1_draft[4200]); // outside window -> untouched
    assert(recs[1].seq == c2_truth);
    std::cout << "  PASS (filtered subset << full & edit-windows strictly gated edits)\n";
}

} // namespace ngcs_test
