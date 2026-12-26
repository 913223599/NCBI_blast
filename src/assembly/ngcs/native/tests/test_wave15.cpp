// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

// TEST 87: Wave 15 adaptive sys_min_alt & bidirectional Anchor-Walk EC
void test_87_anchor_walk_ec() {
    std::cout << "[TEST 87] Wave 15 bidirectional Anchor-Walk EC (isolate tail errors, meta 15x guard, repeat stop)...\n";
    auto mutate_diff = [](char c) -> char {
        switch (c) {
            case 'A': return 'G';
            case 'C': return 'T';
            case 'G': return 'C';
            default:  return 'A';
        }
    };

    // (a) Isolate 16x PE101 Q30 with 3' tail errors (last 25 bp, spacing 4-6 bp) & 5' head errors (first 20 bp)
    {
        std::mt19937_64 rng(87001);
        std::string ref = make_random_dna(4000, rng);
        std::string r1p = TMP_DIR + "/t87a_r1.fq";
        std::string r2p = TMP_DIR + "/t87a_r2.fq";
        std::vector<std::string> clean_reads;
        std::string tail_err_seq;
        std::string head_err_seq;
        size_t tail_err_slot = 0;
        size_t head_err_slot = 0;
        size_t clean_slot = 0;
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            // Deterministic 16x coverage across [0, 3800] (stride ~6 bp)
            for (size_t pos = 0; pos + 101 <= 3800; pos += 6) {
                std::string s1 = ref.substr(pos, 101);
                std::string s2 = rev_comp_str(ref.substr(pos + 90, 101));
                f1 << "@r" << id << "/1\n" << s1 << "\n+\n" << std::string(101, '?') << "\n"; // '?' = Q30
                f2 << "@r" << id << "/2\n" << s2 << "\n+\n" << std::string(101, '?') << "\n";
                id++;
            }
            // Append 1 clean control read
            clean_slot = id * 2u;
            std::string c1 = ref.substr(1500, 101);
            clean_reads.push_back(c1);
            f1 << "@ctrl/1\n" << c1 << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@ctrl/2\n" << rev_comp_str(ref.substr(1600, 101)) << "\n+\n" << std::string(101, '?') << "\n";
            id++;

            // Append 1 read with 4 phased errors inside last 25 bp (positions 78, 84, 89, 95)
            tail_err_slot = id * 2u;
            std::string t_true = ref.substr(1800, 101);
            tail_err_seq = t_true;
            for (size_t p : {78u, 84u, 89u, 95u}) tail_err_seq[p] = mutate_diff(tail_err_seq[p]);
            f1 << "@tail_err/1\n" << tail_err_seq << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@tail_err/2\n" << rev_comp_str(ref.substr(1900, 101)) << "\n+\n" << std::string(101, '?') << "\n";
            id++;

            // Append 1 read with 2 errors inside first 20 bp (positions 5, 14)
            head_err_slot = id * 2u;
            std::string h_true = ref.substr(2200, 101);
            head_err_seq = h_true;
            for (size_t p : {5u, 14u}) head_err_seq[p] = mutate_diff(head_err_seq[p]);
            f1 << "@head_err/1\n" << head_err_seq << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@head_err/2\n" << rev_comp_str(ref.substr(2300, 101)) << "\n+\n" << std::string(101, '?') << "\n";
            id++;
        }

        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        auto rep = LightweightReadCorrector::correct_pool(pool, 2, 64ULL * 1024 * 1024, "isolate");
        std::string got_clean, got_tail, got_head;
        pool.decode_slot_into(clean_slot, got_clean);
        pool.decode_slot_into(tail_err_slot, got_tail);
        pool.decode_slot_into(head_err_slot, got_head);
        std::cout << "  (a) fixed_bases=" << rep.bases_corrected
                  << " tail_match=" << (got_tail == ref.substr(1800, 101))
                  << " head_match=" << (got_head == ref.substr(2200, 101)) << "\n";
        assert(got_clean == clean_reads[0]);
        assert(got_tail == ref.substr(1800, 101));
        assert(got_head == ref.substr(2200, 101));
    }

    // (b) Metagenome 100x major + 15x single-SNP minor strain (Q30): zero SNP loss
    {
        std::mt19937_64 rng(87002);
        std::string major = make_random_dna(1200, rng);
        std::string minor = major;
        const size_t snp_pos = 600;
        minor[snp_pos] = mutate_diff(major[snp_pos]);
        std::string r1p = TMP_DIR + "/t87b_r1.fq";
        std::string r2p = TMP_DIR + "/t87b_r2.fq";
        std::vector<size_t> minor_slots;
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            for (int c = 0; c < 100; ++c) {
                size_t p = static_cast<size_t>(550 - (c % 25));
                std::string s1 = major.substr(p, 101);
                std::string s2 = rev_comp_str(major.substr(p + 120, 101));
                f1 << "@M" << id << "/1\n" << s1 << "\n+\n" << std::string(101, '?') << "\n";
                f2 << "@M" << id << "/2\n" << s2 << "\n+\n" << std::string(101, '?') << "\n";
                id++;
            }
            for (int c = 0; c < 15; ++c) {
                size_t p = static_cast<size_t>(550 - (c % 15));
                minor_slots.push_back(id * 2u);
                std::string s1 = minor.substr(p, 101);
                std::string s2 = rev_comp_str(minor.substr(p + 120, 101));
                f1 << "@m" << id << "/1\n" << s1 << "\n+\n" << std::string(101, '?') << "\n";
                f2 << "@m" << id << "/2\n" << s2 << "\n+\n" << std::string(101, '?') << "\n";
                id++;
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        auto rep = LightweightReadCorrector::correct_pool(pool, 2, 64ULL * 1024 * 1024, "metagenome");
        size_t kept_minor = 0;
        std::string buf;
        for (size_t i = 0; i < minor_slots.size(); ++i) {
            size_t p = static_cast<size_t>(550 - (i % 15));
            pool.decode_slot_into(minor_slots[i], buf);
            if (buf[snp_pos - p] == minor[snp_pos]) kept_minor++;
        }
        std::cout << "  (b) meta fixed=" << rep.bases_corrected << " minor_kept=" << kept_minor << "/15\n";
        assert(kept_minor == 15u);
    }

    // (c) Isolate equal-coverage (12x vs 12x) true repeat bifurcation: no base rewritten at fork
    {
        std::mt19937_64 rng(87003);
        std::string shared = make_random_dna(200, rng);
        std::string armA = shared + make_random_dna(150, rng);
        std::string armB = shared + make_random_dna(150, rng);
        if (armB[200] == armA[200]) armB[200] = mutate_diff(armA[200]);
        std::string r1p = TMP_DIR + "/t87c_r1.fq";
        std::string r2p = TMP_DIR + "/t87c_r2.fq";
        std::vector<std::pair<size_t, std::string>> check_reads;
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            for (int c = 0; c < 12; ++c) {
                std::string sa = armA.substr(150, 101);
                std::string sb = armB.substr(150, 101);
                check_reads.emplace_back(id * 2u, sa);
                f1 << "@A" << id << "/1\n" << sa << "\n+\n" << std::string(101, '?') << "\n";
                f2 << "@A" << id << "/2\n" << rev_comp_str(armA.substr(220, 101)) << "\n+\n" << std::string(101, '?') << "\n";
                id++;
                check_reads.emplace_back(id * 2u, sb);
                f1 << "@B" << id << "/1\n" << sb << "\n+\n" << std::string(101, '?') << "\n";
                f2 << "@B" << id << "/2\n" << rev_comp_str(armB.substr(220, 101)) << "\n+\n" << std::string(101, '?') << "\n";
                id++;
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        auto rep = LightweightReadCorrector::correct_pool(pool, 2, 64ULL * 1024 * 1024, "isolate");
        std::string buf;
        for (const auto& [slot, exp_seq] : check_reads) {
            pool.decode_slot_into(slot, buf);
            assert(buf == exp_seq);
        }
        std::cout << "  (c) repeat bifurcation untouched (fixed=" << rep.bases_corrected << ")\n";
    }
    std::cout << "  PASS\n";
}

// TEST 88: Wave 15 spanning-read & merged-read direct dead-end bridging
void test_88_spanning_read_deadend_bridge() {
    std::cout << "[TEST 88] Wave 15 spanning-read dead-end bridging (trim, dup guard, meta support)...\n";
    auto append_nib_read = [](MergeReport& mr, const std::string& seq) {
        std::vector<uint8_t> nibs;
        nibs.reserve(seq.size());
        for (char c : seq) {
            uint8_t b = char_to_2bit(c);
            nibs.push_back((b == 0xFFu) ? 0u : static_cast<uint8_t>((3u << 2) | (b & 3u)));
        }
        mr.append_packed_read(nibs, 0u);
    };

    // (a) Gap=15 bp with 14 bp bad tail on u0 and 16 bp bad head on u1, bridged by 3 unmapped reads + 1 merged read
    {
        std::mt19937_64 rng(88001);
        std::string left_true = make_random_dna(500, rng);
        std::string gap_true = make_random_dna(15, rng);
        std::string right_true = make_random_dna(500, rng);
        std::string truth = left_true + gap_true + right_true;
        std::string bad_tail = make_random_dna(14, rng);
        std::string bad_head = make_random_dna(16, rng);

        BidirectedUnitigGraph g(77);
        g.nodes.push_back(Unitig{0, left_true + bad_tail, 15.0, false, true});
        g.nodes.push_back(Unitig{1, bad_head + right_true, 15.0, false, true});
        g.out_adj.assign(4, {});

        std::string r1p = TMP_DIR + "/t88a_r1.fq";
        std::string r2p = TMP_DIR + "/t88a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            for (int i = 0; i < 3; ++i) {
                size_t st = 455u - static_cast<size_t>(i * 3u);
                std::string sp = truth.substr(st, 101);
                std::string mate = rev_comp_str(truth.substr(550u + static_cast<size_t>(i * 5u), 101));
                f1 << "@sp" << i << "/1\n" << sp << "\n+\n" << std::string(101, '?') << "\n";
                f2 << "@sp" << i << "/2\n" << mate << "\n+\n" << std::string(101, '?') << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        MergeReport merged;
        merged.pair_to_merged.assign(pool.pair_count(), UINT32_MAX);
        merged.pair_to_merged[0] = 0u;
        append_nib_read(merged, truth.substr(440, 140));

        ReadPathStore rps;
        rps.has_r2 = true;
        rps.mappings.assign(pool.slot_count(), ReadPathStore::ReadMapping{}); // mark all raw reads unmapped
        rps.merged_mappings.assign(pool.pair_count(), ReadPathStore::ReadMapping{});

        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
            g, rps, &pool, &merged, 2, "isolate"
        );
        auto act = g.collect_active_unitigs();
        std::cout << "  (a) bridged=" << bridged << " active=" << act.size()
                  << " len=" << (act.empty() ? 0 : act[0].seq.size())
                  << " expected=" << truth.size() << "\n";
        assert(bridged == 1u);
        assert(act.size() == 1u);
        assert(act[0].seq == truth || rev_comp_str(act[0].seq) == truth);
    }

    // (a2) Overlap=20 bp with 14 bp bad tail and 16 bp bad head
    {
        std::mt19937_64 rng(88002);
        std::string truth = make_random_dna(1000, rng);
        std::string left_true = truth.substr(0, 510);
        std::string right_true = truth.substr(490); // 20 bp overlap [490, 510)
        BidirectedUnitigGraph g(77);
        g.nodes.push_back(Unitig{0, left_true + make_random_dna(14, rng), 15.0, false, true});
        g.nodes.push_back(Unitig{1, make_random_dna(16, rng) + right_true, 15.0, false, true});
        g.out_adj.assign(4, {});

        std::string r1p = TMP_DIR + "/t88a2_r1.fq";
        std::string r2p = TMP_DIR + "/t88a2_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            for (int i = 0; i < 3; ++i) {
                std::string sp = truth.substr(450u + static_cast<size_t>(i * 2u), 101);
                std::string mate = rev_comp_str(truth.substr(580u, 101));
                f1 << "@ov" << i << "/1\n" << sp << "\n+\n" << std::string(101, '?') << "\n";
                f2 << "@ov" << i << "/2\n" << mate << "\n+\n" << std::string(101, '?') << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        ReadPathStore rps;
        rps.has_r2 = true;
        rps.mappings.assign(pool.slot_count(), ReadPathStore::ReadMapping{});
        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
            g, rps, &pool, nullptr, 2, "isolate"
        );
        auto act = g.collect_active_unitigs();
        assert(bridged == 1u && act.size() == 1u);
        assert(act[0].seq == truth || rev_comp_str(act[0].seq) == truth);
    }

    // (b) Duplicate 25-mer repeat prefix/suffix shared by two pairs -> unique seed guard rejects (bridged == 0)
    {
        std::mt19937_64 rng(88003);
        std::string rep_end = make_random_dna(180, rng);
        std::string gap_seq = make_random_dna(10, rng);
        std::string rep_beg = make_random_dna(180, rng);
        std::string p0 = make_random_dna(300, rng) + rep_end;
        std::string p1 = make_random_dna(300, rng) + rep_end;
        std::string q0 = rep_beg + make_random_dna(300, rng);
        std::string q1 = rep_beg + make_random_dna(300, rng);
        BidirectedUnitigGraph g(77);
        g.nodes.push_back(Unitig{0, p0, 15.0, false, true});
        g.nodes.push_back(Unitig{1, p1, 15.0, false, true});
        g.nodes.push_back(Unitig{2, q0, 15.0, false, true});
        g.nodes.push_back(Unitig{3, q1, 15.0, false, true});
        g.out_adj.assign(8, {});

        std::string bridge_read = rep_end.substr(135) + gap_seq + rep_beg.substr(0, 46);
        std::string r1p = TMP_DIR + "/t88b_r1.fq";
        std::string r2p = TMP_DIR + "/t88b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            for (int i = 0; i < 4; ++i) {
                f1 << "@d" << i << "/1\n" << bridge_read << "\n+\n" << std::string(bridge_read.size(), '?') << "\n";
                f2 << "@d" << i << "/2\n" << make_random_dna(101, rng) << "\n+\n" << std::string(101, '?') << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        ReadPathStore rps;
        rps.has_r2 = true;
        rps.mappings.assign(pool.slot_count(), ReadPathStore::ReadMapping{});
        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
            g, rps, &pool, nullptr, 2, "isolate"
        );
        std::cout << "  (b) dup-seed bridged=" << bridged << "\n";
        assert(bridged == 0u);
    }

    // (c) Metagenome support threshold: 2 reads rejected, 3 reads accepted
    {
        std::mt19937_64 rng(88004);
        std::string truth = make_random_dna(1000, rng);
        std::string left_true = truth.substr(0, 495);
        std::string right_true = truth.substr(505);
        auto run_meta_case = [&](int n_reads) -> size_t {
            BidirectedUnitigGraph g(77);
            g.nodes.push_back(Unitig{0, left_true, 15.0, false, true});
            g.nodes.push_back(Unitig{1, right_true, 14.0, false, true});
            g.out_adj.assign(4, {});
            std::string r1p = TMP_DIR + "/t88c_r1.fq";
            std::string r2p = TMP_DIR + "/t88c_r2.fq";
            {
                std::ofstream f1(r1p), f2(r2p);
                for (int i = 0; i < n_reads; ++i) {
                    std::string sp = truth.substr(450u + static_cast<size_t>(i * 2u), 101);
                    f1 << "@m" << i << "/1\n" << sp << "\n+\n" << std::string(101, '?') << "\n";
                    f2 << "@m" << i << "/2\n" << make_random_dna(101, rng) << "\n+\n" << std::string(101, '?') << "\n";
                }
            }
            ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
            ReadPathStore rps;
            rps.has_r2 = true;
            rps.mappings.assign(pool.slot_count(), ReadPathStore::ReadMapping{});
            return DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
                g, rps, &pool, nullptr, 2, "metagenome"
            );
        };
        assert(run_meta_case(2) == 0u);
        assert(run_meta_case(3) == 1u);
    }
    std::cout << "  PASS\n";
}

// TEST 89: Wave 15 clip_tips merged-read error tips, short blind ends & symmetric deadlock
void test_89_clip_tips_merged_and_deadlocks() {
    std::cout << "[TEST 89] Wave 15 clip_tips (179 bp merged tip, short blind end, symmetric deadlock)...\n";
    std::mt19937_64 rng(89001);
    constexpr int k = 77;
    constexpr size_t ol = 76;

    // (a) 179 bp cov=2.0 merged-read error tip clipped with eff_read_len=179; 179 bp cov=6.0 real dead-end preserved
    {
        std::string trunk = make_random_dna(6000, rng);
        std::string a = trunk.substr(0, 1000);
        std::string b = trunk.substr(1000 - ol);
        std::string tip_err = a.substr(1000 - ol, ol) + make_random_dna(179 - ol, rng);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, a, 6.0, false, true});
        g.nodes.push_back({1, b, 6.0, false, true});
        g.nodes.push_back({2, tip_err, 2.0, false, true});
        g.out_adj.assign(6, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        size_t c1 = g.clip_tips("isolate", 179.0);
        assert(c1 == 1u);
        assert(g.nodes[2].active == false);

        BidirectedUnitigGraph g_keep(k);
        g_keep.nodes.push_back({0, a, 6.0, false, true});
        g_keep.nodes.push_back({1, b, 6.0, false, true});
        g_keep.nodes.push_back({2, tip_err, 6.0, false, true});
        g_keep.out_adj.assign(6, {});
        g_keep.add_edge({0, 0}, {1, 0});
        g_keep.add_edge({0, 0}, {2, 0});
        size_t c2 = g_keep.clip_tips("isolate", 179.0);
        assert(c2 == 0u);
        assert(g_keep.nodes[2].active == true);
    }

    // (b) Isolate short blind end (81 bp, cov=3.0) vs non-dead-end sibling (120 bp, cov=2.9, out_deg=1)
    {
        std::string a = make_random_dna(5000, rng);
        std::string sib = a.substr(5000 - ol, ol) + make_random_dna(120 - ol, rng);
        std::string nxt = sib.substr(120 - ol, ol) + make_random_dna(500, rng);
        std::string blind = a.substr(5000 - ol, ol) + make_random_dna(81 - ol, rng);
        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, a, 6.2, false, true});
        g.nodes.push_back({1, sib, 2.9, false, true});
        g.nodes.push_back({2, nxt, 5.5, false, true});
        g.nodes.push_back({3, blind, 3.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({1, 0}, {2, 0});
        g.add_edge({0, 0}, {3, 0});
        size_t clipped = g.clip_tips("isolate", 101.0);
        assert(clipped == 1u);
        assert(!g.nodes[3].active);
        assert(g.nodes[1].active);
    }

    // (c) Symmetric short dead-end tips (90 bp cov=2.5 vs 105 bp cov=2.8): isolate keeps 1, meta keeps both
    {
        std::string a = make_random_dna(5000, rng);
        std::string t1 = a.substr(5000 - ol, ol) + make_random_dna(90 - ol, rng);
        std::string t2 = a.substr(5000 - ol, ol) + make_random_dna(105 - ol, rng);
        BidirectedUnitigGraph gi(k);
        gi.nodes.push_back({0, a, 6.5, false, true});
        gi.nodes.push_back({1, t1, 2.5, false, true});
        gi.nodes.push_back({2, t2, 2.8, false, true});
        gi.out_adj.assign(6, {});
        gi.add_edge({0, 0}, {1, 0});
        gi.add_edge({0, 0}, {2, 0});
        assert(gi.clip_tips("isolate", 101.0) == 1u);
        assert(!gi.nodes[1].active && gi.nodes[2].active);

        BidirectedUnitigGraph gm(k);
        gm.nodes.push_back({0, a, 6.5, false, true});
        gm.nodes.push_back({1, t1, 2.5, false, true});
        gm.nodes.push_back({2, t2, 2.8, false, true});
        gm.out_adj.assign(6, {});
        gm.add_edge({0, 0}, {1, 0});
        gm.add_edge({0, 0}, {2, 0});
        assert(gm.clip_tips("metagenome", 101.0) == 0u);
        assert(gm.nodes[1].active && gm.nodes[2].active);
    }

    // (d) High-depth 2-copy repeat (cov=180) with real single-copy exits (~90x) in component local_med=90:
    //     neither is_short_blind_end nor sym_deadlock may clip real single-copy exits!
    {
        constexpr int hk = 119;
        constexpr size_t hol = 118;
        std::string trunk = make_random_dna(5000, rng);
        std::string rep = trunk.substr(5000 - hol, hol) + make_random_dna(500 - hol, rng);
        std::string sc1 = rep.substr(500 - hol, hol) + make_random_dna(140 - hol, rng);
        std::string sc2 = rep.substr(500 - hol, hol) + make_random_dna(135 - hol, rng);
        BidirectedUnitigGraph gh(hk);
        gh.nodes.push_back({0, trunk, 90.0, false, true});
        gh.nodes.push_back({1, rep, 180.0, false, true});
        gh.nodes.push_back({2, sc1, 90.0, false, true});
        gh.nodes.push_back({3, sc2, 88.0, false, true});
        gh.out_adj.assign(8, {});
        gh.add_edge({0, 0}, {1, 0});
        gh.add_edge({1, 0}, {2, 0});
        gh.add_edge({1, 0}, {3, 0});
        assert(gh.clip_tips("isolate", 200.0) == 0u);
        assert(gh.nodes[2].active && gh.nodes[3].active);

        // Also test a 135 bp cov=90 dead-end alongside a non-dead-end 180x sibling
        std::string sib_nxt = sc1.substr(140 - hol, hol) + make_random_dna(600, rng);
        gh.nodes[2].cov = 180.0;
        gh.nodes.push_back({4, sib_nxt, 180.0, false, true});
        gh.out_adj.emplace_back();
        gh.out_adj.emplace_back();
        gh.add_edge({2, 0}, {4, 0});
        gh.nodes[3].cov = 90.0;
        assert(gh.clip_tips("isolate", 200.0) == 0u);
        assert(gh.nodes[3].active);
    }
    std::cout << "  PASS\n";
}

// TEST 90: Wave 15 low expected_peak guard in estimate_spectral_snr_valley
void test_90_snr_low_expected_peak_guard() {
    std::cout << "[TEST 90] Wave 15 estimate_spectral_snr_valley low expected_peak=3.2 guard...\n";
    CoverageHistogram h;
    // Monotone decaying single-copy tail at 2..4 plus a small 7x rRNA repeat bump around 21
    h.add(1, 500000);
    h.add(2, 180000);
    h.add(3, 120000);
    h.add(4, 65000);
    h.add(5, 25000);
    h.add(6, 9000);
    h.add(7, 3000);
    h.add(18, 2000);
    h.add(19, 3500);
    h.add(20, 5000);
    h.add(21, 6000);
    h.add(22, 4800);
    h.add(23, 3000);
    h.add(24, 1500);
    auto est = estimate_spectral_snr_valley(h, "isolate", 3.2);
    std::cout << "  main_peak=" << est.main_peak
              << " has_clear_valley=" << est.has_clear_valley
              << " min_cov=" << est.min_cov << "\n";
    assert(est.main_peak != 21);
    assert(est.main_peak <= 6);
    assert(!est.has_clear_valley);
    assert(est.min_cov == 2u);
    std::cout << "  PASS\n";
}

// TEST 91: Wave 15B bilateral competing short weak bridge removal
void test_91_bilateral_weak_bridge_removal() {
    std::cout << "[TEST 91] Wave 15B bilateral competing chimeric bridge removal...\n";
    std::mt19937_64 rng(91001);
    constexpr int k = 77;
    constexpr size_t ol = 76;

    // (a) A->B and C->D real paths bridged by a 152 bp cov=2.0 bilateral competing chimeric bridge M (A->M->D)
    auto make_graph = [&]() -> BidirectedUnitigGraph {
        std::string a = make_random_dna(5000, rng);
        std::string b = a.substr(5000 - ol, ol) + make_random_dna(5000 - ol, rng);
        std::string c = make_random_dna(5000, rng);
        std::string d = c.substr(5000 - ol, ol) + make_random_dna(5000 - ol, rng);
        std::string m = a.substr(5000 - ol, ol) + d.substr(0, ol); // len=152
        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, a, 8.0, false, true});
        g.nodes.push_back({1, b, 8.2, false, true});
        g.nodes.push_back({2, c, 8.5, false, true});
        g.nodes.push_back({3, d, 7.9, false, true});
        g.nodes.push_back({4, m, 2.0, false, true});
        g.out_adj.assign(10, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({0, 0}, {4, 0});
        g.add_edge({4, 0}, {3, 0});
        return g;
    };

    {
        BidirectedUnitigGraph gi = make_graph();
        size_t rem = gi.remove_weak_bridges("isolate");
        assert(rem == 1u);
        assert(!gi.nodes[4].active);
        gi.contract_linear_paths();
        auto act = gi.collect_active_unitigs();
        assert(act.size() == 2u);
        assert(act[0].seq.size() == 10000u - ol && act[1].seq.size() == 10000u - ol);
    }

    // (b) Unique high-GC bridge A->U(150bp,2.0x)->B with NO competing siblings must be preserved
    {
        std::string a = make_random_dna(5000, rng);
        std::string u = a.substr(5000 - ol, ol) + make_random_dna(150 - ol, rng);
        std::string b = u.substr(150 - ol, ol) + make_random_dna(5000 - ol, rng);
        BidirectedUnitigGraph gu(k);
        gu.nodes.push_back({0, a, 8.0, false, true});
        gu.nodes.push_back({1, u, 2.0, false, true});
        gu.nodes.push_back({2, b, 8.0, false, true});
        gu.out_adj.assign(6, {});
        gu.add_edge({0, 0}, {1, 0});
        gu.add_edge({1, 0}, {2, 0});
        assert(gu.remove_weak_bridges("isolate") == 0u);
        assert(gu.nodes[1].active);
    }

    // (c) Metagenome must preserve low-cov bridge
    {
        BidirectedUnitigGraph gm = make_graph();
        assert(gm.remove_weak_bridges("metagenome") == 0u);
        assert(gm.nodes[4].active);
    }
    std::cout << "  PASS\n";
}

// TEST 92: Wave 15B spanning-read raw_gap/mapped-end-window & exact global-unique overlap bridging
void test_92_spanning_raw_gap_mapped_and_exact_overlap() {
    std::cout << "[TEST 92] Wave 15B spanning-read fixes & global-unique exact overlap bridging...\n";
    auto mutate_diff = [](char c) -> char {
        switch (c) {
            case 'A': return 'G';
            case 'C': return 'T';
            case 'G': return 'C';
            default:  return 'A';
        }
    };

    // (a) 45 bp exact overlap; read 0 lies wholly inside u0 end window (marked MAPPED in rps!),
    //     read 1 carries 2 sequencing errors in its outermost 5 bp while spanning cores cleanly.
    {
        std::mt19937_64 rng(92001);
        std::string truth = make_random_dna(1000, rng);
        std::string left_s = truth.substr(0, 520);
        std::string right_s = truth.substr(475); // exact 45 bp overlap [475, 520)

        BidirectedUnitigGraph g(77);
        g.nodes.push_back({0, left_s, 12.0, false, true});
        g.nodes.push_back({1, right_s, 11.0, false, true});
        g.out_adj.assign(4, {});

        std::string r1p = TMP_DIR + "/t92a_r1.fq";
        std::string r2p = TMP_DIR + "/t92a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            // Read 0: [419, 520) lies completely inside u0 (length 520) and spans right_s[0..45)
            std::string r0 = truth.substr(419, 101);
            // Read 1: [445, 546) with 2 terminal errors at positions 0 and 1 (outermost 5 bp)
            std::string r1 = truth.substr(445, 101);
            r1[0] = mutate_diff(r1[0]);
            r1[2] = mutate_diff(r1[2]);
            f1 << "@sp0/1\n" << r0 << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@sp0/2\n" << rev_comp_str(truth.substr(600, 101)) << "\n+\n" << std::string(101, '?') << "\n";
            f1 << "@sp1/1\n" << r1 << "\n+\n" << std::string(101, '?') << "\n";
            f2 << "@sp1/2\n" << rev_comp_str(truth.substr(610, 101)) << "\n+\n" << std::string(101, '?') << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        ReadPathStore rps;
        rps.has_r2 = true;
        rps.mappings.assign(pool.slot_count(), ReadPathStore::ReadMapping{});
        rps.path_pool.push_back(OrientNode{0, 0});
        rps.mappings[0].flags = ReadPathStore::FLAG_MAPPED | ReadPathStore::FLAG_UNIQUE;
        rps.mappings[0].path_off = 0u;
        rps.mappings[0].path_len = 1u;
        rps.mappings[0].start_off = 419u;
        rps.mappings[0].end_off = 0u; // at very 3' end of u0

        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_spanning_reads(
            g, rps, &pool, nullptr, 2, "isolate"
        );
        auto act = g.collect_active_unitigs();
        std::cout << "  (a) bridged=" << bridged << " len=" << (act.empty() ? 0 : act[0].seq.size())
                  << " exp=" << truth.size() << "\n";
        assert(bridged == 1u && act.size() == 1u);
        assert(act[0].seq == truth || rev_comp_str(act[0].seq) == truth);
    }

    // (b) Global-unique 28 bp exact dead-end overlap (no reads): must merge;
    //     adding a 3rd active node carrying that 28 bp sequence must reject (bridged == 0).
    {
        std::mt19937_64 rng(92002);
        std::string truth = make_random_dna(1000, rng);
        std::string left_s = truth.substr(0, 514);
        std::string right_s = truth.substr(486); // exact 28 bp overlap [486, 514)
        std::string ov28 = truth.substr(486, 28);

        {
            BidirectedUnitigGraph g(77);
            g.nodes.push_back({0, left_s, 10.0, false, true});
            g.nodes.push_back({1, right_s, 10.5, false, true});
            g.out_adj.assign(4, {});
            ReadPathStore rps;
            size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_exact_overlap(g, rps, "isolate");
            auto act = g.collect_active_unitigs();
            std::cout << "  (b1) unique_ov28 bridged=" << bridged << " len=" << (act.empty() ? 0 : act[0].seq.size()) << "\n";
            assert(bridged == 1u && act.size() == 1u);
            assert(act[0].seq == truth || rev_comp_str(act[0].seq) == truth);
        }

        {
            BidirectedUnitigGraph g(77);
            g.nodes.push_back({0, left_s, 10.0, false, true});
            g.nodes.push_back({1, right_s, 10.5, false, true});
            std::string rep_node = make_random_dna(200, rng) + ov28 + make_random_dna(200, rng);
            g.nodes.push_back({2, rep_node, 20.0, false, true});
            g.out_adj.assign(6, {});
            ReadPathStore rps;
            size_t bridged = DeadEndLocalAssembler::bridge_dead_ends_by_exact_overlap(g, rps, "isolate");
            std::cout << "  (b2) dup_ov28 bridged=" << bridged << "\n";
            assert(bridged == 0u);
        }
    }
    std::cout << "  PASS\n";
}

// TEST 93: Wave 15D high-depth bifurcating/multi-hop prior seam projection chimera guard
void test_93_prior_projection_high_depth_chimera_seam_guard() {
    std::cout << "[TEST 93] Wave 15D prior_projection high-depth chimera seam guard & low-cov preservation...\n";
    constexpr int prev_k = 99;
    constexpr int cur_k = 119;
    constexpr size_t prev_ol = static_cast<size_t>(prev_k - 1); // 98 bp
    constexpr size_t rep_len = 111u; // > prev_k (99), < cur_k (119)

    auto build_fork_fixture = [&](double cov_val, std::string& t1, std::string& t2, std::string& f1, std::string& f2,
                                  std::string& a1, std::string& r_seq, std::string& b1,
                                  BidirectedUnitigGraph& prev_g, uint64_t seed) {
        std::mt19937_64 rng(seed);
        std::string a1_pre = make_random_dna(162, rng);
        std::string a2_pre = make_random_dna(162, rng);
        r_seq = make_random_dna(rep_len, rng);
        std::string b1_suf = make_random_dna(162, rng);
        std::string b2_suf = make_random_dna(162, rng);

        t1 = a1_pre + r_seq + b1_suf; // 435 bp
        t2 = a2_pre + r_seq + b2_suf; // 435 bp
        f1 = a1_pre + r_seq + b2_suf; // chimeric A1 -> R -> B2
        f2 = a2_pre + r_seq + b1_suf; // chimeric A2 -> R -> B1

        a1 = a1_pre + r_seq.substr(0, prev_ol); // 260 bp
        std::string a2 = a2_pre + r_seq.substr(0, prev_ol);
        b1 = r_seq.substr(rep_len - prev_ol) + b1_suf; // 260 bp
        std::string b2 = r_seq.substr(rep_len - prev_ol) + b2_suf;

        prev_g = BidirectedUnitigGraph(prev_k);
        prev_g.nodes.push_back({0, a1, cov_val, false, true});
        prev_g.nodes.push_back({1, a2, cov_val, false, true});
        prev_g.nodes.push_back({2, r_seq, cov_val * 2.0, false, true});
        prev_g.nodes.push_back({3, b1, cov_val, false, true});
        prev_g.nodes.push_back({4, b2, cov_val, false, true});
        prev_g.out_adj.assign(10, {});
        prev_g.add_edge({0, 0}, {2, 0});
        prev_g.add_edge({1, 0}, {2, 0});
        prev_g.add_edge({2, 0}, {3, 0});
        prev_g.add_edge({2, 0}, {4, 0});
    };

    auto lookup_k119 = [&](const CanonicalKmerTable<uint256_kmer>& tbl, const std::string& seq119) -> uint32_t {
        uint256_kmer km;
        assert(tbl.codec.encode(seq119, 0, km));
        uint256_kmer ck = tbl.codec.canonical(km);
        const uint64_t h = KmerHasher<uint256_kmer>{}(ck);
        const int p = CanonicalKmerTable<uint256_kmer>::part_of_hash(h);
        const uint32_t* val = tbl.parts[static_cast<size_t>(p)].find_by_hash(ck, h);
        return val ? (*val & CanonicalKmerTable<uint256_kmer>::COUNT_MASK) : 0u;
    };

    auto seq_matches = [](const std::string& a, const std::string& b) -> bool {
        return a == b || a == rev_comp_str(b);
    };

    // (a) High-depth isolate (min_cov=10, cur_main_peak=80): reject 1x Bloom & 3x chimeric multi-hop seams
    {
        std::string t1, t2, f1, f2, a1, r_seq, b1;
        BidirectedUnitigGraph prev_g(prev_k);
        build_fork_fixture(80.0, t1, t2, f1, f2, a1, r_seq, b1, prev_g, 93001);

        std::string fq1 = TMP_DIR + "/t93a_r1.fq";
        {
            std::ofstream ofs(fq1);
            // Cover both true full-length paths thoroughly with 150 bp sliding reads (12x each window)
            size_t id = 0;
            for (int copy = 0; copy < 12; ++copy) {
                for (size_t pos = 0; pos + 150u <= t1.size(); pos += 10u) {
                    ofs << "@T1_" << id++ << "\n" << t1.substr(pos, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
                    ofs << "@T2_" << id++ << "\n" << t2.substr(pos, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
                }
                ofs << "@T1E_" << id++ << "\n" << t1.substr(t1.size() - 150u, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
                ofs << "@T2E_" << id++ << "\n" << t2.substr(t2.size() - 150u, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
            }
            // F1: 1x PCR chimera crossing R [142..292) -> enters Bloom only (cur_c=0)
            ofs << "@F1_0\n" << f1.substr(142u, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
            // F2: 3x low-support chimera crossing R [142..292) -> cur_c=3 < seam_min_c=5
            for (int i = 0; i < 3; ++i) {
                ofs << "@F2_" << i << "\n" << f2.substr(142u, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, "");
        assert(pool.loaded);
        CanonicalKmerTable<uint256_kmer> tbl(cur_k, 2, 4096, 16ULL * 1024 * 1024);
        tbl.ingest_pool(pool);

        inject_prior_graph(tbl, prev_g, prev_k, 10u, 10.0, 150.0, 80, "isolate");
        // Unique chimeric 119-mers crossing the entire 111 bp repeat R (start at 158..161: 4 bp flank each side)
        std::string f1_cross = f1.substr(158u, static_cast<size_t>(cur_k));
        std::string f2_cross = f2.substr(158u, static_cast<size_t>(cur_k));
        uint32_t c_f1 = lookup_k119(tbl, f1_cross);
        uint32_t c_f2 = lookup_k119(tbl, f2_cross);
        std::cout << "  (a) chimera cross counts: F1(1x)=" << c_f1 << " F2(3x)=" << c_f2 << "\n";
        assert(c_f1 < 10u);
        assert(c_f2 < 10u);

        auto unitigs = tbl.extract_compacted_unitigs(10u);
        assert(unitigs.size() == 2u);
        bool got_t1 = seq_matches(unitigs[0].seq, t1) || seq_matches(unitigs[1].seq, t1);
        bool got_t2 = seq_matches(unitigs[0].seq, t2) || seq_matches(unitigs[1].seq, t2);
        assert(got_t1 && got_t2);
    }

    // (b) Low-coverage isolate (min_cov=2, cur_main_peak=5) & low-abundance meta companion (min_cov=4, peak=200, path_cov=8.0):
    //     1x Bloom-supported true seam across R MUST be raised to >= min_cov.
    auto check_low_cov_rescue = [&](const std::string& mode, uint32_t min_cov, int main_peak, double path_cov, uint64_t seed, const char* tag) {
        std::string t1, t2, f1, f2, a1, r_seq, b1;
        BidirectedUnitigGraph prev_g(prev_k);
        build_fork_fixture(path_cov, t1, t2, f1, f2, a1, r_seq, b1, prev_g, seed);

        std::string fq1 = TMP_DIR + "/t93b_" + tag + ".fq";
        {
            std::ofstream ofs(fq1);
            for (int c = 0; c < 6; ++c) {
                ofs << "@L" << c << "\n" << t1.substr(0, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
                ofs << "@R" << c << "\n" << t1.substr(t1.size() - 150u, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
            }
            // Only 1 read spanning R along T1 (enters Bloom only)
            ofs << "@SP0\n" << t1.substr(142u, 150u) << "\n+\n" << std::string(150u, 'I') << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, "");
        assert(pool.loaded);
        CanonicalKmerTable<uint256_kmer> tbl(cur_k, 2, 4096, 16ULL * 1024 * 1024);
        tbl.ingest_pool(pool);

        inject_prior_graph(tbl, prev_g, prev_k, min_cov, 2.0, 150.0, main_peak, mode);
        std::string t1_cross = t1.substr(158u, static_cast<size_t>(cur_k));
        uint32_t c_t1 = lookup_k119(tbl, t1_cross);
        std::cout << "  (b/" << tag << ") low-cov T1 cross count=" << c_t1 << " (min_cov=" << min_cov << ")\n";
        assert(c_t1 >= min_cov);
    };

    check_low_cov_rescue("isolate", 2u, 5, 5.0, 93002, "iso_low");
    check_low_cov_rescue("metagenome", 4u, 200, 8.0, 93003, "meta_low");
    std::cout << "  PASS\n";
}

} // namespace ngcs_test
