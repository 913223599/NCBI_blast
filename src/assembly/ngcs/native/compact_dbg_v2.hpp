// -*- coding: utf-8 -*-
// NGCS v2 Compact De Bruijn Graph, Spectral SNR Estimator,
// Strict Bidirected Unitig Extraction, Iterative Simplification,
// and In-Graph FR Paired-End Local Repeat Resolver
#ifndef NGCS_COMPACT_DBG_V2_HPP
#define NGCS_COMPACT_DBG_V2_HPP

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <functional>
#include <limits>
#include <memory>
#include <numeric>
#include <string>
#include <string_view>
#include <thread>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>

#include <omp.h>

#include "compact_kmer_v2.hpp"

#if defined(__has_include)
#if __has_include(<zlib.h>)
#include <zlib.h>
#define NGCS_V2_HAS_ZLIB 1
#endif
#endif

#ifndef NGCS_V2_HAS_ZLIB
typedef void* gzFile;
extern "C" {
gzFile gzopen(const char* path, const char* mode);
int gzread(gzFile file, void* buf, unsigned int len);
int gzclose(gzFile file);
}
#endif

namespace ngcs_v2 {

// Lightweight spinlock to minimize contention on shard flush
class SpinLock {
    std::atomic_flag flag_ = ATOMIC_FLAG_INIT;
public:
    inline void lock() noexcept {
        int spins = 0;
        while (flag_.test_and_set(std::memory_order_acquire)) {
            if (++spins < 64) {
#if defined(__x86_64__) || defined(_M_X64)
                __builtin_ia32_pause();
#endif
            } else {
                std::this_thread::yield();
                spins = 0;
            }
        }
    }
    inline void unlock() noexcept {
        flag_.clear(std::memory_order_release);
    }
};

struct SpinLockGuard {
    SpinLock& lk;
    explicit SpinLockGuard(SpinLock& l) noexcept : lk(l) { lk.lock(); }
    ~SpinLockGuard() noexcept { lk.unlock(); }
    SpinLockGuard(const SpinLockGuard&) = delete;
    SpinLockGuard& operator=(const SpinLockGuard&) = delete;
};

// Pointerless Flat Robin Hood Hash Map (RAII, zero leak)
template <typename KeyType, typename ValType, typename Hasher = KmerHasher<KeyType>>
class FlatRobinHoodMap {
public:
    struct Slot {
        KeyType key;
        ValType val;
        uint16_t dist; // 0 = empty, 1 = probe distance 0, ...
    };

private:
    std::vector<Slot> table_;
    size_t mask_ = 0;
    size_t num_elements_ = 0;
    float max_load_factor_ = 0.80f;
    Hasher hasher_{};

    static size_t next_pow2(size_t n) noexcept {
        size_t cap = 16;
        while (cap < n) cap <<= 1;
        return cap;
    }

    void rehash(size_t new_cap) {
        std::vector<Slot> old;
        old.swap(table_);
        table_.assign(new_cap, Slot{});
        mask_ = new_cap - 1;
        num_elements_ = 0;
        for (const auto& s : old) {
            if (s.dist != 0) {
                insert_impl(s.key, s.val, 0);
            }
        }
    }

    // op: 0 = assign, 1 = add_saturating, 2 = raise_to_at_least
    bool insert_impl(const KeyType& key, const ValType& val, int op) {
        if (static_cast<float>(num_elements_ + 1) / static_cast<float>(table_.size()) > max_load_factor_) {
            rehash(table_.size() * 2);
        }
        uint64_t h = hasher_(key);
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        KeyType cur_k = key;
        ValType cur_v = val;

        while (true) {
            Slot& slot = table_[idx];
            if (slot.dist == 0) {
                slot.key = cur_k;
                slot.val = cur_v;
                slot.dist = dist;
                num_elements_++;
                return true;
            }
            if (slot.key == cur_k) {
                if (op == 0) {
                    slot.val = cur_v;
                } else if constexpr (std::is_arithmetic_v<ValType>) {
                    if (op == 1) {
                        if constexpr (std::is_same_v<ValType, uint32_t>) {
                            uint64_t sum = static_cast<uint64_t>(slot.val) + static_cast<uint64_t>(cur_v);
                            slot.val = sum > UINT32_MAX ? UINT32_MAX : static_cast<uint32_t>(sum);
                        } else {
                            slot.val = static_cast<ValType>(slot.val + cur_v);
                        }
                    } else if (op == 2) {
                        if (slot.val < cur_v) slot.val = cur_v;
                    }
                }
                return false;
            }
            if (dist > slot.dist) {
                std::swap(cur_k, slot.key);
                std::swap(cur_v, slot.val);
                std::swap(dist, slot.dist);
            }
            dist++;
            idx = (idx + 1) & mask_;
            if (dist > 60000) {
                rehash(table_.size() * 2);
                return insert_impl(cur_k, cur_v, op);
            }
        }
    }

public:
    explicit FlatRobinHoodMap(size_t initial_cap = 64, float max_load = 0.80f)
        : max_load_factor_(max_load) {
        size_t cap = next_pow2(initial_cap);
        table_.assign(cap, Slot{});
        mask_ = cap - 1;
    }

    inline size_t size() const noexcept { return num_elements_; }
    inline size_t capacity() const noexcept { return table_.size(); }
    inline bool empty() const noexcept { return num_elements_ == 0; }

    void reserve(size_t n) {
        size_t need = next_pow2(static_cast<size_t>(static_cast<double>(n) / max_load_factor_) + 1);
        if (need > table_.size()) rehash(need);
    }

    void clear() {
        std::fill(table_.begin(), table_.end(), Slot{});
        num_elements_ = 0;
    }

    inline bool set(const KeyType& key, const ValType& val) {
        return insert_impl(key, val, 0);
    }

    inline bool add_sat(const KeyType& key, const ValType& delta) {
        return insert_impl(key, delta, 1);
    }

    inline bool raise_min(const KeyType& key, const ValType& floor_val) {
        return insert_impl(key, floor_val, 2);
    }

    inline ValType* find(const KeyType& key) noexcept {
        uint64_t h = hasher_(key);
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        while (true) {
            Slot& slot = table_[idx];
            if (slot.dist == 0 || dist > slot.dist) return nullptr;
            if (slot.key == key) return &slot.val;
            dist++;
            idx = (idx + 1) & mask_;
        }
    }

    inline const ValType* find(const KeyType& key) const noexcept {
        uint64_t h = hasher_(key);
        size_t idx = static_cast<size_t>(h) & mask_;
        uint16_t dist = 1;
        while (true) {
            const Slot& slot = table_[idx];
            if (slot.dist == 0 || dist > slot.dist) return nullptr;
            if (slot.key == key) return &slot.val;
            dist++;
            idx = (idx + 1) & mask_;
        }
    }

    template <typename Callback>
    inline void for_each(Callback&& cb) const {
        for (const auto& s : table_) {
            if (s.dist != 0) cb(s.key, s.val);
        }
    }
};

// Streaming single-file FASTQ / FASTQ.GZ reader
// Handles: plain text & gzip (magic bytes), CRLF & LF, missing trailing newline,
// empty lines after EOF, reads containing N (never dropped).
class FastqFileReader {
    bool is_gz_ = false;
    gzFile gz_ = nullptr;
    FILE* fp_ = nullptr;
    std::vector<char> buf_;
    size_t buf_pos_ = 0;
    size_t buf_len_ = 0;
    bool eof_ = false;

    static bool detect_gzip(const std::string& path) {
        FILE* f = std::fopen(path.c_str(), "rb");
        if (!f) return false;
        unsigned char magic[2] = {0, 0};
        size_t n = std::fread(magic, 1, 2, f);
        std::fclose(f);
        return (n == 2 && magic[0] == 0x1F && magic[1] == 0x8B);
    }

    bool refill() {
        if (eof_) return false;
        buf_pos_ = 0;
        if (is_gz_) {
            int n = gzread(gz_, buf_.data(), static_cast<unsigned int>(buf_.size()));
            if (n <= 0) {
                buf_len_ = 0;
                eof_ = true;
                return false;
            }
            buf_len_ = static_cast<size_t>(n);
        } else {
            size_t n = std::fread(buf_.data(), 1, buf_.size(), fp_);
            if (n == 0) {
                buf_len_ = 0;
                eof_ = true;
                return false;
            }
            buf_len_ = n;
        }
        return true;
    }

    bool read_line(std::string& out) {
        out.clear();
        bool got_any = false;
        while (true) {
            if (buf_pos_ >= buf_len_) {
                if (!refill()) break;
            }
            const char* base = buf_.data() + buf_pos_;
            size_t avail = buf_len_ - buf_pos_;
            const void* nl = std::memchr(base, '\n', avail);
            if (nl) {
                size_t len = static_cast<size_t>(static_cast<const char*>(nl) - base);
                out.append(base, len);
                buf_pos_ += len + 1;
                got_any = true;
                break;
            } else {
                out.append(base, avail);
                buf_pos_ = buf_len_;
                got_any = true;
            }
        }
        if (!out.empty() && out.back() == '\r') out.pop_back();
        return got_any;
    }

    std::string tmp_hdr_;
    std::string tmp_plus_;
    std::string tmp_qual_;

public:
    explicit FastqFileReader(const std::string& path, size_t buf_bytes = 4 * 1024 * 1024)
        : buf_(buf_bytes) {
        if (path.empty() || path == "-") return;
        is_gz_ = detect_gzip(path);
        if (is_gz_) {
            gz_ = gzopen(path.c_str(), "rb");
        } else {
            fp_ = std::fopen(path.c_str(), "rb");
        }
    }

    ~FastqFileReader() { close(); }

    FastqFileReader(const FastqFileReader&) = delete;
    FastqFileReader& operator=(const FastqFileReader&) = delete;

    bool is_open() const noexcept { return (gz_ != nullptr) || (fp_ != nullptr); }

    void close() {
        if (gz_) {
            gzclose(gz_);
            gz_ = nullptr;
        }
        if (fp_) {
            std::fclose(fp_);
            fp_ = nullptr;
        }
    }

    // Read next sequence line; returns false on EOF.
    // Tolerates missing trailing newline and blank trailing lines.
    bool next_seq(std::string& seq_out) {
        while (true) {
            if (!read_line(tmp_hdr_)) return false;
            if (tmp_hdr_.empty()) continue; // skip blank trailing lines
            if (!read_line(seq_out)) return false;
            if (!read_line(tmp_plus_)) {
                // Truncated record without plus/qual: return sequence if header looked valid
                return (tmp_hdr_[0] == '@' || tmp_hdr_[0] == '>');
            }
            // Note: last record may miss trailing newline; read_line handles it.
            read_line(tmp_qual_);
            return true;
        }
    }
};

struct ReadLengthStats {
    size_t total_reads = 0;
    size_t total_pairs = 0;
    double mean_len = 0.0;
    int p90_len = 0;
    int max_len = 0;
};

inline ReadLengthStats estimate_read_length_stats(
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs = 0,
    size_t sample_limit = 20000
) {
    ReadLengthStats st;
    std::vector<int> lengths;
    lengths.reserve(sample_limit);
    double sum_len = 0.0;
    size_t sampled = 0;

    FastqFileReader r1(fq1);
    bool has_r2 = (!fq2.empty() && fq2 != "-");
    FastqFileReader r2(has_r2 ? fq2 : "");
    if (!r1.is_open()) return st;

    std::string s1, s2;
    size_t pairs = 0;
    while (true) {
        if (max_pairs > 0 && pairs >= max_pairs) break;
        bool ok1 = r1.next_seq(s1);
        bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
        if (!ok1 && !ok2) break;
        pairs++;
        if (ok1) {
            st.total_reads++;
            int l = static_cast<int>(s1.size());
            if (l > st.max_len) st.max_len = l;
            if (sampled < sample_limit) {
                lengths.push_back(l);
                sum_len += static_cast<double>(l);
                sampled++;
            }
        }
        if (ok2) {
            st.total_reads++;
            int l = static_cast<int>(s2.size());
            if (l > st.max_len) st.max_len = l;
            if (sampled < sample_limit) {
                lengths.push_back(l);
                sum_len += static_cast<double>(l);
                sampled++;
            }
        }
        if (sampled >= sample_limit) break;
    }
    st.total_pairs = pairs;
    if (!lengths.empty()) {
        st.mean_len = sum_len / static_cast<double>(lengths.size());
        std::sort(lengths.begin(), lengths.end());
        size_t idx = static_cast<size_t>(0.90 * static_cast<double>(lengths.size() - 1));
        st.p90_len = lengths[idx];
    }
    return st;
}

// Single-pass in-memory read pool to eliminate repeated gzip decompression across multi-k tiers.
// Falls back cleanly to streaming when dataset exceeds max_total_bases (default 1.2 Gbp).
struct ReadPairPool {
    std::vector<std::string> r1;
    std::vector<std::string> r2;
    size_t total_bases = 0;
    size_t total_pairs = 0;
    bool has_r2 = false;
    bool loaded = false;

    static ReadPairPool try_load(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs = 0,
        size_t max_total_bases = 1200000000ULL
    ) {
        ReadPairPool pool;
        pool.has_r2 = (!fq2.empty() && fq2 != "-");
        FastqFileReader f1(fq1);
        FastqFileReader f2(pool.has_r2 ? fq2 : "");
        if (!f1.is_open()) return pool;

        pool.r1.reserve(131072);
        if (pool.has_r2) pool.r2.reserve(131072);

        std::string s1, s2;
        while (true) {
            if (max_pairs > 0 && pool.total_pairs >= max_pairs) break;
            bool ok1 = f1.next_seq(s1);
            bool ok2 = (pool.has_r2 && f2.is_open()) ? f2.next_seq(s2) : false;
            if (!ok1 && !ok2) break;
            size_t add_bases = (ok1 ? s1.size() : 0) + (ok2 ? s2.size() : 0);
            if (pool.total_bases + add_bases > max_total_bases) {
                // Exceeds memory cap: abort caching and fall back to streaming
                pool.r1.clear();
                pool.r1.shrink_to_fit();
                pool.r2.clear();
                pool.r2.shrink_to_fit();
                pool.total_bases = 0;
                pool.total_pairs = 0;
                pool.loaded = false;
                return pool;
            }
            pool.total_bases += add_bases;
            pool.total_pairs++;
            pool.r1.push_back(ok1 ? std::move(s1) : std::string{});
            if (pool.has_r2) {
                pool.r2.push_back(ok2 ? std::move(s2) : std::string{});
            }
        }
        pool.loaded = true;
        return pool;
    }

    ReadLengthStats compute_length_stats(size_t sample_limit = 20000) const {
        ReadLengthStats st;
        st.total_pairs = total_pairs;
        std::vector<int> lens;
        lens.reserve(std::min(sample_limit, r1.size() + r2.size()));
        double sum_len = 0.0;
        for (size_t i = 0; i < r1.size(); ++i) {
            if (!r1[i].empty()) {
                st.total_reads++;
                int l = static_cast<int>(r1[i].size());
                if (l > st.max_len) st.max_len = l;
                if (lens.size() < sample_limit) {
                    lens.push_back(l);
                    sum_len += static_cast<double>(l);
                }
            }
            if (has_r2 && i < r2.size() && !r2[i].empty()) {
                st.total_reads++;
                int l = static_cast<int>(r2[i].size());
                if (l > st.max_len) st.max_len = l;
                if (lens.size() < sample_limit) {
                    lens.push_back(l);
                    sum_len += static_cast<double>(l);
                }
            }
        }
        if (!lens.empty()) {
            st.mean_len = sum_len / static_cast<double>(lens.size());
            std::sort(lens.begin(), lens.end());
            st.p90_len = lens[static_cast<size_t>(0.90 * static_cast<double>(lens.size() - 1))];
        }
        return st;
    }
};

// Innovation 1: Adaptive Spectral SNR Valley Estimator
struct SnrEstimate {
    uint32_t min_cov = 2;
    int err_peak = 0;
    int main_peak = 0;
    int valley = 0;
    bool has_clear_valley = false;
    uint64_t total_canonical_kmers = 0;
};

inline SnrEstimate estimate_spectral_snr_valley(
    const std::array<uint64_t, 256>& hist,
    const std::string& mode
) {
    SnrEstimate est;
    uint64_t total = 0;
    for (int c = 1; c < 256; ++c) total += hist[static_cast<size_t>(c)];
    est.total_canonical_kmers = total;
    if (total == 0) {
        est.min_cov = 2;
        return est;
    }

    // Smooth histogram with [0.25, 0.5, 0.25] (boundary safe at c=1)
    std::array<double, 256> sm{};
    sm[1] = 0.75 * static_cast<double>(hist[1]) + 0.25 * static_cast<double>(hist[2]);
    for (int c = 2; c <= 253; ++c) {
        sm[static_cast<size_t>(c)] =
            0.25 * static_cast<double>(hist[static_cast<size_t>(c - 1)]) +
            0.50 * static_cast<double>(hist[static_cast<size_t>(c)]) +
            0.25 * static_cast<double>(hist[static_cast<size_t>(c + 1)]);
    }
    sm[254] = 0.25 * static_cast<double>(hist[253]) + 0.75 * static_cast<double>(hist[254]);

    // Locate first error peak near low end [1..12]
    int err_peak = 1;
    if (sm[1] >= sm[2]) {
        err_peak = 1;
    } else {
        for (int c = 2; c <= 12; ++c) {
            if (sm[static_cast<size_t>(c)] >= sm[static_cast<size_t>(c - 1)] &&
                sm[static_cast<size_t>(c)] >= sm[static_cast<size_t>(c + 1)]) {
                err_peak = c;
                break;
            }
        }
    }
    est.err_peak = err_peak;

    // Locate first descent into a local minimum (valley) after err_peak
    int valley = -1;
    double valley_val = std::numeric_limits<double>::infinity();
    for (int c = err_peak + 1; c <= 60; ++c) {
        double v = sm[static_cast<size_t>(c)];
        if (v < valley_val) {
            valley_val = v;
            valley = c;
        }
        // Check if we turned upward after finding a minimum
        if (c >= err_peak + 1 && v <= sm[static_cast<size_t>(c - 1)] && v < sm[static_cast<size_t>(c + 1)]) {
            valley = c;
            valley_val = v;
            break;
        }
    }

    // Locate main signal peak strictly to the right of valley (or err_peak)
    int search_start = (valley > err_peak) ? (valley + 1) : (err_peak + 2);
    int main_peak = 0;
    double main_val = 0.0;
    for (int c = search_start; c <= 253; ++c) {
        double v = sm[static_cast<size_t>(c)];
        if (v > main_val) {
            main_val = v;
            main_peak = c;
        }
    }
    est.main_peak = main_peak;

    // Refine true global minimum between err_peak and main_peak
    if (main_peak > err_peak + 1 && main_val > 0.0) {
        int best_v = err_peak + 1;
        double best_vv = sm[static_cast<size_t>(best_v)];
        for (int c = err_peak + 1; c < main_peak; ++c) {
            double v = sm[static_cast<size_t>(c)];
            if (v < best_vv) {
                best_vv = v;
                best_v = c;
            }
        }
        double peak_ref = std::min(sm[static_cast<size_t>(err_peak)], main_val);
        // Clear valley if valley is significantly below main peak (or below err_peak)
        if (best_vv <= 0.75 * main_val && (best_vv <= 0.85 * peak_ref || main_val >= 20.0)) {
            // Confirm it is not merely a tiny noisy bump on a flat low-depth tail
            if (main_val >= 0.002 * static_cast<double>(total) || hist[static_cast<size_t>(main_peak)] >= 10) {
                est.valley = best_v;
                est.has_clear_valley = true;
            }
        }
    }

    bool is_meta = (mode == "metagenome" || mode == "meta");
    if (!is_meta) {
        if (est.has_clear_valley) {
            est.min_cov = static_cast<uint32_t>(std::clamp(est.valley, 2, 10));
        } else {
            est.min_cov = 2;
        }
    } else {
        // Metagenome: hard floor 2 to block 1x sequencing errors while preserving low-abundance species/phages
        if (est.has_clear_valley && est.main_peak >= 25 && est.valley >= 2 && est.valley <= 4) {
            double vv = sm[static_cast<size_t>(est.valley)];
            double mv = sm[static_cast<size_t>(est.main_peak)];
            if (vv < 0.05 * mv) {
                est.min_cov = static_cast<uint32_t>(est.valley);
            } else {
                est.min_cov = 2;
            }
        } else {
            est.min_cov = 2;
        }
    }
    return est;
}

// Generic Unitig representation (used across all k-tiers and graph stages)
struct Unitig {
    uint32_t id = 0;
    std::string seq;
    double cov = 0.0;
    bool is_circular = false;
    bool active = true;
};

// 64-sharded single-strand canonical k-mer counter with uint32_t counts
template <typename IntType>
class CanonicalKmerTable {
public:
    static constexpr int NUM_PARTS = 64;
    int k;
    int threads;
    KmerCodec<IntType> codec;
    std::array<FlatRobinHoodMap<IntType, uint32_t>, NUM_PARTS> parts;
    std::array<SpinLock, NUM_PARTS> locks;

    CanonicalKmerTable(int k_val, int n_threads, size_t init_per_part = 16384)
        : k(k_val), threads(std::max(1, n_threads)), codec(k_val) {
        for (int i = 0; i < NUM_PARTS; ++i) {
            parts[static_cast<size_t>(i)].reserve(init_per_part);
        }
    }

    inline int part_of(const IntType& canon_km) const noexcept {
        uint64_t h = KmerHasher<IntType>{}(canon_km);
        return static_cast<int>((h >> 58) & (NUM_PARTS - 1));
    }

    inline uint32_t get_count(const IntType& canon_km) const noexcept {
        int p = part_of(canon_km);
        const uint32_t* ptr = parts[static_cast<size_t>(p)].find(canon_km);
        return ptr ? *ptr : 0u;
    }

    inline void flush_bucket(int p, const std::vector<IntType>& bucket) {
        if (bucket.empty()) return;
        SpinLockGuard g(locks[static_cast<size_t>(p)]);
        auto& mp = parts[static_cast<size_t>(p)];
        for (const auto& km : bucket) {
            mp.add_sat(km, 1u);
        }
    }

    // Parallel batch ingestion; splits on N / non-ACGT bases without dropping reads
    void ingest_batch(const std::vector<std::string>& reads) {
        int n = static_cast<int>(reads.size());
        if (n == 0) return;
        constexpr size_t BUCKET_FLUSH = 64;

        #pragma omp parallel num_threads(threads)
        {
            std::array<std::vector<IntType>, NUM_PARTS> local;
            for (int p = 0; p < NUM_PARTS; ++p) local[static_cast<size_t>(p)].reserve(BUCKET_FLUSH);

            #pragma omp for schedule(dynamic, 256)
            for (int r = 0; r < n; ++r) {
                const std::string& s = reads[static_cast<size_t>(r)];
                const size_t L = s.size();
                if (L < static_cast<size_t>(k)) continue;

                IntType curr = codec.zero();
                int valid = 0;
                for (size_t i = 0; i < L; ++i) {
                    uint8_t b = char_to_2bit(s[i]);
                    if (b == 0xFF) {
                        curr = codec.zero();
                        valid = 0;
                        continue;
                    }
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid >= k) {
                        IntType ck = codec.canonical(curr);
                        int p = part_of(ck);
                        auto& bkt = local[static_cast<size_t>(p)];
                        bkt.push_back(ck);
                        if (bkt.size() >= BUCKET_FLUSH) {
                            flush_bucket(p, bkt);
                            bkt.clear();
                        }
                    }
                }
            }
            for (int p = 0; p < NUM_PARTS; ++p) {
                if (!local[static_cast<size_t>(p)].empty()) {
                    flush_bucket(p, local[static_cast<size_t>(p)]);
                }
            }
        }
    }

    // Stream R1 (+ optional R2) into canonical table
    size_t ingest_fastq_files(const std::string& fq1, const std::string& fq2, size_t max_pairs = 0) {
        FastqFileReader r1(fq1);
        bool has_r2 = (!fq2.empty() && fq2 != "-");
        FastqFileReader r2(has_r2 ? fq2 : "");
        if (!r1.is_open()) return 0;

        constexpr size_t BATCH_SIZE = 16384;
        std::vector<std::string> batch;
        batch.reserve(BATCH_SIZE);
        std::string s1, s2;
        size_t pairs = 0;

        while (true) {
            if (max_pairs > 0 && pairs >= max_pairs) break;
            bool ok1 = r1.next_seq(s1);
            bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
            if (!ok1 && !ok2) break;
            pairs++;
            if (ok1 && s1.size() >= static_cast<size_t>(k)) batch.push_back(std::move(s1));
            if (ok2 && s2.size() >= static_cast<size_t>(k)) batch.push_back(std::move(s2));
            if (batch.size() >= BATCH_SIZE) {
                ingest_batch(batch);
                batch.clear();
            }
        }
        if (!batch.empty()) {
            ingest_batch(batch);
            batch.clear();
        }
        return pairs;
    }

    // Zero-I/O single parallel region ingestion directly from ReadPairPool
    size_t ingest_pool(const ReadPairPool& pool) {
        if (!pool.loaded || pool.r1.empty()) return 0;
        const size_t n = pool.r1.size();
        const bool has_r2 = pool.has_r2 && (pool.r2.size() == n);
        constexpr size_t BUCKET_FLUSH = 64;

        #pragma omp parallel num_threads(threads)
        {
            std::array<std::vector<IntType>, NUM_PARTS> local;
            for (int p = 0; p < NUM_PARTS; ++p) local[static_cast<size_t>(p)].reserve(BUCKET_FLUSH);

            auto push_seq = [&](const std::string& s) {
                const size_t L = s.size();
                if (L < static_cast<size_t>(k)) return;
                IntType curr = codec.zero();
                int valid = 0;
                for (size_t i = 0; i < L; ++i) {
                    uint8_t b = char_to_2bit(s[i]);
                    if (b == 0xFF) {
                        curr = codec.zero();
                        valid = 0;
                        continue;
                    }
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid >= k) {
                        IntType ck = codec.canonical(curr);
                        int p = part_of(ck);
                        auto& bkt = local[static_cast<size_t>(p)];
                        bkt.push_back(ck);
                        if (bkt.size() >= BUCKET_FLUSH) {
                            flush_bucket(p, bkt);
                            bkt.clear();
                        }
                    }
                }
            };

            #pragma omp for schedule(static, 1024)
            for (size_t r = 0; r < n; ++r) {
                push_seq(pool.r1[r]);
                if (has_r2) push_seq(pool.r2[r]);
            }
            for (int p = 0; p < NUM_PARTS; ++p) {
                if (!local[static_cast<size_t>(p)].empty()) {
                    flush_bucket(p, local[static_cast<size_t>(p)]);
                }
            }
        }
        return pool.total_pairs;
    }

    // Inject prior unitigs purely as topological continuity floor (raise to min_cov only).
    // Never inflates coverage of already-solid / repeat k-mers!
    size_t inject_prior_unitigs(
        const std::vector<Unitig>& priors,
        int prev_k,
        uint32_t min_cov,
        double prior_min_cov
    ) {
        size_t raised = 0;
        const size_t min_len = static_cast<size_t>(std::max(prev_k + 15, k));
        for (const auto& u : priors) {
            if (!u.active) continue;
            if (u.cov < prior_min_cov) continue;
            if (u.seq.size() < min_len && !u.is_circular) continue;

            // For circular prior unitigs, wrap around k-1 bp to preserve seam k-mers
            std::string work;
            std::string_view sv;
            if (u.is_circular && static_cast<int>(u.seq.size()) >= k) {
                work = u.seq;
                work.append(u.seq.data(), static_cast<size_t>(k - 1));
                sv = work;
            } else {
                sv = u.seq;
            }
            if (sv.size() < static_cast<size_t>(k)) continue;

            IntType curr = codec.zero();
            int valid = 0;
            for (size_t i = 0; i < sv.size(); ++i) {
                uint8_t b = char_to_2bit(sv[i]);
                if (b == 0xFF) {
                    curr = codec.zero();
                    valid = 0;
                    continue;
                }
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid >= k) {
                    IntType ck = codec.canonical(curr);
                    int p = part_of(ck);
                    auto& mp = parts[static_cast<size_t>(p)];
                    uint32_t* existing = mp.find(ck);
                    if (!existing || *existing < min_cov) {
                        mp.raise_min(ck, min_cov);
                        raised++;
                    }
                }
            }
        }
        return raised;
    }

    // Build canonical k-mer frequency histogram H[1..255]
    std::array<uint64_t, 256> build_histogram() const {
        std::array<uint64_t, 256> global_hist{};
        #pragma omp parallel num_threads(threads)
        {
            std::array<uint64_t, 256> local_hist{};
            #pragma omp for schedule(static)
            for (int p = 0; p < NUM_PARTS; ++p) {
                parts[static_cast<size_t>(p)].for_each([&](const IntType&, uint32_t c) {
                    if (c == 0) return;
                    size_t bin = (c >= 255u) ? 255u : static_cast<size_t>(c);
                    local_hist[bin]++;
                });
            }
            #pragma omp critical
            {
                for (int i = 1; i < 256; ++i) {
                    global_hist[static_cast<size_t>(i)] += local_hist[static_cast<size_t>(i)];
                }
            }
        }
        return global_hist;
    }

    size_t total_entries() const noexcept {
        size_t s = 0;
        for (int p = 0; p < NUM_PARTS; ++p) s += parts[static_cast<size_t>(p)].size();
        return s;
    }

    // Strict bidirected non-branching compacted unitig extraction
    // Explicitly extracts isolated cycles with is_circular = true
    std::vector<Unitig> extract_compacted_unitigs(uint32_t min_cov) const {
        std::vector<Unitig> out;
        if (k < 2) return out;

        // Collect all solid canonical k-mers deterministically
        std::vector<IntType> solid;
        size_t est_solid = 0;
        for (int p = 0; p < NUM_PARTS; ++p) {
            parts[static_cast<size_t>(p)].for_each([&](const IntType&, uint32_t c) {
                if (c >= min_cov) est_solid++;
            });
        }
        if (est_solid == 0) return out;
        solid.reserve(est_solid);
        for (int p = 0; p < NUM_PARTS; ++p) {
            parts[static_cast<size_t>(p)].for_each([&](const IntType& ck, uint32_t c) {
                if (c >= min_cov) solid.push_back(ck);
            });
        }

        // Visited set over canonical k-mers
        FlatRobinHoodMap<IntType, uint8_t> visited(est_solid + 16, 0.75f);

        auto is_solid = [&](const IntType& oriented_km) -> bool {
            return get_count(codec.canonical(oriented_km)) >= min_cov;
        };

        auto is_palindrome_k1 = [&](const IntType& k1) -> bool {
            return k1 == codec.rev_comp_k1(k1);
        };

        auto next_unique_out = [&](const IntType& curr_edge, IntType& out_edge) -> bool {
            IntType v = codec.suffix_k1(curr_edge);
            if (is_palindrome_k1(v)) return false; // hairpin boundary
            // Check in-degree of v == 1: edges ending with v = (b << 2(k-1)) | v
            IntType v_in_base = codec.shift_left(curr_edge, 0);
            int in_deg = 0;
            for (uint8_t b = 0; b < 4; ++b) {
                IntType cand_in = codec.shift_right(v_in_base, b);
                if (is_solid(cand_in)) in_deg++;
            }
            if (in_deg != 1) return false;
            // Check out-degree of v == 1: edges starting with v = (v << 2) | b
            int out_deg = 0;
            IntType saved = codec.zero();
            for (uint8_t b = 0; b < 4; ++b) {
                IntType cand_out = codec.shift_left(curr_edge, b);
                if (is_solid(cand_out)) {
                    out_deg++;
                    saved = cand_out;
                }
            }
            if (out_deg != 1) return false;
            // Avoid self-reverse-complement reversal
            if (saved == codec.rev_comp(curr_edge)) return false;
            out_edge = saved;
            return true;
        };

        auto prev_unique_in = [&](const IntType& curr_edge, IntType& in_edge) -> bool {
            IntType u = codec.prefix_k1(curr_edge);
            if (is_palindrome_k1(u)) return false;
            // Check out-degree of u == 1: edges starting with u = (u << 2) | b
            IntType u_out_base = codec.shift_right(curr_edge, 0);
            int out_deg = 0;
            for (uint8_t b = 0; b < 4; ++b) {
                IntType cand_out = codec.shift_left(u_out_base, b);
                if (is_solid(cand_out)) out_deg++;
            }
            if (out_deg != 1) return false;
            // Check in-degree of u == 1: edges ending with u = (b << 2(k-1)) | u
            int in_deg = 0;
            IntType saved = codec.zero();
            for (uint8_t b = 0; b < 4; ++b) {
                IntType cand_in = codec.shift_right(curr_edge, b);
                if (is_solid(cand_in)) {
                    in_deg++;
                    saved = cand_in;
                }
            }
            if (in_deg != 1) return false;
            if (saved == codec.rev_comp(curr_edge)) return false;
            in_edge = saved;
            return true;
        };

        std::vector<IntType> right_edges;
        std::vector<IntType> left_edges;
        std::vector<IntType> full_edges;

        uint32_t next_id = 1;
        for (const auto& seed_ck : solid) {
            if (visited.find(seed_ck) != nullptr) continue;

            right_edges.clear();
            left_edges.clear();
            full_edges.clear();

            IntType seed = seed_ck;
            IntType seed_rc = codec.rev_comp(seed);
            bool is_cycle = false;

            // Mark seed visited temporarily via path check
            IntType curr = seed;
            while (true) {
                IntType nxt = codec.zero();
                if (!next_unique_out(curr, nxt)) break;
                if (nxt == seed) {
                    is_cycle = true;
                    break;
                }
                IntType nxt_ck = codec.canonical(nxt);
                if (nxt_ck == seed_ck) {
                    // Reached reverse complement of seed (self-RC hairpin loop): stop
                    break;
                }
                if (visited.find(nxt_ck) != nullptr) break;
                if (nxt == curr) {
                    is_cycle = true;
                    break;
                }
                // Check self-loop within right_edges (prevent infinite loop)
                if (!right_edges.empty() && nxt_ck == codec.canonical(right_edges.back())) break;
                right_edges.push_back(nxt);
                curr = nxt;
                // Safety guard: mark via visited after finalizing (or check count <= solid.size())
                if (right_edges.size() > solid.size() + 2) break;
            }

            if (!is_cycle) {
                curr = seed;
                while (true) {
                    IntType prv = codec.zero();
                    if (!prev_unique_in(curr, prv)) break;
                    if (prv == seed) {
                        is_cycle = true;
                        break;
                    }
                    IntType prv_ck = codec.canonical(prv);
                    if (prv_ck == seed_ck) break;
                    if (visited.find(prv_ck) != nullptr) break;
                    if (prv == curr) {
                        is_cycle = true;
                        break;
                    }
                    if (!left_edges.empty() && prv_ck == codec.canonical(left_edges.back())) break;
                    left_edges.push_back(prv);
                    curr = prv;
                    if (left_edges.size() > solid.size() + 2) break;
                }
            }

            // Assemble ordered edge sequence
            full_edges.reserve(left_edges.size() + 1 + right_edges.size());
            for (int i = static_cast<int>(left_edges.size()) - 1; i >= 0; --i) {
                full_edges.push_back(left_edges[static_cast<size_t>(i)]);
            }
            full_edges.push_back(seed);
            for (const auto& e : right_edges) full_edges.push_back(e);

            // Deduplicate if a reverse-complement palindrome closed on itself
            std::vector<IntType> clean_edges;
            clean_edges.reserve(full_edges.size());
            for (const auto& e : full_edges) {
                IntType ck = codec.canonical(e);
                if (visited.find(ck) == nullptr) {
                    visited.set(ck, 1u);
                    clean_edges.push_back(e);
                }
            }
            if (clean_edges.empty()) continue;

            // Verify true isolated cycle connectivity (minimum 500 bp to exclude short tandem repeat loops)
            if (is_cycle && clean_edges.size() >= 1) {
                IntType first_e = clean_edges.front();
                IntType last_e = clean_edges.back();
                if (codec.suffix_k1(last_e) != codec.prefix_k1(first_e)) {
                    is_cycle = false;
                }
                if (first_e == seed_rc && clean_edges.size() == 1) {
                    is_cycle = false;
                }
                if (clean_edges.size() < 500) {
                    is_cycle = false;
                }
            }

            // Decode sequence
            std::string seq;
            if (is_cycle) {
                // For a cycle of M edges (k-mers), circular genome length is exactly M bp!
                seq.reserve(clean_edges.size());
                for (const auto& e : clean_edges) {
                    seq.push_back(bit2_to_char(codec.first_base(e)));
                }
            } else {
                seq = codec.decode(clean_edges[0]);
                seq.reserve(static_cast<size_t>(k) + clean_edges.size() - 1);
                for (size_t i = 1; i < clean_edges.size(); ++i) {
                    seq.push_back(bit2_to_char(codec.last_base(clean_edges[i])));
                }
            }

            // Compute exact mean k-mer coverage (trim 1 edge at each end if linear and >= 3 k-mers)
            double cov_sum = 0.0;
            size_t cov_n = 0;
            if (!is_cycle && clean_edges.size() >= 3) {
                for (size_t i = 1; i + 1 < clean_edges.size(); ++i) {
                    cov_sum += static_cast<double>(get_count(codec.canonical(clean_edges[i])));
                    cov_n++;
                }
            } else {
                for (const auto& e : clean_edges) {
                    cov_sum += static_cast<double>(get_count(codec.canonical(e)));
                    cov_n++;
                }
            }
            double avg_cov = (cov_n > 0) ? (cov_sum / static_cast<double>(cov_n)) : static_cast<double>(min_cov);

            Unitig u;
            u.id = next_id++;
            u.seq = std::move(seq);
            u.cov = avg_cov;
            u.is_circular = is_cycle;
            u.active = true;
            out.push_back(std::move(u));
        }

        return out;
    }
};

// Banded Levenshtein edit distance for Bubble similarity check
inline int banded_edit_distance(std::string_view a, std::string_view b, int max_band) {
    int n = static_cast<int>(a.size());
    int m = static_cast<int>(b.size());
    if (std::abs(n - m) > max_band) return max_band + 1;
    if (n == 0) return m;
    if (m == 0) return n;

    const int INF = max_band + 10000;
    std::vector<int> prev(static_cast<size_t>(m + 1), INF);
    std::vector<int> curr(static_cast<size_t>(m + 1), INF);
    for (int j = 0; j <= std::min(m, max_band); ++j) prev[static_cast<size_t>(j)] = j;

    for (int i = 1; i <= n; ++i) {
        int j_start = std::max(0, i - max_band);
        int j_end = std::min(m, i + max_band);
        std::fill(curr.begin() + j_start, curr.begin() + j_end + 1, INF);
        if (j_start == 0) curr[0] = i;
        int row_min = INF;
        for (int j = std::max(1, j_start); j <= j_end; ++j) {
            int cost = (a[static_cast<size_t>(i - 1)] == b[static_cast<size_t>(j - 1)]) ? 0 : 1;
            int val = prev[static_cast<size_t>(j - 1)] + cost;
            if (prev[static_cast<size_t>(j)] + 1 < val) val = prev[static_cast<size_t>(j)] + 1;
            if (curr[static_cast<size_t>(j - 1)] + 1 < val) val = curr[static_cast<size_t>(j - 1)] + 1;
            curr[static_cast<size_t>(j)] = val;
            if (val < row_min) row_min = val;
        }
        if (row_min > max_band) return max_band + 1;
        prev.swap(curr);
    }
    return prev[static_cast<size_t>(m)];
}

// Oriented edge endpoint: node u, dir 0 = forward seq(u), dir 1 = rc(seq(u))
struct OrientNode {
    uint32_t u = 0;
    uint8_t dir = 0; // 0 or 1
    bool operator==(const OrientNode& o) const noexcept { return u == o.u && dir == o.dir; }
    bool operator!=(const OrientNode& o) const noexcept { return !(*this == o); }
    inline OrientNode rc() const noexcept { return {u, static_cast<uint8_t>(1u - dir)}; }
};

struct RepeatNodeReport {
    uint32_t unitig_id = 0;
    size_t length = 0;
    int in_deg = 0;
    int out_deg = 0;
    bool resolved = false;
    std::string reason;
    int supporting_pairs = 0;
};

struct RepeatReport {
    std::string status = "FULLY_RESOLVABLE";
    bool insert_estimated = false;
    double insert_mean = 0.0;
    double insert_std = 0.0;
    size_t n_unique_kmers = 0;
    size_t n_mapped_pairs = 0;
    size_t n_spanning_pairs = 0;
    int n_repeat_nodes = 0;
    int n_resolved_repeats = 0;
    int n_unresolved_repeats = 0;
    std::vector<RepeatNodeReport> nodes;
};

// Bidirected Unitig Graph with iterative simplification and FR repeat resolution
class BidirectedUnitigGraph {
public:
    int k = 31;
    int overlap = 30;
    std::vector<Unitig> nodes;
    // out_adj[u * 2 + dir] = list of target OrientNodes reached from the 3' end of (u, dir)
    // Duality invariant: (u, du) -> (v, dv)  iff  (v, 1-dv) -> (u, 1-du)
    std::vector<std::vector<OrientNode>> out_adj;

    explicit BidirectedUnitigGraph(int k_val) : k(k_val), overlap(k_val - 1) {}

    inline size_t idx_of(OrientNode n) const noexcept {
        return static_cast<size_t>(n.u) * 2u + static_cast<size_t>(n.dir);
    }

    inline std::vector<OrientNode>& outs(OrientNode n) noexcept {
        return out_adj[idx_of(n)];
    }

    inline const std::vector<OrientNode>& outs(OrientNode n) const noexcept {
        return out_adj[idx_of(n)];
    }

    // In-neighbors of (u, dir) are rc of out-neighbors of (u, 1 - dir)
    inline std::vector<OrientNode> ins(OrientNode n) const {
        const auto& r_outs = outs(n.rc());
        std::vector<OrientNode> res;
        res.reserve(r_outs.size());
        for (const auto& t : r_outs) res.push_back(t.rc());
        return res;
    }

    inline int out_deg(OrientNode n) const noexcept { return static_cast<int>(outs(n).size()); }
    inline int in_deg(OrientNode n) const noexcept { return static_cast<int>(outs(n.rc()).size()); }

    inline bool has_edge(OrientNode a, OrientNode b) const noexcept {
        const auto& v = outs(a);
        return std::find(v.begin(), v.end(), b) != v.end();
    }

    inline void add_edge(OrientNode a, OrientNode b) {
        if (!has_edge(a, b)) outs(a).push_back(b);
        OrientNode br = b.rc();
        OrientNode ar = a.rc();
        if (!has_edge(br, ar)) outs(br).push_back(ar);
    }

    inline void remove_edge(OrientNode a, OrientNode b) {
        auto erase_one = [](std::vector<OrientNode>& vec, OrientNode target) {
            auto it = std::find(vec.begin(), vec.end(), target);
            if (it != vec.end()) vec.erase(it);
        };
        erase_one(outs(a), b);
        erase_one(outs(b.rc()), a.rc());
    }

    inline void deactivate_node(uint32_t u) {
        if (!nodes[u].active) return;
        for (uint8_t d = 0; d < 2; ++d) {
            OrientNode n{u, d};
            auto copy_outs = outs(n);
            for (const auto& t : copy_outs) remove_edge(n, t);
        }
        nodes[u].active = false;
        nodes[u].seq.clear();
    }

    inline std::string orient_seq(OrientNode n) const {
        return (n.dir == 0) ? nodes[n.u].seq : rev_comp_str(nodes[n.u].seq);
    }

    // Build exact (k-1)-mer overlap graph from extracted unitigs
    void build_from_unitigs(std::vector<Unitig> unitigs) {
        nodes = std::move(unitigs);
        for (uint32_t i = 0; i < static_cast<uint32_t>(nodes.size()); ++i) {
            nodes[i].id = i;
        }
        out_adj.assign(nodes.size() * 2u, {});
        if (overlap <= 0 || nodes.empty()) return;

        // Exact (k-1)-mer key via uint256_kmer (supports k <= 128, zero collision)
        KmerCodec<uint256_kmer> k1_codec(overlap);
        std::unordered_map<std::string, std::vector<OrientNode>> starts;
        starts.reserve(nodes.size() * 2u + 16);

        auto get_start_k1 = [&](OrientNode n, std::string& buf) -> bool {
            const auto& s = nodes[n.u].seq;
            if (static_cast<int>(s.size()) < overlap) return false;
            if (n.dir == 0) {
                buf.assign(s.data(), static_cast<size_t>(overlap));
            } else {
                buf = rev_comp_str(std::string_view(s.data() + s.size() - overlap, static_cast<size_t>(overlap)));
            }
            return true;
        };

        auto get_end_k1 = [&](OrientNode n, std::string& buf) -> bool {
            const auto& s = nodes[n.u].seq;
            if (static_cast<int>(s.size()) < overlap) return false;
            if (n.dir == 0) {
                buf.assign(s.data() + s.size() - overlap, static_cast<size_t>(overlap));
            } else {
                buf = rev_comp_str(std::string_view(s.data(), static_cast<size_t>(overlap)));
            }
            return true;
        };
        (void)k1_codec;

        std::string key_buf;
        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode n{u, d};
                if (get_start_k1(n, key_buf)) {
                    starts[key_buf].push_back(n);
                }
            }
        }

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            for (uint8_t d = 0; d < 2; ++d) {
                OrientNode n{u, d};
                if (!get_end_k1(n, key_buf)) continue;
                auto it = starts.find(key_buf);
                if (it == starts.end()) continue;
                for (const auto& tgt : it->second) {
                    if (tgt == n.rc()) continue; // skip hairpin backtrack
                    add_edge(n, tgt);
                }
            }
        }
    }

    // Lossless linear path contraction (also closes newly formed isolated cycles)
    size_t contract_linear_paths() {
        size_t merges = 0;
        bool changed = true;
        while (changed) {
            changed = false;
            // First check isolated single-node self-loops -> mark circular
            for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                if (!nodes[u].active || nodes[u].is_circular) continue;
                OrientNode fwd{u, 0};
                if (out_deg(fwd) == 1 && in_deg(fwd) == 1 && outs(fwd)[0] == fwd) {
                    if (static_cast<int>(nodes[u].seq.size()) > overlap) {
                        std::string tail_ol = nodes[u].seq.substr(nodes[u].seq.size() - overlap);
                        std::string head_ol = nodes[u].seq.substr(0, static_cast<size_t>(overlap));
                        if (tail_ol == head_ol) {
                            size_t circ_len = nodes[u].seq.size() - static_cast<size_t>(overlap);
                            remove_edge(fwd, fwd);
                            nodes[u].seq.resize(circ_len);
                            if (circ_len >= 500) {
                                nodes[u].is_circular = true;
                            }
                            merges++;
                            changed = true;
                        }
                    }
                }
            }

            // Merge linear pairs (u, du) -> (v, dv)
            for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                if (!nodes[u].active || nodes[u].is_circular) continue;
                for (uint8_t du = 0; du < 2; ++du) {
                    OrientNode a{u, du};
                    if (out_deg(a) != 1) continue;
                    OrientNode b = outs(a)[0];
                    if (b.u == u || !nodes[b.u].active || nodes[b.u].is_circular) continue;
                    if (in_deg(b) != 1) continue;

                    // Merge sequence: orient_seq(a) + orient_seq(b)[overlap..]
                    std::string sa = orient_seq(a);
                    std::string sb = orient_seq(b);
                    if (static_cast<int>(sb.size()) < overlap) continue;

                    // Weighted coverage by k-mer count
                    double wa = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(sa.size()) - overlap));
                    double wb = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(sb.size()) - overlap));
                    double merged_cov = (nodes[u].cov * wa + nodes[b.u].cov * wb) / (wa + wb);

                    std::string merged_seq = sa;
                    merged_seq.append(sb.data() + overlap, sb.size() - static_cast<size_t>(overlap));

                    // Save neighborhood before rewiring
                    auto a_ins = ins(a);
                    auto b_outs = outs(b);

                    // Remove edge a -> b and disconnect a, b temporarily
                    remove_edge(a, b);
                    for (const auto& p : a_ins) remove_edge(p, a);
                    for (const auto& q : b_outs) remove_edge(b, q);

                    // Check if merging closed a pure cycle (b_outs contains a)
                    bool closed_cycle = false;
                    if (b_outs.size() == 1 && b_outs[0] == a && a_ins.size() == 1 && a_ins[0] == b) {
                        closed_cycle = true;
                    }

                    // Store result into node u with canonical dir=0
                    nodes[u].seq = std::move(merged_seq);
                    nodes[u].cov = merged_cov;
                    nodes[b.u].active = false;
                    nodes[b.u].seq.clear();

                    if (closed_cycle && static_cast<int>(nodes[u].seq.size()) > overlap) {
                        size_t circ_len = nodes[u].seq.size() - static_cast<size_t>(overlap);
                        nodes[u].seq.resize(circ_len);
                        if (circ_len >= 500) {
                            nodes[u].is_circular = true;
                        }
                    } else {
                        OrientNode new_a{u, 0};
                        for (const auto& p : a_ins) {
                            OrientNode np = (p.u == b.u) ? new_a : p;
                            add_edge(np, new_a);
                        }
                        for (const auto& q : b_outs) {
                            OrientNode nq = (q.u == b.u) ? new_a : q;
                            add_edge(new_a, nq);
                        }
                    }

                    merges++;
                    changed = true;
                    break;
                }
                if (changed) break;
            }
        }
        return merges;
    }

    // Iterative dead-end tip clipping
    size_t clip_tips(const std::string& mode) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        double tip_ratio = is_meta ? 0.30 : 0.50;
        size_t max_tip_len = static_cast<size_t>(std::max(2 * k + 20, 150));
        size_t clipped = 0;

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            if (nodes[u].seq.size() >= max_tip_len) continue;

            OrientNode fwd{u, 0};
            int dl = in_deg(fwd);
            int dr = out_deg(fwd);
            // Must be dead-end on exactly one side
            if (!((dl == 0 && dr > 0) || (dr == 0 && dl > 0))) continue;

            double max_sib_cov = 0.0;
            bool has_sibling = false;
            if (dl == 0 && dr > 0) {
                for (const auto& tgt : outs(fwd)) {
                    for (const auto& sib : ins(tgt)) {
                        if (sib.u == u || !nodes[sib.u].active) continue;
                        has_sibling = true;
                        if (nodes[sib.u].cov > max_sib_cov) max_sib_cov = nodes[sib.u].cov;
                    }
                }
            } else {
                for (const auto& src : ins(fwd)) {
                    for (const auto& sib : outs(src)) {
                        if (sib.u == u || !nodes[sib.u].active) continue;
                        has_sibling = true;
                        if (nodes[sib.u].cov > max_sib_cov) max_sib_cov = nodes[sib.u].cov;
                    }
                }
            }

            if (!has_sibling) continue;
            double c = nodes[u].cov;
            bool is_err_tip = (c <= 1.5) || (c <= 2.1 && max_sib_cov >= 5.0);
            bool is_low_ratio_tip = (max_sib_cov > 0.0 && c < tip_ratio * max_sib_cov);
            if (is_err_tip || is_low_ratio_tip) {
                deactivate_node(u);
                clipped++;
            }
        }
        if (clipped > 0) contract_linear_paths();
        return clipped;
    }

    // Substrain-safe Bubble Popping (1-node and 2-node parallel bubbles)
    size_t pop_bubbles(const std::string& mode) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        size_t popped = 0;

        struct BranchPath {
            std::vector<OrientNode> mids;
            OrientNode target{};
            std::string full_seq;
            double avg_cov = 0.0;
            bool valid = false;
        };

        auto collect_branches = [&](OrientNode src) -> std::vector<BranchPath> {
            std::vector<BranchPath> branches;
            for (const auto& a : outs(src)) {
                if (!nodes[a.u].active || nodes[a.u].is_circular) continue;
                if (in_deg(a) != 1 || out_deg(a) != 1) continue;
                if (a.u == src.u) continue;
                OrientNode t1 = outs(a)[0];
                if (t1.u != a.u && t1.u != src.u) {
                    BranchPath bp;
                    bp.mids = {a};
                    bp.target = t1;
                    bp.full_seq = orient_seq(a);
                    bp.avg_cov = nodes[a.u].cov;
                    bp.valid = true;
                    branches.push_back(std::move(bp));
                }
                // Optional 2-node branch check (if short)
                if (nodes[t1.u].active && !nodes[t1.u].is_circular &&
                    in_deg(t1) == 1 && out_deg(t1) == 1 &&
                    nodes[a.u].seq.size() + nodes[t1.u].seq.size() <= 800 &&
                    t1.u != a.u && t1.u != src.u) {
                    OrientNode t2 = outs(t1)[0];
                    if (t2.u != t1.u && t2.u != a.u && t2.u != src.u) {
                        std::string s1 = orient_seq(a);
                        std::string s2 = orient_seq(t1);
                        if (static_cast<int>(s2.size()) >= overlap) {
                            BranchPath bp;
                            bp.mids = {a, t1};
                            bp.target = t2;
                            bp.full_seq = s1 + s2.substr(static_cast<size_t>(overlap));
                            double w1 = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(s1.size()) - overlap));
                            double w2 = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(s2.size()) - overlap));
                            bp.avg_cov = (nodes[a.u].cov * w1 + nodes[t1.u].cov * w2) / (w1 + w2);
                            bp.valid = true;
                            branches.push_back(std::move(bp));
                        }
                    }
                }
            }
            return branches;
        };

        auto shares_node = [](const BranchPath& p1, const BranchPath& p2) -> bool {
            for (const auto& m1 : p1.mids) {
                for (const auto& m2 : p2.mids) {
                    if (m1.u == m2.u) return true;
                }
            }
            return false;
        };

        for (uint32_t su = 0; su < static_cast<uint32_t>(nodes.size()); ++su) {
            if (!nodes[su].active || nodes[su].is_circular) continue;
            for (uint8_t sd = 0; sd < 2; ++sd) {
                OrientNode src{su, sd};
                if (out_deg(src) < 2) continue;
                auto branches = collect_branches(src);
                if (branches.size() < 2) continue;

                // Sort descending by coverage
                std::sort(branches.begin(), branches.end(), [](const BranchPath& x, const BranchPath& y) {
                    if (x.avg_cov != y.avg_cov) return x.avg_cov > y.avg_cov;
                    return x.full_seq.size() > y.full_seq.size();
                });

                bool any_removed = false;
                for (size_t i = 0; i < branches.size(); ++i) {
                    if (!branches[i].valid) continue;
                    bool hi_alive = true;
                    for (const auto& m : branches[i].mids) {
                        if (!nodes[m.u].active) { hi_alive = false; break; }
                    }
                    if (!hi_alive) continue;

                    for (size_t j = i + 1; j < branches.size(); ++j) {
                        if (!branches[j].valid) continue;
                        if (branches[i].target != branches[j].target) continue;
                        if (shares_node(branches[i], branches[j])) continue;
                        bool lo_alive = true;
                        for (const auto& m : branches[j].mids) {
                            if (!nodes[m.u].active) { lo_alive = false; break; }
                        }
                        if (!lo_alive) continue;

                        const std::string& s_hi = branches[i].full_seq;
                        const std::string& s_lo = branches[j].full_seq;
                        size_t max_l = std::max(s_hi.size(), s_lo.size());
                        size_t min_l = std::min(s_hi.size(), s_lo.size());
                        if (max_l == 0) continue;
                        int len_diff = static_cast<int>(max_l - min_l);
                        int max_diff = std::max(6, static_cast<int>(0.05 * static_cast<double>(max_l)));
                        if (len_diff > max_diff) continue;

                        int max_ed = std::max(1, static_cast<int>(std::floor(0.08 * static_cast<double>(max_l))));
                        int band = std::min(max_ed, std::max(6, len_diff + 4));
                        int ed = banded_edit_distance(s_hi, s_lo, band);
                        if (ed > max_ed) continue;
                        double identity = 1.0 - static_cast<double>(ed) / static_cast<double>(max_l);
                        if (identity < 0.92) continue;

                        double hi_cov = branches[i].avg_cov;
                        double lo_cov = branches[j].avg_cov;
                        double ratio = (hi_cov > 0.0) ? (lo_cov / hi_cov) : 1.0;

                        bool should_pop = false;
                        if (!is_meta) {
                            // Isolate mode: pop lower coverage bubble branch and transfer coverage
                            should_pop = true;
                        } else {
                            // Metagenome mode: strictly preserve 98.8% homologous substrains!
                            // Only pop obvious sequencing errors.
                            if (ratio < 0.15 || (ed <= 1 && lo_cov <= 3.0)) {
                                should_pop = true;
                            }
                        }

                        if (should_pop) {
                            // Transfer coverage to high-coverage branch (isolate & error bubbles)
                            if (ratio < 0.85) {
                                for (const auto& m : branches[i].mids) {
                                    nodes[m.u].cov += lo_cov;
                                }
                                branches[i].avg_cov += lo_cov;
                            }
                            for (const auto& m : branches[j].mids) {
                                deactivate_node(m.u);
                            }
                            branches[j].valid = false;
                            popped++;
                            any_removed = true;
                        }
                    }
                }
                if (any_removed) {
                    contract_linear_paths();
                    break;
                }
            }
        }
        return popped;
    }

    // Remove low-coverage chimeric weak bridge unitigs
    size_t remove_weak_bridges(const std::string& mode) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        size_t removed = 0;
        size_t max_bridge_len = static_cast<size_t>(2 * k);

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            if (nodes[u].seq.size() >= max_bridge_len) continue;
            OrientNode fwd{u, 0};
            auto l_ns = ins(fwd);
            auto r_ns = outs(fwd);
            if (l_ns.empty() || r_ns.empty()) continue;

            double l_max = 0.0, r_max = 0.0;
            for (const auto& ln : l_ns) {
                if (ln.u != u && nodes[ln.u].active) l_max = std::max(l_max, nodes[ln.u].cov);
            }
            for (const auto& rn : r_ns) {
                if (rn.u != u && nodes[rn.u].active) r_max = std::max(r_max, nodes[rn.u].cov);
            }
            double ref_cov = std::min(l_max, r_max);
            double c = nodes[u].cov;

            bool is_weak = false;
            if (!is_meta) {
                if (c <= 2.5 && ref_cov >= 15.0 && c < 0.08 * ref_cov) is_weak = true;
            } else {
                if (c <= 2.0 && ref_cov >= 25.0 && c < 0.05 * ref_cov) is_weak = true;
            }
            if (is_weak) {
                deactivate_node(u);
                removed++;
            }
        }
        if (removed > 0) contract_linear_paths();
        return removed;
    }

    size_t simplify_until_converged(const std::string& mode, int max_iters = 8) {
        size_t total_ops = 0;
        for (int it = 0; it < max_iters; ++it) {
            size_t ops = 0;
            ops += contract_linear_paths();
            ops += clip_tips(mode);
            ops += pop_bubbles(mode);
            ops += remove_weak_bridges(mode);
            ops += contract_linear_paths();
            total_ops += ops;
            if (ops == 0) break;
        }
        return total_ops;
    }

    size_t clean_short_isolated_noise(const std::string& mode) {
        bool is_meta = (mode == "metagenome" || mode == "meta");
        size_t min_noise_len = static_cast<size_t>(std::max(k + 10, 120));
        double min_noise_cov = is_meta ? 3.0 : 4.0;
        size_t removed = 0;

        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode fwd{u, 0};
            if (in_deg(fwd) != 0 || out_deg(fwd) != 0) continue;
            if (nodes[u].seq.size() < min_noise_len && nodes[u].cov < min_noise_cov) {
                deactivate_node(u);
                removed++;
            }
        }
        return removed;
    }

    // Innovation 2: In-Graph FR Paired-End Local Repeat Resolver & Circularizer
    // Uses zero-I/O ReadPairPool when available, falls back to streaming otherwise.
    // Phase A: exact 1-hop repeat node unrolling; Phase B: path-aware multi-hop bridge unrolling.
    RepeatReport resolve_repeats_with_pe(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        int threads,
        const ReadPairPool* pool = nullptr
    ) {
        RepeatReport rep;
        bool use_pool = (pool != nullptr && pool->loaded && pool->has_r2 && pool->r1.size() == pool->r2.size());
        bool has_r2 = use_pool || (!fq2.empty() && fq2 != "-");

        // 1. Identify repeat branching nodes (in_deg >= 2 && out_deg >= 2)
        std::vector<uint32_t> repeat_ids;
        for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
            if (!nodes[u].active || nodes[u].is_circular) continue;
            OrientNode fwd{u, 0};
            if (in_deg(fwd) >= 2 && out_deg(fwd) >= 2) {
                repeat_ids.push_back(u);
            }
        }
        rep.n_repeat_nodes = static_cast<int>(repeat_ids.size());

        if (repeat_ids.empty()) {
            rep.status = "FULLY_RESOLVABLE";
            return rep;
        }

        if (!has_r2) {
            rep.status = "IDENTIFIABILITY_LIMIT";
            rep.n_unresolved_repeats = static_cast<int>(repeat_ids.size());
            for (uint32_t ru : repeat_ids) {
                OrientNode fwd{ru, 0};
                rep.nodes.push_back({ru, nodes[ru].seq.size(), in_deg(fwd), out_deg(fwd), false, "single_end_no_pe_evidence", 0});
            }
            return rep;
        }

        // 2. Build STRICTLY UNIQUE (count == 1) canonical 25-mer index over all active unitigs
        constexpr int IK = 25;
        KmerCodec<uint64_t> ik_codec(IK);
        struct KmerLoc {
            uint32_t u = 0;
            uint32_t pos = 0;
            uint8_t is_rc = 0; // 0 = forward matches unitig +, 1 = forward matches unitig -
            uint8_t valid = 1; // 1 = unique, 0 = ambiguous (seen >= 2 times)
        };

        auto build_unique_index = [&](FlatRobinHoodMap<uint64_t, KmerLoc>& uniq_idx, std::vector<uint32_t>& uniq_cnt_per_node) -> size_t {
            size_t est_kmers = 0;
            for (const auto& nd : nodes) {
                if (nd.active && nd.seq.size() >= static_cast<size_t>(IK)) {
                    est_kmers += nd.seq.size() - IK + 1;
                }
            }
            uniq_idx = FlatRobinHoodMap<uint64_t, KmerLoc>(std::max<size_t>(1024, est_kmers + 64), 0.72f);
            uniq_cnt_per_node.assign(nodes.size(), 0u);

            for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                if (!nodes[u].active) continue;
                const std::string& s = nodes[u].seq;
                if (s.size() < static_cast<size_t>(IK)) continue;
                uint64_t curr = 0;
                int valid = 0;
                for (size_t i = 0; i < s.size(); ++i) {
                    uint8_t b = char_to_2bit(s[i]);
                    if (b == 0xFF) { curr = 0; valid = 0; continue; }
                    curr = ik_codec.shift_left(curr, b);
                    valid++;
                    if (valid >= IK) {
                        uint64_t rc = ik_codec.rev_comp(curr);
                        uint64_t ck = (curr < rc) ? curr : rc;
                        uint8_t is_rc = (curr < rc) ? 0u : 1u;
                        KmerLoc* ex = uniq_idx.find(ck);
                        if (ex == nullptr) {
                            uniq_idx.set(ck, KmerLoc{u, static_cast<uint32_t>(i + 1 - IK), is_rc, 1u});
                        } else {
                            ex->valid = 0u; // Strictly invalidate any k-mer appearing >= 2 times
                        }
                    }
                }
            }
            size_t n_uniq = 0;
            uniq_idx.for_each([&](uint64_t, const KmerLoc& loc) {
                if (loc.valid) {
                    n_uniq++;
                    if (loc.u < uniq_cnt_per_node.size()) uniq_cnt_per_node[loc.u]++;
                }
            });
            return n_uniq;
        };

        struct ReadHit {
            bool mapped = false;
            uint32_t u = 0;
            int64_t start_pos = 0;
            int64_t end_pos = 0;
            bool fwd_strand = true;
            int votes = 0;
        };

        auto map_read_with_idx = [&](const FlatRobinHoodMap<uint64_t, KmerLoc>& uniq_idx, std::string_view rseq) -> ReadHit {
            ReadHit best;
            const size_t L = rseq.size();
            if (L < static_cast<size_t>(IK)) return best;
            const size_t step = (L >= 100) ? 12 : 8;

            struct Vote {
                uint32_t u;
                bool fwd;
                int64_t start_est;
                int cnt;
            };
            std::vector<Vote> votes;
            votes.reserve(16);

            auto push_probe = [&](size_t pos) {
                uint64_t km = 0;
                if (!ik_codec.encode(rseq, pos, km)) return;
                uint64_t rc = ik_codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                uint8_t r_is_rc = (km < rc) ? 0u : 1u;
                const KmerLoc* loc = uniq_idx.find(ck);
                if (!loc || !loc->valid) return;

                bool fwd = (r_is_rc == loc->is_rc);
                int64_t start_est = fwd
                    ? (static_cast<int64_t>(loc->pos) - static_cast<int64_t>(pos))
                    : (static_cast<int64_t>(loc->pos) + static_cast<int64_t>(IK) + static_cast<int64_t>(pos) - static_cast<int64_t>(L));

                for (auto& v : votes) {
                    if (v.u == loc->u && v.fwd == fwd && std::llabs(v.start_est - start_est) <= 10) {
                        v.cnt++;
                        return;
                    }
                }
                votes.push_back({loc->u, fwd, start_est, 1});
            };

            for (size_t pos = 0; pos + IK <= L; pos += step) push_probe(pos);
            if ((L - IK) % step != 0) push_probe(L - IK);

            if (votes.empty()) return best;
            std::sort(votes.begin(), votes.end(), [](const Vote& a, const Vote& b) { return a.cnt > b.cnt; });
            if (votes.size() >= 2 && votes[0].u != votes[1].u && votes[1].cnt >= votes[0].cnt) {
                return best; // ambiguous
            }
            if (votes[0].cnt >= 2 || (votes.size() == 1 && votes[0].cnt == 1)) {
                best.mapped = true;
                best.u = votes[0].u;
                best.fwd_strand = votes[0].fwd;
                best.start_pos = votes[0].start_est;
                best.end_pos = votes[0].start_est + static_cast<int64_t>(L);
                best.votes = votes[0].cnt;
            }
            return best;
        };

        // Helper: scan all read pairs (from pool or files) and invoke parallel callback
        auto for_each_pair_mapped = [&](
            const FlatRobinHoodMap<uint64_t, KmerLoc>& uniq_idx,
            auto&& on_pair_hits
        ) {
            if (use_pool) {
                const size_t np = pool->r1.size();
                #pragma omp parallel num_threads(std::max(1, threads))
                {
                    #pragma omp for schedule(static, 512)
                    for (size_t i = 0; i < np; ++i) {
                        if (pool->r1[i].empty() || pool->r2[i].empty()) continue;
                        ReadHit h1 = map_read_with_idx(uniq_idx, pool->r1[i]);
                        if (!h1.mapped) continue;
                        ReadHit h2 = map_read_with_idx(uniq_idx, pool->r2[i]);
                        if (!h2.mapped) continue;
                        on_pair_hits(h1, h2);
                    }
                }
            } else {
                FastqFileReader r1(fq1);
                FastqFileReader r2(fq2);
                if (!r1.is_open() || !r2.is_open()) return;
                constexpr size_t PBATCH = 8192;
                std::vector<std::pair<std::string, std::string>> pbatch;
                pbatch.reserve(PBATCH);
                std::string seq1, seq2;
                size_t total_pairs = 0;

                auto flush_pb = [&]() {
                    int np = static_cast<int>(pbatch.size());
                    if (np == 0) return;
                    #pragma omp parallel num_threads(std::max(1, threads))
                    {
                        #pragma omp for schedule(static, 256)
                        for (int i = 0; i < np; ++i) {
                            ReadHit h1 = map_read_with_idx(uniq_idx, pbatch[static_cast<size_t>(i)].first);
                            if (!h1.mapped) continue;
                            ReadHit h2 = map_read_with_idx(uniq_idx, pbatch[static_cast<size_t>(i)].second);
                            if (!h2.mapped) continue;
                            on_pair_hits(h1, h2);
                        }
                    }
                };

                while (true) {
                    if (max_pairs > 0 && total_pairs >= max_pairs) break;
                    if (!r1.next_seq(seq1) || !r2.next_seq(seq2)) break;
                    total_pairs++;
                    pbatch.emplace_back(std::move(seq1), std::move(seq2));
                    if (pbatch.size() >= PBATCH) {
                        flush_pb();
                        pbatch.clear();
                    }
                }
                if (!pbatch.empty()) {
                    flush_pb();
                    pbatch.clear();
                }
            }
        };

        // --- Build unique 25-mer index (Pass 1) ---
        FlatRobinHoodMap<uint64_t, KmerLoc> uniq_idx;
        std::vector<uint32_t> uniq_cnt_per_node;
        rep.n_unique_kmers = build_unique_index(uniq_idx, uniq_cnt_per_node);

        // Precompute repeat neighborhood lookup table for 1-hop unrolling
        struct RepeatInfo {
            uint32_t ru = 0;
            std::vector<OrientNode> in_ports;
            std::vector<OrientNode> out_ports;
            std::vector<std::vector<int>> ev;
            int total_ev = 0;
        };
        std::vector<RepeatInfo> rinfos;
        rinfos.reserve(repeat_ids.size());
        std::unordered_map<uint32_t, std::vector<std::tuple<size_t, uint8_t, size_t, uint8_t>>> nbr_index;

        for (uint32_t ru : repeat_ids) {
            RepeatInfo ri;
            ri.ru = ru;
            OrientNode fwd{ru, 0};
            ri.in_ports = ins(fwd);
            ri.out_ports = outs(fwd);
            ri.ev.assign(ri.in_ports.size(), std::vector<int>(ri.out_ports.size(), 0));
            size_t ridx = rinfos.size();
            for (size_t i = 0; i < ri.in_ports.size(); ++i) {
                nbr_index[ri.in_ports[i].u].push_back({ridx, 0u, i, ri.in_ports[i].dir});
            }
            for (size_t j = 0; j < ri.out_ports.size(); ++j) {
                nbr_index[ri.out_ports[j].u].push_back({ridx, 1u, j, ri.out_ports[j].dir});
            }
            rinfos.push_back(std::move(ri));
        }

        auto check_inward_to_repeat = [&](const ReadHit& h, uint8_t side, uint8_t nbr_dir, int64_t& dist_out) -> bool {
            int64_t L = static_cast<int64_t>(nodes[h.u].seq.size());
            if (side == 0) {
                if (nbr_dir == 0) {
                    if (!h.fwd_strand) return false;
                    dist_out = L - h.start_pos;
                } else {
                    if (h.fwd_strand) return false;
                    dist_out = h.end_pos;
                }
            } else {
                if (nbr_dir == 0) {
                    if (h.fwd_strand) return false;
                    dist_out = h.end_pos;
                } else {
                    if (!h.fwd_strand) return false;
                    dist_out = L - h.start_pos;
                }
            }
            return dist_out >= 0;
        };

        struct CandPair {
            uint32_t u1, u2;
            int64_t s1, e1, s2, e2;
            bool f1, f2;
        };
        std::vector<int64_t> insert_samples;
        insert_samples.reserve(50000);
        std::vector<CandPair> cand_1hop;
        cand_1hop.reserve(16384);
        std::vector<CandPair> cand_cross;
        cand_cross.reserve(32768);
        std::atomic<size_t> mapped_pairs{0};

        // Single parallel pass collecting insert sizes, 1-hop candidates, AND multi-hop cross-anchor candidates!
        const size_t min_anchor_len = static_cast<size_t>(std::max(k + 20, 140));
        for_each_pair_mapped(uniq_idx, [&](const ReadHit& h1, const ReadHit& h2) {
            mapped_pairs.fetch_add(1, std::memory_order_relaxed);
            if (h1.u == h2.u && h1.fwd_strand != h2.fwd_strand) {
                size_t ulen = nodes[h1.u].seq.size();
                if (ulen >= 1000 && insert_samples.size() < 50000) {
                    int64_t ins = h1.fwd_strand ? (h2.end_pos - h1.start_pos) : (h1.end_pos - h2.start_pos);
                    if (ins >= 50 && ins <= 2000) {
                        #pragma omp critical(ins_buf)
                        {
                            if (insert_samples.size() < 50000 && (ulen >= 2000 || insert_samples.size() < 400)) {
                                insert_samples.push_back(ins);
                            }
                        }
                    }
                }
            } else if (h1.u != h2.u) {
                bool is_1h = (nbr_index.count(h1.u) && nbr_index.count(h2.u));
                bool is_anchor = (
                    nodes[h1.u].seq.size() >= min_anchor_len &&
                    nodes[h2.u].seq.size() >= min_anchor_len &&
                    uniq_cnt_per_node[h1.u] >= 3 &&
                    uniq_cnt_per_node[h2.u] >= 3
                );
                if (is_1h || is_anchor) {
                    CandPair cp{h1.u, h2.u, h1.start_pos, h1.end_pos, h2.start_pos, h2.end_pos, h1.fwd_strand, h2.fwd_strand};
                    #pragma omp critical(cand_buf)
                    {
                        if (is_1h && cand_1hop.size() < 250000) cand_1hop.push_back(cp);
                        if (is_anchor && cand_cross.size() < 300000) cand_cross.push_back(cp);
                    }
                }
            }
        });
        rep.n_mapped_pairs = mapped_pairs.load();

        // Estimate insert size with Median + 1.4826 * MAD
        double mu = 400.0;
        double sigma = 100.0;
        if (insert_samples.size() >= 20) {
            std::sort(insert_samples.begin(), insert_samples.end());
            double med = static_cast<double>(insert_samples[insert_samples.size() / 2]);
            std::vector<double> devs;
            devs.reserve(insert_samples.size());
            for (int64_t x : insert_samples) devs.push_back(std::fabs(static_cast<double>(x) - med));
            std::sort(devs.begin(), devs.end());
            double mad = devs[devs.size() / 2];
            double sig = std::max(25.0, 1.4826 * mad);
            mu = med;
            sigma = sig;
            rep.insert_estimated = true;
        }
        rep.insert_mean = mu;
        rep.insert_std = sigma;

        double span_lo = std::max(0.0, mu - 3.5 * sigma);
        double span_hi = mu + 3.5 * sigma;

        // 4. Phase A: Exact 1-hop FR spanning evidence & mutual unique winner unrolling
        size_t total_span = 0;
        for (const auto& cp : cand_1hop) {
            ReadHit h1{true, cp.u1, cp.s1, cp.e1, cp.f1, 2};
            ReadHit h2{true, cp.u2, cp.s2, cp.e2, cp.f2, 2};
            auto it1 = nbr_index.find(cp.u1);
            auto it2 = nbr_index.find(cp.u2);
            if (it1 == nbr_index.end() || it2 == nbr_index.end()) continue;

            for (const auto& e1 : it1->second) {
                for (const auto& e2 : it2->second) {
                    size_t ridx1 = std::get<0>(e1), ridx2 = std::get<0>(e2);
                    if (ridx1 != ridx2) continue;
                    uint8_t s1 = std::get<1>(e1), s2 = std::get<1>(e2);
                    if (s1 == s2) continue;

                    size_t in_i = (s1 == 0) ? std::get<2>(e1) : std::get<2>(e2);
                    size_t out_j = (s1 == 1) ? std::get<2>(e1) : std::get<2>(e2);
                    uint8_t in_dir = (s1 == 0) ? std::get<3>(e1) : std::get<3>(e2);
                    uint8_t out_dir = (s1 == 1) ? std::get<3>(e1) : std::get<3>(e2);
                    const ReadHit& h_in = (s1 == 0) ? h1 : h2;
                    const ReadHit& h_out = (s1 == 1) ? h1 : h2;

                    int64_t d_in = 0, d_out = 0;
                    if (!check_inward_to_repeat(h_in, 0u, in_dir, d_in)) continue;
                    if (!check_inward_to_repeat(h_out, 1u, out_dir, d_out)) continue;

                    double r_int = static_cast<double>(std::max<ptrdiff_t>(0, static_cast<ptrdiff_t>(nodes[rinfos[ridx1].ru].seq.size()) - 2 * overlap));
                    double est_span = static_cast<double>(d_in) + r_int + static_cast<double>(d_out);
                    if (est_span >= span_lo && est_span <= span_hi) {
                        rinfos[ridx1].ev[in_i][out_j]++;
                        rinfos[ridx1].total_ev++;
                        total_span++;
                    }
                }
            }
        }
        rep.n_spanning_pairs = total_span;

        bool any_unrolled = false;
        for (const auto& ri : rinfos) {
            uint32_t ru = ri.ru;
            size_t rlen = nodes[ru].seq.size();
            int n_in = static_cast<int>(ri.in_ports.size());
            int n_out = static_cast<int>(ri.out_ports.size());

            if (static_cast<double>(rlen) > std::min(5000.0, mu + 2.5 * sigma) && ri.total_ev < 3) {
                rep.nodes.push_back({ru, rlen, n_in, n_out, false, "exceeds_insert_size", ri.total_ev});
                rep.n_unresolved_repeats++;
                continue;
            }

            std::vector<std::pair<int, int>> winners;
            for (int i = 0; i < n_in; ++i) {
                int best_j = -1, best_c = 0, second_row = 0;
                for (int j = 0; j < n_out; ++j) {
                    int c = ri.ev[static_cast<size_t>(i)][static_cast<size_t>(j)];
                    if (c > best_c) {
                        second_row = best_c;
                        best_c = c;
                        best_j = j;
                    } else if (c > second_row) {
                        second_row = c;
                    }
                }
                if (best_j < 0 || best_c < 3) continue;
                if (static_cast<double>(best_c) < 2.5 * static_cast<double>(second_row)) continue;

                int best_i = -1, col_best = 0, second_col = 0;
                for (int i2 = 0; i2 < n_in; ++i2) {
                    int c = ri.ev[static_cast<size_t>(i2)][static_cast<size_t>(best_j)];
                    if (c > col_best) {
                        second_col = col_best;
                        col_best = c;
                        best_i = i2;
                    } else if (c > second_col) {
                        second_col = c;
                    }
                }
                if (best_i == i && static_cast<double>(col_best) >= 2.5 * static_cast<double>(second_col)) {
                    winners.push_back({i, best_j});
                }
            }

            if (winners.size() == static_cast<size_t>(std::min(n_in, n_out)) && n_in == n_out && n_in >= 2) {
                std::string r_seq = nodes[ru].seq;
                double r_cov = nodes[ru].cov / static_cast<double>(winners.size());
                for (const auto& lp : ri.in_ports) remove_edge(lp, OrientNode{ru, 0});
                for (const auto& rp : ri.out_ports) remove_edge(OrientNode{ru, 0}, rp);
                nodes[ru].active = false;
                nodes[ru].seq.clear();

                for (const auto& wp : winners) {
                    OrientNode lp = ri.in_ports[static_cast<size_t>(wp.first)];
                    OrientNode rp = ri.out_ports[static_cast<size_t>(wp.second)];
                    uint32_t cid = static_cast<uint32_t>(nodes.size());
                    Unitig clone;
                    clone.id = cid;
                    clone.seq = r_seq;
                    clone.cov = r_cov;
                    clone.is_circular = false;
                    clone.active = true;
                    nodes.push_back(std::move(clone));
                    out_adj.emplace_back();
                    out_adj.emplace_back();
                    add_edge(lp, OrientNode{cid, 0});
                    add_edge(OrientNode{cid, 0}, rp);
                }

                rep.nodes.push_back({ru, rlen, n_in, n_out, true, "resolved_by_fr_pairs", ri.total_ev});
                rep.n_resolved_repeats++;
                any_unrolled = true;
            } else {
                std::string reason = (static_cast<double>(rlen) > mu + 2.5 * sigma)
                    ? "exceeds_insert_size"
                    : (ri.total_ev < 3 ? "insufficient_evidence" : "ambiguous_evidence");
                rep.nodes.push_back({ru, rlen, n_in, n_out, false, reason, ri.total_ev});
                rep.n_unresolved_repeats++;
            }
        }

        if (any_unrolled) {
            contract_linear_paths();
        }

        // 5. Phase B: Path-Aware Multi-Hop FR Bridge Unrolling
        // Resolves 2..6 hop repeat complexes (e.g., 3-copy repeats with 1-bp shared flank transitions,
        // short adjacent repeat chains, closely spaced dual-strain SNP bubbles) ONLY when there is a
        // UNIQUE valid graph path matching both FR inward orientation and insert-size span.
        auto make_port_key = [](OrientNode n) -> uint64_t {
            return (static_cast<uint64_t>(n.u) << 1) | static_cast<uint64_t>(n.dir);
        };

        auto run_multihop_round = [&]() -> int {
            if (cand_cross.empty()) return 0;

            // Only true non-repeat anchor unitigs may serve as bridge endpoints.
            // A repeat junction node (in_deg >= 2 && out_deg >= 2) has "unique" 25-mers inside
            // the unitig FASTA despite existing in multiple genome copies, which previously
            // shadowed true cross-repeat links!
            auto is_valid_anchor = [&](uint32_t u) -> bool {
                if (u >= nodes.size() || !nodes[u].active || nodes[u].is_circular) return false;
                if (nodes[u].seq.size() < min_anchor_len) return false;
                OrientNode f{u, 0};
                if (in_deg(f) >= 2 && out_deg(f) >= 2) return false;
                if ((in_deg(f) >= 2 || out_deg(f) >= 2) && nodes[u].seq.size() < static_cast<size_t>(k + 60)) return false;
                return true;
            };

            // Count FR inward links (src -> dst) among currently active unique anchor nodes
            struct LinkAgg {
                std::vector<double> d_ends;
            };
            std::unordered_map<uint64_t, std::unordered_map<uint64_t, LinkAgg>> links;
            double max_d_ends = mu + 3.0 * sigma;

            for (const auto& cp : cand_cross) {
                if (!is_valid_anchor(cp.u1) || !is_valid_anchor(cp.u2)) continue;
                // Must still have branching on at least one endpoint to be worth bridging
                OrientNode n1{cp.u1, static_cast<uint8_t>(cp.f1 ? 0 : 1)};
                OrientNode n2{cp.u2, static_cast<uint8_t>(cp.f2 ? 1 : 0)};
                // Wait: in FR inward pair pointing toward the gap:
                // If h1 maps + on u1, it points toward 3' of (u1, 0): d1 = L1 - s1
                // If h1 maps - on u1, it points toward 5' of (u1, 0) = 3' of (u1, 1): d1 = e1
                // If h2 maps - on u2, it points toward 5' of (u2, 0): d2 = e2
                // If h2 maps + on u2, it points toward 3' of (u2, 0) = 5' of (u2, 1): d2 = L2 - s2
                int64_t L1 = static_cast<int64_t>(nodes[cp.u1].seq.size());
                int64_t L2 = static_cast<int64_t>(nodes[cp.u2].seq.size());
                int64_t d1 = cp.f1 ? (L1 - cp.s1) : cp.e1;
                int64_t d2 = cp.f2 ? (L2 - cp.s2) : cp.e2;
                if (d1 < 0 || d2 < 0) continue;
                double d_sum = static_cast<double>(d1 + d2);
                if (d_sum > max_d_ends) continue;

                // Canonicalize pair direction (either n1 -> n2 or n2.rc() -> n1.rc())
                uint64_t k1 = make_port_key(n1);
                uint64_t k2 = make_port_key(n2);
                if (out_deg(n1) == 0 && in_deg(n2) == 0) continue;
                if (links[k1][k2].d_ends.size() < 200) {
                    links[k1][k2].d_ends.push_back(d_sum);
                }
                uint64_t kr1 = make_port_key(n2.rc());
                uint64_t kr2 = make_port_key(n1.rc());
                if (links[kr1][kr2].d_ends.size() < 200) {
                    links[kr1][kr2].d_ends.push_back(d_sum);
                }
            }

            if (links.empty()) return 0;

            // Precompute bounded unique graph path finder from src to dst
            auto find_unique_graph_path = [&](
                OrientNode src,
                OrientNode dst,
                double max_mid_len,
                std::vector<OrientNode>& best_path,
                double& best_mid_int
            ) -> int {
                constexpr int MAX_HOPS = 6;
                int found_count = 0;
                std::vector<OrientNode> cur_path;
                cur_path.reserve(MAX_HOPS);

                std::function<void(OrientNode, int, double)> dfs = [&](OrientNode curr, int depth, double mid_acc) {
                    if (found_count >= 2) return;
                    if (depth > MAX_HOPS) return;
                    for (const auto& nxt : outs(curr)) {
                        if (!nodes[nxt.u].active || nodes[nxt.u].is_circular) continue;
                        if (nxt == dst && depth >= 1) {
                            double mid_int = mid_acc - static_cast<double>(overlap);
                            if (mid_int >= -static_cast<double>(overlap) && mid_int <= max_mid_len) {
                                found_count++;
                                if (found_count == 1) {
                                    best_path = cur_path;
                                    best_mid_int = mid_int;
                                }
                            }
                            continue;
                        }
                        if (nxt.u == src.u || nxt.u == dst.u) continue;
                        if (depth >= MAX_HOPS) continue;
                        double step_add = static_cast<double>(std::max<ptrdiff_t>(1, static_cast<ptrdiff_t>(nodes[nxt.u].seq.size()) - overlap));
                        if (mid_acc + step_add - static_cast<double>(overlap) > max_mid_len) continue;
                        bool seen = false;
                        for (const auto& p : cur_path) {
                            if (p.u == nxt.u) { seen = true; break; }
                        }
                        if (seen) continue;
                        cur_path.push_back(nxt);
                        dfs(nxt, depth + 1, mid_acc + step_add);
                        cur_path.pop_back();
                        if (found_count >= 2) return;
                    }
                };
                dfs(src, 0, 0.0);
                return found_count;
            };

            struct VerifiedBridge {
                OrientNode src;
                OrientNode dst;
                std::vector<OrientNode> path;
                int support;
            };
            std::vector<VerifiedBridge> accepted;

            // Compute mutual unique significant winners with unique graph path verification
            auto get_best_in = [&](uint64_t dst_k, uint64_t& best_src_k, int& best_c, int& second_c) {
                best_src_k = 0; best_c = 0; second_c = 0;
                OrientNode dst_n{static_cast<uint32_t>(dst_k >> 1), static_cast<uint8_t>(dst_k & 1)};
                OrientNode dst_rc = dst_n.rc();
                auto it = links.find(make_port_key(dst_rc));
                if (it == links.end()) return;
                for (const auto& kv : it->second) {
                    OrientNode src_rc{static_cast<uint32_t>(kv.first >> 1), static_cast<uint8_t>(kv.first & 1)};
                    uint64_t sk = make_port_key(src_rc.rc());
                    int c = static_cast<int>(kv.second.d_ends.size());
                    if (c > best_c) {
                        second_c = best_c;
                        best_c = c;
                        best_src_k = sk;
                    } else if (c > second_c) {
                        second_c = c;
                    }
                }
            };

            std::vector<uint64_t> src_keys;
            src_keys.reserve(links.size());
            for (const auto& kv : links) src_keys.push_back(kv.first);
            std::sort(src_keys.begin(), src_keys.end());

            std::unordered_map<uint64_t, bool> used_src, used_dst;
            for (uint64_t sk : src_keys) {
                if (used_src.count(sk)) continue;
                const auto& nbrs = links[sk];
                uint64_t best_dk = 0;
                int best_c = 0, second_c = 0;
                for (const auto& kv : nbrs) {
                    int c = static_cast<int>(kv.second.d_ends.size());
                    if (c > best_c) {
                        second_c = best_c;
                        best_c = c;
                        best_dk = kv.first;
                    } else if (c > second_c) {
                        second_c = c;
                    }
                }
                if (best_c < 3) continue;
                if (static_cast<double>(best_c) < 2.5 * static_cast<double>(second_c)) continue;
                if (used_dst.count(best_dk)) continue;

                // Mutual best-in check
                uint64_t rev_best_sk = 0;
                int rev_best_c = 0, rev_second_c = 0;
                get_best_in(best_dk, rev_best_sk, rev_best_c, rev_second_c);
                if (rev_best_sk != sk || rev_best_c < 3) continue;
                if (static_cast<double>(rev_best_c) < 2.5 * static_cast<double>(rev_second_c)) continue;

                OrientNode src_n{static_cast<uint32_t>(sk >> 1), static_cast<uint8_t>(sk & 1)};
                OrientNode dst_n{static_cast<uint32_t>(best_dk >> 1), static_cast<uint8_t>(best_dk & 1)};
                if (src_n.u == dst_n.u) continue;
                if (!nodes[src_n.u].active || !nodes[dst_n.u].active) continue;
                // Skip if already directly contracted or directly connected with no branching
                if (out_deg(src_n) == 1 && outs(src_n)[0] == dst_n && in_deg(dst_n) == 1) continue;
                // Require at least one branching port along the way (otherwise it's already linear)
                std::vector<OrientNode> path;
                double mid_int = 0.0;
                int n_paths = find_unique_graph_path(src_n, dst_n, mu + 3.0 * sigma, path, mid_int);
                if (n_paths != 1 || path.empty()) continue;

                // Require >= 75% (and >= 3) FR pairs to agree with path insert-size span
                const auto& d_vec = nbrs.at(best_dk).d_ends;
                int in_range = 0;
                for (double ds : d_vec) {
                    double est_span = ds + std::max(0.0, mid_int);
                    if (est_span >= span_lo && est_span <= span_hi) in_range++;
                }
                if (in_range < 3 || static_cast<double>(in_range) < 0.75 * static_cast<double>(d_vec.size())) continue;

                // Avoid double-using same undirected pair
                uint64_t rsk = make_port_key(dst_n.rc());
                uint64_t rdk = make_port_key(src_n.rc());
                if (used_src.count(rsk) || used_dst.count(rdk)) continue;

                used_src[sk] = true;
                used_dst[best_dk] = true;
                used_src[rsk] = true;
                used_dst[rdk] = true;
                accepted.push_back({src_n, dst_n, std::move(path), in_range});
            }

            if (accepted.empty()) return 0;

            int applied = 0;
            for (const auto& br : accepted) {
                if (!nodes[br.src.u].active || !nodes[br.dst.u].active) continue;
                // Verify first/last edges still exist
                if (!has_edge(br.src, br.path.front()) || !has_edge(br.path.back(), br.dst)) continue;
                // Build exact sequence of cloned internal path
                std::string mid_seq = orient_seq(br.path[0]);
                double cov_sum = nodes[br.path[0].u].cov;
                bool ok = true;
                for (size_t i = 1; i < br.path.size(); ++i) {
                    std::string ps = orient_seq(br.path[i]);
                    if (static_cast<int>(ps.size()) < overlap) { ok = false; break; }
                    mid_seq.append(ps.data() + overlap, ps.size() - static_cast<size_t>(overlap));
                    cov_sum += nodes[br.path[i].u].cov;
                }
                if (!ok) continue;

                remove_edge(br.src, br.path.front());
                remove_edge(br.path.back(), br.dst);

                uint32_t cid = static_cast<uint32_t>(nodes.size());
                Unitig clone;
                clone.id = cid;
                clone.seq = std::move(mid_seq);
                clone.cov = cov_sum / static_cast<double>(br.path.size());
                clone.is_circular = false;
                clone.active = true;
                nodes.push_back(std::move(clone));
                out_adj.emplace_back();
                out_adj.emplace_back();
                add_edge(br.src, OrientNode{cid, 0});
                add_edge(OrientNode{cid, 0}, br.dst);
                applied++;
            }

            if (applied > 0) {
                contract_linear_paths();
                // Clean any internal nodes left strictly isolated (in_deg==0 && out_deg==0)
                // Only deactivate if very short repeat transition nodes (<= 500 bp)
                for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                    if (!nodes[u].active || nodes[u].is_circular) continue;
                    OrientNode f{u, 0};
                    if (in_deg(f) == 0 && out_deg(f) == 0 && nodes[u].seq.size() <= static_cast<size_t>(k + 400)) {
                        // Safe: cloned bridges already carry the full sequence for every resolved copy
                        // Leave nodes >= 150 bp alone unless they were truly short bridges (< 120 bp or < k+20)
                        if (nodes[u].seq.size() < static_cast<size_t>(k + 20)) {
                            nodes[u].active = false;
                            nodes[u].seq.clear();
                        }
                    }
                }
            }
            return applied;
        };

        int multihop_resolved = run_multihop_round();
        if (multihop_resolved > 0) {
            rep.n_resolved_repeats += multihop_resolved;
            // Re-check remaining unresolved repeat nodes after multi-hop unrolling
            int remain_branch = 0;
            for (uint32_t u = 0; u < static_cast<uint32_t>(nodes.size()); ++u) {
                if (!nodes[u].active || nodes[u].is_circular) continue;
                OrientNode f{u, 0};
                if (in_deg(f) >= 2 && out_deg(f) >= 2) remain_branch++;
            }
            rep.n_unresolved_repeats = remain_branch;
        }

        rep.status = (rep.n_unresolved_repeats == 0) ? "FULLY_RESOLVABLE" : "IDENTIFIABILITY_LIMIT";
        return rep;
    }

    std::vector<Unitig> collect_active_unitigs() const {
        std::vector<Unitig> res;
        for (const auto& nd : nodes) {
            if (nd.active && !nd.seq.empty()) res.push_back(nd);
        }
        return res;
    }
};

// Strict containment deduplication (>= 99.5% identity full-length containment only)
// Preserves 65% homologous prophages and 98.8% homologous substrains!
inline std::vector<Unitig> dedup_strict_containment(
    std::vector<Unitig> unitigs,
    double min_identity = 0.995
) {
    if (unitigs.size() <= 1) return unitigs;
    std::sort(unitigs.begin(), unitigs.end(), [](const Unitig& a, const Unitig& b) {
        if (a.seq.size() != b.seq.size()) return a.seq.size() > b.seq.size();
        return a.cov > b.cov;
    });

    constexpr int SK = 25;
    KmerCodec<uint64_t> codec(SK);
    // Index seeds from kept longer unitigs: seed_ck -> list of (kept_idx, pos, is_rc)
    struct SeedPos {
        uint32_t idx;
        uint32_t pos;
        uint8_t is_rc;
    };
    FlatRobinHoodMap<uint64_t, std::vector<SeedPos>> seed_idx(16384, 0.72f);

    auto index_unitig = [&](uint32_t kidx, const std::string& s) {
        if (s.size() < static_cast<size_t>(SK)) return;
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = 0; i < s.size(); ++i) {
            uint8_t b = char_to_2bit(s[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= SK) {
                uint64_t rc = codec.rev_comp(curr);
                uint64_t ck = (curr < rc) ? curr : rc;
                uint8_t is_rc = (curr < rc) ? 0u : 1u;
                auto* lst = seed_idx.find(ck);
                if (!lst) {
                    seed_idx.set(ck, std::vector<SeedPos>{{kidx, static_cast<uint32_t>(i + 1 - SK), is_rc}});
                } else if (lst->size() < 32) {
                    lst->push_back({kidx, static_cast<uint32_t>(i + 1 - SK), is_rc});
                }
            }
        }
    };

    auto check_contained_at = [&](const std::string& q, const std::string& ref, int64_t offset, bool is_circular_ref) -> bool {
        size_t ql = q.size();
        size_t rl = ref.size();
        if (!is_circular_ref && (offset < 0 || static_cast<size_t>(offset) + ql > rl)) return false;
        size_t max_mm = static_cast<size_t>(std::floor((1.0 - min_identity) * static_cast<double>(ql)));
        size_t mm = 0;
        for (size_t i = 0; i < ql; ++i) {
            int64_t rp = offset + static_cast<int64_t>(i);
            if (is_circular_ref) {
                rp %= static_cast<int64_t>(rl);
                if (rp < 0) rp += static_cast<int64_t>(rl);
            }
            if (std::toupper(static_cast<unsigned char>(q[i])) !=
                std::toupper(static_cast<unsigned char>(ref[static_cast<size_t>(rp)]))) {
                mm++;
                if (mm > max_mm) return false;
            }
        }
        return true;
    };

    std::vector<Unitig> kept;
    kept.reserve(unitigs.size());

    for (auto& cand : unitigs) {
        if (cand.is_circular && kept.empty()) {
            index_unitig(0u, cand.seq);
            kept.push_back(std::move(cand));
            continue;
        }
        bool is_dup = false;
        const size_t L = cand.seq.size();
        if (L >= static_cast<size_t>(SK)) {
            std::string rc_q = rev_comp_str(cand.seq);
            // Probe start, mid, end 25-mers
            size_t probes[3] = {0, (L - SK) / 2, L - SK};
            for (int pi = 0; pi < 3 && !is_dup; ++pi) {
                size_t p = probes[pi];
                uint64_t km = 0;
                if (!codec.encode(cand.seq, p, km)) continue;
                uint64_t rc = codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                uint8_t q_rc = (km < rc) ? 0u : 1u;
                const auto* lst = seed_idx.find(ck);
                if (!lst) continue;
                for (const auto& sp : *lst) {
                    const auto& ref = kept[sp.idx];
                    if (ref.seq.size() < L) continue;
                    if (q_rc == sp.is_rc) {
                        int64_t off = static_cast<int64_t>(sp.pos) - static_cast<int64_t>(p);
                        if (check_contained_at(cand.seq, ref.seq, off, ref.is_circular)) {
                            is_dup = true;
                            break;
                        }
                    } else {
                        size_t p_rc = L - SK - p;
                        int64_t off = static_cast<int64_t>(sp.pos) - static_cast<int64_t>(p_rc);
                        if (check_contained_at(rc_q, ref.seq, off, ref.is_circular)) {
                            is_dup = true;
                            break;
                        }
                    }
                }
            }
        } else if (L > 0) {
            std::string rc_q = rev_comp_str(cand.seq);
            for (const auto& ref : kept) {
                if (ref.seq.find(cand.seq) != std::string::npos || ref.seq.find(rc_q) != std::string::npos) {
                    is_dup = true;
                    break;
                }
            }
        }
        if (!is_dup) {
            index_unitig(static_cast<uint32_t>(kept.size()), cand.seq);
            kept.push_back(std::move(cand));
        }
    }
    return kept;
}

// Conservative cross-tier rescue: only rescue prior unitigs with >= 70% uncovered k-mers
// Protects low-abundance commensal species / phages lost at high k-tiers.
inline size_t supplement_uncovered_prior(
    std::vector<Unitig>& current,
    const std::vector<Unitig>& prior,
    int prev_k,
    double prior_min_cov,
    size_t min_len = 150
) {
    if (prior.empty()) return 0;
    int probe_k = std::min(25, std::max(15, prev_k));
    KmerCodec<uint64_t> codec(probe_k);
    FlatRobinHoodMap<uint64_t, uint8_t> covered(16384, 0.72f);

    for (const auto& u : current) {
        if (!u.active) continue;
        std::string work;
        std::string_view sv = u.seq;
        if (u.is_circular && static_cast<int>(u.seq.size()) >= probe_k) {
            work = u.seq;
            work.append(u.seq.data(), static_cast<size_t>(probe_k - 1));
            sv = work;
        }
        if (sv.size() < static_cast<size_t>(probe_k)) continue;
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = 0; i < sv.size(); ++i) {
            uint8_t b = char_to_2bit(sv[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= probe_k) {
                covered.set(codec.canonical(curr), 1u);
            }
        }
    }

    size_t added = 0;
    double cov_floor = std::max(2.0, prior_min_cov);
    size_t len_floor = std::max<size_t>(150, min_len);

    for (const auto& pu : prior) {
        if (!pu.active) continue;
        if (pu.seq.size() < len_floor) continue;
        if (pu.cov < cov_floor) continue;

        uint64_t curr = 0;
        int valid = 0;
        size_t total_km = 0, uncov_km = 0;
        for (size_t i = 0; i < pu.seq.size(); ++i) {
            uint8_t b = char_to_2bit(pu.seq[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= probe_k) {
                total_km++;
                if (covered.find(codec.canonical(curr)) == nullptr) uncov_km++;
            }
        }
        if (total_km == 0) continue;
        double uncov_ratio = static_cast<double>(uncov_km) / static_cast<double>(total_km);
        if (uncov_ratio >= 0.70) {
            current.push_back(pu);
            added++;
        }
    }
    return added;
}

} // namespace ngcs_v2

#endif // NGCS_COMPACT_DBG_V2_HPP
