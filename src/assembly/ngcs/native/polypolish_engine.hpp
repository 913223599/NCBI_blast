// -*- coding: utf-8 -*-
// NGCS Wave 9 High-Throughput C++20 Polypolish-Style SAM Polisher
// Features:
//   - Streaming stdin minimap2 SAM parser (batched multi-threaded processing)
//   - Strict paired-end FR filtering (drops discordant pairs instead of passing multi-hits)
//   - Automatic max_insert estimation from first 10000 unique FR pairs when --max-insert 0
//   - Strict 1/n equal weight distribution across all valid hits for both SNPs and Indels
//   - Left-normalized Indel representation
//   - O(1) difference-array coverage accounting (skips D bases and 3 bp read-end flanks)
// Pure standard C++20 + OpenMP, zero external dependencies.
#ifndef NGCS_POLYPOLISH_ENGINE_HPP
#define NGCS_POLYPOLISH_ENGINE_HPP

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <limits>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#include <omp.h>

#include "compact_kmer_v2.hpp"
#include "compact_dbg_v2.hpp"

namespace ngcs_v2 {

namespace detail_polypolish {

struct CliOptions {
    std::string ref_fa;
    std::string out_fa;
    std::string stats_json;
    std::string circular_pad_file;
    std::string edits_out;
    std::string edit_windows_file;
    bool paired = false;
    int min_depth = 5;
    double min_alt_frac = 0.65;
    int max_insert = 0;
    int threads = 8;
};

struct RefContig {
    std::string name;
    std::string header;
    std::string seq;
    uint32_t orig_len = 0;
    bool is_circular_padded = false;
};

struct CigarOp {
    uint32_t len = 0;
    char op = 0;
};

struct SamHit {
    uint32_t cid = 0;
    uint32_t pos0 = 0;
    uint32_t ref_len = 0;
    uint16_t flag = 0;
    uint8_t mate_id = 0; // 0 = unpaired/unknown, 1 = R1, 2 = R2
    uint8_t is_rev = 0;
    uint8_t exact_no_mismatch = 0;
    int nm = -1;
    std::string cigar;
    std::string seq;
    std::string qual;
};

struct SamGroup {
    std::vector<SamHit> r1;
    std::vector<SamHit> r2;
    std::vector<SamHit> single;
};

struct CovSpan {
    uint32_t cid = 0;
    uint32_t s0 = 0;
    uint32_t e0 = 0; // exclusive
    double w = 0.0;
    uint8_t is_rev = 0;
};

struct SnpObs {
    uint32_t cid = 0;
    uint32_t pos = 0;
    double w = 0.0;
    uint8_t base = 0; // 0..3 (A,C,G,T)
    uint8_t is_rev = 0;
    uint8_t is_best = 1;
};

struct IndelObs {
    uint32_t cid = 0;
    uint32_t pos = 0;
    uint32_t del_len = 0;
    double w = 0.0;
    uint8_t is_rev = 0;
    uint8_t is_best = 1;
    std::string ins_seq;
};

struct BestRefSpan {
    uint32_t cid = 0;
    uint32_t s0 = 0;
    uint32_t e0 = 0; // exclusive
    int32_t delta = 1;
    uint8_t is_rev = 0;
};

struct DelCovSpan {
    uint32_t cid = 0;
    uint32_t s0 = 0;
    uint32_t e0 = 0; // exclusive
    double w = 0.0;
    uint8_t is_rev = 0;
};

struct IndelKey {
    uint32_t pos = 0;
    uint32_t del_len = 0;
    std::string ins_seq;

    bool operator==(const IndelKey& o) const noexcept {
        return pos == o.pos && del_len == o.del_len && ins_seq == o.ins_seq;
    }
};

struct IndelKeyHash {
    size_t operator()(const IndelKey& k) const noexcept {
        uint64_t h = splitmix64((static_cast<uint64_t>(k.pos) << 20) ^ static_cast<uint64_t>(k.del_len));
        for (char c : k.ins_seq) {
            h = splitmix64(h ^ static_cast<uint8_t>(c));
        }
        return static_cast<size_t>(h);
    }
};

struct WeightVote {
    double fwd_w = 0.0;
    double rev_w = 0.0;
    uint32_t fwd_cnt = 0;
    uint32_t rev_cnt = 0;
    uint32_t best_cnt = 0;

    inline void add(double w, uint8_t is_rev, bool is_best = true) noexcept {
        if (is_rev) {
            rev_w += w;
            rev_cnt++;
        } else {
            fwd_w += w;
            fwd_cnt++;
        }
        if (is_best) {
            best_cnt++;
        }
    }
};

struct SnpSiteVotes {
    std::array<WeightVote, 4> bases{};
};

struct ContigEdit {
    uint32_t pos = 0;
    uint32_t del_len = 0; // 1 for SNP, 0 for insertion, >=1 for deletion
    bool is_snp = false;
    std::string repl;
    double alt_w = 0.0;
    double cov_w = 0.0;
    double frac = 0.0;
};

inline bool parse_args(int argc, char** argv, CliOptions& opt, std::string& err) {
    for (int i = 1; i < argc; ++i) {
        std::string_view a(argv[i]);
        if (a == "--polypolish-sam") {
            continue;
        } else if (a == "--paired") {
            opt.paired = true;
        } else if (a == "--ref" && i + 1 < argc) {
            opt.ref_fa = argv[++i];
        } else if (a == "--out" && i + 1 < argc) {
            opt.out_fa = argv[++i];
        } else if (a == "--stats" && i + 1 < argc) {
            opt.stats_json = argv[++i];
        } else if (a == "--circular-pad-file" && i + 1 < argc) {
            opt.circular_pad_file = argv[++i];
        } else if (a == "--edits-out" && i + 1 < argc) {
            opt.edits_out = argv[++i];
        } else if (a == "--edit-windows" && i + 1 < argc) {
            opt.edit_windows_file = argv[++i];
        } else if (a == "--min-depth" && i + 1 < argc) {
            opt.min_depth = std::max(1, std::atoi(argv[++i]));
        } else if (a == "--min-alt-frac" && i + 1 < argc) {
            opt.min_alt_frac = std::clamp(std::atof(argv[++i]), 0.01, 1.0);
        } else if (a == "--max-insert" && i + 1 < argc) {
            opt.max_insert = std::max(0, std::atoi(argv[++i]));
        } else if (a == "--threads" && i + 1 < argc) {
            opt.threads = std::max(1, std::atoi(argv[++i]));
        } else {
            err = std::string("Unknown or incomplete option: ") + std::string(a);
            return false;
        }
    }
    if (opt.ref_fa.empty() || opt.out_fa.empty()) {
        err = "Missing required --ref or --out option";
        return false;
    }
    return true;
}

inline void uppercase_inplace(std::string& s) noexcept {
    for (char& c : s) {
        if (c >= 'a' && c <= 'z') {
            c = static_cast<char>(c - 'a' + 'A');
        }
    }
}

struct TransparentStringHash {
    using is_transparent = void;
    size_t operator()(std::string_view sv) const noexcept {
        return std::hash<std::string_view>{}(sv);
    }
    size_t operator()(const std::string& s) const noexcept {
        return std::hash<std::string_view>{}(s);
    }
};

struct TransparentStringEq {
    using is_transparent = void;
    bool operator()(std::string_view a, std::string_view b) const noexcept {
        return a == b;
    }
};

using ContigNameMap = std::unordered_map<std::string, uint32_t, TransparentStringHash, TransparentStringEq>;

inline bool load_fasta(
    const std::string& path,
    std::vector<RefContig>& contigs,
    ContigNameMap& name_to_cid
) {
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs.is_open()) return false;
    contigs.clear();
    name_to_cid.clear();

    std::string line;
    RefContig cur;
    bool in_rec = false;
    while (std::getline(ifs, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        if (line[0] == '>') {
            if (in_rec) {
                uppercase_inplace(cur.seq);
                cur.orig_len = static_cast<uint32_t>(cur.seq.size());
                uint32_t cid = static_cast<uint32_t>(contigs.size());
                name_to_cid[cur.name] = cid;
                contigs.push_back(std::move(cur));
                cur = RefContig{};
            }
            cur.header = line.substr(1);
            size_t sp = cur.header.find_first_of(" \t");
            cur.name = (sp == std::string::npos) ? cur.header : cur.header.substr(0, sp);
            in_rec = true;
        } else if (in_rec) {
            cur.seq.append(line);
        }
    }
    if (in_rec) {
        uppercase_inplace(cur.seq);
        cur.orig_len = static_cast<uint32_t>(cur.seq.size());
        uint32_t cid = static_cast<uint32_t>(contigs.size());
        name_to_cid[cur.name] = cid;
        contigs.push_back(std::move(cur));
    }
    return !contigs.empty();
}

inline void load_circular_pad_map(
    const std::string& path,
    std::vector<RefContig>& contigs,
    const ContigNameMap& name_to_cid
) {
    if (path.empty()) return;
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs.is_open()) return;
    std::string line;
    while (std::getline(ifs, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty() || line[0] == '#') continue;
        size_t sep = line.find_first_of("\t :");
        if (sep == std::string::npos) continue;
        std::string cname = line.substr(0, sep);
        size_t vpos = line.find_first_not_of("\t :", sep);
        if (vpos == std::string::npos) continue;
        uint64_t olen = std::strtoull(line.c_str() + vpos, nullptr, 10);
        auto it = name_to_cid.find(cname);
        if (it != name_to_cid.end()) {
            RefContig& rc = contigs[it->second];
            if (olen > 0u && olen < rc.seq.size()) {
                rc.orig_len = static_cast<uint32_t>(olen);
                rc.is_circular_padded = true;
            }
        }
    }
}

inline std::string_view strip_mate_suffix(std::string_view qname) noexcept {
    if (qname.size() >= 2u && qname[qname.size() - 2u] == '/' &&
        (qname.back() == '1' || qname.back() == '2')) {
        return qname.substr(0, qname.size() - 2u);
    }
    return qname;
}

inline bool parse_cigar_ops(std::string_view cigar, std::vector<CigarOp>& out_ops, uint32_t& out_ref_len) {
    out_ops.clear();
    out_ref_len = 0;
    if (cigar.empty() || cigar == "*") return false;
    uint32_t num = 0;
    bool has_num = false;
    for (char c : cigar) {
        if (c >= '0' && c <= '9') {
            num = num * 10u + static_cast<uint32_t>(c - '0');
            has_num = true;
        } else {
            if (!has_num || num == 0u) return false;
            out_ops.push_back(CigarOp{num, c});
            if (c == 'M' || c == '=' || c == 'X' || c == 'D' || c == 'N') {
                out_ref_len += num;
            }
            num = 0;
            has_num = false;
        }
    }
    return !out_ops.empty() && !has_num && out_ref_len > 0u;
}

inline uint32_t cigar_ref_len_fast(std::string_view cigar) noexcept {
    uint32_t num = 0;
    uint32_t ref_len = 0;
    for (char c : cigar) {
        if (c >= '0' && c <= '9') {
            num = num * 10u + static_cast<uint32_t>(c - '0');
        } else {
            if (c == 'M' || c == '=' || c == 'X' || c == 'D' || c == 'N') {
                ref_len += num;
            }
            num = 0;
        }
    }
    return ref_len;
}

inline bool split_sam_fields(std::string_view line, std::array<std::string_view, 11>& fixed_fields, size_t& opt_start) noexcept {
    size_t pos = 0;
    for (size_t fi = 0; fi < 11u; ++fi) {
        size_t tab = line.find('\t', pos);
        if (tab == std::string_view::npos) {
            if (fi == 10u) {
                fixed_fields[fi] = line.substr(pos);
                opt_start = line.size();
                return true;
            }
            return false;
        }
        fixed_fields[fi] = line.substr(pos, tab - pos);
        pos = tab + 1u;
    }
    opt_start = pos;
    return true;
}

inline uint32_t parse_u32_fast(std::string_view sv, bool& ok) noexcept {
    if (sv.empty()) {
        ok = false;
        return 0;
    }
    uint64_t v = 0;
    for (char c : sv) {
        if (c < '0' || c > '9') {
            ok = false;
            return 0;
        }
        v = v * 10ULL + static_cast<uint64_t>(c - '0');
        if (v > std::numeric_limits<uint32_t>::max()) {
            ok = false;
            return 0;
        }
    }
    ok = true;
    return static_cast<uint32_t>(v);
}

inline int parse_nm_tag(std::string_view opts) noexcept {
    size_t pos = 0;
    while (pos < opts.size()) {
        size_t tab = opts.find('\t', pos);
        std::string_view tok = (tab == std::string_view::npos) ? opts.substr(pos) : opts.substr(pos, tab - pos);
        if (tok.size() > 5u && tok.substr(0, 5) == "NM:i:") {
            bool neg = false;
            size_t k = 5u;
            if (tok[k] == '-') {
                neg = true;
                k++;
            }
            int val = 0;
            for (; k < tok.size(); ++k) {
                char c = tok[k];
                if (c < '0' || c > '9') break;
                val = val * 10 + static_cast<int>(c - '0');
            }
            return neg ? -val : val;
        }
        if (tab == std::string_view::npos) break;
        pos = tab + 1u;
    }
    return -1;
}

inline void left_normalize_indel(const std::string& ref_seq, uint32_t& pos, uint32_t del_len, std::string& ins_seq) {
    if (del_len == 0u && !ins_seq.empty()) {
        while (pos > 0u && ref_seq[pos - 1u] == ins_seq.back()) {
            char ch = ins_seq.back();
            ins_seq.pop_back();
            ins_seq.insert(ins_seq.begin(), ch);
            pos--;
        }
    } else if (del_len > 0u && ins_seq.empty()) {
        while (pos > 0u && static_cast<size_t>(pos + del_len - 1u) < ref_seq.size() &&
               ref_seq[pos - 1u] == ref_seq[pos + del_len - 1u]) {
            pos--;
        }
    }
}

inline void left_normalize_indel_circular(
    const std::string& ref_seq,
    uint32_t orig_L,
    bool is_circular_padded,
    uint32_t& pos,
    uint32_t del_len,
    std::string& ins_seq
) {
    if (!is_circular_padded || orig_L == 0u) {
        left_normalize_indel(ref_seq, pos, del_len, ins_seq);
        return;
    }
    if (pos >= orig_L) pos %= orig_L;
    if (del_len == 0u && !ins_seq.empty()) {
        uint32_t steps = 0;
        while (steps < orig_L) {
            const uint32_t prev = (pos == 0u) ? (orig_L - 1u) : (pos - 1u);
            if (ref_seq[prev] != ins_seq.back()) break;
            char ch = ins_seq.back();
            ins_seq.pop_back();
            ins_seq.insert(ins_seq.begin(), ch);
            pos = prev;
            steps++;
        }
    } else if (del_len > 0u && ins_seq.empty() && del_len < orig_L) {
        uint32_t steps = 0;
        while (steps < orig_L) {
            const uint32_t prev = (pos == 0u) ? (orig_L - 1u) : (pos - 1u);
            const uint32_t last = (pos + del_len - 1u) % orig_L;
            if (ref_seq[prev] != ref_seq[last]) break;
            pos = prev;
            steps++;
        }
    }
}

inline bool is_isolated_n(const std::string& seq, uint32_t orig_L, uint32_t pos) noexcept {
    if (pos >= orig_L || pos >= seq.size()) return false;
    if (seq[pos] != 'N') return false;
    uint32_t run = 1u;
    uint32_t l = pos;
    while (l > 0u && seq[l - 1u] == 'N' && run <= 2u) {
        l--;
        run++;
    }
    uint32_t r = pos + 1u;
    while (r < orig_L && r < seq.size() && seq[r] == 'N' && run <= 2u) {
        r++;
        run++;
    }
    return run <= 2u;
}

inline void push_folded_best_ref_span(
    const RefContig& ref,
    uint32_t cid,
    uint32_t s0,
    uint32_t e0,
    int32_t delta,
    uint8_t is_rev,
    std::vector<BestRefSpan>& out_best
) {
    if (s0 >= e0 || delta == 0) return;
    const uint32_t L = ref.orig_len;
    if (!ref.is_circular_padded || L == 0u) {
        if (s0 < L) out_best.push_back(BestRefSpan{cid, s0, std::min(e0, L), delta, is_rev});
        return;
    }
    if (e0 <= L) {
        out_best.push_back(BestRefSpan{cid, s0, e0, delta, is_rev});
    } else if (s0 >= L) {
        const uint32_t ws = s0 - L;
        const uint32_t we = std::min(L, e0 - L);
        if (we > ws) out_best.push_back(BestRefSpan{cid, ws, we, delta, is_rev});
    } else {
        out_best.push_back(BestRefSpan{cid, s0, L, delta, is_rev});
        const uint32_t we = std::min(L, e0 - L);
        if (we > 0u) out_best.push_back(BestRefSpan{cid, 0u, we, delta, is_rev});
    }
}

inline void push_folded_del_cov_span(
    const RefContig& ref,
    uint32_t cid,
    uint32_t s0,
    uint32_t e0,
    double w,
    uint8_t is_rev,
    std::vector<DelCovSpan>& out_del
) {
    if (s0 >= e0 || w <= 0.0) return;
    const uint32_t L = ref.orig_len;
    if (!ref.is_circular_padded || L == 0u) {
        if (s0 < L) out_del.push_back(DelCovSpan{cid, s0, std::min(e0, L), w, is_rev});
        return;
    }
    if (e0 <= L) {
        out_del.push_back(DelCovSpan{cid, s0, e0, w, is_rev});
    } else if (s0 >= L) {
        const uint32_t ws = s0 - L;
        const uint32_t we = std::min(L, e0 - L);
        if (we > ws) out_del.push_back(DelCovSpan{cid, ws, we, w, is_rev});
    } else {
        out_del.push_back(DelCovSpan{cid, s0, L, w, is_rev});
        const uint32_t we = std::min(L, e0 - L);
        if (we > 0u) out_del.push_back(DelCovSpan{cid, 0u, we, w, is_rev});
    }
}

inline bool is_single_ungapped_match_cigar(std::string_view cigar) noexcept {
    if (cigar.size() < 2u) return false;
    const char last = cigar.back();
    if (last != 'M' && last != '=') return false;
    for (size_t i = 0; i + 1u < cigar.size(); ++i) {
        if (cigar[i] < '0' || cigar[i] > '9') return false;
    }
    return true;
}

inline bool is_valid_fr_pair(const SamHit& h1, const SamHit& h2, int max_insert, int64_t& out_frag) noexcept {
    if (h1.cid != h2.cid) return false;
    if (h1.is_rev == h2.is_rev) return false;
    constexpr int64_t FR_OV_TOL = 10;
    const int64_t p1 = static_cast<int64_t>(h1.pos0);
    const int64_t p2 = static_cast<int64_t>(h2.pos0);
    const int64_t l1 = static_cast<int64_t>(h1.ref_len);
    const int64_t l2 = static_cast<int64_t>(h2.ref_len);
    const SamHit& fwd = (h1.is_rev == 0u) ? h1 : h2;
    const SamHit& rev = (h1.is_rev == 0u) ? h2 : h1;
    const int64_t pf = static_cast<int64_t>(fwd.pos0);
    const int64_t pr = static_cast<int64_t>(rev.pos0);
    const int64_t lf = static_cast<int64_t>(fwd.ref_len);
    const int64_t lr = static_cast<int64_t>(rev.ref_len);
    if (pf > pr + FR_OV_TOL) return false;
    if (pr + lr < pf) return false;
    const int64_t frag = std::max(pf + lf, pr + lr) - std::min(pf, pr);
    const int64_t min_ins = std::max<int64_t>(1, std::min(l1, l2) - FR_OV_TOL);
    if (frag < min_ins || frag > static_cast<int64_t>(max_insert)) return false;
    (void)p1;
    (void)p2;
    out_frag = frag;
    return true;
}

inline bool is_valid_cross_contig_boundary_pair(
    const SamHit& h1,
    const SamHit& h2,
    const std::vector<RefContig>& contigs,
    int max_insert
) noexcept {
    if (h1.cid == h2.cid) return false;
    auto near_outward_end = [&](const SamHit& h) noexcept -> int64_t {
        const int64_t L = static_cast<int64_t>(contigs[h.cid].orig_len);
        const int64_t p = static_cast<int64_t>(h.pos0);
        const int64_t rl = static_cast<int64_t>(h.ref_len);
        if (h.is_rev == 0u) {
            return std::max<int64_t>(0, L - p);
        }
        return std::min<int64_t>(L, p + rl);
    };
    const int64_t d1 = near_outward_end(h1);
    const int64_t d2 = near_outward_end(h2);
    const int64_t lim = static_cast<int64_t>(std::max(max_insert, 500));
    return (d1 <= lim && d2 <= lim && (d1 + d2) <= lim + 150);
}

inline void push_folded_cov_span(
    const RefContig& ref,
    uint32_t cid,
    uint32_t s0,
    uint32_t e0,
    double w,
    uint8_t is_rev,
    std::vector<CovSpan>& out_cov
) {
    if (s0 >= e0 || w <= 0.0) return;
    const uint32_t L = ref.orig_len;
    if (!ref.is_circular_padded || L == 0u) {
        if (s0 < L) {
            out_cov.push_back(CovSpan{cid, s0, std::min(e0, L), w, is_rev});
        }
        return;
    }
    if (e0 <= L) {
        out_cov.push_back(CovSpan{cid, s0, e0, w, is_rev});
    } else if (s0 >= L) {
        const uint32_t ws = s0 - L;
        const uint32_t we = std::min(L, e0 - L);
        if (we > ws) out_cov.push_back(CovSpan{cid, ws, we, w, is_rev});
    } else {
        out_cov.push_back(CovSpan{cid, s0, L, w, is_rev});
        const uint32_t we = std::min(L, e0 - L);
        if (we > 0u) out_cov.push_back(CovSpan{cid, 0u, we, w, is_rev});
    }
}

inline void emit_hit_observations(
    const RefContig& ref,
    const SamHit& hit,
    double w,
    bool is_best,
    std::vector<CigarOp>& ops_buf,
    std::vector<CovSpan>& out_cov,
    std::vector<BestRefSpan>& out_best_ref,
    std::vector<DelCovSpan>& out_del_cov,
    std::vector<SnpObs>& out_snp,
    std::vector<IndelObs>& out_indel
) {
    if (w <= 0.0 || hit.ref_len == 0u) return;
    const size_t ref_size = ref.seq.size();
    const uint32_t orig_L = ref.orig_len;
    if (orig_L == 0u) return;
    constexpr uint32_t FLANK = 3u;
    constexpr char MIN_QUAL_CHR = static_cast<char>(15 + 33); // Phred Q15 ('0')
    const uint8_t best_flag = is_best ? 1u : 0u;

    // Fast O(1) bit-exact path for error-free ungapped hits (NM==0 & single M/= op)
    if (hit.exact_no_mismatch != 0u) {
        const uint32_t aln_start = hit.pos0;
        const uint32_t aln_end = aln_start + hit.ref_len;
        if (aln_start >= ref_size || hit.ref_len <= FLANK * 2u) return;
        const uint32_t inner_lo = aln_start + FLANK;
        const uint32_t inner_hi = std::min<uint32_t>(aln_end - FLANK, static_cast<uint32_t>(ref_size));
        if (inner_hi > inner_lo) {
            push_folded_cov_span(ref, hit.cid, inner_lo, inner_hi, w, hit.is_rev, out_cov);
            if (is_best) {
                push_folded_best_ref_span(ref, hit.cid, inner_lo, inner_hi, 1, hit.is_rev, out_best_ref);
            }
        }
        return;
    }

    uint32_t rlen_check = 0;
    if (!parse_cigar_ops(hit.cigar, ops_buf, rlen_check)) return;
    const uint32_t aln_start = hit.pos0;
    const uint32_t aln_end = aln_start + rlen_check;
    if (aln_start >= ref_size || rlen_check <= FLANK * 2u) return;

    const uint32_t inner_lo = aln_start + FLANK;
    const uint32_t inner_hi = (aln_end > FLANK) ? std::min<uint32_t>(aln_end - FLANK, static_cast<uint32_t>(ref_size)) : 0u;
    if (inner_hi <= inner_lo) return;

    const bool has_seq = (!hit.seq.empty() && hit.seq != "*");
    const uint32_t qlen = has_seq ? static_cast<uint32_t>(hit.seq.size()) : 0u;
    const bool has_qual = (has_seq && hit.qual.size() == hit.seq.size());
    uint32_t rpos = aln_start;
    uint32_t qpos = 0;

    for (const auto& cop : ops_buf) {
        const uint32_t len = cop.len;
        const char op = cop.op;
        if (op == '=' || op == 'X' || op == 'M') {
            const uint32_t seg_s = std::max(rpos, inner_lo);
            const uint32_t seg_e = std::min(rpos + len, inner_hi);
            if (seg_e > seg_s) {
                push_folded_cov_span(ref, hit.cid, seg_s, seg_e, w, hit.is_rev, out_cov);
                if (is_best) {
                    push_folded_best_ref_span(ref, hit.cid, seg_s, seg_e, 1, hit.is_rev, out_best_ref);
                }
            }
            if (has_seq && qpos + len <= qlen && rpos + len <= ref_size) {
                if (op == 'X' || op == 'M') {
                    for (uint32_t j = 0; j < len; ++j) {
                        const uint32_t rp = rpos + j;
                        if (rp < inner_lo || rp >= inner_hi) continue;
                        const char rc = ref.seq[rp];
                        char qc = hit.seq[qpos + j];
                        if (qc >= 'a' && qc <= 'z') qc = static_cast<char>(qc - 'a' + 'A');
                        const uint32_t fold_rp = (ref.is_circular_padded && rp >= orig_L) ? (rp % orig_L) : rp;
                        if (qc == rc) continue;
                        if (is_best && fold_rp < orig_L) {
                            // Remove mismatching/non-ref positions from best_ref count
                            out_best_ref.push_back(BestRefSpan{hit.cid, fold_rp, fold_rp + 1u, -1, hit.is_rev});
                        }
                        if (has_qual && hit.qual[qpos + j] < MIN_QUAL_CHR) continue;
                        const uint8_t qb = char_to_2bit(qc);
                        const uint8_t rb = char_to_2bit(rc);
                        if (qb > 3u) continue;
                        if (rb > 3u && !is_isolated_n(ref.seq, orig_L, fold_rp)) continue;
                        if (fold_rp < orig_L) {
                            out_snp.push_back(SnpObs{hit.cid, fold_rp, w, qb, hit.is_rev, best_flag});
                        }
                    }
                }
            }
            rpos += len;
            qpos += len;
        } else if (op == 'I') {
            if (has_seq && qpos + len <= qlen && len <= 50u && rpos >= inner_lo && rpos <= inner_hi) {
                bool qual_ok = true;
                if (has_qual) {
                    for (uint32_t k_q = 0; k_q < len; ++k_q) {
                        if (hit.qual[qpos + k_q] < MIN_QUAL_CHR) { qual_ok = false; break; }
                    }
                }
                if (qual_ok) {
                    std::string ins_seq = hit.seq.substr(qpos, len);
                    uppercase_inplace(ins_seq);
                    bool valid_dna = true;
                    for (char c : ins_seq) {
                        if (char_to_2bit(c) > 3u) {
                            valid_dna = false;
                            break;
                        }
                    }
                    if (valid_dna) {
                        uint32_t npos = rpos;
                        left_normalize_indel_circular(ref.seq, orig_L, ref.is_circular_padded, npos, 0u, ins_seq);
                        if (ref.is_circular_padded && npos >= orig_L) npos %= orig_L;
                        if (npos <= orig_L) {
                            out_indel.push_back(IndelObs{hit.cid, npos, 0u, w, hit.is_rev, best_flag, std::move(ins_seq)});
                        }
                    }
                }
            }
            qpos += len;
        } else if (op == 'D') {
            // Skip D from regular cov_diff to avoid double-counting against indel denom;
            // track deleted coverage separately so SNP denominators include spanning deletions.
            const uint32_t d_s = std::max(rpos, inner_lo);
            const uint32_t d_e = std::min(rpos + len, inner_hi);
            if (d_e > d_s) {
                push_folded_del_cov_span(ref, hit.cid, d_s, d_e, w, hit.is_rev, out_del_cov);
            }
            if (len <= 50u && rpos >= inner_lo && rpos + len <= inner_hi) {
                uint32_t npos = rpos;
                std::string empty_ins;
                left_normalize_indel_circular(ref.seq, orig_L, ref.is_circular_padded, npos, len, empty_ins);
                if (ref.is_circular_padded) {
                    if (npos >= orig_L) npos %= orig_L;
                    if (len < orig_L) {
                        out_indel.push_back(IndelObs{hit.cid, npos, len, w, hit.is_rev, best_flag, {}});
                    }
                } else if (static_cast<size_t>(npos) + static_cast<size_t>(len) <= static_cast<size_t>(orig_L)) {
                    out_indel.push_back(IndelObs{hit.cid, npos, len, w, hit.is_rev, best_flag, {}});
                }
            }
            rpos += len;
        } else if (op == 'N') {
            rpos += len;
        } else if (op == 'S') {
            qpos += len;
        } else if (op == 'H' || op == 'P') {
            // consumes neither query nor reference
        }
    }
}

inline int resolve_max_insert_from_samples(std::vector<int64_t>& samples) {
    if (samples.size() < 20u) return 1500;
    std::sort(samples.begin(), samples.end());
    const size_t n = samples.size();
    const double med = static_cast<double>(samples[n / 2u]);
    std::vector<double> devs;
    devs.reserve(n);
    for (int64_t v : samples) {
        devs.push_back(std::fabs(static_cast<double>(v) - med));
    }
    std::sort(devs.begin(), devs.end());
    const double mad = devs[n / 2u];
    const double sigma = std::max(25.0, 1.4826 * mad);
    const double p99 = static_cast<double>(samples[static_cast<size_t>(0.99 * static_cast<double>(n - 1u))]);
    const double est = std::round(p99 + 4.0 * sigma);
    return std::clamp(static_cast<int>(est), 800, 25000);
}

inline std::string json_escape_pp(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (char c : s) {
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '"': out += "\\\""; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default: out.push_back(c); break;
        }
    }
    return out;
}

inline void write_fasta_wrapped80(std::ofstream& ofs, const std::string& header, const std::string& seq) {
    ofs << '>' << header << '\n';
    const size_t n = seq.size();
    for (size_t i = 0; i < n; i += 80u) {
        const size_t chunk = std::min<size_t>(80u, n - i);
        ofs.write(seq.data() + i, static_cast<std::streamsize>(chunk));
        ofs.put('\n');
    }
}

struct ThreadObsBuf {
    std::vector<CovSpan> covs;
    std::vector<BestRefSpan> best_refs;
    std::vector<DelCovSpan> del_covs;
    std::vector<SnpObs> snps;
    std::vector<IndelObs> indels;

    void clear() {
        covs.clear();
        best_refs.clear();
        del_covs.clear();
        snps.clear();
        indels.clear();
    }
};

struct ContigAccum {
    std::vector<double> diff_fwd;
    std::vector<double> diff_rev;
    std::vector<int32_t> best_ref_fwd_diff;
    std::vector<int32_t> best_ref_rev_diff;
    std::vector<double> del_cov_fwd_diff;
    std::vector<double> del_cov_rev_diff;
    std::unordered_map<uint32_t, SnpSiteVotes> snp_votes;
    std::unordered_map<IndelKey, WeightVote, IndelKeyHash> indel_votes;
};

inline void process_group_batch(
    const std::vector<SamGroup>& batch,
    const std::vector<RefContig>& contigs,
    const CliOptions& opt,
    int resolved_max_ins,
    int n_threads,
    std::vector<ContigAccum>& accums
) {
    const size_t nb = batch.size();
    if (nb == 0u) return;

    std::vector<ThreadObsBuf> tbufs(static_cast<size_t>(n_threads));

    #pragma omp parallel num_threads(n_threads)
    {
        const int tid = omp_get_thread_num();
        auto& tb = tbufs[static_cast<size_t>(tid)];
        tb.clear();
        std::vector<CigarOp> ops_buf;
        ops_buf.reserve(16);
        std::vector<std::pair<uint32_t, uint32_t>> valid_pairs;
        valid_pairs.reserve(16);
        std::vector<double> weights;
        weights.reserve(16);
        std::vector<uint8_t> is_best_flags;
        is_best_flags.reserve(16);
        std::vector<uint32_t> dedup_idx;
        dedup_idx.reserve(16);

        auto pair_paralog_weights = [&](const auto& plist, const auto& r1v, const auto& r2v, int grace_nm) {
            weights.assign(plist.size(), 1.0);
            is_best_flags.assign(plist.size(), 1u);
            if (plist.size() <= 1u) return;
            int min_nm = std::numeric_limits<int>::max();
            bool all_have_nm = true;
            for (const auto& pr : plist) {
                const int nm1 = r1v[pr.first].nm;
                const int nm2 = r2v[pr.second].nm;
                if (nm1 < 0 || nm2 < 0) { all_have_nm = false; break; }
                min_nm = std::min(min_nm, nm1 + nm2);
            }
            double wsum = 0.0;
            for (size_t k = 0; k < plist.size(); ++k) {
                double wk = 1.0;
                uint8_t bf = 1u;
                if (all_have_nm) {
                    const int pnm = r1v[plist[k].first].nm + r2v[plist[k].second].nm;
                    const int delta = pnm - min_nm;
                    bf = (delta == 0) ? 1u : 0u;
                    // Strictly 1/n equal weight within grace_nm (<=2 for pairs) to protect identical repeats with 1-2 draft errors;
                    // smoothly decay diverged paralogs (delta >= 3) so 99% prophage/paralog shadows cannot lock polishing.
                    if (delta > grace_nm) {
                        wk = std::pow(0.15, static_cast<double>(std::min(12, delta - grace_nm)));
                    }
                }
                weights[k] = wk;
                is_best_flags[k] = bf;
                wsum += wk;
            }
            if (wsum > 0.0) {
                for (double& wk : weights) wk /= wsum;
            }
        };

        auto emit_dedup_single_list = [&](const std::vector<SamHit>& hits) {
            if (hits.empty()) return;
            dedup_idx.clear();
            for (uint32_t idx = 0; idx < static_cast<uint32_t>(hits.size()); ++idx) {
                const auto& h = hits[idx];
                const uint32_t L = std::max(1u, contigs[h.cid].orig_len);
                const uint32_t p_mod = contigs[h.cid].is_circular_padded ? (h.pos0 % L) : h.pos0;
                bool dup = false;
                for (uint32_t prev : dedup_idx) {
                    const auto& hp = hits[prev];
                    const uint32_t Lp = std::max(1u, contigs[hp.cid].orig_len);
                    const uint32_t pp_mod = contigs[hp.cid].is_circular_padded ? (hp.pos0 % Lp) : hp.pos0;
                    if (hp.cid == h.cid && pp_mod == p_mod && hp.is_rev == h.is_rev && hp.ref_len == h.ref_len) {
                        dup = true;
                        break;
                    }
                }
                if (!dup) dedup_idx.push_back(idx);
            }
            if (dedup_idx.empty()) return;
            weights.assign(dedup_idx.size(), 1.0);
            is_best_flags.assign(dedup_idx.size(), 1u);
            if (dedup_idx.size() > 1u) {
                int min_nm = std::numeric_limits<int>::max();
                bool all_nm = true;
                for (uint32_t idx : dedup_idx) {
                    if (hits[idx].nm < 0) { all_nm = false; break; }
                    min_nm = std::min(min_nm, hits[idx].nm);
                }
                double wsum = 0.0;
                for (size_t k = 0; k < dedup_idx.size(); ++k) {
                    double wk = 1.0;
                    uint8_t bf = 1u;
                    if (all_nm) {
                        const int delta = hits[dedup_idx[k]].nm - min_nm;
                        bf = (delta == 0) ? 1u : 0u;
                        if (delta > 1) {
                            wk = std::pow(0.15, static_cast<double>(std::min(12, delta - 1)));
                        }
                    }
                    weights[k] = wk;
                    is_best_flags[k] = bf;
                    wsum += wk;
                }
                if (wsum > 0.0) {
                    for (double& wk : weights) wk /= wsum;
                }
            }
            for (size_t k = 0; k < dedup_idx.size(); ++k) {
                const auto& h = hits[dedup_idx[k]];
                emit_hit_observations(
                    contigs[h.cid], h, weights[k], is_best_flags[k] != 0u,
                    ops_buf, tb.covs, tb.best_refs, tb.del_covs, tb.snps, tb.indels
                );
            }
        };

        #pragma omp for schedule(static, 256)
        for (size_t gi = 0; gi < nb; ++gi) {
            const auto& grp = batch[gi];
            if (opt.paired) {
                if (!grp.r1.empty() && !grp.r2.empty()) {
                    valid_pairs.clear();
                    for (uint32_t i1 = 0; i1 < static_cast<uint32_t>(grp.r1.size()); ++i1) {
                        for (uint32_t i2 = 0; i2 < static_cast<uint32_t>(grp.r2.size()); ++i2) {
                            int64_t frag = 0;
                            if (is_valid_fr_pair(grp.r1[i1], grp.r2[i2], resolved_max_ins, frag)) {
                                // Deduplicate circular-pad mirror pairs with identical modulo coordinates
                                const auto& h1 = grp.r1[i1];
                                const auto& h2 = grp.r2[i2];
                                const uint32_t L1 = std::max(1u, contigs[h1.cid].orig_len);
                                const uint32_t L2 = std::max(1u, contigs[h2.cid].orig_len);
                                const uint32_t m1 = contigs[h1.cid].is_circular_padded ? (h1.pos0 % L1) : h1.pos0;
                                const uint32_t m2 = contigs[h2.cid].is_circular_padded ? (h2.pos0 % L2) : h2.pos0;
                                bool dup = false;
                                for (const auto& vp : valid_pairs) {
                                    const auto& p1 = grp.r1[vp.first];
                                    const auto& p2 = grp.r2[vp.second];
                                    const uint32_t pm1 = contigs[p1.cid].is_circular_padded ? (p1.pos0 % L1) : p1.pos0;
                                    const uint32_t pm2 = contigs[p2.cid].is_circular_padded ? (p2.pos0 % L2) : p2.pos0;
                                    if (p1.cid == h1.cid && p2.cid == h2.cid &&
                                        pm1 == m1 && pm2 == m2 &&
                                        p1.is_rev == h1.is_rev && p2.is_rev == h2.is_rev) {
                                        dup = true;
                                        break;
                                    }
                                }
                                if (!dup) valid_pairs.emplace_back(i1, i2);
                            }
                        }
                    }
                    // When no same-contig FR pair exists, rescue legitimate cross-contig boundary pairs near contig ends
                    if (valid_pairs.empty()) {
                        for (uint32_t i1 = 0; i1 < static_cast<uint32_t>(grp.r1.size()); ++i1) {
                            for (uint32_t i2 = 0; i2 < static_cast<uint32_t>(grp.r2.size()); ++i2) {
                                if (is_valid_cross_contig_boundary_pair(grp.r1[i1], grp.r2[i2], contigs, resolved_max_ins)) {
                                    valid_pairs.emplace_back(i1, i2);
                                }
                            }
                        }
                    }
                    if (valid_pairs.empty()) continue;
                    pair_paralog_weights(valid_pairs, grp.r1, grp.r2, /*grace_nm=*/2);
                    for (size_t k = 0; k < valid_pairs.size(); ++k) {
                        const auto& pr = valid_pairs[k];
                        const double wk = weights[k];
                        const bool bf = (is_best_flags[k] != 0u);
                        const auto& h1 = grp.r1[pr.first];
                        const auto& h2 = grp.r2[pr.second];
                        emit_hit_observations(contigs[h1.cid], h1, wk, bf, ops_buf, tb.covs, tb.best_refs, tb.del_covs, tb.snps, tb.indels);
                        emit_hit_observations(contigs[h2.cid], h2, wk, bf, ops_buf, tb.covs, tb.best_refs, tb.del_covs, tb.snps, tb.indels);
                    }
                    continue;
                }
                const std::vector<SamHit>* side = nullptr;
                if (!grp.r1.empty()) side = &grp.r1;
                else if (!grp.r2.empty()) side = &grp.r2;
                else if (!grp.single.empty()) side = &grp.single;
                if (side && !side->empty()) {
                    emit_dedup_single_list(*side);
                }
            } else {
                if (!grp.r1.empty() || !grp.r2.empty()) {
                    emit_dedup_single_list(grp.r1);
                    emit_dedup_single_list(grp.r2);
                }
                if (!grp.single.empty()) {
                    emit_dedup_single_list(grp.single);
                }
            }
        }
    }

    // Merge thread observations deterministically into per-contig accumulators
    for (int tid = 0; tid < n_threads; ++tid) {
        auto& tb = tbufs[static_cast<size_t>(tid)];
        for (const auto& cs : tb.covs) {
            auto& ac = accums[cs.cid];
            if (cs.is_rev) {
                ac.diff_rev[cs.s0] += cs.w;
                ac.diff_rev[cs.e0] -= cs.w;
            } else {
                ac.diff_fwd[cs.s0] += cs.w;
                ac.diff_fwd[cs.e0] -= cs.w;
            }
        }
        for (const auto& bs : tb.best_refs) {
            auto& ac = accums[bs.cid];
            if (bs.is_rev) {
                ac.best_ref_rev_diff[bs.s0] += bs.delta;
                ac.best_ref_rev_diff[bs.e0] -= bs.delta;
            } else {
                ac.best_ref_fwd_diff[bs.s0] += bs.delta;
                ac.best_ref_fwd_diff[bs.e0] -= bs.delta;
            }
        }
        for (const auto& ds : tb.del_covs) {
            auto& ac = accums[ds.cid];
            if (ds.is_rev) {
                ac.del_cov_rev_diff[ds.s0] += ds.w;
                ac.del_cov_rev_diff[ds.e0] -= ds.w;
            } else {
                ac.del_cov_fwd_diff[ds.s0] += ds.w;
                ac.del_cov_fwd_diff[ds.e0] -= ds.w;
            }
        }
        for (const auto& so : tb.snps) {
            accums[so.cid].snp_votes[so.pos].bases[so.base].add(so.w, so.is_rev, so.is_best != 0u);
        }
        for (auto& io : tb.indels) {
            IndelKey key{io.pos, io.del_len, std::move(io.ins_seq)};
            accums[io.cid].indel_votes[std::move(key)].add(io.w, io.is_rev, io.is_best != 0u);
        }
        tb.clear();
    }
}

} // namespace detail_polypolish

inline std::vector<std::vector<std::pair<uint32_t, uint32_t>>> load_edit_windows(
    const std::string& path,
    size_t n_contigs,
    const detail_polypolish::ContigNameMap& name_to_cid,
    bool& out_active
) {
    std::vector<std::vector<std::pair<uint32_t, uint32_t>>> wins(n_contigs);
    out_active = false;
    if (path.empty()) return wins;
    out_active = true;
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs.is_open()) return wins;
    std::string line;
    while (std::getline(ifs, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty() || line[0] == '#') continue;
        size_t t1 = line.find('\t');
        if (t1 == std::string::npos) continue;
        size_t t2 = line.find('\t', t1 + 1u);
        if (t2 == std::string::npos) continue;
        std::string cname = line.substr(0, t1);
        auto it = name_to_cid.find(cname);
        if (it == name_to_cid.end()) continue;
        uint32_t s = static_cast<uint32_t>(std::strtoul(line.c_str() + t1 + 1u, nullptr, 10));
        uint32_t e = static_cast<uint32_t>(std::strtoul(line.c_str() + t2 + 1u, nullptr, 10));
        if (e > s) wins[it->second].emplace_back(s, e);
    }
    for (auto& wv : wins) {
        if (wv.size() <= 1u) continue;
        std::sort(wv.begin(), wv.end());
        std::vector<std::pair<uint32_t, uint32_t>> merged;
        merged.push_back(wv[0]);
        for (size_t i = 1; i < wv.size(); ++i) {
            if (wv[i].first <= merged.back().second) {
                merged.back().second = std::max(merged.back().second, wv[i].second);
            } else {
                merged.push_back(wv[i]);
            }
        }
        wv.swap(merged);
    }
    return wins;
}

inline bool pos_in_edit_windows(
    const std::vector<std::pair<uint32_t, uint32_t>>& wins,
    uint32_t pos,
    uint32_t del_len
) noexcept {
    if (wins.empty()) return false;
    const uint32_t end_p = pos + std::max<uint32_t>(1u, del_len);
    for (const auto& iv : wins) {
        if (iv.second <= pos) continue;
        if (iv.first >= end_p) return false;
        return true;
    }
    return false;
}

inline int run_polypolish_sam_cli(int argc, char** argv) {
    using namespace detail_polypolish;
    CliOptions opt;
    std::string err;
    if (!parse_args(argc, argv, opt, err)) {
        std::cerr << "[ERROR] polypolish-sam: " << err << "\n"
                  << "Usage: --polypolish-sam --ref <ref.fa> --out <out.fa> --stats <stats.json>"
                  << " [--paired] [--min-depth 5] [--min-alt-frac 0.65] [--max-insert 0] [--threads 8]"
                  << " [--edits-out <edits.tsv>] [--edit-windows <win.tsv>]\n";
        return 1;
    }

    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);

    std::vector<RefContig> contigs;
    ContigNameMap name_to_cid;
    if (!load_fasta(opt.ref_fa, contigs, name_to_cid)) {
        std::cerr << "[ERROR] polypolish-sam: failed to load reference FASTA: " << opt.ref_fa << "\n";
        return 2;
    }
    load_circular_pad_map(opt.circular_pad_file, contigs, name_to_cid);

    const size_t n_contigs = contigs.size();
    bool windows_active = false;
    auto edit_windows = load_edit_windows(opt.edit_windows_file, n_contigs, name_to_cid, windows_active);

    std::vector<ContigAccum> accums(n_contigs);
    for (size_t ci = 0; ci < n_contigs; ++ci) {
        const size_t L = contigs[ci].orig_len;
        accums[ci].diff_fwd.assign(L + 1u, 0.0);
        accums[ci].diff_rev.assign(L + 1u, 0.0);
        accums[ci].best_ref_fwd_diff.assign(L + 1u, 0);
        accums[ci].best_ref_rev_diff.assign(L + 1u, 0);
        accums[ci].del_cov_fwd_diff.assign(L + 1u, 0.0);
        accums[ci].del_cov_rev_diff.assign(L + 1u, 0.0);
    }

    const int n_threads = std::max(1, opt.threads);
    int resolved_max_ins = (opt.max_insert > 0) ? opt.max_insert : 0;
    bool need_auto_ins = (opt.paired && resolved_max_ins == 0);
    constexpr size_t MAX_INS_GROUPS = 10000u;
    std::vector<int64_t> ins_samples;
    std::vector<SamGroup> pending_init;
    if (need_auto_ins) {
        ins_samples.reserve(MAX_INS_GROUPS);
        pending_init.reserve(MAX_INS_GROUPS);
    }

    constexpr size_t BATCH_GROUPS = 16384u;
    std::vector<SamGroup> batch;
    batch.reserve(BATCH_GROUPS);

    std::string line;
    std::string cur_qname;
    SamGroup cur_grp;
    bool has_cur_grp = false;
    uint64_t reads_processed = 0;

    auto finalize_auto_ins_and_flush = [&]() {
        if (!need_auto_ins) return;
        resolved_max_ins = resolve_max_insert_from_samples(ins_samples);
        need_auto_ins = false;
        ins_samples.clear();
        ins_samples.shrink_to_fit();
        if (!pending_init.empty()) {
            process_group_batch(pending_init, contigs, opt, resolved_max_ins, n_threads, accums);
            pending_init.clear();
            pending_init.shrink_to_fit();
        }
    };

    auto flush_cur_group = [&]() {
        if (!has_cur_grp) return;
        has_cur_grp = false;
        if (need_auto_ins) {
            if (cur_grp.r1.size() == 1u && cur_grp.r2.size() == 1u) {
                int64_t frag = 0;
                if (is_valid_fr_pair(cur_grp.r1[0], cur_grp.r2[0], 25000, frag)) {
                    ins_samples.push_back(frag);
                }
            }
            pending_init.push_back(std::move(cur_grp));
            cur_grp = SamGroup{};
            if (pending_init.size() >= MAX_INS_GROUPS || ins_samples.size() >= MAX_INS_GROUPS) {
                finalize_auto_ins_and_flush();
            }
            return;
        }
        batch.push_back(std::move(cur_grp));
        cur_grp = SamGroup{};
        if (batch.size() >= BATCH_GROUPS) {
            process_group_batch(batch, contigs, opt, resolved_max_ins > 0 ? resolved_max_ins : 1200, n_threads, accums);
            batch.clear();
        }
    };

    std::array<std::string_view, 11> f{};
    auto ingest_sam_line = [&](std::string_view sv) {
        if (!sv.empty() && sv.back() == '\r') sv.remove_suffix(1u);
        if (sv.empty() || sv[0] == '@') return;

        size_t opt_start = 0;
        if (!split_sam_fields(sv, f, opt_start)) return;

        bool ok_flag = false;
        const uint32_t flag = parse_u32_fast(f[1], ok_flag);
        if (!ok_flag) return;
        // Skip unmapped (4), QC fail (512), and supplementary (2048)
        if ((flag & (4u | 512u | 2048u)) != 0u) return;
        reads_processed++;

        std::string_view rname = f[2];
        if (rname == "*") return;
        auto it_cid = name_to_cid.find(rname);
        if (it_cid == name_to_cid.end()) return;

        bool ok_pos = false;
        const uint32_t pos1 = parse_u32_fast(f[3], ok_pos);
        if (!ok_pos || pos1 == 0u) return;
        const uint32_t ref_len = cigar_ref_len_fast(f[5]);
        if (ref_len == 0u) return;

        std::string_view qraw = f[0];
        std::string_view qkey = opt.paired ? strip_mate_suffix(qraw) : qraw;
        if (!has_cur_grp || qkey != cur_qname) {
            flush_cur_group();
            cur_qname.assign(qkey.data(), qkey.size());
            has_cur_grp = true;
        }

        SamHit hit;
        hit.cid = it_cid->second;
        hit.pos0 = pos1 - 1u;
        hit.ref_len = ref_len;
        hit.flag = static_cast<uint16_t>(flag & 0xFFFFu);
        hit.is_rev = ((flag & 16u) != 0u) ? 1u : 0u;
        if (opt_start < sv.size()) {
            hit.nm = parse_nm_tag(sv.substr(opt_start));
        }
        // Zero-copy fast path: ~98% of short reads match draft with NM==0 and single M/= op (no seq/qual copy needed!)
        if ((hit.nm == 0 && is_single_ungapped_match_cigar(f[5])) ||
            (f[5].size() >= 2u && f[5].back() == '=' && is_single_ungapped_match_cigar(f[5]))) {
            hit.exact_no_mismatch = 1u;
            if (hit.nm < 0) hit.nm = 0;
        } else {
            hit.cigar.assign(f[5].data(), f[5].size());
            if (f[9] != "*") {
                hit.seq.assign(f[9].data(), f[9].size());
            }
            if (f[10] != "*") {
                hit.qual.assign(f[10].data(), f[10].size());
            }
        }

        const bool is_r1 = ((flag & 64u) != 0u);
        const bool is_r2 = ((flag & 128u) != 0u);
        if (opt.paired && is_r1 != is_r2) {
            hit.mate_id = is_r1 ? 1u : 2u;
            if (is_r1) cur_grp.r1.push_back(std::move(hit));
            else cur_grp.r2.push_back(std::move(hit));
        } else {
            hit.mate_id = 0u;
            cur_grp.single.push_back(std::move(hit));
        }
    };

    // High-throughput 8 MB buffered fread line splitter (eliminates millions of std::getline heap reallocations)
    constexpr size_t IO_BUF_SZ = 8ULL * 1024ULL * 1024ULL;
    std::vector<char> io_buf(IO_BUF_SZ);
    size_t carry = 0u;
    while (true) {
        if (carry == io_buf.size()) {
            io_buf.resize(io_buf.size() * 2u);
        }
        const size_t got = std::fread(io_buf.data() + carry, 1u, io_buf.size() - carry, stdin);
        const size_t avail = carry + got;
        if (avail == 0u) break;
        size_t start = 0u;
        const char* base = io_buf.data();
        while (start < avail) {
            const void* nl_ptr = std::memchr(base + start, '\n', avail - start);
            if (!nl_ptr) break;
            const size_t nl_idx = static_cast<size_t>(static_cast<const char*>(nl_ptr) - base);
            ingest_sam_line(std::string_view(base + start, nl_idx - start));
            start = nl_idx + 1u;
        }
        carry = avail - start;
        if (carry > 0u && start > 0u) {
            std::memmove(io_buf.data(), base + start, carry);
        }
        if (got == 0u) {
            if (carry > 0u) {
                ingest_sam_line(std::string_view(io_buf.data(), carry));
                carry = 0u;
            }
            break;
        }
    }
    (void)line;
    flush_cur_group();
    if (need_auto_ins) {
        finalize_auto_ins_and_flush();
    }
    if (!batch.empty()) {
        process_group_batch(batch, contigs, opt, resolved_max_ins > 0 ? resolved_max_ins : 1200, n_threads, accums);
        batch.clear();
    }
    if (resolved_max_ins == 0) {
        resolved_max_ins = opt.paired ? 1200 : 0;
    }

    size_t snps_fixed = 0;
    size_t indels_fixed = 0;
    std::ofstream ofs(opt.out_fa, std::ios::binary);
    if (!ofs.is_open()) {
        std::cerr << "[ERROR] polypolish-sam: failed to open output FASTA: " << opt.out_fa << "\n";
        return 2;
    }

    auto strand_ok = [&](const WeightVote& v, double cov_f, double cov_r, double tot_cov) noexcept -> bool {
        if (!opt.paired && (cov_f <= 1e-9 || cov_r <= 1e-9)) {
            return tot_cov >= std::max(10.0, static_cast<double>(opt.min_depth));
        }
        return (v.fwd_cnt >= 1u && v.rev_cnt >= 1u && v.fwd_w > 0.0 && v.rev_w > 0.0);
    };

    auto depth_and_frac_ok = [&](double w_cov, double frac, const WeightVote& v, double cf, double cr) noexcept -> bool {
        if (w_cov >= static_cast<double>(opt.min_depth)) {
            return (frac >= opt.min_alt_frac) && strand_ok(v, cf, cr, w_cov);
        }
        // Poisson lower-tail unanimous double-strand rescue (3.0 <= w_cov < min_depth, e.g. 6x minor strain):
        // requires >= 90% concordant support across both strands (>=1 fwd & >=1 rev independent reads).
        if (w_cov >= 3.0 && frac >= std::max(0.90, opt.min_alt_frac)) {
            return (v.fwd_cnt >= 1u && v.rev_cnt >= 1u && v.fwd_w > 0.0 && v.rev_w > 0.0);
        }
        return false;
    };

    std::ofstream efs;
    const bool write_edits = !opt.edits_out.empty();
    if (write_edits) {
        efs.open(opt.edits_out, std::ios::binary);
    }

    for (size_t ci = 0; ci < n_contigs; ++ci) {
        const auto& ref = contigs[ci];
        auto& ac = accums[ci];
        const size_t L = ref.orig_len;

        std::vector<double> cov_fwd(L, 0.0);
        std::vector<double> cov_rev(L, 0.0);
        std::vector<int32_t> best_ref_f(L, 0);
        std::vector<int32_t> best_ref_r(L, 0);
        std::vector<double> del_cov_f(L, 0.0);
        std::vector<double> del_cov_r(L, 0.0);
        double run_f = 0.0;
        double run_r = 0.0;
        int32_t run_bf = 0;
        int32_t run_br = 0;
        double run_df = 0.0;
        double run_dr = 0.0;
        for (size_t p = 0; p < L; ++p) {
            run_f += ac.diff_fwd[p];
            run_r += ac.diff_rev[p];
            run_bf += ac.best_ref_fwd_diff[p];
            run_br += ac.best_ref_rev_diff[p];
            run_df += ac.del_cov_fwd_diff[p];
            run_dr += ac.del_cov_rev_diff[p];
            cov_fwd[p] = (run_f > 0.0) ? run_f : 0.0;
            cov_rev[p] = (run_r > 0.0) ? run_r : 0.0;
            best_ref_f[p] = (run_bf > 0) ? run_bf : 0;
            best_ref_r[p] = (run_br > 0) ? run_br : 0;
            del_cov_f[p] = (run_df > 0.0) ? run_df : 0.0;
            del_cov_r[p] = (run_dr > 0.0) ? run_dr : 0.0;
        }
        ac.diff_fwd.clear(); ac.diff_fwd.shrink_to_fit();
        ac.diff_rev.clear(); ac.diff_rev.shrink_to_fit();
        ac.best_ref_fwd_diff.clear(); ac.best_ref_fwd_diff.shrink_to_fit();
        ac.best_ref_rev_diff.clear(); ac.best_ref_rev_diff.shrink_to_fit();
        ac.del_cov_fwd_diff.clear(); ac.del_cov_fwd_diff.shrink_to_fit();
        ac.del_cov_rev_diff.clear(); ac.del_cov_rev_diff.shrink_to_fit();

        auto has_native_ref_guard = [&](uint32_t pos, uint32_t span_len) noexcept -> bool {
            if (L == 0u) return false;
            const uint32_t eff = std::max<uint32_t>(1u, span_len);
            for (uint32_t k = 0; k < eff; ++k) {
                const size_t idx = ref.is_circular_padded ? ((static_cast<size_t>(pos) + k) % L) : (static_cast<size_t>(pos) + k);
                if (idx >= L) break;
                const int32_t bf = best_ref_f[idx];
                const int32_t br = best_ref_r[idx];
                if (bf >= 1 && br >= 1 && (bf + br) >= 3) {
                    return true;
                }
            }
            return false;
        };

        std::vector<ContigEdit> cands;

        for (const auto& kv : ac.snp_votes) {
            const uint32_t pos = kv.first;
            if (pos >= L) continue;
            if (windows_active && !pos_in_edit_windows(edit_windows[ci], pos, 1u)) continue;
            const double cf = cov_fwd[pos];
            const double cr = cov_rev[pos];
            const double w_cov = cf + cr + del_cov_f[pos] + del_cov_r[pos];
            if (w_cov < std::min(3.0, static_cast<double>(opt.min_depth))) continue;
            const uint8_t rb = char_to_2bit(ref.seq[pos]);
            const bool ref_is_iso_n = (rb > 3u && is_isolated_n(ref.seq, ref.orig_len, pos));
            if (rb > 3u && !ref_is_iso_n) continue;

            int best_b = -1;
            double best_w = 0.0;
            for (int b = 0; b < 4; ++b) {
                if (!ref_is_iso_n && b == static_cast<int>(rb)) continue;
                const auto& vv = kv.second.bases[static_cast<size_t>(b)];
                const double bw = vv.fwd_w + vv.rev_w;
                if (bw > best_w) {
                    best_w = bw;
                    best_b = b;
                }
            }
            if (best_b < 0) continue;
            const auto& win_v = kv.second.bases[static_cast<size_t>(best_b)];
            const double frac = best_w / w_cov;
            if (!depth_and_frac_ok(w_cov, frac, win_v, cf, cr)) continue;
            // Native delta==0 double-strand haplotype guard: never bleach a reference allele
            // supported by both strands of best-hit (delta==0) reads using only borrowed paralog votes.
            if (!ref_is_iso_n && win_v.best_cnt == 0u && has_native_ref_guard(pos, 1u)) continue;

            cands.push_back(ContigEdit{
                pos,
                1u,
                true,
                std::string(1u, bit2_to_char(static_cast<uint8_t>(best_b))),
                best_w,
                w_cov,
                frac
            });
        }

        for (const auto& kv : ac.indel_votes) {
            const auto& key = kv.first;
            if (key.pos > L) continue;
            if (!ref.is_circular_padded && key.del_len > 0u && static_cast<size_t>(key.pos + key.del_len) > L) continue;
            if (ref.is_circular_padded && key.del_len >= L) continue;
            if (windows_active && !pos_in_edit_windows(edit_windows[ci], key.pos, key.del_len)) continue;

            uint32_t anchor = key.pos;
            if (key.del_len > 0u) {
                if (key.pos > 0u) anchor = key.pos - 1u;
                else if (ref.is_circular_padded && L > 0u) anchor = static_cast<uint32_t>(L - 1u);
                else if (key.pos + key.del_len < L) anchor = key.pos + key.del_len;
                else anchor = 0u;
            } else if (anchor >= L && L > 0u) {
                anchor = static_cast<uint32_t>(L - 1u);
            }
            if (anchor >= L) continue;

            const double cf = cov_fwd[anchor];
            const double cr = cov_rev[anchor];
            const double w_cov = cf + cr;
            if (w_cov < std::min(3.0, static_cast<double>(opt.min_depth))) continue;

            const auto& vv = kv.second;
            const double alt_w = vv.fwd_w + vv.rev_w;
            const double frac = alt_w / w_cov;
            if (!depth_and_frac_ok(w_cov, frac, vv, cf, cr)) continue;
            if (vv.best_cnt == 0u && has_native_ref_guard(key.del_len > 0u ? key.pos : anchor, key.del_len > 0u ? key.del_len : 1u)) continue;

            cands.push_back(ContigEdit{
                key.pos,
                key.del_len,
                false,
                key.ins_seq,
                alt_w,
                w_cov,
                frac
            });
        }

        // Bucketed confidence-first conflict resolution (0.05 frac bins, then alt_w, then indel over SNP)
        // prevents a 3/3 (100%) noise SNP from overriding a 38/41 (92.7%) real deletion.
        std::sort(cands.begin(), cands.end(), [](const ContigEdit& a, const ContigEdit& b) {
            const int ba = static_cast<int>(std::floor(a.frac * 20.0));
            const int bb = static_cast<int>(std::floor(b.frac * 20.0));
            if (ba != bb) return ba > bb;
            if (a.alt_w != b.alt_w) return a.alt_w > b.alt_w;
            if (a.is_snp != b.is_snp) return !a.is_snp;
            return a.pos < b.pos;
        });
        std::vector<ContigEdit> edits;
        edits.reserve(cands.size());
        for (const auto& cand : cands) {
            const uint32_t c_end = cand.pos + cand.del_len;
            bool clash = false;
            for (const auto& sel : edits) {
                const uint32_t s_end = sel.pos + sel.del_len;
                const bool ov = (cand.del_len == 0u && sel.del_len == 0u)
                    ? (cand.pos == sel.pos)
                    : (cand.del_len == 0u
                        ? (cand.pos > sel.pos && cand.pos < s_end)
                        : (sel.del_len == 0u
                            ? (sel.pos > cand.pos && sel.pos < c_end)
                            : (cand.pos < s_end && sel.pos < c_end)));
                if (ov) { clash = true; break; }
            }
            if (!clash) edits.push_back(cand);
        }
        std::sort(edits.begin(), edits.end(), [](const ContigEdit& a, const ContigEdit& b) {
            if (a.pos != b.pos) return a.pos < b.pos;
            return a.del_len < b.del_len;
        });

        // Handle rare circular wrap-around deletions spanning L -> 0 boundary cleanly.
        size_t head_skip = 0u;
        size_t eff_L = L;
        std::vector<ContigEdit> lin_edits;
        lin_edits.reserve(edits.size());
        for (const auto& ed : edits) {
            if (ref.is_circular_padded && ed.del_len > 0u && static_cast<size_t>(ed.pos) + ed.del_len > L) {
                const size_t wrap = (static_cast<size_t>(ed.pos) + ed.del_len) - L;
                head_skip = std::max(head_skip, wrap);
                eff_L = std::min(eff_L, static_cast<size_t>(ed.pos));
                if (ed.is_snp) snps_fixed++;
                else indels_fixed++;
                if (write_edits && efs.is_open()) {
                    efs << ref.name << '\t' << ed.pos << '\t' << ed.del_len << '\t' << ed.repl.size() << '\n';
                }
            } else {
                lin_edits.push_back(ed);
            }
        }

        std::string out_seq;
        out_seq.reserve(L + 64u);
        size_t cursor = head_skip;
        for (const auto& ed : lin_edits) {
            if (ed.pos < cursor) continue;
            const size_t end_pos = static_cast<size_t>(ed.pos) + static_cast<size_t>(ed.del_len);
            if (end_pos > eff_L) continue;
            out_seq.append(ref.seq.data() + cursor, static_cast<size_t>(ed.pos) - cursor);
            out_seq.append(ed.repl);
            cursor = end_pos;
            if (ed.is_snp) snps_fixed++;
            else indels_fixed++;
            if (write_edits && efs.is_open()) {
                efs << ref.name << '\t' << ed.pos << '\t' << ed.del_len << '\t' << ed.repl.size() << '\n';
            }
        }
        if (cursor < eff_L) {
            out_seq.append(ref.seq.data() + cursor, eff_L - cursor);
        }
        write_fasta_wrapped80(ofs, ref.header, out_seq);
    }

    if (write_edits && efs.is_open()) {
        efs.flush();
        efs.close();
    }

    const size_t total_edits = snps_fixed + indels_fixed;
    if (!opt.stats_json.empty()) {
        std::ofstream jfs(opt.stats_json, std::ios::binary);
        if (!jfs.is_open()) {
            std::cerr << "[WARN] polypolish-sam: failed to open stats JSON: " << opt.stats_json << "\n";
        } else {
            jfs << "{\n"
                << "  \"snps_fixed\": " << snps_fixed << ",\n"
                << "  \"indels_fixed\": " << indels_fixed << ",\n"
                << "  \"total_edits\": " << total_edits << ",\n"
                << "  \"resolved_max_insert_size\": " << resolved_max_ins << ",\n"
                << "  \"reads_processed\": " << reads_processed << "\n"
                << "}\n";
        }
    }
    return 0;
}

namespace detail_region_filter {

struct CompactU64Set {
    static constexpr uint64_t EMPTY = std::numeric_limits<uint64_t>::max();
    std::vector<uint64_t> table;
    size_t mask = 0;
    size_t count = 0;

    explicit CompactU64Set(size_t est_items = 1024u) {
        size_t cap = 1024u;
        while (cap < est_items * 2u) cap <<= 1u;
        table.assign(cap, EMPTY);
        mask = cap - 1u;
    }

    void rehash(size_t new_cap) {
        std::vector<uint64_t> next(new_cap, EMPTY);
        const size_t nmask = new_cap - 1u;
        for (uint64_t v : table) {
            if (v == EMPTY) continue;
            size_t idx = static_cast<size_t>(splitmix64(v)) & nmask;
            while (next[idx] != EMPTY) idx = (idx + 1u) & nmask;
            next[idx] = v;
        }
        table.swap(next);
        mask = nmask;
    }

    void insert(uint64_t key) {
        if ((count + 1u) * 10u >= table.size() * 7u) {
            rehash(table.size() * 2u);
        }
        size_t idx = static_cast<size_t>(splitmix64(key)) & mask;
        while (table[idx] != EMPTY) {
            if (table[idx] == key) return;
            idx = (idx + 1u) & mask;
        }
        table[idx] = key;
        count++;
    }

    bool contains(uint64_t key) const noexcept {
        size_t idx = static_cast<size_t>(splitmix64(key)) & mask;
        while (table[idx] != EMPTY) {
            if (table[idx] == key) return true;
            idx = (idx + 1u) & mask;
        }
        return false;
    }
};

inline bool read_matches_window_kmer(const std::string& seq, const CompactU64Set& kmers) noexcept {
    constexpr size_t K = 19u;
    constexpr uint64_t MASK = (1ULL << (2u * K)) - 1ULL;
    const size_t n = seq.size();
    if (n < K) return false;
    auto check_at = [&](size_t start) noexcept -> bool {
        uint64_t fwd = 0ULL;
        uint64_t rc = 0ULL;
        for (size_t i = 0; i < K; ++i) {
            const uint8_t b = char_to_2bit(seq[start + i]);
            if (b > 3u) return false;
            fwd = ((fwd << 2u) | b) & MASK;
            rc = (rc >> 2u) | (static_cast<uint64_t>(b ^ 3u) << (2u * (K - 1u)));
        }
        const uint64_t ck = (fwd < rc) ? fwd : rc;
        return kmers.contains(ck);
    };
    const size_t last = n - K;
    for (size_t s = 0; s <= last; s += 10u) {
        if (check_at(s)) return true;
    }
    if (last % 10u != 0u) {
        if (check_at(last)) return true;
    }
    return false;
}

} // namespace detail_region_filter

inline int run_filter_fastq_regions_cli(int argc, char** argv) {
    using namespace detail_polypolish;
    using namespace detail_region_filter;

    std::string ref_fa, edits_tsv, r1_path, r2_path, out_r1, out_r2, out_windows, circ_pad_file;
    uint32_t window_pad = 600u;
    int threads = 4;
    for (int i = 1; i < argc; ++i) {
        std::string_view a(argv[i]);
        if (a == "--filter-fastq-regions") continue;
        else if (a == "--ref" && i + 1 < argc) ref_fa = argv[++i];
        else if (a == "--edits" && i + 1 < argc) edits_tsv = argv[++i];
        else if (a == "--r1" && i + 1 < argc) r1_path = argv[++i];
        else if (a == "--r2" && i + 1 < argc) r2_path = argv[++i];
        else if (a == "--out-r1" && i + 1 < argc) out_r1 = argv[++i];
        else if (a == "--out-r2" && i + 1 < argc) out_r2 = argv[++i];
        else if (a == "--out-windows" && i + 1 < argc) out_windows = argv[++i];
        else if (a == "--circular-pad-file" && i + 1 < argc) circ_pad_file = argv[++i];
        else if (a == "--window-pad" && i + 1 < argc) window_pad = static_cast<uint32_t>(std::max(100, std::atoi(argv[++i])));
        else if (a == "--threads" && i + 1 < argc) threads = std::max(1, std::atoi(argv[++i]));
        else {
            std::cerr << "[ERROR] filter-fastq-regions: unknown option " << a << "\n";
            return 1;
        }
    }
    (void)threads;
    if (ref_fa.empty() || edits_tsv.empty() || r1_path.empty() || out_r1.empty()) {
        std::cerr << "[ERROR] filter-fastq-regions: missing required arguments\n";
        return 1;
    }

    std::vector<RefContig> contigs;
    ContigNameMap name_to_cid;
    if (!load_fasta(ref_fa, contigs, name_to_cid)) {
        std::cerr << "[ERROR] filter-fastq-regions: failed to load ref FASTA: " << ref_fa << "\n";
        return 2;
    }
    load_circular_pad_map(circ_pad_file, contigs, name_to_cid);

    const size_t n_contigs = contigs.size();
    std::vector<std::vector<std::pair<uint32_t, uint32_t>>> wins(n_contigs);
    {
        std::ifstream efs(edits_tsv, std::ios::binary);
        if (!efs.is_open()) {
            std::cerr << "[ERROR] filter-fastq-regions: failed to open edits TSV: " << edits_tsv << "\n";
            return 2;
        }
        std::string line;
        while (std::getline(efs, line)) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line.empty() || line[0] == '#') continue;
            size_t t1 = line.find('\t');
            if (t1 == std::string::npos) continue;
            size_t t2 = line.find('\t', t1 + 1u);
            if (t2 == std::string::npos) continue;
            std::string cname = line.substr(0, t1);
            auto it = name_to_cid.find(cname);
            if (it == name_to_cid.end()) continue;
            const uint32_t cid = it->second;
            const uint32_t L = contigs[cid].orig_len;
            if (L == 0u) continue;
            const uint32_t pos = static_cast<uint32_t>(std::strtoul(line.c_str() + t1 + 1u, nullptr, 10));
            const uint32_t dlen = static_cast<uint32_t>(std::strtoul(line.c_str() + t2 + 1u, nullptr, 10));
            const uint32_t p_end = pos + std::max<uint32_t>(1u, dlen);
            if (contigs[cid].is_circular_padded) {
                const uint32_t lo = (pos >= window_pad) ? (pos - window_pad) : 0u;
                const uint32_t hi = std::min(L, p_end + window_pad);
                wins[cid].emplace_back(lo, hi);
                if (pos < window_pad) {
                    const uint32_t wrap_lo = (window_pad - pos < L) ? (L - (window_pad - pos)) : 0u;
                    wins[cid].emplace_back(wrap_lo, L);
                }
                if (p_end + window_pad > L) {
                    wins[cid].emplace_back(0u, std::min(L, (p_end + window_pad) - L));
                }
            } else {
                const uint32_t lo = (pos >= window_pad) ? (pos - window_pad) : 0u;
                const uint32_t hi = std::min(L, p_end + window_pad);
                if (hi > lo) wins[cid].emplace_back(lo, hi);
            }
        }
    }

    size_t total_win_bp = 0;
    for (size_t ci = 0; ci < n_contigs; ++ci) {
        auto& wv = wins[ci];
        if (wv.empty()) continue;
        std::sort(wv.begin(), wv.end());
        std::vector<std::pair<uint32_t, uint32_t>> merged;
        merged.push_back(wv[0]);
        for (size_t j = 1; j < wv.size(); ++j) {
            if (wv[j].first <= merged.back().second) {
                merged.back().second = std::max(merged.back().second, wv[j].second);
            } else {
                merged.push_back(wv[j]);
            }
        }
        wv.swap(merged);
        for (const auto& iv : wv) total_win_bp += (iv.second - iv.first);
    }

    if (!out_windows.empty()) {
        std::ofstream wfs(out_windows, std::ios::binary);
        for (size_t ci = 0; ci < n_contigs; ++ci) {
            for (const auto& iv : wins[ci]) {
                wfs << contigs[ci].name << '\t' << iv.first << '\t' << iv.second << '\n';
            }
        }
    }

    const bool paired = (!r2_path.empty() && !out_r2.empty());
    std::ofstream o1(out_r1, std::ios::binary);
    std::ofstream o2;
    if (paired) o2.open(out_r2, std::ios::binary);
    if (!o1.is_open() || (paired && !o2.is_open())) {
        std::cerr << "[ERROR] filter-fastq-regions: failed to open output FASTQ\n";
        return 2;
    }
    if (total_win_bp == 0u) return 0;

    CompactU64Set kmers(std::max<size_t>(1024u, total_win_bp));
    constexpr size_t K = 19u;
    constexpr uint64_t MASK = (1ULL << (2u * K)) - 1ULL;
    for (size_t ci = 0; ci < n_contigs; ++ci) {
        const auto& seq = contigs[ci].seq;
        const uint32_t L = contigs[ci].orig_len;
        for (const auto& iv : wins[ci]) {
            const uint32_t s = iv.first;
            const uint32_t e = contigs[ci].is_circular_padded
                ? std::min<uint32_t>(static_cast<uint32_t>(seq.size()), iv.second + static_cast<uint32_t>(K - 1u))
                : std::min<uint32_t>(L, iv.second);
            if (e < s + K) continue;
            uint64_t fwd = 0ULL, rc = 0ULL;
            size_t run = 0;
            for (size_t p = s; p < e; ++p) {
                const uint8_t b = char_to_2bit(seq[p]);
                if (b > 3u) {
                    run = 0;
                    continue;
                }
                fwd = ((fwd << 2u) | b) & MASK;
                rc = (rc >> 2u) | (static_cast<uint64_t>(b ^ 3u) << (2u * (K - 1u)));
                if (++run >= K) {
                    kmers.insert((fwd < rc) ? fwd : rc);
                }
            }
        }
    }

    FastqFileReader fr1(r1_path);
    if (!fr1.is_open()) {
        std::cerr << "[ERROR] filter-fastq-regions: failed to open r1: " << r1_path << "\n";
        return 2;
    }
    std::string h1, s1, q1, h2, s2, q2;
    if (paired) {
        FastqFileReader fr2(r2_path);
        if (!fr2.is_open()) {
            std::cerr << "[ERROR] filter-fastq-regions: failed to open r2: " << r2_path << "\n";
            return 2;
        }
        while (fr1.next_record(h1, s1, q1) && fr2.next_record(h2, s2, q2)) {
            if (read_matches_window_kmer(s1, kmers) || read_matches_window_kmer(s2, kmers)) {
                o1 << h1 << '\n' << s1 << "\n+\n" << q1 << '\n';
                o2 << h2 << '\n' << s2 << "\n+\n" << q2 << '\n';
            }
        }
    } else {
        while (fr1.next_record(h1, s1, q1)) {
            if (read_matches_window_kmer(s1, kmers)) {
                o1 << h1 << '\n' << s1 << "\n+\n" << q1 << '\n';
            }
        }
    }
    o1.flush();
    if (paired) o2.flush();
    return 0;
}

} // namespace ngcs_v2

#endif // NGCS_POLYPOLISH_ENGINE_HPP
