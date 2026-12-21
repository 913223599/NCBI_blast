// -*- coding: utf-8 -*-
// NGCS v2 Unit & End-to-End Integration Test Suite
// Tests:
//   0. Compact k-mer codec (k<=32, k<=64, k<=128) & Spectral SNR Valley Estimator
//   1. Single-chain circular plasmid (10 kb, 0.2% errors) -> 1 circular contig, 0 mismatch, 0 indel
//   2. Two-copy 200 bp repeat (PE150, 400 bp insert) -> FR unrolled, 0 chimera
//   3. Two-copy 800 bp repeat (PE150, 400 bp insert) -> broken honestly, IDENTIFIABILITY_LIMIT, 0 chimera
//   4. 98.8% homologous dual substrains (metagenome, 15x vs 40x) -> both preserved
//   5. 65% homologous prophage + host coexistence -> prophage preserved
//   6. FASTQ with N bases and missing trailing newline -> correctly parsed & assembled
//   7. High-GC (72%) sequence lossless recovery

#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <random>
#include <sstream>
#include <string>
#include <vector>

#include "compact_dbg_v2.hpp"

using namespace ngcs_v2;
namespace fs = std::filesystem;

namespace {

#include <filesystem>

static std::string g_engine_bin;

static std::string resolve_engine_bin(const char* argv0) {
    if (const char* env_bin = std::getenv("NGCS_TEST_ENGINE_BIN")) {
        if (*env_bin) return std::string(env_bin);
    }
    std::filesystem::path self_dir = std::filesystem::path(argv0).parent_path();
    std::filesystem::path cand = self_dir / "ngcs_cxx_engine";
    if (std::filesystem::exists(cand)) return cand.string();
    std::filesystem::path cand_exe = self_dir / "ngcs_cxx_engine.exe";
    if (std::filesystem::exists(cand_exe)) return cand_exe.string();
    return "./ngcs_cxx_engine";
}

#define ENGINE_BIN g_engine_bin
const std::string TMP_DIR = "/tmp/ngcs_cxx_unit_tests";

struct FastaRec {
    std::string header;
    std::string seq;
    size_t length = 0;
    double cov = 0.0;
    bool circular = false;
};

char rand_base(std::mt19937_64& rng, double gc_prob = 0.50) {
    std::uniform_real_distribution<double> u(0.0, 1.0);
    double p = u(rng);
    double at_half = (1.0 - gc_prob) * 0.5;
    double gc_half = gc_prob * 0.5;
    if (p < at_half) return 'A';
    if (p < 2.0 * at_half) return 'T';
    if (p < 2.0 * at_half + gc_half) return 'C';
    return 'G';
}

std::string make_random_dna(size_t len, std::mt19937_64& rng, double gc_prob = 0.50) {
    std::string s;
    s.reserve(len);
    for (size_t i = 0; i < len; ++i) s.push_back(rand_base(rng, gc_prob));
    return s;
}

char mutate_base(char orig, std::mt19937_64& rng) {
    static const char BASES[4] = {'A', 'C', 'G', 'T'};
    std::uniform_int_distribution<int> d(0, 2);
    int idx = d(rng);
    int c = 0;
    for (int i = 0; i < 4; ++i) {
        if (BASES[i] == orig) continue;
        if (c == idx) return BASES[i];
        c++;
    }
    return 'A';
}

void simulate_pe_reads(
    const std::string& ref,
    bool circular,
    double coverage,
    int read_len,
    double insert_mean,
    double insert_std,
    double err_rate,
    std::mt19937_64& rng,
    std::ofstream& r1,
    std::ofstream& r2,
    const std::string& prefix,
    size_t& id_counter,
    bool inject_n = false
) {
    size_t L = ref.size();
    size_t n_pairs = static_cast<size_t>(std::round(coverage * static_cast<double>(L) / (2.0 * read_len)));
    std::normal_distribution<double> ins_dist(insert_mean, insert_std);
    std::uniform_real_distribution<double> u01(0.0, 1.0);
    std::uniform_int_distribution<size_t> pos_dist(0, L - 1);

    auto extract_sub = [&](size_t start, int len) -> std::string {
        std::string s;
        s.reserve(static_cast<size_t>(len));
        for (int i = 0; i < len; ++i) {
            size_t idx = circular ? ((start + static_cast<size_t>(i)) % L) : (start + static_cast<size_t>(i));
            s.push_back(ref[idx]);
        }
        return s;
    };

    auto apply_err = [&](std::string& s) {
        for (size_t i = 0; i < s.size(); ++i) {
            if (u01(rng) < err_rate) s[i] = mutate_base(s[i], rng);
        }
        if (inject_n && u01(rng) < 0.05 && s.size() > 80) {
            s[s.size() / 2] = 'N';
        }
    };

    std::string qual(static_cast<size_t>(read_len), 'I');
    for (size_t i = 0; i < n_pairs; ++i) {
        int ins = static_cast<int>(std::round(ins_dist(rng)));
        ins = std::clamp(ins, read_len + 10, static_cast<int>(circular ? std::min<size_t>(L - 10, 1500) : std::min<size_t>(L, 1500)));
        size_t start = 0;
        if (circular) {
            start = pos_dist(rng);
        } else {
            if (L <= static_cast<size_t>(ins)) continue;
            std::uniform_int_distribution<size_t> lin_pos(0, L - static_cast<size_t>(ins));
            start = lin_pos(rng);
        }
        std::string frag = extract_sub(start, ins);
        std::string s1 = frag.substr(0, static_cast<size_t>(read_len));
        std::string s2 = rev_comp_str(frag.substr(static_cast<size_t>(ins - read_len), static_cast<size_t>(read_len)));
        apply_err(s1);
        apply_err(s2);
        // Randomly swap strand (standard Illumina)
        if (u01(rng) < 0.5) std::swap(s1, s2);
        size_t rid = ++id_counter;
        r1 << "@" << prefix << "_" << rid << "/1\n" << s1 << "\n+\n" << qual << "\n";
        r2 << "@" << prefix << "_" << rid << "/2\n" << s2 << "\n+\n" << qual << "\n";
    }
}

std::vector<FastaRec> read_fasta(const std::string& path) {
    std::vector<FastaRec> recs;
    std::ifstream ifs(path);
    std::string line;
    FastaRec cur;
    bool has = false;
    while (std::getline(ifs, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        if (line[0] == '>') {
            if (has) recs.push_back(std::move(cur));
            cur = FastaRec{};
            cur.header = line.substr(1);
            cur.circular = (cur.header.find("circular=true") != std::string::npos);
            has = true;
        } else if (has) {
            cur.seq += line;
        }
    }
    if (has) recs.push_back(std::move(cur));
    for (auto& r : recs) r.length = r.seq.size();
    return recs;
}

std::string read_text_file(const std::string& path) {
    std::ifstream ifs(path);
    std::ostringstream oss;
    oss << ifs.rdbuf();
    return oss.str();
}

bool exact_circular_match(const std::string& ref, const std::string& q) {
    if (ref.size() != q.size()) return false;
    std::string dbl = ref + ref;
    if (dbl.find(q) != std::string::npos) return true;
    std::string rq = rev_comp_str(q);
    return (dbl.find(rq) != std::string::npos);
}

bool is_exact_subseq_of(const std::string& contig, const std::string& ref, bool circular) {
    std::string hay = circular ? (ref + ref) : ref;
    if (hay.find(contig) != std::string::npos) return true;
    return hay.find(rev_comp_str(contig)) != std::string::npos;
}

double best_kmer_containment(const std::string& ref, const std::vector<FastaRec>& contigs, int k = 25) {
    KmerCodec<uint64_t> codec(k);
    FlatRobinHoodMap<uint64_t, uint8_t> kmset(16384, 0.72f);
    for (const auto& c : contigs) {
        std::string s = c.circular ? (c.seq + c.seq.substr(0, std::min<size_t>(c.seq.size(), k - 1))) : c.seq;
        for (size_t i = 0; i + k <= s.size(); ++i) {
            uint64_t km = 0;
            if (codec.encode(s, i, km)) kmset.set(codec.canonical(km), 1u);
        }
    }
    size_t tot = 0, hit = 0;
    for (size_t i = 0; i + k <= ref.size(); ++i) {
        uint64_t km = 0;
        if (codec.encode(ref, i, km)) {
            tot++;
            if (kmset.find(codec.canonical(km)) != nullptr) hit++;
        }
    }
    return tot == 0 ? 0.0 : static_cast<double>(hit) / static_cast<double>(tot);
}

// Compute fraction of unique 25-mers in ref_a (absent from ref_b) recovered in contigs
double unique_kmer_recovery(const std::string& ref_a, const std::string& ref_b, const std::vector<FastaRec>& contigs, int k = 25) {
    KmerCodec<uint64_t> codec(k);
    FlatRobinHoodMap<uint64_t, uint8_t> b_set(16384, 0.72f);
    for (size_t i = 0; i + k <= ref_b.size(); ++i) {
        uint64_t km = 0;
        if (codec.encode(ref_b, i, km)) b_set.set(codec.canonical(km), 1u);
    }
    FlatRobinHoodMap<uint64_t, uint8_t> c_set(16384, 0.72f);
    for (const auto& c : contigs) {
        std::string s = c.circular ? (c.seq + c.seq.substr(0, std::min<size_t>(c.seq.size(), k - 1))) : c.seq;
        for (size_t i = 0; i + k <= s.size(); ++i) {
            uint64_t km = 0;
            if (codec.encode(s, i, km)) c_set.set(codec.canonical(km), 1u);
        }
    }
    size_t tot = 0, hit = 0;
    for (size_t i = 0; i + k <= ref_a.size(); ++i) {
        uint64_t km = 0;
        if (codec.encode(ref_a, i, km)) {
            uint64_t ck = codec.canonical(km);
            if (b_set.find(ck) == nullptr) {
                tot++;
                if (c_set.find(ck) != nullptr) hit++;
            }
        }
    }
    return tot == 0 ? 0.0 : static_cast<double>(hit) / static_cast<double>(tot);
}

int run_engine(
    const std::string& r1,
    const std::string& r2,
    const std::string& out_fa,
    const std::string& k_tiers,
    const std::string& mode,
    const std::string& out_manifest,
    const std::string& out_repeat
) {
    std::string cmd = "\"" + ENGINE_BIN + "\" \"" + r1 + "\" \"" + r2 + "\" \"" + out_fa + "\" 8 0 \"" +
                      k_tiers + "\" \"" + mode + "\" \"" + out_manifest + "\" \"" + out_repeat + "\"";
    return std::system(cmd.c_str());
}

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

} // namespace

int main(int argc, char* argv[]) {
    g_engine_bin = resolve_engine_bin(argc > 0 ? argv[0] : "./test_unitig_engine");
    fs::create_directories(TMP_DIR);
    test_0_codecs_and_snr();
    test_1_circular_plasmid();
    test_2_resolvable_repeat_200bp();
    test_3_unresolvable_repeat_800bp();
    test_4_dual_substrains_98_8();
    test_5_prophage_65_identity();
    test_6_fastq_n_and_no_trailing_nl();
    test_7_high_gc_72();
    std::cout << "\n[ALL 8 TEST SUITES PASSED]\n";
    return 0;
}
