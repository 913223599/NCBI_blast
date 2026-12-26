// -*- coding: utf-8 -*-
#include "test_common.hpp"

namespace ngcs_test {

void test_21_read_path_store_no_overlap_blindspot() {
    std::cout << "[TEST 21] GraphSeedIndex + ReadPathStore (no 206bp blindspot, >=97.5% guard, InsertDist)...\n";
    constexpr int k = 119;
    constexpr int ol = k - 1;
    std::mt19937_64 rng(21101);

    // 构造 k=119 气泡链: B1a/B1b (237 bp) -> M1 (150 bp < 206 bp 旧索引黑洞!) -> B2a/B2b (237 bp)
    std::string u_pre = make_random_dna(300, rng, 0.50);
    std::string m1 = make_random_dna(150, rng, 0.50);
    std::string u_post = make_random_dna(300, rng, 0.50);

    std::string b1a = u_pre.substr(u_pre.size() - ol) + std::string(1, 'A') + m1.substr(0, ol);
    std::string b1b = u_pre.substr(u_pre.size() - ol) + std::string(1, 'T') + m1.substr(0, ol);
    std::string b2a = m1.substr(m1.size() - ol) + std::string(1, 'C') + u_post.substr(0, ol);
    std::string b2b = m1.substr(m1.size() - ol) + std::string(1, 'G') + u_post.substr(0, ol);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back({0, u_pre, 40.0, false, true});
    g.nodes.push_back({1, b1a, 25.0, false, true});
    g.nodes.push_back({2, b1b, 15.0, false, true});
    g.nodes.push_back({3, m1, 40.0, false, true});
    g.nodes.push_back({4, b2a, 25.0, false, true});
    g.nodes.push_back({5, b2b, 15.0, false, true});
    g.nodes.push_back({6, u_post, 40.0, false, true});
    g.out_adj.assign(14, {});
    g.add_edge({0, 0}, {1, 0}); g.add_edge({0, 0}, {2, 0});
    g.add_edge({1, 0}, {3, 0}); g.add_edge({2, 0}, {3, 0});
    g.add_edge({3, 0}, {4, 0}); g.add_edge({3, 0}, {5, 0});
    g.add_edge({4, 0}, {6, 0}); g.add_edge({5, 0}, {6, 0});

    // 拼接真单倍型 A 与 B
    std::string hapA = u_pre + b1a.substr(ol) + m1.substr(ol) + b2a.substr(ol) + u_post.substr(ol);
    // 跨越 B1a 的 SNP (pos 300) -> M1 (301..450) -> B2a 的 SNP (pos 451) 的读段 (长 180 bp)
    size_t snp1_pos = u_pre.size();
    std::string span_read = hapA.substr(snp1_pos - 10, 180);
    // 仅共享前 62 bp（2个 31-mer），后 88 bp 随机的嵌合读段（一致率远低于 97.5%）
    std::string chimera = u_pre.substr(20, 62) + make_random_dna(88, rng, 0.50);

    // 另外放入一个 2000 bp 长节点与 300 对插入长度 ~420+-40 的读段校验 InsertDist
    std::string long_u = make_random_dna(2000, rng, 0.50);
    g.nodes.push_back({7, long_u, 40.0, false, true});
    g.out_adj.emplace_back();
    g.out_adj.emplace_back();

    std::string fq1 = TMP_DIR + "/t21_r1.fq";
    std::string fq2 = TMP_DIR + "/t21_r2.fq";
    {
        std::ofstream f1(fq1), f2(fq2);
        std::string r_dummy = make_random_dna(150, rng, 0.50);
        f1 << "@span/1\n" << span_read << "\n+\n" << std::string(span_read.size(), 'I') << "\n";
        f2 << "@span/2\n" << r_dummy << "\n+\n" << std::string(r_dummy.size(), 'I') << "\n";
        f1 << "@chi/1\n" << chimera << "\n+\n" << std::string(chimera.size(), 'I') << "\n";
        f2 << "@chi/2\n" << r_dummy << "\n+\n" << std::string(r_dummy.size(), 'I') << "\n";
        size_t id = 0;
        simulate_pe_reads(long_u, false, 30.0, 150, 420.0, 40.0, 0.001, rng, f1, f2, "ins", id);
    }

    ReadPairPool pool = ReadPairPool::try_load(fq1, fq2);
    assert(pool.loaded);
    ReadPathStore rps;
    rps.build(g, fq1, fq2, 0, 4, &pool);

    // 校验 span_read (pair 0, r1) 精准恢复 [1, 3, 4] 完整多节点路径（含 150 bp M1 黑洞）
    auto path0 = rps.get_path(0);
    assert(rps.is_mapped(0));
    assert(rps.is_unique(0));
    bool has_b1a = false, has_m1 = false, has_b2a = false;
    for (const auto& nd : path0) {
        if (nd.u == 1) has_b1a = true;
        if (nd.u == 3) has_m1 = true;
        if (nd.u == 4) has_b2a = true;
    }
    assert(has_b1a && has_m1 && has_b2a);

    // 校验嵌合读段 (pair 1, r1 -> slot 2) 被 >= 97.5% 一致率校验拒绝
    assert(!rps.is_mapped(2));

    // 校验 InsertDist
    assert(rps.ins.estimated);
    assert(rps.ins.mu >= 390.0 && rps.ins.mu <= 450.0);
    assert(rps.ins.sigma >= 20.0 && rps.ins.sigma <= 65.0);
    assert(rps.ins.in_range(420.0));
    assert(!rps.ins.in_range(950.0));
    assert(rps.ins.weight(420.0) > rps.ins.weight(540.0));
    assert(rps.ins.weight(950.0) == 0.0f);

    std::cout << "  PASS (multi-node [B1a,M1,B2a] recovered, chimera rejected, ins="
              << rps.ins.mu << "+-" << rps.ins.sigma << ")\n";
}

void test_22_haplotype_bubble_phasing_chain() {
    std::cout << "[TEST 22] HaplotypeBubblePhaser across >120 continuous SNP bubbles (ANI ~99%, 40x vs 18x)...\n";
    std::mt19937_64 rng(22101);
    std::string hap1 = make_random_dna(30000, rng, 0.50);
    std::string hap2 = hap1;
    // 每 180 bp 放置 1 个 SNP（约 160 个连续气泡，ANI ≈ 99.4%，间距远超 119 bp 且 < 420 bp insert）
    for (size_t pos = 400; pos + 400 < hap1.size(); pos += 180) {
        hap2[pos] = mutate_base(hap2[pos], rng);
    }

    std::string r1p = TMP_DIR + "/t22_r1.fq";
    std::string r2p = TMP_DIR + "/t22_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(hap1, false, 40.0, 150, 420.0, 40.0, 0.001, rng, f1, f2, "h1", id);
        simulate_pe_reads(hap2, false, 18.0, 150, 420.0, 40.0, 0.001, rng, f1, f2, "h2", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    assert(pool.loaded);

    // TEST 22: use k=77 where hap2 (18x) has ~8.9x effective k-mer coverage (no dropout)
    CanonicalKmerTable<uint256_kmer> tbl(77, 4, 4096, 32ULL * 1024 * 1024);
    tbl.ingest_pool(pool);
    auto hist = tbl.build_histogram();
    auto snr = estimate_spectral_snr_valley(hist, "metagenome");
    auto raw_u = tbl.extract_compacted_unitigs(snr.min_cov);
    BidirectedUnitigGraph g(77);
    g.build_from_unitigs(std::move(raw_u));
    g.simplify_until_converged("metagenome", 16, false);
    g.compact_active_nodes();

    auto before_u = g.collect_active_unitigs();
    size_t before_max = 0;
    for (const auto& u : before_u) before_max = std::max(before_max, u.seq.size());

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    size_t phased = HaplotypeBubblePhaser::phase_bubble_chains(g, rps, "metagenome");
    g.contract_linear_paths();
    auto after_u = g.collect_active_unitigs();
    // 计算 N50 与精确子串检查（0 switch error）
    std::vector<size_t> lens;
    size_t tot = 0;
    size_t max_l = 0;
    for (const auto& u : after_u) {
        if (u.seq.size() < 200) continue;
        lens.push_back(u.seq.size());
        tot += u.seq.size();
        max_l = std::max(max_l, u.seq.size());
        bool ok = is_exact_subseq_of(u.seq, hap1, false) || is_exact_subseq_of(u.seq, hap2, false);
        assert(ok);
    }
    std::sort(lens.begin(), lens.end(), std::greater<size_t>());
    size_t acc = 0, n50 = 0;
    for (size_t l : lens) { acc += l; if (acc * 2 >= tot) { n50 = l; break; } }

    auto to_recs = [](const std::vector<Unitig>& us) {
        std::vector<FastaRec> rs;
        for (const auto& u : us) {
            if (u.seq.size() >= 300) rs.push_back({"", u.seq, u.seq.size(), u.cov, u.is_circular});
        }
        return rs;
    };
    auto recs = to_recs(after_u);
    double cov1 = best_kmer_containment(hap1, recs, 25);
    double cov2 = best_kmer_containment(hap2, recs, 25);

    std::cout << "  phased_sites=" << phased << " before_max=" << before_max
              << " after_max=" << max_l << " n50=" << n50
              << " cov1=" << cov1 << " cov2=" << cov2 << "\n";
    assert(phased >= 80);
    assert(n50 >= 10000);
    assert(cov1 >= 0.95);
    assert(cov2 >= 0.95);
    std::cout << "  PASS (0 switch error, both haplotypes phased to N50 >= 10 kb)\n";
}

void test_23_exspander_imperfect_inverted_tandem_and_chimera_guard() {
    std::cout << "[TEST 23] ExSpander (imperfect repeat, inverted repeat, self-loop safety, 200x chimera guard)...\n";

    // Part A: 不完全长重复 (A -> R1(240) -> {S1,S2}(60bp, 1 SNP) -> R2(240) -> B, 总长 540 bp > 480 bp insert)
    // 每个子重复(240bp)可由 PE 跨越到中继 SNP 锚点，从而通过两步接力无损解开整个 540 bp 不完全重复
    {
        std::mt19937_64 rng(23101);
        std::string A = make_random_dna(2000, rng, 0.50);
        std::string C = make_random_dna(2000, rng, 0.50);
        std::string B = make_random_dna(2000, rng, 0.50);
        std::string D = make_random_dna(2000, rng, 0.50);
        std::string R1 = make_random_dna(240, rng, 0.50);
        std::string R2 = make_random_dna(240, rng, 0.50);
        std::string mid_a = make_random_dna(60, rng, 0.50);
        std::string mid_b = mid_a;
        mid_b[30] = mutate_base(mid_b[30], rng); // 1 SNP 区分两条不完全长重复
        std::string ref1 = A + R1 + mid_a + R2 + B;
        std::string ref2 = C + R1 + mid_b + R2 + D;

        std::string r1p = TMP_DIR + "/t23a_r1.fq";
        std::string r2p = TMP_DIR + "/t23a_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(ref1, false, 60.0, 150, 480.0, 35.0, 0.001, rng, f1, f2, "a1", id);
            simulate_pe_reads(ref2, false, 60.0, 150, 480.0, 35.0, 0.001, rng, f1, f2, "a2", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        constexpr int k = 99;
        CanonicalKmerTable<uint256_kmer> tbl(k, 4, 4096, 32ULL * 1024 * 1024);
        tbl.ingest_pool(pool);
        auto snr = estimate_spectral_snr_valley(tbl.build_histogram(), "isolate");
        BidirectedUnitigGraph g(k);
        g.build_from_unitigs(tbl.extract_compacted_unitigs(snr.min_cov));
        g.simplify_until_converged("isolate", 16, /*post_pe=*/false);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto us = g.collect_active_unitigs();
        for (const auto& u : us) {
            if (u.seq.size() < 200) continue;
            assert(is_exact_subseq_of(u.seq, ref1, false) || is_exact_subseq_of(u.seq, ref2, false));
        }
        bool got1 = false, got2 = false;
        for (const auto& u : us) {
            if (u.seq.size() >= ref1.size() - 200 && is_exact_subseq_of(u.seq, ref1, false)) got1 = true;
            if (u.seq.size() >= ref2.size() - 200 && is_exact_subseq_of(u.seq, ref2, false)) got2 = true;
        }
        assert(got1 && got2);
        (void)rep;
    }

    // Part B: 短间隔反向重复 (A -> R(220) -> B(180) -> rc(R) -> C)
    {
        std::mt19937_64 rng(23102);
        std::string A = make_random_dna(1500, rng, 0.50);
        std::string R = make_random_dna(220, rng, 0.50);
        std::string B = make_random_dna(180, rng, 0.50);
        std::string C = make_random_dna(1500, rng, 0.50);
        std::string ref = A + R + B + rev_comp_str(R) + C;
        std::string r1p = TMP_DIR + "/t23b_r1.fq";
        std::string r2p = TMP_DIR + "/t23b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(ref, false, 75.0, 150, 500.0, 35.0, 0.001, rng, f1, f2, "b1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        constexpr int k = 99;
        CanonicalKmerTable<uint256_kmer> tbl(k, 4, 4096, 32ULL * 1024 * 1024);
        tbl.ingest_pool(pool);
        auto snr = estimate_spectral_snr_valley(tbl.build_histogram(), "isolate");
        BidirectedUnitigGraph g(k);
        g.build_from_unitigs(tbl.extract_compacted_unitigs(snr.min_cov));
        g.simplify_until_converged("isolate", 16, /*post_pe=*/false);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto us = g.collect_active_unitigs();
        bool got_full = false;
        for (const auto& u : us) {
            if (u.seq.size() < 200) continue;
            assert(is_exact_subseq_of(u.seq, ref, false));
            if (u.seq.size() >= ref.size() - 200) got_full = true;
        }
        assert(got_full);
    }

    // Part C: 自环串联重复安全 (A -> R(180) -> R -> B, 不删节点且 0 Misassembly)
    {
        std::mt19937_64 rng(23103);
        std::string A = make_random_dna(1500, rng, 0.50);
        std::string R = make_random_dna(180, rng, 0.50);
        std::string B = make_random_dna(1500, rng, 0.50);
        std::string ref = A + R + R + B;
        std::string r1p = TMP_DIR + "/t23c_r1.fq";
        std::string r2p = TMP_DIR + "/t23c_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(ref, false, 75.0, 150, 500.0, 35.0, 0.001, rng, f1, f2, "c1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        constexpr int k = 99;
        CanonicalKmerTable<uint256_kmer> tbl(k, 4, 4096, 32ULL * 1024 * 1024);
        tbl.ingest_pool(pool);
        auto snr = estimate_spectral_snr_valley(tbl.build_histogram(), "isolate");
        BidirectedUnitigGraph g(k);
        g.build_from_unitigs(tbl.extract_compacted_unitigs(snr.min_cov));
        g.simplify_until_converged("isolate", 16, /*post_pe=*/false);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto us = g.collect_active_unitigs();
        assert(!us.empty());
        for (const auto& u : us) {
            if (u.seq.size() < 200) continue;
            assert(is_exact_subseq_of(u.seq, ref, false));
        }
        std::vector<FastaRec> rs;
        for (const auto& u : us) rs.push_back({"", u.seq, u.seq.size(), u.cov, u.is_circular});
        assert(best_kmer_containment(ref, rs, 25) >= 0.98);
    }

    // Part D: 200x 高深度下 4 对嵌合 PE 必须被深度自适应门限拦截
    {
        constexpr int k = 99;
        constexpr int ol = k - 1;
        std::mt19937_64 rng(23104);
        std::string in0 = make_random_dna(1000, rng, 0.50);
        std::string in1 = make_random_dna(1000, rng, 0.50);
        std::string rep_s = make_random_dna(400, rng, 0.50);
        std::string out0 = rep_s.substr(rep_s.size() - ol) + make_random_dna(1000, rng, 0.50);
        std::string out1 = rep_s.substr(rep_s.size() - ol) + make_random_dna(1000, rng, 0.50);
        in0.replace(in0.size() - ol, ol, rep_s.substr(0, ol));
        in1.replace(in1.size() - ol, ol, rep_s.substr(0, ol));
        std::string chimera_pair_seq = in0 + out1.substr(ol);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, in0, 200.0, false, true});
        g.nodes.push_back({1, in1, 200.0, false, true});
        g.nodes.push_back({2, rep_s, 400.0, false, true});
        g.nodes.push_back({3, out0, 200.0, false, true});
        g.nodes.push_back({4, out1, 200.0, false, true});
        g.out_adj.assign(10, {});
        g.add_edge({0, 0}, {2, 0}); g.add_edge({1, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0}); g.add_edge({2, 0}, {4, 0});

        std::string fq1 = TMP_DIR + "/t23d_r1.fq";
        std::string fq2 = TMP_DIR + "/t23d_r2.fq";
        {
            std::ofstream f1(fq1), f2(fq2);
            std::string q(150, 'I');
            // 仅放入 4 对错误嵌合跨接 pair (in0 -> out1)，在 200x 下必须被 min_support=10 拦截
            for (int i = 0; i < 4; ++i) {
                std::string s1 = in0.substr(in0.size() - 220, 150);
                std::string s2 = rev_comp_str(out1.substr(80, 150));
                f1 << "@ch" << i << "/1\n" << s1 << "\n+\n" << q << "\n";
                f2 << "@ch" << i << "/2\n" << s2 << "\n+\n" << q << "\n";
            }
            // 放入若干长节点内正常 pair 以估计 insert_size ~ 450
            size_t id = 0;
            simulate_pe_reads(in0, false, 30.0, 150, 450.0, 35.0, 0.0, rng, f1, f2, "ok", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, fq2);
        ReadPathStore rps;
        rps.build(g, fq1, fq2, 0, 4, &pool);
        auto rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        assert(rep.n_resolved_repeats == 0);
        for (const auto& u : g.collect_active_unitigs()) {
            assert(!is_exact_subseq_of(chimera_pair_seq, u.seq, false));
        }
    }

    std::cout << "  PASS (imperfect repeat resolved, inverted repeat resolved, self-loop safe, 200x chimera blocked)\n";
}

void test_24_deadend_local_assembly_and_pe_circularization() {
    std::cout << "[TEST 24] DeadEndLocalAssembler (local k=25 gap bridge) & PE circularization...\n";

    // Part A: 40 bp 高 GC 断口（k=119 完全断开，仅 2 条覆盖读段）由 DeadEndLocalAssembler 无 N 精确缝合
    {
        constexpr int k = 119;
        std::mt19937_64 rng(24101);
        std::string left = make_random_dna(1500, rng, 0.50);
        std::string gap = make_random_dna(40, rng, 0.85); // 极高 GC 缺口
        std::string right = make_random_dna(1500, rng, 0.50);
        std::string full = left + gap + right;

        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, left, 40.0, false, true});
        g.nodes.push_back({1, right, 40.0, false, true});
        g.out_adj.assign(4, {}); // 断开状态

        std::string fq1 = TMP_DIR + "/t24a_r1.fq";
        std::string fq2 = TMP_DIR + "/t24a_r2.fq";
        {
            std::ofstream f1(fq1), f2(fq2);
            size_t id = 0;
            simulate_pe_reads(full, false, 35.0, 150, 450.0, 35.0, 0.001, rng, f1, f2, "g1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, fq2);
        ReadPathStore rps;
        rps.build(g, fq1, fq2, 0, 4, &pool);
        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends(g, rps, &pool, 4);
        g.contract_linear_paths();
        auto us = g.collect_active_unitigs();
        assert(bridged >= 1);
        assert(us.size() == 1);
        assert(us[0].seq.find('N') == std::string::npos);
        assert(us[0].seq == full || us[0].seq == rev_comp_str(full));
    }

    // Part B: 15 kb 环状噬菌体带 60 bp 末端重叠与外指 FR PE -> 裁去 60 bp 并置 circular=true
    {
        std::mt19937_64 rng(24102);
        std::string ref = make_random_dna(15000, rng, 0.50);
        std::string with_ov = ref + ref.substr(0, 60);

        std::string fq1 = TMP_DIR + "/t24b_r1.fq";
        std::string fq2 = TMP_DIR + "/t24b_r2.fq";
        {
            std::ofstream f1(fq1), f2(fq2);
            size_t id = 0;
            simulate_pe_reads(ref, true, 40.0, 150, 420.0, 35.0, 0.001, rng, f1, f2, "c1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, fq2);
        InsertDist ins;
        std::vector<int64_t> samps;
        for (int i = 0; i < 200; ++i) samps.push_back(420 + (i % 5 - 2) * 20);
        ins.build_from_samples(samps);

        std::vector<Unitig> us = {{0, with_ov, 20.0, false, true}};
        size_t closed = verify_and_close_circular_contigs(us, 119, &pool, fq1, fq2, 0, 4, ins);
        assert(closed == 1);
        assert(us.size() == 1);
        assert(us[0].is_circular);
        assert(us[0].seq.size() == 15000);
        assert(exact_circular_match(ref, us[0].seq));
    }

    std::cout << "  PASS (40bp high-GC gap bridged without N, 15kb phage trimmed 60bp & circularized)\n";
}

void test_25_exspander_single_copy_and_unbalanced_haplotype_guard() {
    std::cout << "[TEST 25] ExSpander single-copy ownership/stitching & unbalanced dual-strain phasing guard...\n";

    // Part A1: A(8kb) -> r(300bp) -> B(8kb) -> r(300bp) -> C(8kb) 兼容路径自动缝合且无重复输出
    {
        std::mt19937_64 rng(25101);
        std::string A = make_random_dna(8000, rng, 0.50);
        std::string r = make_random_dna(300, rng, 0.50);
        std::string B = make_random_dna(8000, rng, 0.50);
        std::string C = make_random_dna(8000, rng, 0.50);
        std::string ref = A + r + B + r + C;

        std::string r1p = TMP_DIR + "/t25a1_r1.fq";
        std::string r2p = TMP_DIR + "/t25a1_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(ref, false, 45.0, 150, 400.0, 45.0, 0.001, rng, f1, f2, "s1", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        constexpr int k = 99;
        CanonicalKmerTable<uint256_kmer> tbl(k, 4, 4096, 32ULL * 1024 * 1024);
        tbl.ingest_pool(pool);
        auto snr = estimate_spectral_snr_valley(tbl.build_histogram(), "isolate");
        BidirectedUnitigGraph g(k);
        g.build_from_unitigs(tbl.extract_compacted_unitigs(snr.min_cov));
        g.simplify_until_converged("isolate", 16, /*post_pe=*/false);
        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto us = g.collect_active_unitigs();
        size_t total_bp = 0, max_bp = 0;
        for (const auto& u : us) {
            total_bp += u.seq.size();
            max_bp = std::max(max_bp, u.seq.size());
        }
        std::cout << "  PartA1 total_bp=" << total_bp << " max_bp=" << max_bp << " n=" << us.size() << "\n";
        assert(total_bp >= 24000u && total_bp <= 25500u);
        assert(max_bp >= 22000u);
    }

    // Part A2: 不可解分叉 A(6kb) -> {B1(4kb), B2(4kb)}，非重复节点 A 严格仅输出 1 次
    {
        constexpr int k = 99;
        constexpr size_t ol = static_cast<size_t>(k - 1);
        std::mt19937_64 rng(25102);
        std::string A = make_random_dna(6000, rng, 0.50);
        std::string ov = A.substr(A.size() - ol);
        std::string B1 = ov + make_random_dna(4000 - ol, rng, 0.50);
        std::string B2 = ov + make_random_dna(4000 - ol, rng, 0.50);

        BidirectedUnitigGraph g(k);
        g.nodes.push_back({0, A, 40.0, false, true});
        g.nodes.push_back({1, B1, 40.0, false, true});
        g.nodes.push_back({2, B2, 40.0, false, true});
        g.out_adj.assign(6, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});

        std::string fq1 = TMP_DIR + "/t25a2_r1.fq";
        std::string fq2 = TMP_DIR + "/t25a2_r2.fq";
        {
            std::ofstream f1(fq1), f2(fq2);
            std::string q(150, 'I');
            // 仅放入 1 对弱跨接 pair（不足以决出唯一分支）及若干 A 内正常 pair
            f1 << "@w0/1\n" << A.substr(A.size() - 250, 150) << "\n+\n" << q << "\n";
            f2 << "@w0/2\n" << rev_comp_str(B1.substr(100, 150)) << "\n+\n" << q << "\n";
            size_t id = 0;
            simulate_pe_reads(A, false, 20.0, 150, 400.0, 40.0, 0.0, rng, f1, f2, "a", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(fq1, fq2);
        ReadPathStore rps;
        rps.build(g, fq1, fq2, 0, 4, &pool);
        ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
        auto us = g.collect_active_unitigs();
        size_t total_bp = 0;
        for (const auto& u : us) total_bp += u.seq.size();
        std::cout << "  PartA2 total_bp=" << total_bp << " n=" << us.size() << "\n";
        assert(total_bp <= 14500u);
    }

    // Part B: 30 kb 不均衡双亚株 (40x vs 15x, ANI~98.8%, 0.25% err, 0.5% chimera PE)
    {
        std::mt19937_64 rng(25103);
        std::string hap1 = make_random_dna(30000, rng, 0.50);
        std::string hap2 = hap1;
        std::uniform_int_distribution<size_t> step_dist(160, 240);
        size_t p = 180;
        while (p + 180 < hap2.size()) {
            hap2[p] = mutate_base(hap2[p], rng);
            p += step_dist(rng);
        }

        std::string r1p = TMP_DIR + "/t25b_r1.fq";
        std::string r2p = TMP_DIR + "/t25b_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(hap1, false, 40.0, 150, 400.0, 50.0, 0.0025, rng, f1, f2, "h1", id);
            simulate_pe_reads(hap2, false, 15.0, 150, 400.0, 50.0, 0.0025, rng, f1, f2, "h2", id);
            // 注入 ~0.5% 嵌合 PE
            std::uniform_int_distribution<size_t> pos_d(0, 29800);
            std::string q(150, 'I');
            for (int c = 0; c < 30; ++c) {
                const std::string& src1 = (c % 2 == 0) ? hap1 : hap2;
                const std::string& src2 = (c % 2 == 0) ? hap2 : hap1;
                f1 << "@ch" << c << "/1\n" << src1.substr(pos_d(rng), 150) << "\n+\n" << q << "\n";
                f2 << "@ch" << c << "/2\n" << rev_comp_str(src2.substr(pos_d(rng), 150)) << "\n+\n" << q << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.loaded);
        constexpr int k = 77;
        CanonicalKmerTable<uint256_kmer> tbl(k, 4, 4096, 32ULL * 1024 * 1024);
        tbl.ingest_pool(pool);
        auto snr = estimate_spectral_snr_valley(tbl.build_histogram(), "metagenome");
        BidirectedUnitigGraph g(k);
        g.build_from_unitigs(tbl.extract_compacted_unitigs(snr.min_cov));
        g.simplify_until_converged("metagenome", 16, /*post_pe=*/false);
        g.compact_active_nodes();

        ReadPathStore rps;
        rps.build(g, r1p, r2p, 0, 4, &pool);
        size_t bridged = DeadEndLocalAssembler::bridge_dead_ends(g, rps, &pool, 4, "metagenome");
        if (bridged > 0) {
            g.contract_linear_paths();
            rps.build(g, r1p, r2p, 0, 4, &pool);
        }
        size_t phased = HaplotypeBubblePhaser::phase_bubble_chains(g, rps, "metagenome");
        if (phased > 0) {
            g.contract_linear_paths();
            rps.build(g, r1p, r2p, 0, 4, &pool);
        }
        if (g.pop_bubbles("metagenome", /*post_pe=*/true) > 0) {
            g.contract_linear_paths();
            rps.build(g, r1p, r2p, 0, 4, &pool);
        }
        ExSpanderPathResolver::resolve(g, rps, "metagenome", 4);

        auto us = g.collect_active_unitigs();
        std::sort(us.begin(), us.end(), [](const Unitig& a, const Unitig& b) {
            return a.seq.size() > b.seq.size();
        });
        size_t total_bp = 0;
        for (const auto& u : us) total_bp += u.seq.size();

        auto best_mm_rate = [](const std::string& q, const std::string& ref) -> double {
            auto check_dir = [&](const std::string& s) -> double {
                if (s.size() < 40 || s.size() > ref.size()) return 1.0;
                std::string anchor = s.substr(0, 31);
                size_t hit = ref.find(anchor);
                if (hit == std::string::npos) {
                    anchor = s.substr(s.size() / 2, 31);
                    size_t h2 = ref.find(anchor);
                    if (h2 == std::string::npos || h2 < s.size() / 2) return 1.0;
                    hit = h2 - s.size() / 2;
                }
                if (hit + s.size() > ref.size()) return 1.0;
                size_t mm = 0;
                for (size_t i = 0; i < s.size(); ++i) {
                    if (s[i] != ref[hit + i]) mm++;
                }
                return static_cast<double>(mm) / static_cast<double>(s.size());
            };
            return std::min(check_dir(q), check_dir(rev_comp_str(q)));
        };

        int checked = 0;
        double max_mm_rate = 0.0;
        for (const auto& u : us) {
            if (u.seq.size() < 2000u || checked >= 4) continue;
            double r1 = best_mm_rate(u.seq, hap1);
            double r2 = best_mm_rate(u.seq, hap2);
            double best = std::min(r1, r2);
            max_mm_rate = std::max(max_mm_rate, best);
            std::cout << "  PartB top[" << checked << "] len=" << u.seq.size()
                      << " mm_h1=" << (r1 * 100.0) << "% mm_h2=" << (r2 * 100.0) << "%\n";
            assert(best < 0.002);
            checked++;
        }
        std::cout << "  PartB phased=" << phased << " total_bp=" << total_bp
                  << " checked=" << checked << " max_mm=" << (max_mm_rate * 100.0) << "%\n";
        assert(phased >= 10u);
        assert(total_bp <= 64000u);
        assert(checked >= 1);
    }

    std::cout << "  PASS (single-copy ownership, stitching & zero-switch unbalanced phasing)\n";
}

// TEST 26: Bloom 1x histogram count subtracts promoted unique k-mers
void test_26_bloom_1x_histogram_subtraction() {
    std::cout << "[TEST 26] Bloom 1x histogram subtraction...\n";
    std::mt19937_64 rng(26026);
    std::string ref = make_random_dna(12000, rng);
    std::string r1p = TMP_DIR + "/t26_r1.fq";
    std::string r2p = TMP_DIR + "/t26_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        // Clean high-coverage reads (near-zero errors): bins[1] must stay far below total unique k-mers
        simulate_pe_reads(ref, false, 25.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t26", id);
    }

    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    CanonicalKmerTable<uint64_t> tbl(31, 4, 4096, 16ULL * 1024 * 1024);
    tbl.ingest_pool(pool);
    auto hist = tbl.build_histogram();
    uint64_t total_tbl = tbl.total_entries();
    std::cout << "  total_tbl=" << total_tbl << " bins[1]=" << hist.bins[1] << "\n";
    assert(total_tbl > 5000u);
    assert(hist.bins[1] < total_tbl / 2u);
    std::cout << "  PASS (no phantom 1x genome-sized error peak)\n";
}

// TEST 27: pop_bubbles converts k-mer cov to physical depth at k=119
void test_27_pop_bubbles_physical_depth_k119() {
    std::cout << "[TEST 27] pop_bubbles physical depth conversion (k=119)...\n";
    std::mt19937_64 rng(27027);
    const int K = 119;
    std::string left = make_random_dna(400, rng);
    std::string right = make_random_dna(400, rng);
    std::string mid_a = make_random_dna(120, rng);
    std::string mid_b = mid_a;
    mid_b[60] = (mid_a[60] == 'A') ? 'C' : 'A'; // single SNP

    std::string u_a = left.substr(left.size() - (K - 1)) + mid_a + right.substr(0, K - 1);
    std::string u_b = left.substr(left.size() - (K - 1)) + mid_b + right.substr(0, K - 1);

    BidirectedUnitigGraph g(K);
    std::vector<Unitig> units;
    units.push_back(Unitig{0, left, 8.5, false, true});
    units.push_back(Unitig{1, u_a, 8.5, false, true});   // ~40x physical at k=119, L=150
    units.push_back(Unitig{2, u_b, 3.2, false, true});   // ~15x physical at k=119, L=150 (k-mer cov <= 3.5!)
    units.push_back(Unitig{3, right, 8.5, false, true});
    g.build_from_unitigs(std::move(units));

    size_t popped_phys = g.pop_bubbles("metagenome", /*post_pe=*/true, /*mean_read_len=*/150.0);
    std::cout << "  popped_with_phys_depth=" << popped_phys << " branch_b_active=" << g.nodes[2].active << "\n";
    assert(popped_phys == 0u);
    assert(g.nodes[2].active);
    std::cout << "  PASS (15x substrain k=119 SNP bubble preserved via physical depth)\n";
}

// TEST 28: DeadEndLocalAssembler self-circularization & negative-gap overlap closure
void test_28_deadend_self_loop_and_negative_overlap() {
    std::cout << "[TEST 28] DeadEndLocalAssembler self-loop & negative-gap overlap...\n";
    std::mt19937_64 rng(28028);
    // Construct a 6 kb plasmid with a 40 bp exact end-overlap (representing k=119 split with -40 gap)
    std::string core = make_random_dna(6000, rng);
    std::string seq_ov = core + core.substr(0, 40);
    std::string r1p = TMP_DIR + "/t28_r1.fq";
    std::string r2p = TMP_DIR + "/t28_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(core, true, 40.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t28", id);
    }

    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    BidirectedUnitigGraph g(77);
    std::vector<Unitig> units;
    units.push_back(Unitig{0, seq_ov, 35.0, false, true});
    g.build_from_unitigs(std::move(units));

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    size_t br = DeadEndLocalAssembler::bridge_dead_ends(g, rps, &pool, 4, "isolate");
    auto us = g.collect_active_unitigs();
    std::cout << "  bridges=" << br << " active=" << us.size()
              << " len=" << (us.empty() ? 0 : us[0].seq.size())
              << " circ=" << (us.empty() ? 0 : (us[0].is_circular ? 1 : 0)) << "\n";
    assert(us.size() == 1u);
    assert(us[0].is_circular);
    assert(us[0].seq.size() == core.size());
    std::cout << "  PASS (single-contig negative-overlap self-circularized cleanly)\n";
}

// TEST 29: verify_and_close_circular_contigs widx non-overlapping index + direct-span rescue
void test_29_circularizer_overlap_and_high_depth_cap() {
    std::cout << "[TEST 29] Circularizer widx overlap guard & high-depth cap...\n";
    std::mt19937_64 rng(29029);
    std::string core = make_random_dna(10000, rng);
    // Simulate a 300 bp terminal overlap (previously >180 bp blind spot and widx self-pollution!)
    std::string seq = core + core.substr(0, 300);
    std::string r1p = TMP_DIR + "/t29_r1.fq";
    std::string r2p = TMP_DIR + "/t29_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(core, true, 40.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t29", id);
    }

    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    InsertDist ins;
    ins.mu = 350.0;
    ins.sigma = 30.0;
    ins.p01 = 270.0;
    ins.p99 = 430.0;

    std::vector<Unitig> units;
    units.push_back(Unitig{0, seq, 5800.0, false, true}); // mimic 27,000x phage k-mer depth (old min_req=580!)
    size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
    std::cout << "  closed=" << closed << " len=" << units[0].seq.size()
              << " circ=" << (units[0].is_circular ? 1 : 0) << "\n";
    assert(closed == 1u);
    assert(units[0].is_circular);
    assert(units[0].seq.size() == core.size());
    std::cout << "  PASS (300bp overlap + ultra-high depth capped & closed without self-pollution)\n";
}

// TEST 30: uint512_kmer codec & shift_left_pair equivalence across all 4 types
void test_30_uint512_and_shift_left_pair() {
    std::cout << "[TEST 30] uint512_kmer codec & shift_left_pair equivalence...\n";
    std::mt19937_64 rng(30030);
    std::string dna = make_random_dna(400, rng, 0.55);

    auto check_type = [&](auto tag, int k) {
        using T = decltype(tag);
        KmerCodec<T> codec(k);
        T fwd = codec.zero();
        T rc = codec.zero();
        for (size_t i = 0; i + static_cast<size_t>(k) <= dna.size(); ++i) {
            if (i == 0) {
                assert(codec.encode(dna, 0, fwd));
                rc = codec.rev_comp(fwd);
            } else {
                uint8_t nb = char_to_2bit(dna[i + static_cast<size_t>(k) - 1]);
                codec.shift_left_pair(fwd, rc, nb);
            }
            T expect_fwd = codec.zero();
            assert(codec.encode(dna, i, expect_fwd));
            assert(fwd == expect_fwd);
            assert(rc == codec.rev_comp(expect_fwd));
        }
    };
    check_type(uint64_t{}, 25);
    check_type(uint128_kmer{}, 55);
    check_type(uint256_kmer{}, 119);
    check_type(uint512_kmer{}, 215);
    std::cout << "  PASS (uint64/128/256/512 shift_left_pair exact match up to k=215)\n";
}

// TEST 31: LightweightReadCorrector & PeOverlapMerger
void test_31_read_ec_and_pe_overlap_merger() {
    std::cout << "[TEST 31] LightweightReadCorrector & PeOverlapMerger...\n";
    std::mt19937_64 rng(31031);
    std::string ref = make_random_dna(6000, rng);
    std::string r1p = TMP_DIR + "/t31_r1.fq";
    std::string r2p = TMP_DIR + "/t31_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        // Short insert (220 bp) with 150 bp reads -> ~80 bp exact FR overlap
        simulate_pe_reads(ref, true, 25.0, 150, 220.0, 10.0, 0.0, rng, f1, f2, "t31", id);
        // Inject 10 reads with a single low-quality error base in middle
        for (int i = 0; i < 10; ++i) {
            size_t pos = 500 + static_cast<size_t>(i) * 100;
            std::string s1 = ref.substr(pos, 150);
            std::string q1(150, 'I');
            s1[75] = mutate_base(s1[75], rng);
            q1[75] = '%'; // Q4 -> tier 1
            std::string s2 = rev_comp_str(ref.substr(pos + 70, 150));
            std::string q2(150, 'I');
            f1 << "@err" << i << "/1\n" << s1 << "\n+\n" << q1 << "\n";
            f2 << "@err" << i << "/2\n" << s2 << "\n+\n" << q2 << "\n";
        }
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    auto ec = LightweightReadCorrector::correct_pool(pool, 4, 64ULL * 1024 * 1024, "isolate");
    auto mr = PeOverlapMerger::merge_overlapping_pairs(pool, 4, 20, 0.015, 64ULL * 1024 * 1024);
    std::cout << "  ec_fixed=" << ec.bases_corrected << " merged=" << mr.pairs_merged << "/" << mr.pairs_scanned << "\n";
    assert(ec.bases_corrected >= 5u);
    assert(mr.pairs_merged > mr.pairs_scanned / 2u);
    std::string dec;
    mr.decode_into(0, dec);
    assert(dec.size() >= 180u && dec.size() <= 280u);
    std::cout << "  PASS (low-qual errors fixed & FR pairs merged non-destructively)\n";
}

// TEST 32: pop_superbubbles handles direct-edge indel bubble & preserves paralogs
void test_32_pop_superbubbles_direct_edge() {
    std::cout << "[TEST 32] pop_superbubbles direct-edge indel & paralog guard...\n";
    std::mt19937_64 rng(32032);
    const int K = 31;
    const size_t ol = static_cast<size_t>(K - 1);
    std::string src = make_random_dna(300, rng);
    // In a real DBG, direct edge src -> dst implies dst starts with src's last (k-1) bases
    std::string shared_ov = src.substr(src.size() - ol);
    std::string dst = shared_ov + make_random_dna(300 - ol, rng);
    // Direct edge src -> dst (0 mid node) and low-cov 1bp insertion branch src -> b -> dst
    std::string mid = shared_ov + "A" + shared_ov;

    BidirectedUnitigGraph g(K);
    g.nodes.push_back(Unitig{0, src, 50.0, false, true});
    g.nodes.push_back(Unitig{1, mid, 3.0, false, true});  // 3/50 = 6% error indel bubble
    g.nodes.push_back(Unitig{2, dst, 50.0, false, true});
    g.out_adj.assign(6, {});
    g.add_edge({0, 0}, {2, 0});
    g.add_edge({0, 0}, {1, 0});
    g.add_edge({1, 0}, {2, 0});

    size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
    std::cout << "  popped=" << popped << " mid_active=" << g.nodes[1].active << "\n";
    assert(popped >= 1u);
    assert(!g.nodes[1].active);
    std::cout << "  PASS (direct-edge indel superbubble collapsed)\n";
}

// TEST 33: ExSpander verify_reverse_symmetry left-end failure keeps center & right trunk
void test_33_exspander_independent_bwd_fwd_and_9bp_circular() {
    std::cout << "[TEST 33] 9bp micro-overlap dual-verified circularization...\n";
    std::mt19937_64 rng(33033);
    std::string core = make_random_dna(10000, rng);
    std::string seq = core + core.substr(0, 9); // mimic phage_025C 9 bp exact overlap!
    std::string r1p = TMP_DIR + "/t33_r1.fq";
    std::string r2p = TMP_DIR + "/t33_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(core, true, 40.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t33", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    InsertDist ins;
    ins.mu = 350.0;
    ins.sigma = 30.0;
    ins.p01 = 270.0;
    ins.p99 = 430.0;

    std::vector<Unitig> units;
    units.push_back(Unitig{0, seq, 50.0, false, true});
    size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
    std::cout << "  closed=" << closed << " len=" << units[0].seq.size()
              << " circ=" << (units[0].is_circular ? 1 : 0) << "\n";
    assert(closed == 1u);
    assert(units[0].is_circular);
    assert(units[0].seq.size() == core.size());
    std::cout << "  PASS (9bp micro-overlap closed cleanly with dual span+PE proof)\n";
}

// TEST 34: ContigPolisher corrects isolated SNP & keeps clean ref at 0 edits; write_gfa exports valid GFA v1
void test_34_contig_polisher_and_write_gfa() {
    std::cout << "[TEST 34] ContigPolisher & GFA v1 export...\n";
    std::mt19937_64 rng(34034);
    std::string truth = make_random_dna(5000, rng);
    std::string r1p = TMP_DIR + "/t34_r1.fq";
    std::string r2p = TMP_DIR + "/t34_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(truth, false, 30.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t34", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    // 1) Clean contig: must produce 0 edits
    std::vector<Unitig> clean_u = {Unitig{0, truth, 30.0, false, true}};
    auto r_clean = ContigPolisher::polish_contigs(clean_u, pool, 4, 25);
    assert(r_clean.snps_corrected == 0u);
    assert(clean_u[0].seq == truth);

    // 2) Inject 2 SNPs into contig: must restore truth exactly
    std::string dirty = truth;
    dirty[1500] = mutate_base(dirty[1500], rng);
    dirty[3500] = mutate_base(dirty[3500], rng);
    std::vector<Unitig> dirty_u = {Unitig{0, dirty, 30.0, false, true}};
    auto r_dirty = ContigPolisher::polish_contigs(dirty_u, pool, 4, 25);
    std::cout << "  clean_edits=" << r_clean.snps_corrected << " dirty_edits=" << r_dirty.snps_corrected << "\n";
    assert(r_dirty.snps_corrected == 2u);
    assert(dirty_u[0].seq == truth);

    // 3) GFA v1 export check
    BidirectedUnitigGraph g(31);
    g.nodes.push_back(Unitig{0, truth.substr(0, 2000), 30.0, false, true});
    g.nodes.push_back(Unitig{1, truth.substr(1970, 2000), 30.0, false, true});
    g.out_adj.assign(4, {});
    g.add_edge({0, 0}, {1, 0});
    std::string gfa_p = TMP_DIR + "/t34.gfa";
    assert(g.write_gfa(gfa_p, 150.0));
    std::ifstream ifs(gfa_p);
    std::string line;
    int hs = 0, ss = 0, ls = 0;
    while (std::getline(ifs, line)) {
        if (line.rfind("H\tVN:Z:1.0", 0) == 0) hs++;
        else if (line.rfind("S\t", 0) == 0) ss++;
        else if (line.rfind("L\t", 0) == 0) ls++;
    }
    assert(hs == 1 && ss == 2 && ls == 1);
    std::cout << "  PASS (0 false edits, 2/2 SNPs restored, GFA v1 valid)\n";
}

// TEST 35: Spectral valley + Poisson 3-sigma isolate cleanup at decayed k=119 preserves low-copy plasmid
void test_35_high_depth_isolate_noise_cleanup() {
    std::cout << "[TEST 35] Spectral valley isolate noise cleanup (decayed k=119)...\n";
    std::mt19937_64 rng(35035);
    BidirectedUnitigGraph g(119);
    g.nodes.push_back(Unitig{0, make_random_dna(1000, rng), 80.0, false, true}); // main chr
    g.nodes.push_back(Unitig{1, make_random_dna(2000, rng), 35.0, false, true}); // low-copy plasmid
    g.nodes.push_back(Unitig{2, make_random_dna(300, rng), 10.0, false, true});  // isolated error island
    g.out_adj.assign(6, {});

    SnrEstimate snr;
    snr.has_clear_valley = true;
    snr.min_cov = 8u;
    snr.valley = 20;
    snr.main_peak = 75;
    size_t removed = g.clean_spectral_valley_isolated_noise(snr, "isolate", 150.0);
    std::cout << "  removed=" << removed
              << " chr=" << g.nodes[0].active
              << " plasmid=" << g.nodes[1].active
              << " noise=" << g.nodes[2].active << "\n";
    assert(removed == 1u);
    assert(g.nodes[0].active);
    assert(g.nodes[1].active);
    assert(!g.nodes[2].active);
    std::cout << "  PASS (error island removed; main chr and low-copy plasmid preserved)\n";
}

// TEST 36: Unified ov >= 0 (0 bp blunt, 3 bp, 9 bp) ML circularization & linear false-positive rejection
void test_36_unified_ml_circularization_0_3_9_and_linear() {
    std::cout << "[TEST 36] Unified ov>=0 ML circularization (0bp, 3bp, 9bp, linear reject)...\n";
    InsertDist ins;
    ins.mu = 350.0;
    ins.sigma = 30.0;
    ins.p01 = 270.0;
    ins.p99 = 430.0;

    for (size_t ov : {size_t(0u), size_t(3u), size_t(9u)}) {
        std::mt19937_64 rng(36000 + ov);
        std::string core = make_random_dna(10000, rng);
        std::string seq = (ov == 0u) ? core : (core + core.substr(0, ov));
        std::string r1p = TMP_DIR + "/t36_ov" + std::to_string(ov) + "_r1.fq";
        std::string r2p = TMP_DIR + "/t36_ov" + std::to_string(ov) + "_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(core, true, 50.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t36", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> units;
        units.push_back(Unitig{0, seq, 50.0, false, true});
        size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
        std::cout << "  ov=" << ov << " closed=" << closed
                  << " len=" << units[0].seq.size()
                  << " expect=" << core.size()
                  << " circ=" << (units[0].is_circular ? 1 : 0) << "\n";
        assert(closed == 1u);
        assert(units[0].is_circular);
        assert(units[0].seq.size() == core.size());
    }

    // Linear negative control (no wrap-around reads or outward FR pairs)
    {
        std::mt19937_64 rng(36999);
        std::string lin = make_random_dna(10000, rng);
        std::string r1p = TMP_DIR + "/t36_lin_r1.fq";
        std::string r2p = TMP_DIR + "/t36_lin_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(lin, false, 50.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t36l", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> units;
        units.push_back(Unitig{0, lin, 50.0, false, true});
        size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
        std::cout << "  linear closed=" << closed << " circ=" << (units[0].is_circular ? 1 : 0) << "\n";
        assert(closed == 0u);
        assert(!units[0].is_circular);
        assert(units[0].seq.size() == lin.size());
    }

    // Subcase A: 9-G homopolymer junction with 30% +1G slippage reads still closes cleanly at ov=9
    {
        std::mt19937_64 rng(36777);
        std::string core = make_random_dna(10000, rng);
        core.replace(0, 9, "GGGGGGGGG");
        core[9] = 'A';
        core[core.size() - 1] = 'C';
        std::string core_10g = "G" + core;
        std::string seq = core + core.substr(0, 9);
        std::string r1p = TMP_DIR + "/t36_hp_r1.fq";
        std::string r2p = TMP_DIR + "/t36_hp_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(core, true, 70.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t36h9", id);
            simulate_pe_reads(core_10g, true, 30.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t36h10", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> units;
        units.push_back(Unitig{0, seq, 100.0, false, true});
        size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
        std::cout << "  hp_9g_slip30 closed=" << closed
                  << " len=" << units[0].seq.size()
                  << " expect=" << core.size()
                  << " circ=" << (units[0].is_circular ? 1 : 0) << "\n";
        assert(closed == 1u);
        assert(units[0].is_circular);
        assert(units[0].seq.size() == core.size());
    }

    // Subcase B: 50/50 homopolymer allele tie (30 vs 30, z_diff=0.0 < 2.0) honestly rejected
    {
        std::mt19937_64 rng(36888);
        std::string core = make_random_dna(10000, rng);
        core.replace(0, 9, "GGGGGGGGG");
        core[9] = 'A';
        core[core.size() - 1] = 'C';
        std::string core_10g = "G" + core;
        std::string seq = core + core.substr(0, 9);
        std::string r1p = TMP_DIR + "/t36_tie_r1.fq";
        std::string r2p = TMP_DIR + "/t36_tie_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            const std::string q150(150, 'I');
            const std::string frag9 = core.substr(core.size() - 90, 90) + core.substr(0, 260);
            const std::string frag10 = core_10g.substr(core_10g.size() - 90, 90) + core_10g.substr(0, 260);
            const std::string r1_9 = frag9.substr(0, 150);
            const std::string r2_9 = rev_comp_str(frag9.substr(200, 150));
            const std::string r1_10 = frag10.substr(0, 150);
            const std::string r2_10 = rev_comp_str(frag10.substr(200, 150));
            for (int i = 0; i < 30; ++i) {
                f1 << "@tie9_" << i << "/1\n" << r1_9 << "\n+\n" << q150 << "\n";
                f2 << "@tie9_" << i << "/2\n" << r2_9 << "\n+\n" << q150 << "\n";
                f1 << "@tie10_" << i << "/1\n" << r1_10 << "\n+\n" << q150 << "\n";
                f2 << "@tie10_" << i << "/2\n" << r2_10 << "\n+\n" << q150 << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> units;
        units.push_back(Unitig{0, seq, 60.0, false, true});
        size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, ins);
        std::cout << "  hp_tie_30_30 closed=" << closed
                  << " len=" << units[0].seq.size()
                  << " expect=" << seq.size()
                  << " circ=" << (units[0].is_circular ? 1 : 0) << "\n";
        assert(closed == 0u);
        assert(!units[0].is_circular);
        assert(units[0].seq.size() == seq.size());
    }

    // Subcase C: Linear chromosomal segment flanked by 185 bp identical direct repeats MUST NOT pseudo-circularize
    {
        std::mt19937_64 rng(36555);
        std::string ext_l = make_random_dna(4000, rng);
        std::string rep185 = make_random_dna(185, rng);
        std::string mid = make_random_dna(10000, rng);
        std::string ext_r = make_random_dna(4000, rng);
        std::string chrom = ext_l + rep185 + mid + rep185 + ext_r;
        std::string excised = rep185 + mid + rep185;
        std::string r1p = TMP_DIR + "/t36_dr_r1.fq";
        std::string r2p = TMP_DIR + "/t36_dr_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(chrom, false, 60.0, 150, 450.0, 40.0, 0.0, rng, f1, f2, "t36dr", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        InsertDist dr_ins;
        dr_ins.estimated = true;
        dr_ins.mu = 450.0;
        dr_ins.sigma = 40.0;
        dr_ins.p01 = 350.0;
        dr_ins.p99 = 550.0;
        std::vector<Unitig> units;
        units.push_back(Unitig{0, excised, 60.0, false, true});
        size_t closed = verify_and_close_circular_contigs(units, 119, &pool, r1p, r2p, 0, 4, dr_ins);
        std::cout << "  direct_rep_185 closed=" << closed << " circ=" << (units[0].is_circular ? 1 : 0) << "\n";
        assert(closed == 0u);
        assert(!units[0].is_circular);
        assert(units[0].seq.size() == excised.size());
    }
    std::cout << "  PASS (0bp/3bp/9bp closed; 9G+30% slippage closed ov=9; 50/50 tie, linear & 185bp DR rejected)\n";
}

// TEST 37: Cross-scale spectral valley + Poisson 3-sigma extrapolation
void test_37_cross_scale_spectral_valley_poisson_3sigma() {
    std::cout << "[TEST 37] Cross-scale spectral valley + Poisson 3-sigma extrapolation...\n";
    std::mt19937_64 rng(37037);

    // (a1) 400x isolate (k=119 cov=80) + 2000 bp cov=25 plasmid -> safe_floor = 25 - 3*5 = 10.0
    //      cov=9 island (<10.0) removed; cov=12 (within 2.6 sigma of plasmid=25) & plasmid & chr preserved
    {
        BidirectedUnitigGraph g(119);
        g.nodes.push_back(Unitig{0, make_random_dna(1000, rng), 80.0, false, true}); // main chr
        g.nodes.push_back(Unitig{1, make_random_dna(2000, rng), 25.0, false, true}); // low-copy plasmid
        g.nodes.push_back(Unitig{2, make_random_dna(300, rng), 9.0, false, true});   // strictly < 10.0 error island
        g.nodes.push_back(Unitig{3, make_random_dna(300, rng), 12.0, false, true});  // inside 2.6 sigma of cov=25
        g.out_adj.assign(8, {});
        SnrEstimate snr;
        snr.has_clear_valley = true;
        snr.min_cov = 10u;
        snr.valley = 18;
        snr.main_peak = 80;
        size_t removed = g.clean_spectral_valley_isolated_noise(snr, "isolate", 150.0);
        assert(removed == 1u);
        assert(g.nodes[0].active);
        assert(g.nodes[1].active);
        assert(!g.nodes[2].active);
        assert(g.nodes[3].active);
    }

    // (a2) 400x isolate (k=119 cov=80) + 2000 bp cov=30 plasmid (safe_floor=13.57) + 300 bp cov=12 island -> removed
    {
        BidirectedUnitigGraph g(119);
        g.nodes.push_back(Unitig{0, make_random_dna(1000, rng), 80.0, false, true});
        g.nodes.push_back(Unitig{1, make_random_dna(2000, rng), 30.0, false, true});
        g.nodes.push_back(Unitig{2, make_random_dna(300, rng), 12.0, false, true});
        g.out_adj.assign(6, {});
        SnrEstimate snr;
        snr.has_clear_valley = true;
        snr.min_cov = 10u;
        snr.valley = 18;
        snr.main_peak = 80;
        size_t removed = g.clean_spectral_valley_isolated_noise(snr, "isolate", 150.0);
        assert(removed == 1u);
        assert(g.nodes[0].active);
        assert(g.nodes[1].active);
        assert(!g.nodes[2].active);
    }

    // (b) 30x low-depth with valley == min_cov -> 0 deletions
    {
        BidirectedUnitigGraph g(55);
        g.nodes.push_back(Unitig{0, make_random_dna(1000, rng), 30.0, false, true});
        g.nodes.push_back(Unitig{1, make_random_dna(120, rng), 3.0, false, true});
        g.out_adj.assign(4, {});
        SnrEstimate snr;
        snr.has_clear_valley = true;
        snr.min_cov = 5u;
        snr.valley = 5; // valley == min_cov
        snr.main_peak = 30;
        size_t removed = g.clean_spectral_valley_isolated_noise(snr, "isolate", 150.0);
        assert(removed == 0u);
        assert(g.nodes[0].active && g.nodes[1].active);
    }

    // (c) Metagenome 100x + 8x companion (min_sig=8, safe_floor=max(0, 8 - 3*sqrt(8))=0) -> 0 deletions
    {
        BidirectedUnitigGraph g(77);
        g.nodes.push_back(Unitig{0, make_random_dna(2000, rng), 100.0, false, true}); // abundant strain
        g.nodes.push_back(Unitig{1, make_random_dna(1000, rng), 8.0, false, true});   // low-abundance companion
        g.nodes.push_back(Unitig{2, make_random_dna(150, rng), 8.0, false, true});    // companion fragment
        g.out_adj.assign(6, {});
        SnrEstimate snr;
        snr.has_clear_valley = true;
        snr.min_cov = 2u;
        snr.valley = 15;
        snr.main_peak = 100;
        size_t removed = g.clean_spectral_valley_isolated_noise(snr, "metagenome", 150.0);
        assert(removed == 0u);
        assert(g.nodes[0].active && g.nodes[1].active && g.nodes[2].active);
    }

    std::cout << "  PASS (isolate 3-sigma floor exact, valley==min_cov noop, meta 8x companion safe)\n";
}

// TEST 38: rescue_deadend_1x_mercy_kmers uses SnrEstimate valley guard
void test_38_mercy_deadend_spectral_valley_guard() {
    std::cout << "[TEST 38] Dead-end 1x mercy spectral valley guard...\n";
    constexpr int k = 55;
    std::mt19937_64 rng(38038);
    // High-coverage backbone (cov=80) with a narrow gap covered by 2 unanimous bridging reads (valley=20 requires >=2 votes)
    std::string main_g = make_random_dna(380, rng, 0.50);
    // Low-coverage error-valley island pair (cov=12 < valley=20) with a gap covered by 3 bridging reads
    std::string err_g = make_random_dna(380, rng, 0.50);

    std::string fq1 = TMP_DIR + "/t38_r1.fq";
    {
        std::ofstream f1(fq1);
        for (int rep = 0; rep < 80; ++rep) {
            f1 << "@ml" << rep << "\n" << main_g.substr(0, 205) << "\n+\n" << std::string(205, 'I') << "\n";
            f1 << "@mr" << rep << "\n" << main_g.substr(170, 210) << "\n+\n" << std::string(210, 'I') << "\n";
        }
        for (int b = 0; b < 2; ++b) {
            f1 << "@mb" << b << "\n" << main_g.substr(90, 180) << "\n+\n" << std::string(180, 'I') << "\n";
        }
        for (int rep = 0; rep < 12; ++rep) {
            f1 << "@el" << rep << "\n" << err_g.substr(0, 205) << "\n+\n" << std::string(205, 'I') << "\n";
            f1 << "@er" << rep << "\n" << err_g.substr(170, 210) << "\n+\n" << std::string(210, 'I') << "\n";
        }
        for (int b = 0; b < 3; ++b) {
            f1 << "@eb" << b << "\n" << err_g.substr(90, 180) << "\n+\n" << std::string(180, 'I') << "\n";
        }
    }

    ReadPairPool pool = ReadPairPool::try_load(fq1, "");
    assert(pool.loaded);
    CanonicalKmerTable<uint128_kmer> tbl(k, 4, 2048, 16ULL * 1024 * 1024);
    tbl.ingest_pool(pool);

    SnrEstimate snr;
    snr.has_clear_valley = true;
    snr.min_cov = 10u;
    snr.valley = 20;
    snr.main_peak = 80;

    KmerCodec<uint128_kmer> codec(k);
    uint128_kmer m_mid, e_mid;
    assert(codec.encode(main_g, 160, m_mid));
    assert(codec.encode(err_g, 160, e_mid));
    uint32_t m_cov_before = tbl.get_count(codec.canonical(m_mid));
    uint32_t e_cov_before = tbl.get_count(codec.canonical(e_mid));
    assert(m_cov_before < 10u);
    assert(e_cov_before < 10u);

    size_t rescued = tbl.rescue_deadend_1x_mercy_kmers(fq1, "", 0, 10u, "isolate", &pool, 80, 150.0, &snr);
    assert(rescued > 0u);

    // Confirm backbone middle k-mer was rescued while error-valley middle k-mer stayed unrescued
    uint32_t m_cov = tbl.get_count(codec.canonical(m_mid));
    uint32_t e_cov = tbl.get_count(codec.canonical(e_mid));
    std::cout << "  rescued=" << rescued
              << " main_mid_cov=" << m_cov_before << "->" << m_cov
              << " err_mid_cov=" << e_cov_before << "->" << e_cov << "\n";
    assert(m_cov >= 10u);
    assert(e_cov == e_cov_before);
    std::cout << "  PASS (valley=20 dead end rejected, cov=80 backbone gap rescued)\n";
}

// TEST 39: Compound dead-end subtree clipping (e.g., main -> stem -> {leaf1, leaf2}) + valid branch guard
void test_39_compound_deadend_subtree_clipping() {
    std::cout << "[TEST 39] Compound dead-end subtree clipping...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(39039);

    std::string backbone = make_random_dna(20000, rng);
    std::string flank_left = backbone.substr(0, 10000);
    std::string flank_right = backbone.substr(10000 - ol);
    // Compound dead-end tree branching off flank_left tail
    std::string stem_core = make_random_dna(30, rng);
    std::string stem_seq = flank_left.substr(flank_left.size() - ol) + stem_core;
    std::string leaf1 = stem_seq.substr(stem_seq.size() - ol) + make_random_dna(20, rng);
    std::string leaf2 = stem_seq.substr(stem_seq.size() - ol) + make_random_dna(20, rng);

    // Valid short branch connecting flank_left tail to a separate real backbone (must NOT be clipped)
    std::string valid_br = flank_left.substr(flank_left.size() - ol) + make_random_dna(25, rng);
    std::string other_bb = valid_br.substr(valid_br.size() - ol) + make_random_dna(2000, rng);

    // Case A: pure compound dead-end tree -> stem, leaf1, leaf2 all clipped; left+right merged
    {
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, flank_left, 55.0, false, true});
        g.nodes.push_back(Unitig{1, flank_right, 55.0, false, true});
        g.nodes.push_back(Unitig{2, stem_seq, 15.0, false, true});
        g.nodes.push_back(Unitig{3, leaf1, 9.0, false, true});
        g.nodes.push_back(Unitig{4, leaf2, 9.0, false, true});
        g.out_adj.assign(10, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});
        g.add_edge({2, 0}, {4, 0});

        size_t ops = g.simplify_until_converged("isolate");
        auto active = g.collect_active_unitigs();
        std::cout << "  CaseA ops=" << ops << " active=" << active.size()
                  << " len=" << (active.empty() ? 0u : active[0].seq.size()) << "\n";
        assert(active.size() == 1u);
        assert(active[0].seq.size() == backbone.size());
    }

    // Case B: valid short branch connecting to another backbone -> preserved
    {
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, flank_left, 55.0, false, true});
        g.nodes.push_back(Unitig{1, flank_right, 55.0, false, true});
        g.nodes.push_back(Unitig{2, valid_br, 15.0, false, true});
        g.nodes.push_back(Unitig{3, other_bb, 40.0, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({2, 0}, {3, 0});

        g.simplify_until_converged("isolate");
        auto active = g.collect_active_unitigs();
        assert(active.size() == 3u);
        size_t total_bp = 0;
        for (const auto& u : active) total_bp += u.seq.size();
        assert(total_bp == flank_left.size() + flank_right.size() + valid_br.size() + other_bb.size() - ol);
    }

    std::cout << "  PASS (compound dead-end subtree clipped; valid inter-backbone branch preserved)\n";
}

// TEST 40: pop_superbubbles large-indel low-cov error bubble cleanup + 2x paralog & meta guards
void test_40_superbubble_large_indel_error_and_guards() {
    std::cout << "[TEST 40] pop_superbubbles large-indel error cleanup & paralog/meta guards...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(40040);

    auto build_graph = [&](double flank_cov, double hi_cov, double lo_cov) -> BidirectedUnitigGraph {
        std::string src = make_random_dna(10000, rng);
        std::string dst = make_random_dna(10000, rng);
        std::string arm_hi = src.substr(src.size() - ol) + make_random_dna(61, rng) + dst.substr(0, ol); // 297 bp
        std::string arm_lo = src.substr(src.size() - ol) + make_random_dna(5, rng) + dst.substr(0, 45);  // 168 bp (diff=129)
        // Ensure arm_lo overlaps dst head cleanly for graph validity (replace tail with dst head ol)
        arm_lo = src.substr(src.size() - ol) + make_random_dna(0, rng) + dst.substr(0, ol);
        // Use 297 bp vs 238 bp (both carry k-1 overlap; diff=59 > max_diff=44)
        arm_lo = src.substr(src.size() - ol) + make_random_dna(2, rng) + dst.substr(0, ol); // 238 bp
        BidirectedUnitigGraph g(k);
        g.nodes.push_back(Unitig{0, src, flank_cov, false, true});
        g.nodes.push_back(Unitig{1, arm_hi, hi_cov, false, true});
        g.nodes.push_back(Unitig{2, arm_lo, lo_cov, false, true});
        g.nodes.push_back(Unitig{3, dst, flank_cov, false, true});
        g.out_adj.assign(8, {});
        g.add_edge({0, 0}, {1, 0});
        g.add_edge({0, 0}, {2, 0});
        g.add_edge({1, 0}, {3, 0});
        g.add_edge({2, 0}, {3, 0});
        return g;
    };

    // Positive: isolate post_pe, src/dst=55, hi=55 (>=0.7*55), lo=9 (ratio=0.164 < 0.22, z=5.75 >= 3.0)
    {
        auto g = build_graph(55.0, 55.0, 9.0);
        size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        auto active = g.collect_active_unitigs();
        std::cout << "  pos popped=" << popped << " active=" << active.size() << "\n";
        assert(popped >= 1u);
        assert(active.size() == 1u);
    }

    // Negative A: 2x split repeat (src/dst=100, hi=55, lo=45 -> hi < 0.70*100, ratio=0.82)
    {
        auto g = build_graph(100.0, 55.0, 45.0);
        size_t popped = g.pop_superbubbles("isolate", /*post_pe=*/true, 150.0);
        assert(popped == 0u);
        assert(g.nodes[1].active && g.nodes[2].active);
    }

    // Negative B: metagenome mode with same depth as positive -> protected
    {
        auto g = build_graph(55.0, 55.0, 9.0);
        size_t popped = g.pop_superbubbles("metagenome", /*post_pe=*/true, 150.0);
        assert(popped == 0u);
        assert(g.nodes[1].active && g.nodes[2].active);
    }

    std::cout << "  PASS (large-indel isolate error popped; 2x paralog & meta protected)\n";
}

// TEST 41: Long single-copy backbone is not misclassified as repeat & votes directly when P.size() >= 2
void test_41_long_single_copy_backbone_and_direct_vote() {
    std::cout << "[TEST 41] Long single-copy backbone classification & direct PE vote...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(41041);

    std::string prev_s = make_random_dna(5000, rng);
    std::string main_s = prev_s.substr(prev_s.size() - ol) + make_random_dna(10000, rng);
    std::string true_next = main_s.substr(main_s.size() - ol) + make_random_dna(5000, rng);
    std::string alt_next = main_s.substr(main_s.size() - ol) + make_random_dna(5000, rng);
    std::string side_in = make_random_dna(1200, rng);
    // Connect side_in tail to main_s head
    side_in.replace(side_in.size() - ol, ol, main_s.substr(0, ol));
    std::string side_in2 = make_random_dna(1200, rng);
    side_in2.replace(0, ol, prev_s.substr(prev_s.size() - ol));

    // True genome sequence: prev -> main -> true_next (~20 kb)
    std::string truth = prev_s + main_s.substr(ol) + true_next.substr(ol);
    std::string r1p = TMP_DIR + "/t41_r1.fq";
    std::string r2p = TMP_DIR + "/t41_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(truth, false, 50.0, 150, 350.0, 30.0, 0.0, rng, f1, f2, "t41", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, prev_s, 50.0, false, true});
    g.nodes.push_back(Unitig{1, main_s, 50.0, false, true});
    g.nodes.push_back(Unitig{2, true_next, 50.0, false, true});
    g.nodes.push_back(Unitig{3, alt_next, 50.0, false, true});
    g.nodes.push_back(Unitig{4, side_in, 50.0, false, true});
    g.nodes.push_back(Unitig{5, side_in2, 50.0, false, true});
    g.out_adj.assign(12, {});
    // main_s has in_deg=2 (prev, side_in) and out_deg=2 (true_next, alt_next), yet cov=50 == 1.0x C_base!
    g.add_edge({0, 0}, {1, 0});
    g.add_edge({4, 0}, {1, 0});
    g.add_edge({0, 0}, {5, 0});
    g.add_edge({1, 0}, {2, 0});
    g.add_edge({1, 0}, {3, 0});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
    auto active = g.collect_active_unitigs();
    size_t max_len = 0;
    for (const auto& u : active) max_len = std::max(max_len, u.seq.size());
    std::cout << "  n_repeat_nodes=" << rep.n_repeat_nodes
              << " active=" << active.size()
              << " max_len=" << max_len
              << " truth=" << truth.size() << "\n";
    assert(rep.n_repeat_nodes == 0);
    assert(max_len >= truth.size() - 500u);
    std::cout << "  PASS (long 1x backbone kept single-copy and bridged prev->main->true_next)\n";
}

// TEST 42: repeat.json diagnostic fields (rep.nodes & n_spanning_pairs) populated accurately
void test_42_repeat_report_diagnostics_populated() {
    std::cout << "[TEST 42] RepeatReport diagnostics population...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(42042);

    // One 200 bp resolvable repeat (R1) + one 800 bp unresolvable repeat (R2)
    std::string a1 = make_random_dna(3000, rng);
    std::string b1 = make_random_dna(3000, rng);
    std::string r1 = make_random_dna(200, rng);
    std::string c1 = make_random_dna(3000, rng);
    std::string d1 = make_random_dna(3000, rng);

    std::string a2 = make_random_dna(3000, rng);
    std::string b2 = make_random_dna(3000, rng);
    std::string r2 = make_random_dna(800, rng);
    std::string c2 = make_random_dna(3000, rng);
    std::string d2 = make_random_dna(3000, rng);

    std::string r1_node = a1.substr(a1.size() - ol) + r1 + c1.substr(0, ol);
    std::string r2_node = a2.substr(a2.size() - ol) + r2 + c2.substr(0, ol);

    // Build reads from true pairing: a1-r1-c1, b1-r1-d1, a2-r2-c2, b2-r2-d2
    std::string m1 = a1.substr(0, a1.size() - ol) + r1_node.substr(0, r1_node.size() - ol) + c1;
    std::string m2 = b1 + r1 + d1;
    std::string m3 = a2.substr(0, a2.size() - ol) + r2_node.substr(0, r2_node.size() - ol) + c2;
    std::string m4 = b2 + r2 + d2;
    // Align flanks b1/d1/b2/d2 overlaps with r1_node/r2_node so graph edges match simulated reads
    b1.replace(b1.size() - ol, ol, r1_node.substr(0, ol));
    d1.replace(0, ol, r1_node.substr(r1_node.size() - ol));
    b2.replace(b2.size() - ol, ol, r2_node.substr(0, ol));
    d2.replace(0, ol, r2_node.substr(r2_node.size() - ol));
    m2 = b1.substr(0, b1.size() - ol) + r1_node.substr(0, r1_node.size() - ol) + d1;
    m4 = b2.substr(0, b2.size() - ol) + r2_node.substr(0, r2_node.size() - ol) + d2;

    std::string r1p = TMP_DIR + "/t42_r1.fq";
    std::string r2p = TMP_DIR + "/t42_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(m1, false, 40.0, 150, 560.0, 30.0, 0.0, rng, f1, f2, "t42a", id);
        simulate_pe_reads(m2, false, 40.0, 150, 560.0, 30.0, 0.0, rng, f1, f2, "t42b", id);
        simulate_pe_reads(m3, false, 40.0, 150, 560.0, 30.0, 0.0, rng, f1, f2, "t42c", id);
        simulate_pe_reads(m4, false, 40.0, 150, 560.0, 30.0, 0.0, rng, f1, f2, "t42d", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, a1, 40.0, false, true});
    g.nodes.push_back(Unitig{1, b1, 40.0, false, true});
    g.nodes.push_back(Unitig{2, r1_node, 80.0, false, true});
    g.nodes.push_back(Unitig{3, c1, 40.0, false, true});
    g.nodes.push_back(Unitig{4, d1, 40.0, false, true});
    g.nodes.push_back(Unitig{5, a2, 40.0, false, true});
    g.nodes.push_back(Unitig{6, b2, 40.0, false, true});
    g.nodes.push_back(Unitig{7, r2_node, 80.0, false, true});
    g.nodes.push_back(Unitig{8, c2, 40.0, false, true});
    g.nodes.push_back(Unitig{9, d2, 40.0, false, true});
    g.out_adj.assign(20, {});
    g.add_edge({0, 0}, {2, 0}); g.add_edge({1, 0}, {2, 0});
    g.add_edge({2, 0}, {3, 0}); g.add_edge({2, 0}, {4, 0});
    g.add_edge({5, 0}, {7, 0}); g.add_edge({6, 0}, {7, 0});
    g.add_edge({7, 0}, {8, 0}); g.add_edge({7, 0}, {9, 0});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
    std::cout << "  n_rep=" << rep.n_repeat_nodes
              << " resolved=" << rep.n_resolved_repeats
              << " unresolved=" << rep.n_unresolved_repeats
              << " span_pairs=" << rep.n_spanning_pairs
              << " nodes_sz=" << rep.nodes.size() << "\n";
    assert(rep.nodes.size() >= 2u);
    assert(rep.n_spanning_pairs > 0);
    bool saw_res = false, saw_unres = false;
    for (const auto& nd : rep.nodes) {
        if (nd.resolved) saw_res = true;
        else saw_unres = true;
    }
    assert(saw_res && saw_unres);
    assert(rep.n_resolved_repeats == 1 && rep.n_unresolved_repeats == 1);
    std::cout << "  PASS (repeat.json nodes and n_spanning_pairs populated accurately)\n";
}

// TEST 43: Adaptive InsertDist (5 kb Mate-Pair across 3 kb repeat) & GraphSeedIndex 16 postings
void test_43_matepair_insert_dist_and_16_postings() {
    std::cout << "[TEST 43] Adaptive InsertDist (5 kb Mate-Pair) & GraphSeedIndex 16 postings...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(43043);

    // 1) GraphSeedIndex: 12 copies of the same 25-mer retained; 17 copies overflow
    {
        std::string shared_motif = make_random_dna(80, rng);
        BidirectedUnitigGraph g12(31);
        for (int i = 0; i < 12; ++i) {
            std::string seq = make_random_dna(40, rng) + shared_motif + make_random_dna(40, rng);
            g12.nodes.push_back(Unitig{static_cast<uint32_t>(i), std::move(seq), 20.0, false, true});
        }
        g12.out_adj.assign(24, {});
        GraphSeedIndex idx12;
        idx12.build(g12);
        uint64_t km = 0;
        assert(idx12.codec.encode(shared_motif, 10, km));
        uint64_t rc = idx12.codec.rev_comp(km);
        uint64_t ck = (km < rc) ? km : rc;
        const GraphSeedIndex::SeedPosting* ptr = nullptr;
        size_t cnt12 = idx12.lookup(ck, ptr);
        assert(cnt12 == 12u && ptr != nullptr && !idx12.is_overflow(ck));

        const int over_n = static_cast<int>(GraphSeedIndex::MAX_POSTINGS) + 1;
        BidirectedUnitigGraph g17(31);
        for (int i = 0; i < over_n; ++i) {
            std::string seq = make_random_dna(40, rng) + shared_motif + make_random_dna(40, rng);
            g17.nodes.push_back(Unitig{static_cast<uint32_t>(i), std::move(seq), 20.0, false, true});
        }
        g17.out_adj.assign(static_cast<size_t>(over_n) * 2u, {});
        GraphSeedIndex idx17;
        idx17.build(g17);
        size_t cnt17 = idx17.lookup(ck, ptr);
        assert(cnt17 == 0u && idx17.is_overflow(ck));

        // 1b) Single-copy flank + 12-copy shared repeat 25-mer (cands.size()==12 > 10):
        //     0-mm read with unique 25-mer anchor MUST stay FLAG_UNIQUE;
        //     1-mm read hitting the same 12-copy repeat with unverified candidates MUST drop FLAG_UNIQUE.
        {
            std::string rep_tail = make_random_dna(105, rng);
            BidirectedUnitigGraph g12u(31);
            std::vector<std::string> seqs;
            for (int i = 0; i < 12; ++i) {
                std::string s = make_random_dna(45, rng) + rep_tail;
                seqs.push_back(s);
                g12u.nodes.push_back(Unitig{static_cast<uint32_t>(i), s, 20.0, false, true});
            }
            g12u.out_adj.assign(24, {});
            GraphSeedIndex idx12u;
            idx12u.build(g12u);

            std::vector<OrientNode> path;
            uint32_t soff = 0, eoff = 0;
            int mm = -1;
            bool uniq = false;
            bool ok = ReadPathStore::align_read(g12u, idx12u, seqs[0], path, soff, eoff, mm, uniq);
            assert(ok && mm == 0 && path.size() == 1u && path[0].u == 0u);
            assert(uniq);

            // 1-mm read hitting an overflowing repeat 25-mer (> MAX_POSTINGS) with weak anchor support MUST drop FLAG_UNIQUE
            std::string rep_tail17 = make_random_dna(105, rng);
            BidirectedUnitigGraph g17u(31);
            std::vector<std::string> seqs17;
            for (int i = 0; i < over_n; ++i) {
                std::string s = make_random_dna(45, rng) + rep_tail17;
                seqs17.push_back(s);
                g17u.nodes.push_back(Unitig{static_cast<uint32_t>(i), s, 20.0, false, true});
            }
            g17u.out_adj.assign(static_cast<size_t>(over_n) * 2u, {});
            GraphSeedIndex idx17u;
            idx17u.build(g17u);

            std::string mm1_read = seqs17[0];
            mm1_read[10] = mutate_base(mm1_read[10], rng);
            bool ok_mm = ReadPathStore::align_read(g17u, idx17u, mm1_read, path, soff, eoff, mm, uniq);
            assert(ok_mm && mm == 1);
            assert(!uniq);

            // Also verify cross-flank read with only 1 unique seed (short flank) + 12-copy repeat
            std::string r_short = rep_tail.substr(0, 105);
            BidirectedUnitigGraph g_xf(31);
            std::vector<std::string> xf_seqs;
            for (int i = 0; i < 12; ++i) {
                std::string s = make_random_dna(40, rng) + r_short;
                xf_seqs.push_back(s);
                g_xf.nodes.push_back(Unitig{static_cast<uint32_t>(i), s, 20.0, false, true});
            }
            g_xf.out_adj.assign(24, {});
            GraphSeedIndex idx_xf;
            idx_xf.build(g_xf);
            ok = ReadPathStore::align_read(g_xf, idx_xf, xf_seqs[0], path, soff, eoff, mm, uniq);
            assert(ok && mm == 0 && path.size() == 1u && path[0].u == 0u);
            assert(uniq);
        }
    }

    // 2) Mate-Pair 5,000 bp insert resolves a 3,000 bp exact repeat
    // Flanks must exceed insert_mean (8,000 bp > 5,000 bp) so single-contig FR pairs sample InsertDist.
    std::string a = make_random_dna(8000, rng);
    std::string b = make_random_dna(8000, rng);
    std::string rep_mid = make_random_dna(3000, rng);
    std::string c = make_random_dna(8000, rng);
    std::string d = make_random_dna(8000, rng);
    std::string r_node = a.substr(a.size() - ol) + rep_mid + c.substr(0, ol);
    b.replace(b.size() - ol, ol, r_node.substr(0, ol));
    d.replace(0, ol, r_node.substr(r_node.size() - ol));

    std::string m1 = a.substr(0, a.size() - ol) + r_node.substr(0, r_node.size() - ol) + c;
    std::string m2 = b.substr(0, b.size() - ol) + r_node.substr(0, r_node.size() - ol) + d;

    std::string r1p = TMP_DIR + "/t43_r1.fq";
    std::string r2p = TMP_DIR + "/t43_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(m1, false, 35.0, 150, 5000.0, 250.0, 0.0, rng, f1, f2, "t43a", id);
        simulate_pe_reads(m2, false, 35.0, 150, 5000.0, 250.0, 0.0, rng, f1, f2, "t43b", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    g.nodes.push_back(Unitig{0, a, 35.0, false, true});
    g.nodes.push_back(Unitig{1, b, 35.0, false, true});
    g.nodes.push_back(Unitig{2, r_node, 70.0, false, true});
    g.nodes.push_back(Unitig{3, c, 35.0, false, true});
    g.nodes.push_back(Unitig{4, d, 35.0, false, true});
    g.out_adj.assign(10, {});
    g.add_edge({0, 0}, {2, 0}); g.add_edge({1, 0}, {2, 0});
    g.add_edge({2, 0}, {3, 0}); g.add_edge({2, 0}, {4, 0});

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    std::cout << "  ins_est=" << rps.ins.estimated
              << " mu=" << rps.ins.mu
              << " sigma=" << rps.ins.sigma
              << " bin_w=" << rps.ins.bin_w << "\n";
    assert(rps.ins.estimated);
    assert(std::fabs(rps.ins.mu - 5000.0) < 400.0);
    assert(rps.ins.bin_w > 5);

    RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
    auto active = g.collect_active_unitigs();
    size_t max_len = 0;
    for (const auto& u : active) max_len = std::max(max_len, u.seq.size());
    std::cout << "  resolved=" << rep.n_resolved_repeats
              << "/" << rep.n_repeat_nodes
              << " active=" << active.size()
              << " max_len=" << max_len << "\n";
    assert(rep.n_resolved_repeats == 1);
    assert(max_len >= m1.size() - 200u);
    std::cout << "  PASS (12 postings retained, 17 overflow, 5kb Mate-Pair resolved 3kb repeat)\n";
}

// TEST 44: ContigPolisher blocks high-depth single-strand bias & fixes 1-5 bp short indels
void test_44_contig_polisher_strand_bias_and_short_indel() {
    std::cout << "[TEST 44] ContigPolisher strand-bias guard & short indel polishing...\n";
    std::mt19937_64 rng(44044);
    std::string truth = make_random_dna(5000, rng);

    // 1) Pure single-strand 30x fake SNP in PE pool (has_r2=true) MUST be blocked
    {
        std::string r1p = TMP_DIR + "/t44_ss_r1.fq";
        std::string r2p = TMP_DIR + "/t44_ss_r2.fq";
        std::string fake = truth;
        fake[2000] = mutate_base(fake[2000], rng);
        {
            std::ofstream f1(r1p), f2(r2p);
            std::string q150(150, 'I');
            for (int i = 0; i < 30; ++i) {
                size_t st = 1930u + static_cast<size_t>(i % 10);
                f1 << "@ss" << i << "/1\n" << fake.substr(st, 150) << "\n+\n" << q150 << "\n";
                f2 << "@ss" << i << "/2\n" << rev_comp_str(truth.substr(3000, 150)) << "\n+\n" << q150 << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        assert(pool.has_r2);
        std::vector<Unitig> u = {Unitig{0, truth, 30.0, false, true}};
        auto rep = ContigPolisher::polish_contigs(u, pool, 4, 25);
        assert(rep.snps_corrected == 0u);
        assert(u[0].seq == truth);
    }

    // 2) Double-strand 20x true SNP (10 fwd / 10 rev) MUST be fixed
    {
        std::string r1p = TMP_DIR + "/t44_ds_r1.fq";
        std::string r2p = TMP_DIR + "/t44_ds_r2.fq";
        std::string dirty = truth;
        dirty[2000] = mutate_base(dirty[2000], rng);
        {
            std::ofstream f1(r1p), f2(r2p);
            std::string q150(150, 'I');
            for (int i = 0; i < 10; ++i) {
                size_t st = 1930u + static_cast<size_t>(i % 5);
                f1 << "@ds" << i << "/1\n" << truth.substr(st, 150) << "\n+\n" << q150 << "\n";
                f2 << "@ds" << i << "/2\n" << rev_comp_str(truth.substr(st + 10u, 150)) << "\n+\n" << q150 << "\n";
            }
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> u = {Unitig{0, dirty, 20.0, false, true}};
        auto rep = ContigPolisher::polish_contigs(u, pool, 4, 25);
        assert(rep.snps_corrected == 1u);
        assert(u[0].seq == truth);
    }

    // 3) Double-strand reads fix a 2 bp deletion and a 3 bp spurious insertion in the contig
    {
        std::string dirty = truth;
        // Inject 3 bp spurious insertion at pos 3500 first (higher index)
        dirty.insert(3500, "ACG");
        // Inject 2 bp deletion at pos 1500
        dirty.erase(1500, 2);

        std::string r1p = TMP_DIR + "/t44_id_r1.fq";
        std::string r2p = TMP_DIR + "/t44_id_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            size_t id = 0;
            simulate_pe_reads(truth, false, 40.0, 150, 350.0, 25.0, 0.0, rng, f1, f2, "t44id", id);
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        std::vector<Unitig> u = {Unitig{0, dirty, 40.0, false, true}};
        auto rep = ContigPolisher::polish_contigs(u, pool, 4, 25);
        std::cout << "  indel_fixed=" << rep.indels_corrected
                  << " len=" << u[0].seq.size()
                  << " truth=" << truth.size() << "\n";
        assert(rep.indels_corrected == 2u);
        assert(u[0].seq == truth);
    }
    std::cout << "  PASS (strand-bias blocked, double-strand SNP & 2 short indels restored)\n";
}

// TEST 45: EC adjacent 2-bp error, isolate systematic high-Q error vs meta guard, and 1-bp indel PE merge
void test_45_ec_double_error_sys_error_and_indel_merge() {
    std::cout << "[TEST 45] EC double/sys error & PeOverlapMerger 1-bp indel...\n";
    std::mt19937_64 rng(45045);
    std::string ref = make_random_dna(3000, rng);

    // 1) Adjacent 2-bp low-Q error in EC
    {
        std::string r1p = TMP_DIR + "/t45_d_r1.fq";
        std::string r2p = TMP_DIR + "/t45_d_r2.fq";
        std::string q_hi(150, 'I'); // Q40 (tier 3)
        std::string q_err = q_hi;
        q_err[75] = '!'; // Q0 (tier 1)
        q_err[76] = '!'; // Q0 (tier 1)
        std::string err_read = ref.substr(1000, 150);
        err_read[75] = mutate_base(err_read[75], rng);
        err_read[76] = mutate_base(err_read[76], rng);
        {
            std::ofstream f1(r1p), f2(r2p);
            for (int i = 0; i < 30; ++i) {
                size_t st = 960u + static_cast<size_t>((i * 3) % 60);
                f1 << "@bg" << i << "/1\n" << ref.substr(st, 150) << "\n+\n" << q_hi << "\n";
                f2 << "@bg" << i << "/2\n" << rev_comp_str(ref.substr(st + 200u, 150)) << "\n+\n" << q_hi << "\n";
            }
            f1 << "@target/1\n" << err_read << "\n+\n" << q_err << "\n";
            f2 << "@target/2\n" << rev_comp_str(ref.substr(1200, 150)) << "\n+\n" << q_hi << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        auto ec_rep = LightweightReadCorrector::correct_pool(pool, 4, 256ULL * 1024 * 1024, "isolate");
        std::string fixed_read;
        pool.decode_slot_into(60u, fixed_read);
        std::cout << "  adj2_fixed_bases=" << ec_rep.bases_corrected << "\n";
        assert(ec_rep.bases_corrected >= 2u);
        assert(fixed_read == ref.substr(1000, 150));
    }

    // 2) High-Q (tier 3) systematic single-base error: fixed in isolate, protected in metagenome
    {
        std::string r1p = TMP_DIR + "/t45_s_r1.fq";
        std::string r2p = TMP_DIR + "/t45_s_r2.fq";
        std::string q_hi(150, 'I');
        std::string err_read = ref.substr(1000, 150);
        err_read[75] = mutate_base(err_read[75], rng);
        {
            std::ofstream f1(r1p), f2(r2p);
            for (int i = 0; i < 30; ++i) {
                size_t st = 960u + static_cast<size_t>((i * 3) % 60);
                f1 << "@sbg" << i << "/1\n" << ref.substr(st, 150) << "\n+\n" << q_hi << "\n";
                f2 << "@sbg" << i << "/2\n" << rev_comp_str(ref.substr(st + 200u, 150)) << "\n+\n" << q_hi << "\n";
            }
            f1 << "@stgt/1\n" << err_read << "\n+\n" << q_hi << "\n";
            f2 << "@stgt/2\n" << rev_comp_str(ref.substr(1200, 150)) << "\n+\n" << q_hi << "\n";
        }
        ReadPairPool pool_iso = ReadPairPool::try_load(r1p, r2p);
        auto rep_iso = LightweightReadCorrector::correct_pool(pool_iso, 4, 256ULL * 1024 * 1024, "isolate");
        std::string out_iso;
        pool_iso.decode_slot_into(60u, out_iso);
        assert(rep_iso.bases_corrected == 1u);
        assert(out_iso == ref.substr(1000, 150));

        ReadPairPool pool_meta = ReadPairPool::try_load(r1p, r2p);
        auto rep_meta = LightweightReadCorrector::correct_pool(pool_meta, 4, 256ULL * 1024 * 1024, "metagenome");
        std::string out_meta;
        pool_meta.decode_slot_into(60u, out_meta);
        assert(rep_meta.bases_corrected == 0u);
        assert(out_meta == err_read);
    }

    // 3) PeOverlapMerger 1-bp low-Q insertion merge vs equal-Q conservative skip
    {
        std::string frag = ref.substr(500, 220); // R1=[0..150), rc(R2)=[70..220), true overlap=80 bp
        std::string r1_seq = frag.substr(0, 150);
        // Inject a 1-bp low-Q insertion inside the overlap of R1 at offset 110
        r1_seq.insert(110, 1, mutate_base(r1_seq[110], rng));
        std::string q_r1(r1_seq.size(), 'I');
        q_r1[110] = '!'; // tier 1
        std::string q_r2(150, 'I'); // tier 3
        std::string r2_seq = rev_comp_str(frag.substr(70, 150));

        std::string r1p = TMP_DIR + "/t45_m_r1.fq";
        std::string r2p = TMP_DIR + "/t45_m_r2.fq";
        {
            std::ofstream f1(r1p), f2(r2p);
            f1 << "@ind/1\n" << r1_seq << "\n+\n" << q_r1 << "\n";
            f2 << "@ind/2\n" << r2_seq << "\n+\n" << q_r2 << "\n";
            // Equal-quality pair with same 1-bp insertion must be skipped conservatively
            f1 << "@eq/1\n" << r1_seq << "\n+\n" << std::string(r1_seq.size(), 'I') << "\n";
            f2 << "@eq/2\n" << r2_seq << "\n+\n" << q_r2 << "\n";
        }
        ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
        auto mrep = PeOverlapMerger::merge_overlapping_pairs(pool, 4, 20, 0.015, 64ULL * 1024 * 1024);
        std::cout << "  indel_merged=" << mrep.pairs_merged << "/" << mrep.pairs_scanned << "\n";
        assert(mrep.pairs_merged == 1u);
        std::string merged_seq;
        mrep.decode_into(0u, merged_seq);
        assert(merged_seq == frag);
    }
    std::cout << "  PASS (adjacent 2-bp EC, isolate sys-error vs meta guard, 1-bp indel PE merge)\n";
}

// TEST 46: Global integer copy-number flow & 3-copy exact repeat bijection unfolding
void test_46_integer_copy_flow_and_3copy_repeat() {
    std::cout << "[TEST 46] Integer copy-number flow & 3-copy repeat unfolding...\n";
    constexpr int k = 119;
    const size_t ol = static_cast<size_t>(k - 1);
    std::mt19937_64 rng(46046);

    std::string a[3], c[3];
    for (int i = 0; i < 3; ++i) {
        a[i] = make_random_dna(3000, rng);
        c[i] = make_random_dna(3000, rng);
    }
    std::string r_core = make_random_dna(220, rng);
    std::string r_node = a[0].substr(a[0].size() - ol) + r_core + c[0].substr(0, ol);
    for (int i = 1; i < 3; ++i) {
        a[i].replace(a[i].size() - ol, ol, r_node.substr(0, ol));
        c[i].replace(0, ol, r_node.substr(r_node.size() - ol));
    }

    std::string r1p = TMP_DIR + "/t46_r1.fq";
    std::string r2p = TMP_DIR + "/t46_r2.fq";
    std::vector<std::string> truths;
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        for (int i = 0; i < 3; ++i) {
            std::string m = a[i].substr(0, a[i].size() - ol) + r_node.substr(0, r_node.size() - ol) + c[i];
            truths.push_back(m);
            simulate_pe_reads(m, false, 40.0, 150, 560.0, 35.0, 0.0, rng, f1, f2, "t46_" + std::to_string(i), id);
        }
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);

    BidirectedUnitigGraph g(k);
    // Deliberately noisy coverages (36/44/38 for flanks, 105 for 3-copy repeat) to test flow-constrained integer copy solver
    g.nodes.push_back(Unitig{0, a[0], 36.0, false, true});
    g.nodes.push_back(Unitig{1, a[1], 44.0, false, true});
    g.nodes.push_back(Unitig{2, a[2], 38.0, false, true});
    g.nodes.push_back(Unitig{3, r_node, 105.0, false, true});
    g.nodes.push_back(Unitig{4, c[0], 37.0, false, true});
    g.nodes.push_back(Unitig{5, c[1], 42.0, false, true});
    g.nodes.push_back(Unitig{6, c[2], 39.0, false, true});
    g.out_adj.assign(14, {});
    for (uint32_t i = 0; i < 3; ++i) {
        g.add_edge({i, 0}, {3, 0});
        g.add_edge({3, 0}, {4u + i, 0});
    }

    ReadPathStore rps;
    rps.build(g, r1p, r2p, 0, 4, &pool);
    RepeatReport rep = ExSpanderPathResolver::resolve(g, rps, "isolate", 4);
    auto active = g.collect_active_unitigs();
    std::cout << "  resolved=" << rep.n_resolved_repeats << "/" << rep.n_repeat_nodes
              << " active=" << active.size() << "\n";
    assert(rep.n_resolved_repeats == 1);
    assert(active.size() == 3u);
    for (const auto& t : truths) {
        bool found = false;
        std::string trc = rev_comp_str(t);
        for (const auto& u : active) {
            if (u.seq == t || u.seq == trc) { found = true; break; }
        }
        assert(found);
    }
    std::cout << "  PASS (3-copy repeat solved via integer copy flow bijection, 3/3 exact)\n";
}

// TEST 47: Optional N-gap PE scaffolding (default 0-N vs --scaffold-gaps joined)
void test_47_optional_pe_gap_scaffolding() {
    std::cout << "[TEST 47] Optional N-gap PE scaffolding...\n";
    std::mt19937_64 rng(47047);
    std::string left = make_random_dna(4000, rng);
    std::string gap = make_random_dna(250, rng);
    std::string right = make_random_dna(4000, rng);
    std::string circ = make_random_dna(5000, rng);
    std::string mol = left + gap + right;

    std::string r1p = TMP_DIR + "/t47_r1.fq";
    std::string r2p = TMP_DIR + "/t47_r2.fq";
    {
        std::ofstream f1(r1p), f2(r2p);
        size_t id = 0;
        simulate_pe_reads(mol, false, 45.0, 150, 700.0, 40.0, 0.0, rng, f1, f2, "t47m", id);
        simulate_pe_reads(circ, true, 45.0, 150, 700.0, 40.0, 0.0, rng, f1, f2, "t47c", id);
    }
    ReadPairPool pool = ReadPairPool::try_load(r1p, r2p);
    InsertDist ins;
    ins.estimated = true;
    ins.mu = 700.0;
    ins.sigma = 40.0;
    ins.p01 = 590.0;
    ins.p99 = 810.0;

    std::vector<Unitig> contigs;
    contigs.push_back(Unitig{0, left, 45.0, false, true});
    contigs.push_back(Unitig{1, right, 45.0, false, true});
    contigs.push_back(Unitig{2, circ, 45.0, true, true});

    std::vector<Unitig> scaffolds;
    GapScaffoldReport srep = scaffold_contigs_with_pe_gaps(
        contigs, &pool, r1p, r2p, 0, 4, ins, "isolate", scaffolds
    );
    std::cout << "  joins=" << srep.joins
              << " total_n=" << srep.total_n_bases
              << " before=" << srep.contigs_before
              << " after=" << srep.scaffolds_after << "\n";
    assert(srep.joins == 1u);
    assert(srep.scaffolds_after == 2u);
    assert(srep.total_n_bases >= 50u && srep.total_n_bases <= 450u);
    bool circ_intact = false;
    bool joined_ok = false;
    for (const auto& s : scaffolds) {
        if (s.is_circular && s.seq.size() == circ.size()) circ_intact = true;
        if (!s.is_circular && s.seq.find('N') != std::string::npos && s.seq.size() > 8000u) joined_ok = true;
    }
    assert(circ_intact && joined_ok);
    std::cout << "  PASS (N-gap scaffold joined with estimated N; circular contig untouched)\n";
}

} // namespace ngcs_test
