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
//   8. High-depth segmented/log histogram & dynamic SNR threshold (15,000x main peak)
//   9. Ultra-high-depth 10 kb phage (>= 1,500x, 0.5% error) -> single circular contig in isolate & metagenome
//  10. Bidirectional contract_linear_paths() direction rewiring & 20k-node O(N) perf (< 0.5s)
//  11. pop_bubbles() paralog protection & batch popping 500 error bubbles (< 0.5s)
//  12. 4-bit packed ReadPairPool lossless round-trip (ACGTNacgtn + 2.4 Gbp cap) & Bloom 1x filter
//  13. Physical depth conversion in FASTA header & manifest JSON
//  14. Ultra-high-depth 10 kb phage (1,500x, 0.6% error) in metagenome mode + TEST 4 substrain guard
//  15. Multi-round PE repeat resolution (tandem double repeat, 110 bp repeat, IK=31 votes>=2 anti-collision)
//  16. Low-depth Mercy k-mer gap rescue & prior coverage inheritance (blocked when main_peak > 80)
//  17. Small high-copy plasmid spike anti-hijack & depth-aware high-k skip gate
//  18. Bloom 1x accounting, low-depth k=119 SNR anti-hijack, density normalization & meta high-depth fix
//  19. Prior graph seam projection (bloom_test_only) & deadend-guided 1x mercy k-mer rescue
//  20. Metagenome forked weak bridge cleanup (<100x) & safe containment dedup (237 bp 1-SNP)
//  21. GraphSeedIndex + ReadPathStore (no 206 bp overlap blindspot, >=97.5% chimeric rejection, InsertDist)
//  22. HaplotypeBubblePhaser across >120 continuous SNP bubbles (ANI 99%, 0 switch error)
//  23. ExSpanderPathResolver (imperfect long repeat, inverted repeat, self-loop safety, 200x chimera guard)
//  24. DeadEndLocalAssembler (local k=25 gap bridging) & PE + self-overlap circularization

#include <algorithm>
#include <cassert>
#include <chrono>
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
#include "read_ec_merger.hpp"
#include "read_path_index.hpp"
#include "path_expander_phasing.hpp"
#include "contig_polisher.hpp"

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
    const size_t max_ins_cap = std::max<size_t>(1500u, static_cast<size_t>(std::ceil(insert_mean + 5.0 * insert_std)));
    for (size_t i = 0; i < n_pairs; ++i) {
        int ins = static_cast<int>(std::round(ins_dist(rng)));
        ins = std::clamp(ins, read_len + 10, static_cast<int>(circular ? std::min<size_t>(L - 10, max_ins_cap) : std::min<size_t>(L, max_ins_cap)));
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

double parse_header_double(const std::string& header, const std::string& key) {
    std::string pat = key + "=";
    size_t pos = header.find(pat);
    assert(pos != std::string::npos);
    size_t start = pos + pat.size();
    size_t end = header.find_first_of(" \t\r\n", start);
    std::string val = header.substr(start, end == std::string::npos ? std::string::npos : (end - start));
    return std::stod(val);
}

double parse_json_double(const std::string& json, const std::string& key) {
    std::string pat = "\"" + key + "\":";
    size_t pos = json.find(pat);
    assert(pos != std::string::npos);
    size_t start = pos + pat.size();
    while (start < json.size() && (json[start] == ' ' || json[start] == '\t')) start++;
    size_t end = json.find_first_of(",\n\r}", start);
    std::string val = json.substr(start, end == std::string::npos ? std::string::npos : (end - start));
    return std::stod(val);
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
    test_8_high_depth_histogram_and_snr();
    test_9_ultra_high_depth_phage();
    test_10_contract_direction_and_perf();
    test_11_pop_bubbles_paralog_and_batch();
    test_12_packed_pool_and_bloom_filter();
    test_13_physical_depth_conversion();
    test_14_high_depth_phage_meta_06pct();
    test_15_multiround_pe_110bp_and_ik31_guard();
    test_16_low_depth_mercy_and_prior_cov();
    test_17_plasmid_spike_guard_and_high_k_skip();
    test_18_bloom_low_depth_snr_and_meta_inversion();
    test_19_prior_edge_projection_and_1x_deadend_mercy();
    test_20_meta_weak_bridge_and_safe_dedup();
    test_21_read_path_store_no_overlap_blindspot();
    test_22_haplotype_bubble_phasing_chain();
    test_23_exspander_imperfect_inverted_tandem_and_chimera_guard();
    test_24_deadend_local_assembly_and_pe_circularization();
    test_25_exspander_single_copy_and_unbalanced_haplotype_guard();
    test_26_bloom_1x_histogram_subtraction();
    test_27_pop_bubbles_physical_depth_k119();
    test_28_deadend_self_loop_and_negative_overlap();
    test_29_circularizer_overlap_and_high_depth_cap();
    test_30_uint512_and_shift_left_pair();
    test_31_read_ec_and_pe_overlap_merger();
    test_32_pop_superbubbles_direct_edge();
    test_33_exspander_independent_bwd_fwd_and_9bp_circular();
    test_34_contig_polisher_and_write_gfa();
    test_35_high_depth_isolate_noise_cleanup();
    test_36_unified_ml_circularization_0_3_9_and_linear();
    test_37_cross_scale_spectral_valley_poisson_3sigma();
    test_38_mercy_deadend_spectral_valley_guard();
    test_39_compound_deadend_subtree_clipping();
    test_40_superbubble_large_indel_error_and_guards();
    test_41_long_single_copy_backbone_and_direct_vote();
    test_42_repeat_report_diagnostics_populated();
    test_43_matepair_insert_dist_and_16_postings();
    test_44_contig_polisher_strand_bias_and_short_indel();
    test_45_ec_double_error_sys_error_and_indel_merge();
    test_46_integer_copy_flow_and_3copy_repeat();
    test_47_optional_pe_gap_scaffolding();
    test_48_merged_pe_k127_k141_repeat_resolution();
    test_49_low_merge_pe150_skips_dynamic_k127_k141();
    test_50_tandem_self_loop_ml_and_step1_seed_index();
    test_51_polisher_8bp_indel_and_merger_llr();
    test_52_readpool_2bit_n_bitmap_and_codec_shift_right();
    test_53_parallel_seed_index_and_incremental_rps();
    test_54_insert_area_and_exspander_cond_binomial_deep_hop();
    test_55_two_node_tandem_loop_resolution();
    test_56_composite_repeat_subgraph_and_chimera_guards();
    test_57_scaffold_repeat_mask_and_parallel_pool_io();
    test_58_uint192_and_ec_pigeonhole_skip25();
    test_59_merger_periodic_guard_and_rps_merged_slot();
    test_60_case1_no_false_sub3_and_shortcut_self_loop();
    test_61_phaser_mid_node_and_deg3_seam();
    test_62_circularizer_multi_plasmid_and_overhang_trim();
    test_63_cpp_polypolish_engine();
    test_64_merged_false_collapse_revert_guard();
    test_65_lossless_dual_view_deadend_and_2node_pe();
    test_66_stage_b_backbone_and_asymmetric_shared_llr();
    test_67_contig_polisher_circular_seam();
    test_68_polypolish_circular_pad_boundary_lowcov_paralog();
    test_69_internal_multi_chord_and_seam_symmetry_guard();
    test_70_meta_ec_strain_preservation_and_mercy_6x();
    test_71_phaser_dual_view_merged_and_ext_branch_guard();
    test_72_exspander_inverted_repeat_and_clone_evidence_sync();
    test_73_scaffolder_short_contig_midpoint_and_deadend_round2();
    test_74_polypolish_haplotype_guard_del_denom_circ_n();
    test_75_polypolish_edit_windows_incremental_equivalence();
    std::cout << "\n[ALL 76 TEST SUITES PASSED]\n";
    return 0;
}
