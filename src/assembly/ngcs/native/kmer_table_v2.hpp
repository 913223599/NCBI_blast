// -*- coding: utf-8 -*-
#ifndef NGCS_KMER_TABLE_V2_HPP
#define NGCS_KMER_TABLE_V2_HPP

#include "dbg_containers_io.hpp"
#include "read_ec_merger.hpp"

namespace ngcs_v2 {

struct CoverageHistogram {
    static constexpr uint32_t EXACT_LIMIT = 512u;
    static constexpr size_t FIRST_LOG_EXP = 9u;
    static constexpr size_t MAX_LOG_EXP = 28u; // exclusive upper bound (2^28)
    static constexpr size_t SUB_BINS_PER_OCTAVE = 16u;
    static constexpr size_t SUB_SHIFT_BITS = 4u; // log2(16)
    static constexpr size_t NUM_OCTAVES = MAX_LOG_EXP - FIRST_LOG_EXP; // 19
    static constexpr size_t OVERFLOW_BIN = EXACT_LIMIT + NUM_OCTAVES * SUB_BINS_PER_OCTAVE; // 816
    static constexpr size_t total_bins = OVERFLOW_BIN + 1u; // 817

    std::array<uint64_t, total_bins> bins{};

    static inline constexpr size_t bucket_of(uint32_t c) noexcept {
        if (c < EXACT_LIMIT) return static_cast<size_t>(c);
        uint32_t exp = static_cast<uint32_t>(std::bit_width(c) - 1);
        if (exp >= MAX_LOG_EXP) return OVERFLOW_BIN;
        uint32_t sub = (c >> (exp - SUB_SHIFT_BITS)) & (SUB_BINS_PER_OCTAVE - 1u);
        return static_cast<size_t>(EXACT_LIMIT) + static_cast<size_t>(exp - FIRST_LOG_EXP) * SUB_BINS_PER_OCTAVE + static_cast<size_t>(sub);
    }

    static inline constexpr uint32_t bucket_rep(size_t b) noexcept {
        if (b < EXACT_LIMIT) return static_cast<uint32_t>(b);
        if (b >= OVERFLOW_BIN) return (1u << MAX_LOG_EXP);
        size_t idx = b - EXACT_LIMIT;
        uint32_t exp = static_cast<uint32_t>(FIRST_LOG_EXP + idx / SUB_BINS_PER_OCTAVE);
        uint32_t sub = static_cast<uint32_t>(idx % SUB_BINS_PER_OCTAVE);
        uint32_t shift = exp - SUB_SHIFT_BITS;
        uint32_t lo = (1u << exp) + (sub << shift);
        uint32_t half = 1u << (shift - 1u);
        return lo + half;
    }

    static inline constexpr uint32_t bucket_width(size_t b) noexcept {
        if (b < EXACT_LIMIT) return 1u;
        if (b >= OVERFLOW_BIN) return (1u << MAX_LOG_EXP);
        size_t idx = b - EXACT_LIMIT;
        uint32_t exp = static_cast<uint32_t>(FIRST_LOG_EXP + idx / SUB_BINS_PER_OCTAVE);
        return 1u << (exp - SUB_SHIFT_BITS);
    }

    inline void add(uint32_t c, uint64_t delta = 1ULL) noexcept {
        if (c == 0u) return;
        bins[bucket_of(c)] += delta;
    }

    inline void merge_from(const CoverageHistogram& other) noexcept {
        for (size_t i = 1; i < total_bins; ++i) bins[i] += other.bins[i];
    }
};

// Poisson lower-tail P(X < c_min) for X ~ Poisson(lambda), computed stably in log space when lambda is large.
inline double poisson_lower_tail(double lambda, int c_min) noexcept {
    if (c_min <= 0) return 0.0;
    if (lambda <= 0.0) return 1.0;
    if (lambda > 500.0 && static_cast<double>(c_min) < lambda - 8.0 * std::sqrt(lambda)) {
        return 0.0;
    }
    double sum = 0.0;
    const double log_lam = std::log(lambda);
    double log_fact = 0.0;
    for (int r = 0; r < c_min; ++r) {
        if (r > 0) log_fact += std::log(static_cast<double>(r));
        double log_p = static_cast<double>(r) * log_lam - lambda - log_fact;
        if (log_p > -745.0) sum += std::exp(log_p);
    }
    return std::clamp(sum, 0.0, 1.0);
}

// Innovation 1: Adaptive Spectral SNR Valley Estimator (supports 1x - 100,000x+)
struct SnrEstimate {
    uint32_t min_cov = 2;
    int err_peak = 0;
    int main_peak = 0;
    int valley = 0;
    bool has_clear_valley = false;
    uint64_t total_canonical_kmers = 0;
};

inline SnrEstimate estimate_spectral_snr_valley(
    const CoverageHistogram& hist,
    const std::string& mode,
    double expected_peak = 0.0
) {
    constexpr size_t N = CoverageHistogram::total_bins;
    SnrEstimate est;
    uint64_t total = 0;
    for (size_t b = 1; b < N; ++b) total += hist.bins[b];
    est.total_canonical_kmers = total;
    if (total == 0) {
        est.min_cov = 2;
        return est;
    }

    // Smooth coverage DENSITY (count / bucket_width) and log-coordinate density dN/d(ln c)
    // independently, without mixing across the bucket-width jump at b=511 (width 1) -> b=512 (width 32).
    constexpr size_t B_EXACT_END = static_cast<size_t>(CoverageHistogram::EXACT_LIMIT); // 512
    std::array<double, N> dens{};
    std::array<double, N> ld_raw{};
    for (size_t b = 1; b < N; ++b) {
        dens[b] = static_cast<double>(hist.bins[b]) / static_cast<double>(CoverageHistogram::bucket_width(b));
        ld_raw[b] = dens[b] * static_cast<double>(CoverageHistogram::bucket_rep(b));
    }
    std::array<double, N> sm{};
    std::array<double, N> ld{};
    auto smooth_segmented = [&](const std::array<double, N>& src, std::array<double, N>& dst) {
        dst[1] = 0.75 * src[1] + 0.25 * src[2];
        for (size_t b = 2; b + 1 < B_EXACT_END; ++b) {
            dst[b] = 0.25 * src[b - 1] + 0.50 * src[b] + 0.25 * src[b + 1];
        }
        dst[B_EXACT_END - 1] = 0.25 * src[B_EXACT_END - 2] + 0.75 * src[B_EXACT_END - 1];
        dst[B_EXACT_END] = 0.75 * src[B_EXACT_END] + 0.25 * src[B_EXACT_END + 1];
        for (size_t b = B_EXACT_END + 1; b + 1 < N; ++b) {
            dst[b] = 0.25 * src[b - 1] + 0.50 * src[b] + 0.25 * src[b + 1];
        }
        dst[N - 1] = 0.25 * src[N - 2] + 0.75 * src[N - 1];
    };
    smooth_segmented(dens, sm);
    smooth_segmented(ld_raw, ld);

    // Restrict error peak strictly to [1..3] so low-depth single-copy peaks (e.g. s5 k=119 ~8x)
    // are never misclassified as sequencing error peaks when Bloom filters out 1x k-mers.
    size_t err_bin = 1;
    if (sm[1] >= sm[2]) {
        err_bin = 1;
    } else {
        for (size_t b = 2; b <= 3; ++b) {
            double rep = static_cast<double>(CoverageHistogram::bucket_rep(b));
            if (expected_peak > 0.0 && rep >= 0.5 * expected_peak) break;
            if (sm[b] >= sm[b - 1] && sm[b] >= sm[b + 1]) {
                err_bin = b;
                break;
            }
        }
    }
    est.err_peak = static_cast<int>(CoverageHistogram::bucket_rep(err_bin));

    // Locate first descent into a local minimum (valley) after err_bin in linear density space
    // (error tails decay monotonically in dN/dc, whereas c * dN/dc can create pseudo-peaks).
    size_t valley_bin = 0;
    bool found_valley_turn = false;
    double valley_val = std::numeric_limits<double>::infinity();
    for (size_t b = err_bin + 1; b + 1 < N; ++b) {
        double v = sm[b];
        if (v < valley_val) {
            valley_val = v;
            valley_bin = b;
        }
        if (v <= sm[b - 1] && v < sm[b + 1]) {
            valley_bin = b;
            valley_val = v;
            found_valley_turn = true;
            break;
        }
    }

    // Locate main signal peak strictly right of err_bin whose neighborhood (+/-25%, min +/-2 bins)
    // carries >= 2% of non-error mass (prevents high-copy small plasmid spikes from hijacking).
    // Local maxima in wide log-bins (>= 512) are evaluated in log-density space ld[b] so dN/d(ln c)
    // stays scale-invariant across octaves.
    size_t search_start = (found_valley_turn && valley_bin > err_bin) ? (valley_bin + 1) : (err_bin + 1);
    double non_err_total = 0.0;
    for (size_t b = search_start; b < N; ++b) {
        non_err_total += static_cast<double>(hist.bins[b]);
    }
    auto peak_neighborhood_mass = [&](size_t b, size_t r_start) -> double {
        uint32_t rep = CoverageHistogram::bucket_rep(b);
        uint32_t lo_c = static_cast<uint32_t>(std::max(1.0, std::floor(static_cast<double>(rep) * 0.75)));
        uint32_t hi_c = static_cast<uint32_t>(std::ceil(static_cast<double>(rep) * 1.25));
        size_t lo_b = CoverageHistogram::bucket_of(lo_c);
        size_t hi_b = CoverageHistogram::bucket_of(hi_c);
        lo_b = std::min(lo_b, (b >= 2) ? (b - 2) : 0);
        hi_b = std::max(hi_b, std::min(N - 1, b + 2));
        lo_b = std::max(lo_b, r_start);
        hi_b = std::min(hi_b, N - 1);
        double mass = 0.0;
        for (size_t j = lo_b; j <= hi_b; ++j) {
            mass += static_cast<double>(hist.bins[j]);
        }
        return mass;
    };
    auto find_best_peak_in_range = [&](size_t r_start, size_t r_end, size_t& sig_bin, double& sig_mass, size_t& any_bin, double& any_val) {
        sig_bin = 0; sig_mass = 0.0;
        any_bin = 0; any_val = 0.0;
        double range_mass = 0.0;
        for (size_t b = r_start; b <= r_end && b < N; ++b) range_mass += static_cast<double>(hist.bins[b]);
        double denom = (non_err_total > 0.0) ? non_err_total : range_mass;
        for (size_t b = r_start; b <= r_end && b < N; ++b) {
            if (b <= err_bin) continue;
            const auto& curve = (b >= B_EXACT_END) ? ld : sm;
            double v = curve[b];
            bool is_local_max = (b + 1 < N)
                ? (v >= curve[b - 1] && v >= curve[b + 1] && (v > curve[b - 1] || v > curve[b + 1]))
                : (v > curve[b - 1]);
            if (!is_local_max) continue;
            if (ld[b] > any_val) {
                any_val = ld[b];
                any_bin = b;
            }
            if (denom > 0.0) {
                double mass = peak_neighborhood_mass(b, r_start);
                if (mass / denom >= 0.02 && mass > sig_mass) {
                    sig_mass = mass;
                    sig_bin = b;
                }
            }
        }
    };

    size_t best_sig_bin = 0, best_any_bin = 0;
    double best_sig_mass = 0.0, best_any_val = 0.0;
    find_best_peak_in_range(search_start, N - 1, best_sig_bin, best_sig_mass, best_any_bin, best_any_val);

    size_t main_bin = (best_sig_bin > 0) ? best_sig_bin : best_any_bin;
    double main_mass = (best_sig_bin > 0)
        ? best_sig_mass
        : ((main_bin > 0) ? peak_neighborhood_mass(main_bin, search_start) : 0.0);
    est.main_peak = (main_bin > 0) ? static_cast<int>(CoverageHistogram::bucket_rep(main_bin)) : 0;

    bool is_meta = (mode == "metagenome" || mode == "meta");
    // Cross-tier expected single-copy peak guard: prevent locking onto 2x/4x/7x repeat peaks at sparse high k
    if (expected_peak >= 2.0 && !is_meta &&
        static_cast<double>(est.main_peak) > std::max(6.0, 1.8 * expected_peak)) {
        size_t hi_exp_bin = CoverageHistogram::bucket_of(
            static_cast<uint32_t>(std::max(3.0, std::ceil(1.6 * expected_peak)))
        );
        size_t r_sig_b = 0, r_any_b = 0;
        double r_sig_m = 0.0, r_any_v = 0.0;
        find_best_peak_in_range(2u, std::min(N - 1, hi_exp_bin), r_sig_b, r_sig_m, r_any_b, r_any_v);
        if (r_sig_b > 0) {
            main_bin = r_sig_b;
            main_mass = r_sig_m;
            est.main_peak = static_cast<int>(CoverageHistogram::bucket_rep(main_bin));
        } else {
            main_bin = 0;
            main_mass = 0.0;
            est.main_peak = static_cast<int>(std::llround(expected_peak));
        }
    }

    // Refine true global minimum between err_bin and main_bin in a single consistent coordinate space:
    // log-density ld[b] when main_bin falls in wide log-bins (>= 512), linear density sm[b] otherwise.
    size_t best_v_bin = 0;
    const bool wide_main = (main_bin > 0 && CoverageHistogram::bucket_width(main_bin) > 1u);
    const auto& ratio_curve = wide_main ? ld : sm;
    const double main_val = (main_bin > 0) ? ratio_curve[main_bin] : 0.0;
    if (main_bin > err_bin + 1 && main_val > 0.0) {
        best_v_bin = err_bin + 1;
        double best_vv = ratio_curve[best_v_bin];
        for (size_t b = err_bin + 1; b < main_bin; ++b) {
            double v = ratio_curve[b];
            if (v < best_vv) {
                best_vv = v;
                best_v_bin = b;
            }
        }
        double v_for_ratio = ratio_curve[best_v_bin];
        double m_for_ratio = main_val;
        double e_for_ratio = ratio_curve[err_bin];
        double peak_ref = std::min(e_for_ratio, m_for_ratio);
        const double total_d = static_cast<double>(total);
        const double main_bin_frac = static_cast<double>(hist.bins[main_bin]) / total_d;
        const double main_mass_frac = main_mass / total_d;
        // Dimensionless mass-fraction checks avoid unit mismatch between sm[b] and ld[b].
        const bool peak_significant = (main_bin_frac >= 0.002) || (main_mass_frac >= 0.02) || (hist.bins[main_bin] >= 10u);
        const bool valley_deep = (v_for_ratio <= 0.75 * m_for_ratio) &&
                                 (v_for_ratio <= 0.85 * peak_ref || main_mass_frac >= 0.05);
        if (valley_deep && peak_significant) {
            est.valley = static_cast<int>(CoverageHistogram::bucket_rep(best_v_bin));
            est.has_clear_valley = true;
        }
    }

    if (!is_meta) {
        if (est.has_clear_valley) {
            uint32_t upper = (est.main_peak >= 200)
                ? std::max<uint32_t>(10u, static_cast<uint32_t>(est.main_peak) / 50u)
                : 10u;
            if (expected_peak >= 4.0) {
                uint32_t exp_cap = std::max<uint32_t>(2u, static_cast<uint32_t>(std::floor(0.45 * expected_peak)));
                upper = std::min(upper, exp_cap);
            }
            if (est.main_peak > 0) {
                double ref_lam = static_cast<double>(est.main_peak);
                if (expected_peak >= 4.0) ref_lam = std::min(ref_lam, expected_peak);
                // Protect low-coverage single-copy k-mers: cap min_cov so P(X < min_cov | lambda) <= 1e-3.
                uint32_t poisson_cap = 2u;
                while (poisson_cap < upper &&
                       poisson_lower_tail(ref_lam, static_cast<int>(poisson_cap + 1u)) <= 1e-3) {
                    ++poisson_cap;
                }
                upper = std::min(upper, poisson_cap);
            }
            est.min_cov = static_cast<uint32_t>(std::clamp(est.valley, 2, static_cast<int>(upper)));
        } else {
            est.min_cov = 2;
        }
    } else {
        // Metagenome: protect low-abundance companions (e.g. 6x) by defaulting to min_cov=2;
        // only raise up to 4 when the main peak is deep enough to produce a 2x-3x sequencing-error
        // cloud (main_peak >= 120 -> lambda_err >= 0.2 at ~0.5% error) and the valley is deep (<5% of main).
        if (est.has_clear_valley && est.main_peak >= 120 && best_v_bin > 0 && main_bin > 0 && main_val > 0.0 &&
            ratio_curve[best_v_bin] < 0.05 * main_val) {
            est.min_cov = std::clamp<uint32_t>(static_cast<uint32_t>(est.valley), 2u, 4u);
        } else {
            est.min_cov = 2u;
        }
    }
    return est;
}

// Backward-compatible overload for legacy 256-bin histograms
inline SnrEstimate estimate_spectral_snr_valley(
    const std::array<uint64_t, 256>& hist,
    const std::string& mode
) {
    CoverageHistogram ch;
    for (size_t c = 1; c < 256; ++c) {
        if (hist[c] > 0) ch.add(static_cast<uint32_t>(c), hist[c]);
    }
    return estimate_spectral_snr_valley(ch, mode);
}

// Predict effective k-mer depth for the next tier based on read-length overlap decay
inline double predict_next_tier_depth(
    int prev_k,
    int next_k,
    int prev_main_peak,
    double mean_read_len
) noexcept {
    if (prev_k <= 0 || prev_main_peak <= 0 || mean_read_len <= static_cast<double>(next_k)) {
        return static_cast<double>(prev_main_peak);
    }
    double num = std::max(1.0, mean_read_len - static_cast<double>(next_k) + 1.0);
    double den = std::max(1.0, mean_read_len - static_cast<double>(prev_k) + 1.0);
    return static_cast<double>(prev_main_peak) * num / den;
}

// Depth-aware early stop gate for very high k tiers (> 99) only
inline bool should_skip_high_k_tier(
    int prev_k,
    int next_k,
    int prev_main_peak,
    double mean_read_len
) noexcept {
    if (next_k <= 99) return false;
    if (prev_k <= 0 || prev_main_peak <= 0 || mean_read_len <= static_cast<double>(next_k)) return false;
    return predict_next_tier_depth(prev_k, next_k, prev_main_peak, mean_read_len) < 8.0;
}

// Generic Unitig representation (used across all k-tiers and graph stages)
struct Unitig {
    uint32_t id = 0;
    std::string seq;
    double cov = 0.0;
    bool is_circular = false;
    bool active = true;
};

// 64-sharded single-strand canonical k-mer counter with:
// - Sharded lock-free atomic blocked Bloom Filter 1x pre-filter (zero false negatives under concurrency)
// - uint32_t counts with bit 31 reserved as in-place visited flag for unitig extraction
template <typename IntType>
class CanonicalKmerTable {
public:
    static constexpr int NUM_PARTS = 64;
    static constexpr uint32_t VISITED_BIT = 0x80000000u;
    static constexpr uint32_t COUNT_MASK = 0x7FFFFFFFu;

    int k;
    int threads;
    KmerCodec<IntType> codec;
    std::array<FlatRobinHoodMap<IntType, uint32_t>, NUM_PARTS> parts;
    std::array<SpinLock, NUM_PARTS> locks;
    std::array<std::atomic<uint64_t>, NUM_PARTS> approx_1x_filtered{};

    bool bloom_enabled = true;
    size_t bloom_words_per_part = 0;
    size_t bloom_word_mask = 0;
    std::array<std::unique_ptr<std::atomic<uint64_t>[]>, NUM_PARTS> bloom_parts;

    static size_t next_pow2_size(size_t n) noexcept {
        size_t cap = 1;
        while (cap < n) cap <<= 1;
        return cap;
    }

    static constexpr size_t MAX_INIT_PER_PART = 131072u; // ~8.39M entries across 64 shards; larger tables grow via rehash

    CanonicalKmerTable(
        int k_val,
        int n_threads,
        size_t init_per_part = 16384,
        size_t bloom_bytes_total = 0,
        bool enable_bloom = true,
        size_t est_unique_hint = 0
    )
        : k(k_val), threads(std::max(1, n_threads)), codec(k_val), bloom_enabled(enable_bloom) {
        // Respect caller init_per_part (or capped est_unique_hint) instead of blindly inflating
        // from bloom_bytes_total (which scales with total read bases, not unique solid k-mers).
        size_t effective_init = std::max<size_t>(16u, init_per_part);
        if (est_unique_hint > 0u) {
            // FlatRobinHoodMap::reserve already divides by max_load_factor_; avoid extra 1.10x that tips power-of-2 boundaries.
            size_t raw_per_part = (est_unique_hint + static_cast<size_t>(NUM_PARTS) - 1u) / static_cast<size_t>(NUM_PARTS);
            effective_init = std::clamp<size_t>(raw_per_part, 256u, 262144u);
        }
        #pragma omp parallel for num_threads(threads) schedule(static)
        for (int i = 0; i < NUM_PARTS; ++i) {
            parts[static_cast<size_t>(i)].reserve(effective_init);
            approx_1x_filtered[static_cast<size_t>(i)].store(0ULL, std::memory_order_relaxed);
        }
        if (bloom_enabled) {
            size_t total_bytes = bloom_bytes_total;
            if (total_bytes == 0) {
                total_bytes = std::clamp<size_t>(
                    init_per_part * static_cast<size_t>(NUM_PARTS) * 8ULL,
                    16ULL * 1024 * 1024,
                    512ULL * 1024 * 1024
                );
            } else {
                total_bytes = std::clamp<size_t>(total_bytes, 256ULL * 1024, 512ULL * 1024 * 1024);
            }
            size_t bytes_per_part = std::max<size_t>(4ULL * 1024, total_bytes / static_cast<size_t>(NUM_PARTS));
            size_t words = next_pow2_size(bytes_per_part / sizeof(uint64_t));
            if (words > (1ULL << 20)) words = (1ULL << 20); // cap 8 MB per shard (512 MB total)
            bloom_words_per_part = words;
            bloom_word_mask = words - 1;
            #pragma omp parallel for num_threads(threads) schedule(static)
            for (int i = 0; i < NUM_PARTS; ++i) {
                auto ptr = std::make_unique<std::atomic<uint64_t>[]>(words);
#if !defined(__cpp_lib_atomic_value_initialization) || __cpp_lib_atomic_value_initialization < 201911L
                for (size_t w = 0; w < words; ++w) {
                    ptr[w].store(0ULL, std::memory_order_relaxed);
                }
#endif
                bloom_parts[static_cast<size_t>(i)] = std::move(ptr);
            }
        }
    }

    // Pre-size all 64 shards based on estimated total unique canonical k-mers, capped to avoid blind over-allocation.
    void reserve_estimated(size_t est_unique_kmers) {
        if (est_unique_kmers == 0u) return;
        size_t raw_per_part = (est_unique_kmers + static_cast<size_t>(NUM_PARTS) - 1u) / static_cast<size_t>(NUM_PARTS);
        size_t per_part = std::clamp<size_t>(raw_per_part, 256u, MAX_INIT_PER_PART);
        #pragma omp parallel for num_threads(threads) schedule(static)
        for (int i = 0; i < NUM_PARTS; ++i) {
            parts[static_cast<size_t>(i)].reserve(per_part);
        }
    }

    static inline int part_of_hash(uint64_t h) noexcept {
        return static_cast<int>((h >> 58) & (NUM_PARTS - 1));
    }

    inline int part_of(const IntType& canon_km) const noexcept {
        return part_of_hash(KmerHasher<IntType>{}(canon_km));
    }

    inline uint64_t bloom_word_mask_of(uint64_t h, size_t& widx_out) const noexcept {
        const uint64_t bh = splitmix64(h ^ 0xA0761D6478BD642FULL);
        widx_out = static_cast<size_t>(bh >> 6) & bloom_word_mask;
        const uint32_t b1 = static_cast<uint32_t>(bh & 63u);
        // Branchless uniform sampling of 2 distinct non-zero offsets in [1, 63]
        const uint32_t d1 = 1u + static_cast<uint32_t>((((bh >> 26) & 0xFFFFu) * 63u) >> 16);
        const uint32_t d2 = 1u + static_cast<uint32_t>((((bh >> 42) & 0xFFFFu) * 62u) >> 16);
        const uint32_t off3 = d2 + static_cast<uint32_t>(d2 >= d1);
        const uint32_t b2 = (b1 + d1) & 63u;
        const uint32_t b3 = (b1 + off3) & 63u;
        return (1ULL << b1) | (1ULL << b2) | (1ULL << b3);
    }

    // Release Bloom filter memory once ingestion/projection stages no longer need it.
    void release_bloom() {
        for (int i = 0; i < NUM_PARTS; ++i) {
            bloom_parts[static_cast<size_t>(i)].reset();
        }
        bloom_words_per_part = 0;
        bloom_word_mask = 0;
        bloom_enabled = false;
    }

    // Single-word 3-bit blocked atomic Bloom Filter test-and-test-and-set (precomputed widx/mask).
    inline bool bloom_seen_before_pre(int p, size_t widx, uint64_t mask) noexcept {
        auto& cell = bloom_parts[static_cast<size_t>(p)][widx];
        if ((cell.load(std::memory_order_relaxed) & mask) == mask) return true;
        const uint64_t old = cell.fetch_or(mask, std::memory_order_relaxed);
        return (old & mask) == mask;
    }

    // Single-word 3-bit blocked atomic Bloom Filter test-and-test-and-set.
    // Relaxed read fast path avoids RMW cache-line ping-pong on already-seen k-mers.
    inline bool bloom_seen_before(int p, uint64_t h) noexcept {
        if (!bloom_enabled) return true;
        size_t widx = 0;
        const uint64_t mask = bloom_word_mask_of(h, widx);
        return bloom_seen_before_pre(p, widx, mask);
    }

    inline bool bloom_test_only(int p, uint64_t h) const noexcept {
        if (!bloom_enabled) return false;
        size_t widx = 0;
        const uint64_t mask = bloom_word_mask_of(h, widx);
        const uint64_t cur = bloom_parts[static_cast<size_t>(p)][widx].load(std::memory_order_relaxed);
        return (cur & mask) == mask;
    }

    uint64_t approx_1x_filtered_total() const noexcept {
        uint64_t s = 0ULL;
        for (int p = 0; p < NUM_PARTS; ++p) {
            s += approx_1x_filtered[static_cast<size_t>(p)].load(std::memory_order_relaxed);
        }
        return s;
    }

    inline uint32_t get_count(const IntType& canon_km) const noexcept {
        uint64_t h = KmerHasher<IntType>{}(canon_km);
        int p = part_of_hash(h);
        const uint32_t* ptr = parts[static_cast<size_t>(p)].find_by_hash(canon_km, h);
        return ptr ? (*ptr & COUNT_MASK) : 0u;
    }

    struct HashedKmer {
        IntType key;
        uint64_t h;
        uint32_t delta;
    };

    inline void flush_hashed_bucket(int p, const std::vector<HashedKmer>& bucket) {
        if (bucket.empty()) return;
        SpinLockGuard g(locks[static_cast<size_t>(p)]);
        auto& mp = parts[static_cast<size_t>(p)];
        const size_t n = bucket.size();
        if (bloom_enabled) {
            for (size_t i = 0; i < n; ++i) {
                if (i + 4u < n) {
                    const size_t pf_idx = mp.index_of_hash(bucket[i + 4u].h);
                    prefetch_write_t1(&mp.slot_at(pf_idx));
                }
                const auto& item = bucket[i];
                const uint32_t init_v = (item.delta >= COUNT_MASK) ? COUNT_MASK : (1u + item.delta);
                mp.add_sat_init_capped_with_hash(item.key, item.h, init_v, item.delta, COUNT_MASK);
            }
        } else {
            for (size_t i = 0; i < n; ++i) {
                if (i + 4u < n) {
                    const size_t pf_idx = mp.index_of_hash(bucket[i + 4u].h);
                    prefetch_write_t1(&mp.slot_at(pf_idx));
                }
                const auto& item = bucket[i];
                mp.add_sat_capped_with_hash(item.key, item.h, item.delta, COUNT_MASK);
            }
        }
    }

    inline void flush_bucket(int p, const std::vector<IntType>& bucket) {
        if (bucket.empty()) return;
        SpinLockGuard g(locks[static_cast<size_t>(p)]);
        auto& mp = parts[static_cast<size_t>(p)];
        if (bloom_enabled) {
            for (const auto& km : bucket) {
                mp.add_sat_init_capped(km, 2u, 1u, COUNT_MASK);
            }
        } else {
            for (const auto& km : bucket) {
                mp.add_sat_capped(km, 1u, COUNT_MASK);
            }
        }
    }

    // Parallel batch ingestion; splits on N / non-ACGT bases without dropping reads
    void ingest_batch(const std::vector<std::string>& reads) {
        int n = static_cast<int>(reads.size());
        if (n == 0) return;
        constexpr size_t BUCKET_FLUSH = (sizeof(IntType) <= 16u) ? 512u : 256u;

        #pragma omp parallel num_threads(threads)
        {
            std::array<std::vector<HashedKmer>, NUM_PARTS> local;
            std::array<uint64_t, NUM_PARTS> local_1x{};
            for (int p = 0; p < NUM_PARTS; ++p) local[static_cast<size_t>(p)].reserve(BUCKET_FLUSH);

            #pragma omp for schedule(dynamic, 256)
            for (int r = 0; r < n; ++r) {
                const std::string& s = reads[static_cast<size_t>(r)];
                const size_t L = s.size();
                if (L < static_cast<size_t>(k)) continue;

                IntType fwd = codec.zero();
                IntType rc = codec.zero();
                int valid = 0;
                for (size_t i = 0; i < L; ++i) {
                    uint8_t b = char_to_2bit(s[i]);
                    if (b == 0xFF) {
                        fwd = codec.zero();
                        rc = codec.zero();
                        valid = 0;
                        continue;
                    }
                    if (valid < k) {
                        fwd = codec.shift_left(fwd, b);
                        valid++;
                        if (valid < k) continue;
                        rc = codec.rev_comp(fwd);
                    } else {
                        codec.shift_left_pair(fwd, rc, b);
                    }
                    IntType ck = (fwd < rc) ? fwd : rc;
                    uint64_t h = KmerHasher<IntType>{}(ck);
                    int p = part_of_hash(h);
                    if (!bloom_seen_before(p, h)) {
                        local_1x[static_cast<size_t>(p)]++;
                        continue;
                    }
                    auto& bkt = local[static_cast<size_t>(p)];
                    bkt.push_back(HashedKmer{ck, h, 1u});
                    if (bkt.size() >= BUCKET_FLUSH) {
                        flush_hashed_bucket(p, bkt);
                        bkt.clear();
                    }
                }
            }
            for (int p = 0; p < NUM_PARTS; ++p) {
                if (local_1x[static_cast<size_t>(p)] > 0) {
                    approx_1x_filtered[static_cast<size_t>(p)].fetch_add(local_1x[static_cast<size_t>(p)], std::memory_order_relaxed);
                }
                if (!local[static_cast<size_t>(p)].empty()) {
                    flush_hashed_bucket(p, local[static_cast<size_t>(p)]);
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

    // Zero-I/O, zero-copy ingestion directly from packed ReadPairPool with
    // branchless N-free fast path, 8-ahead Bloom read prefetching, L1/L2 write-combining cache,
    // and pre-hashed shard flush.
    size_t ingest_pool(
        const ReadPairPool& pool,
        const std::vector<uint32_t>* skip_merged_pair_map = nullptr,
        const std::vector<uint8_t>* periodic_ambig = nullptr
    ) {
        const size_t nslots = pool.slot_count();
        if (!pool.loaded || nslots == 0) return 0;
        constexpr size_t BUCKET_FLUSH = (sizeof(IntType) <= 16u) ? 512u : 256u;
        constexpr size_t LC_SIZE = 1024u;
        constexpr size_t LC_MASK = LC_SIZE - 1u;
        constexpr size_t LC_PROBE_WINDOW = 8192u;
        constexpr size_t KMER_BATCH = 128u;
        constexpr size_t PF_AHEAD = 8u;
        struct LcSlot {
            IntType key{};
            uint64_t h = 0ULL;
            uint32_t cnt = 0u;
        };
        struct PendingKmer {
            IntType ck{};
            uint64_t h = 0ULL;
            uint64_t bmask = 0ULL;
            size_t widx = 0u;
            int p = 0;
        };

        #pragma omp parallel num_threads(threads)
        {
            std::array<std::vector<HashedKmer>, NUM_PARTS> local;
            std::array<uint64_t, NUM_PARTS> local_1x{};
            for (int p = 0; p < NUM_PARTS; ++p) local[static_cast<size_t>(p)].reserve(BUCKET_FLUSH);
            std::vector<LcSlot> lc(LC_SIZE);
            std::vector<PendingKmer> pending;
            pending.reserve(KMER_BATCH);
            size_t lc_probes = 0u;
            size_t lc_hits = 0u;
            bool lc_active = true;

            auto push_to_bucket = [&](const IntType& key, uint64_t h, int p, uint32_t delta) {
                auto& bkt = local[static_cast<size_t>(p)];
                bkt.push_back(HashedKmer{key, h, delta});
                if (bkt.size() >= BUCKET_FLUSH) {
                    flush_hashed_bucket(p, bkt);
                    bkt.clear();
                }
            };

            auto flush_lc = [&]() {
                for (auto& s : lc) {
                    if (s.cnt > 0u) {
                        push_to_bucket(s.key, s.h, part_of_hash(s.h), s.cnt);
                        s.cnt = 0u;
                    }
                }
            };

            auto emit_after_bloom = [&](const IntType& ck, uint64_t h, int p) {
                if (!lc_active) {
                    push_to_bucket(ck, h, p, 1u);
                    return;
                }
                auto& sl = lc[static_cast<size_t>(h) & LC_MASK];
                if (sl.cnt != 0u) {
                    if (sl.h == h && sl.key == ck) {
                        if (sl.cnt < COUNT_MASK) {
                            sl.cnt++;
                        } else {
                            push_to_bucket(sl.key, sl.h, part_of_hash(sl.h), sl.cnt);
                            sl.cnt = 1u;
                        }
                        if (lc_probes < LC_PROBE_WINDOW) {
                            lc_hits++;
                            if (++lc_probes == LC_PROBE_WINDOW && lc_hits * 100u < LC_PROBE_WINDOW * 15u) {
                                flush_lc();
                                lc_active = false;
                            }
                        }
                        return;
                    }
                    push_to_bucket(sl.key, sl.h, part_of_hash(sl.h), sl.cnt);
                }
                sl.key = ck;
                sl.h = h;
                sl.cnt = 1u;
                if (lc_probes < LC_PROBE_WINDOW) {
                    if (++lc_probes == LC_PROBE_WINDOW && lc_hits * 100u < LC_PROBE_WINDOW * 15u) {
                        flush_lc();
                        lc_active = false;
                    }
                }
            };

            auto flush_pending = [&]() {
                const size_t n = pending.size();
                if (n == 0u) return;
                if (bloom_enabled) {
                    for (size_t i = 0u; i < n && i < PF_AHEAD; ++i) {
                        prefetch_read_t0(&bloom_parts[static_cast<size_t>(pending[i].p)][pending[i].widx]);
                    }
                    for (size_t i = 0u; i < n; ++i) {
                        if (i + PF_AHEAD < n) {
                            const auto& pf = pending[i + PF_AHEAD];
                            prefetch_read_t0(&bloom_parts[static_cast<size_t>(pf.p)][pf.widx]);
                        }
                        const auto& it = pending[i];
                        if (!bloom_seen_before_pre(it.p, it.widx, it.bmask)) {
                            local_1x[static_cast<size_t>(it.p)]++;
                            continue;
                        }
                        emit_after_bloom(it.ck, it.h, it.p);
                    }
                } else {
                    for (size_t i = 0u; i < n; ++i) {
                        const auto& it = pending[i];
                        emit_after_bloom(it.ck, it.h, it.p);
                    }
                }
                pending.clear();
            };

            auto emit_kmer = [&](const IntType& ck) {
                const uint64_t h = KmerHasher<IntType>{}(ck);
                const int p = part_of_hash(h);
                PendingKmer pk;
                pk.ck = ck;
                pk.h = h;
                pk.p = p;
                if (bloom_enabled) {
                    pk.bmask = bloom_word_mask_of(h, pk.widx);
                }
                pending.push_back(pk);
                if (pending.size() == KMER_BATCH) {
                    flush_pending();
                }
            };

            #pragma omp for schedule(static, 2048)
            for (size_t slot = 0; slot < nslots; ++slot) {
                if (skip_merged_pair_map != nullptr && pool.has_r2) {
                    const size_t pair_idx = slot >> 1;
                    if (pair_idx < skip_merged_pair_map->size()) {
                        const uint32_t midx = (*skip_merged_pair_map)[pair_idx];
                        const bool is_per = (periodic_ambig != nullptr && midx < periodic_ambig->size() && (*periodic_ambig)[midx] != 0u);
                        if (midx != UINT32_MAX && !is_per) continue;
                    }
                }
                const uint64_t b0 = pool.base_offsets[slot];
                const uint64_t b1 = pool.base_offsets[slot + 1u];
                if (b1 - b0 < static_cast<uint64_t>(k)) continue;

                if (!pool.has_n_in_slot(slot)) {
                    const uint64_t pre_end = b0 + static_cast<uint64_t>(k - 1);
                    IntType fwd = codec.zero();
                    if (pool.packed_2bit) {
                        for (uint64_t pos = b0; pos < pre_end; ++pos) {
                            const uint8_t byte = pool.data[static_cast<size_t>(pos >> 2)];
                            const uint8_t sh = static_cast<uint8_t>((3u - (pos & 3ULL)) * 2u);
                            fwd = codec.shift_left(fwd, static_cast<uint8_t>((byte >> sh) & 0x03u));
                        }
                        {
                            const uint8_t byte = pool.data[static_cast<size_t>(pre_end >> 2)];
                            const uint8_t sh = static_cast<uint8_t>((3u - (pre_end & 3ULL)) * 2u);
                            fwd = codec.shift_left(fwd, static_cast<uint8_t>((byte >> sh) & 0x03u));
                        }
                        IntType rc = codec.rev_comp(fwd);
                        emit_kmer((fwd < rc) ? fwd : rc);

                        uint64_t pos = pre_end + 1u;
                        while (pos < b1 && (pos & 3ULL) != 0ULL) {
                            const uint8_t byte = pool.data[static_cast<size_t>(pos >> 2)];
                            const uint8_t sh = static_cast<uint8_t>((3u - (pos & 3ULL)) * 2u);
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>((byte >> sh) & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                            ++pos;
                        }
                        const uint64_t aligned_end = b1 & ~3ULL;
                        const uint8_t* ptr = pool.data.data() + static_cast<size_t>(pos >> 2);
                        for (; pos < aligned_end; pos += 4ULL, ++ptr) {
                            const uint8_t byte = *ptr;
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>((byte >> 6) & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>((byte >> 4) & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>((byte >> 2) & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>(byte & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                        }
                        while (pos < b1) {
                            const uint8_t byte = pool.data[static_cast<size_t>(pos >> 2)];
                            const uint8_t sh = static_cast<uint8_t>((3u - (pos & 3ULL)) * 2u);
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>((byte >> sh) & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                            ++pos;
                        }
                    } else {
                        for (uint64_t pos = b0; pos < pre_end; ++pos) {
                            const uint8_t byte = pool.data[static_cast<size_t>(pos >> 1)];
                            const uint8_t b = (pos & 1ULL) ? static_cast<uint8_t>(byte & 0x03u) : static_cast<uint8_t>((byte >> 4) & 0x03u);
                            fwd = codec.shift_left(fwd, b);
                        }
                        {
                            const uint8_t byte = pool.data[static_cast<size_t>(pre_end >> 1)];
                            const uint8_t b = (pre_end & 1ULL) ? static_cast<uint8_t>(byte & 0x03u) : static_cast<uint8_t>((byte >> 4) & 0x03u);
                            fwd = codec.shift_left(fwd, b);
                        }
                        IntType rc = codec.rev_comp(fwd);
                        emit_kmer((fwd < rc) ? fwd : rc);

                        uint64_t pos = pre_end + 1u;
                        if ((pos & 1ULL) != 0ULL && pos < b1) {
                            const uint8_t byte = pool.data[static_cast<size_t>(pos >> 1)];
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>(byte & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                            ++pos;
                        }
                        const uint64_t aligned_end = b1 & ~1ULL;
                        const uint8_t* ptr = pool.data.data() + static_cast<size_t>(pos >> 1);
                        for (; pos < aligned_end; pos += 2ULL, ++ptr) {
                            const uint8_t byte = *ptr;
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>((byte >> 4) & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>(byte & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                        }
                        if (pos < b1) {
                            const uint8_t byte = pool.data[static_cast<size_t>(pos >> 1)];
                            codec.shift_left_pair(fwd, rc, static_cast<uint8_t>((byte >> 4) & 0x03u));
                            emit_kmer((fwd < rc) ? fwd : rc);
                        }
                    }
                } else {
                    IntType fwd = codec.zero();
                    IntType rc = codec.zero();
                    int valid = 0;
                    pool.for_each_base_in_slot(
                        slot,
                        [&](uint8_t b) {
                            if (valid < k) {
                                fwd = codec.shift_left(fwd, b);
                                valid++;
                                if (valid < k) return;
                                rc = codec.rev_comp(fwd);
                            } else {
                                codec.shift_left_pair(fwd, rc, b);
                            }
                            emit_kmer((fwd < rc) ? fwd : rc);
                        },
                        [&]() {
                            fwd = codec.zero();
                            rc = codec.zero();
                            valid = 0;
                        }
                    );
                }
            }
            flush_pending();
            if (lc_active) flush_lc();
            for (int p = 0; p < NUM_PARTS; ++p) {
                if (local_1x[static_cast<size_t>(p)] > 0) {
                    approx_1x_filtered[static_cast<size_t>(p)].fetch_add(local_1x[static_cast<size_t>(p)], std::memory_order_relaxed);
                }
                if (!local[static_cast<size_t>(p)].empty()) {
                    flush_hashed_bucket(p, local[static_cast<size_t>(p)]);
                }
            }
        }
        return pool.total_pairs;
    }

    // Ingest PE-overlap-merged pseudo-long reads into k-mer table without modifying the original PE pool.
    // MergedPoolT contract: size_t size() const, const std::vector<uint64_t>& base_offsets,
    // uint8_t base_2bit_at(uint64_t i) const (0xFF for N, else 0..3).
    template <typename MergedPoolT>
    size_t ingest_merged_pool(const MergedPoolT& mp, bool skip_periodic = false) {
        const size_t nslots = mp.size();
        if (nslots == 0u || mp.base_offsets.size() < nslots + 1u) return 0u;
        constexpr size_t BUCKET_FLUSH = (sizeof(IntType) <= 16u) ? 512u : 256u;
        constexpr size_t LC_SIZE = 1024u;
        constexpr size_t LC_MASK = LC_SIZE - 1u;
        constexpr size_t LC_PROBE_WINDOW = 8192u;
        constexpr size_t KMER_BATCH = 128u;
        constexpr size_t PF_AHEAD = 8u;
        struct LcSlot {
            IntType key{};
            uint64_t h = 0;
            uint32_t cnt = 0;
        };
        struct PendingKmer {
            IntType ck{};
            uint64_t h = 0ULL;
            uint64_t bmask = 0ULL;
            size_t widx = 0u;
            int p = 0;
        };

        #pragma omp parallel num_threads(threads)
        {
            std::array<std::vector<HashedKmer>, NUM_PARTS> local;
            std::array<uint64_t, NUM_PARTS> local_1x{};
            for (int p = 0; p < NUM_PARTS; ++p) local[static_cast<size_t>(p)].reserve(BUCKET_FLUSH);
            std::vector<LcSlot> lc(LC_SIZE);
            std::vector<PendingKmer> pending;
            pending.reserve(KMER_BATCH);
            size_t lc_probes = 0u;
            size_t lc_hits = 0u;
            bool lc_active = true;

            auto push_to_bucket = [&](const IntType& key, uint64_t h, int p, uint32_t delta) {
                auto& bkt = local[static_cast<size_t>(p)];
                bkt.push_back(HashedKmer{key, h, delta});
                if (bkt.size() >= BUCKET_FLUSH) {
                    flush_hashed_bucket(p, bkt);
                    bkt.clear();
                }
            };

            auto flush_lc = [&]() {
                for (auto& s : lc) {
                    if (s.cnt > 0u) {
                        push_to_bucket(s.key, s.h, part_of_hash(s.h), s.cnt);
                        s.cnt = 0u;
                    }
                }
            };

            auto emit_after_bloom = [&](const IntType& ck, uint64_t h, int p) {
                if (!lc_active) {
                    push_to_bucket(ck, h, p, 1u);
                    return;
                }
                auto& sl = lc[static_cast<size_t>(h) & LC_MASK];
                if (sl.cnt != 0u) {
                    if (sl.h == h && sl.key == ck) {
                        if (sl.cnt < COUNT_MASK) {
                            sl.cnt++;
                        } else {
                            push_to_bucket(sl.key, sl.h, part_of_hash(sl.h), sl.cnt);
                            sl.cnt = 1u;
                        }
                        if (lc_probes < LC_PROBE_WINDOW) {
                            lc_hits++;
                            if (++lc_probes == LC_PROBE_WINDOW && lc_hits * 100u < LC_PROBE_WINDOW * 15u) {
                                flush_lc();
                                lc_active = false;
                            }
                        }
                        return;
                    }
                    push_to_bucket(sl.key, sl.h, part_of_hash(sl.h), sl.cnt);
                }
                sl.key = ck;
                sl.h = h;
                sl.cnt = 1u;
                if (lc_probes < LC_PROBE_WINDOW) {
                    if (++lc_probes == LC_PROBE_WINDOW && lc_hits * 100u < LC_PROBE_WINDOW * 15u) {
                        flush_lc();
                        lc_active = false;
                    }
                }
            };

            auto flush_pending = [&]() {
                const size_t n = pending.size();
                if (n == 0u) return;
                if (bloom_enabled) {
                    for (size_t i = 0u; i < n && i < PF_AHEAD; ++i) {
                        prefetch_read_t0(&bloom_parts[static_cast<size_t>(pending[i].p)][pending[i].widx]);
                    }
                    for (size_t i = 0u; i < n; ++i) {
                        if (i + PF_AHEAD < n) {
                            const auto& pf = pending[i + PF_AHEAD];
                            prefetch_read_t0(&bloom_parts[static_cast<size_t>(pf.p)][pf.widx]);
                        }
                        const auto& it = pending[i];
                        if (!bloom_seen_before_pre(it.p, it.widx, it.bmask)) {
                            local_1x[static_cast<size_t>(it.p)]++;
                            continue;
                        }
                        emit_after_bloom(it.ck, it.h, it.p);
                    }
                } else {
                    for (size_t i = 0u; i < n; ++i) {
                        const auto& it = pending[i];
                        emit_after_bloom(it.ck, it.h, it.p);
                    }
                }
                pending.clear();
            };

            auto emit_kmer = [&](const IntType& ck) {
                const uint64_t h = KmerHasher<IntType>{}(ck);
                const int p = part_of_hash(h);
                PendingKmer pk;
                pk.ck = ck;
                pk.h = h;
                pk.p = p;
                if (bloom_enabled) {
                    pk.bmask = bloom_word_mask_of(h, pk.widx);
                }
                pending.push_back(pk);
                if (pending.size() == KMER_BATCH) {
                    flush_pending();
                }
            };

            #pragma omp for schedule(static, 2048)
            for (size_t slot = 0; slot < nslots; ++slot) {
                if (skip_periodic && mp.is_periodic_or_indel(slot)) continue;
                uint64_t b0 = mp.base_offsets[slot];
                uint64_t b1 = mp.base_offsets[slot + 1u];
                if (b1 - b0 < static_cast<uint64_t>(k)) continue;
                IntType fwd = codec.zero();
                IntType rc = codec.zero();
                int valid = 0;
                for (uint64_t i = b0; i < b1; ++i) {
                    uint8_t b = mp.base_2bit_at(i);
                    if (b == 0xFF) {
                        fwd = codec.zero();
                        rc = codec.zero();
                        valid = 0;
                        continue;
                    }
                    if (valid < k) {
                        fwd = codec.shift_left(fwd, b);
                        valid++;
                        if (valid < k) continue;
                        rc = codec.rev_comp(fwd);
                    } else {
                        codec.shift_left_pair(fwd, rc, b);
                    }
                    emit_kmer((fwd < rc) ? fwd : rc);
                }
            }
            flush_pending();
            if (lc_active) flush_lc();
            for (int p = 0; p < NUM_PARTS; ++p) {
                if (local_1x[static_cast<size_t>(p)] > 0) {
                    approx_1x_filtered[static_cast<size_t>(p)].fetch_add(local_1x[static_cast<size_t>(p)], std::memory_order_relaxed);
                }
                if (!local[static_cast<size_t>(p)].empty()) {
                    flush_hashed_bucket(p, local[static_cast<size_t>(p)]);
                }
            }
        }
        return nslots;
    }

    // Inject prior unitigs strictly as continuity floor for missing/sub-threshold k-mers (< min_cov).
    // Never overwrites k-mers whose measured read count is already >= min_cov.
    // Bypasses Bloom Filter to guarantee all qualifying prior continuity k-mers are protected.
    size_t inject_prior_unitigs(
        const std::vector<Unitig>& priors,
        int prev_k,
        uint32_t min_cov,
        double prior_min_cov,
        double mean_read_len = 0.0,
        int cur_main_peak = 0
    ) {
        size_t raised = 0;
        const double cov_floor_in = std::max(2.0, prior_min_cov);
        const size_t min_len = static_cast<size_t>(std::max(prev_k + 10, k));
        const double eff_upper = std::max(static_cast<double>(min_cov), 10.0);
        for (const auto& u : priors) {
            if (!u.active) continue;
            if (u.cov < cov_floor_in) continue;
            if (u.seq.size() < min_len && !u.is_circular) continue;
            // Do not propagate short low-coverage sequencing error islands into higher k-tiers
            if (!u.is_circular && u.seq.size() < 250u && u.cov < 4.0) continue;
            // Under high main peak, block short relative error islands (< 400 bp and < 3% of main peak)
            if (!u.is_circular && cur_main_peak >= 100 && u.seq.size() < 400u &&
                u.cov < 0.03 * static_cast<double>(cur_main_peak)) {
                continue;
            }

            double eff_d = u.cov;
            if (mean_read_len > static_cast<double>(k)) {
                double num = std::max(1.0, mean_read_len - static_cast<double>(k) + 1.0);
                double den = std::max(1.0, mean_read_len - static_cast<double>(prev_k) + 1.0);
                eff_d = u.cov * num / den;
            }
            uint32_t eff_cov = static_cast<uint32_t>(std::clamp(
                std::round(eff_d),
                static_cast<double>(min_cov),
                eff_upper
            ));
            eff_cov = std::min(eff_cov, COUNT_MASK);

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
                    uint64_t h = KmerHasher<IntType>{}(ck);
                    int p = part_of_hash(h);
                    auto& mp = parts[static_cast<size_t>(p)];
                    uint32_t* existing = mp.find_by_hash(ck, h);
                    uint32_t cur_c = existing ? (*existing & COUNT_MASK) : 0u;
                    if (cur_c < min_cov) {
                        mp.raise_min(ck, eff_cov);
                        raised++;
                    }
                }
            }
        }
        return raised;
    }

    // Simplified read-guided Mercy k-mer gap rescue for sparse high-k (k >= 55) low main-peak tiers only.
    // Strictly disabled when k < 55, main_peak > 40, no clear valley, or min_cov < 3.
    // Requires >= 3 consecutive solid k-mers on both flanks and only promotes gap k-mers with count >= 2.
    size_t rescue_mercy_kmers(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        uint32_t min_cov,
        const SnrEstimate& snr,
        const ReadPairPool* pool = nullptr
    ) {
        if (!(k >= 55 && snr.has_clear_valley && snr.main_peak <= 40 && min_cov >= 3u)) return 0;
        const uint32_t target_cov = std::min(min_cov, COUNT_MASK);
        const size_t max_gap_len = static_cast<size_t>(k);

        struct KPosInfo {
            IntType ck;
            int part;
            uint32_t count;
        };

        auto flush_seg = [&](std::vector<KPosInfo>& seg, std::array<std::vector<IntType>, NUM_PARTS>& local_rescue) {
            const size_t m = seg.size();
            if (m < 7) {
                seg.clear();
                return;
            }
            size_t run_solid = 0;
            bool have_left_anchor = false;
            size_t gap_start = 0;
            bool in_gap = false;
            bool gap_valid = false;
            for (size_t i = 0; i < m; ++i) {
                if (seg[i].count >= target_cov) {
                    run_solid++;
                    if (in_gap && run_solid >= 3) {
                        size_t gap_end = i - run_solid + 1;
                        size_t gap_len = gap_end - gap_start;
                        if (gap_valid && gap_len >= 1 && gap_len <= max_gap_len) {
                            for (size_t g = gap_start; g < gap_end; ++g) {
                                local_rescue[static_cast<size_t>(seg[g].part)].push_back(seg[g].ck);
                            }
                        }
                        in_gap = false;
                        gap_valid = false;
                        have_left_anchor = true;
                    } else if (!in_gap && run_solid >= 3) {
                        have_left_anchor = true;
                    }
                } else {
                    if (in_gap) {
                        if (run_solid > 0) {
                            in_gap = false;
                            gap_valid = false;
                            have_left_anchor = false;
                        } else if (seg[i].count < 2u || (i - gap_start + 1) > max_gap_len) {
                            gap_valid = false;
                        }
                    } else if (have_left_anchor) {
                        in_gap = true;
                        gap_start = i;
                        gap_valid = (seg[i].count >= 2u);
                    }
                    run_solid = 0;
                }
            }
            seg.clear();
        };

        auto scan_read_into = [&](
            std::string_view sv,
            std::vector<KPosInfo>& seg,
            std::array<std::vector<IntType>, NUM_PARTS>& local_rescue
        ) {
            if (sv.size() < static_cast<size_t>(k)) return;
            seg.clear();
            IntType fwd = codec.zero();
            IntType rc = codec.zero();
            int valid = 0;
            for (size_t i = 0; i < sv.size(); ++i) {
                uint8_t b = char_to_2bit(sv[i]);
                if (b == 0xFF) {
                    flush_seg(seg, local_rescue);
                    fwd = codec.zero();
                    rc = codec.zero();
                    valid = 0;
                    continue;
                }
                if (valid < k) {
                    fwd = codec.shift_left(fwd, b);
                    valid++;
                    if (valid < k) continue;
                    rc = codec.rev_comp(fwd);
                } else {
                    codec.shift_left_pair(fwd, rc, b);
                }
                const IntType ck = (fwd < rc) ? fwd : rc;
                const uint64_t h = KmerHasher<IntType>{}(ck);
                const int p = part_of_hash(h);
                const uint32_t* ptr = parts[static_cast<size_t>(p)].find_by_hash(ck, h);
                const uint32_t c = ptr ? (*ptr & COUNT_MASK) : 0u;
                seg.push_back({ck, p, c});
            }
            flush_seg(seg, local_rescue);
        };

        std::array<std::vector<IntType>, NUM_PARTS> global_rescue;
        if (pool && pool->loaded) {
            const size_t nslots = pool->slot_count();
            #pragma omp parallel num_threads(threads)
            {
                std::array<std::vector<IntType>, NUM_PARTS> local_rescue;
                std::vector<KPosInfo> seg;
                seg.reserve(512);
                #pragma omp for schedule(static, 2048)
                for (size_t slot = 0; slot < nslots; ++slot) {
                    if (pool->seq_len(slot) < static_cast<size_t>(k)) continue;
                    seg.clear();
                    IntType fwd = codec.zero();
                    IntType rc = codec.zero();
                    int valid = 0;
                    pool->for_each_base_in_slot(
                        slot,
                        [&](uint8_t b) {
                            if (valid < k) {
                                fwd = codec.shift_left(fwd, b);
                                valid++;
                                if (valid < k) return;
                                rc = codec.rev_comp(fwd);
                            } else {
                                codec.shift_left_pair(fwd, rc, b);
                            }
                            const IntType ck = (fwd < rc) ? fwd : rc;
                            const uint64_t h = KmerHasher<IntType>{}(ck);
                            const int p = part_of_hash(h);
                            const uint32_t* ptr = parts[static_cast<size_t>(p)].find_by_hash(ck, h);
                            const uint32_t c = ptr ? (*ptr & COUNT_MASK) : 0u;
                            seg.push_back({ck, p, c});
                        },
                        [&]() {
                            flush_seg(seg, local_rescue);
                            fwd = codec.zero();
                            rc = codec.zero();
                            valid = 0;
                        }
                    );
                    flush_seg(seg, local_rescue);
                }
                #pragma omp critical(mercy_merge)
                {
                    for (int p = 0; p < NUM_PARTS; ++p) {
                        auto& src = local_rescue[static_cast<size_t>(p)];
                        auto& dst = global_rescue[static_cast<size_t>(p)];
                        dst.insert(dst.end(), src.begin(), src.end());
                    }
                }
            }
        } else {
            FastqFileReader r1(fq1);
            bool has_r2 = (!fq2.empty() && fq2 != "-");
            FastqFileReader r2(has_r2 ? fq2 : "");
            if (!r1.is_open()) return 0;

            constexpr size_t BATCH_SIZE = 16384;
            std::vector<std::string> batch;
            batch.reserve(BATCH_SIZE);
            std::string s1, s2;
            size_t pairs = 0;

            auto process_batch = [&]() {
                int n = static_cast<int>(batch.size());
                if (n == 0) return;
                #pragma omp parallel num_threads(threads)
                {
                    std::array<std::vector<IntType>, NUM_PARTS> local_rescue;
                    std::vector<KPosInfo> seg;
                    seg.reserve(512);
                    #pragma omp for schedule(dynamic, 256)
                    for (int i = 0; i < n; ++i) {
                        scan_read_into(batch[static_cast<size_t>(i)], seg, local_rescue);
                    }
                    #pragma omp critical(mercy_merge)
                    {
                        for (int p = 0; p < NUM_PARTS; ++p) {
                            auto& src = local_rescue[static_cast<size_t>(p)];
                            auto& dst = global_rescue[static_cast<size_t>(p)];
                            dst.insert(dst.end(), src.begin(), src.end());
                        }
                    }
                }
            };

            while (true) {
                if (max_pairs > 0 && pairs >= max_pairs) break;
                bool ok1 = r1.next_seq(s1);
                bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
                if (!ok1 && !ok2) break;
                pairs++;
                if (ok1 && s1.size() >= static_cast<size_t>(k)) batch.push_back(std::move(s1));
                if (ok2 && s2.size() >= static_cast<size_t>(k)) batch.push_back(std::move(s2));
                if (batch.size() >= BATCH_SIZE) {
                    process_batch();
                    batch.clear();
                }
            }
            if (!batch.empty()) {
                process_batch();
                batch.clear();
            }
        }

        size_t rescued_unique = 0;
        #pragma omp parallel num_threads(threads) reduction(+:rescued_unique)
        {
            #pragma omp for schedule(dynamic, 1)
            for (int p = 0; p < NUM_PARTS; ++p) {
                auto& mp = parts[static_cast<size_t>(p)];
                for (const auto& ck : global_rescue[static_cast<size_t>(p)]) {
                    uint32_t* ptr = mp.find(ck);
                    if (ptr && (*ptr & COUNT_MASK) >= 2u && (*ptr & COUNT_MASK) < target_cov) {
                        *ptr = (*ptr & VISITED_BIT) | target_cov;
                        rescued_unique++;
                    }
                }
            }
        }
        return rescued_unique;
    }

    // Build segmented exact + log-binned coverage histogram
    CoverageHistogram build_histogram() const {
        CoverageHistogram global_hist;
        #pragma omp parallel num_threads(threads)
        {
            CoverageHistogram local_hist;
            #pragma omp for schedule(static)
            for (int p = 0; p < NUM_PARTS; ++p) {
                parts[static_cast<size_t>(p)].for_each([&](const IntType&, uint32_t raw_val) {
                    uint32_t c = raw_val & COUNT_MASK;
                    if (c == 0u) return;
                    local_hist.add(c);
                });
            }
            #pragma omp critical
            {
                global_hist.merge_from(local_hist);
            }
        }
        if (bloom_enabled && global_hist.bins[1] == 0) {
            uint64_t est1x = 0;
            uint64_t total_tbl = 0;
            for (int p = 0; p < NUM_PARTS; ++p) {
                est1x += approx_1x_filtered[static_cast<size_t>(p)].load(std::memory_order_relaxed);
                total_tbl += static_cast<uint64_t>(parts[static_cast<size_t>(p)].size());
            }
            // Estimate 3-bit single-word Bloom false-positive rate from shard 0 occupancy sample.
            // Unbiased inversion:
            //   est1x     ~ (N1 + N_ge2) * (1 - p_fp)
            //   total_tbl ~ N_ge2 + N1 * p_fp
            //   => N1     ~ (est1x - total_tbl * (1 - p_fp)) / (1 - p_fp)^2
            // Reduces to max(0, est1x - total_tbl) when p_fp == 0; guarded against high saturation.
            double p_fp = 0.0;
            if (bloom_words_per_part > 0 && bloom_parts[0]) {
                const size_t sample_words = std::min<size_t>(bloom_words_per_part, 1024u);
                uint64_t set_bits = 0;
                for (size_t w = 0; w < sample_words; ++w) {
                    set_bits += static_cast<uint64_t>(
                        std::popcount(bloom_parts[0][w].load(std::memory_order_relaxed))
                    );
                }
                const double fill = std::clamp(
                    static_cast<double>(set_bits) / static_cast<double>(sample_words * 64u),
                    0.0, 1.0
                );
                const double k_bits = fill * 64.0;
                if (k_bits >= 3.0) {
                    p_fp = std::clamp(
                        (k_bits / 64.0) * ((k_bits - 1.0) / 63.0) * ((k_bits - 2.0) / 62.0),
                        0.0, 1.0
                    );
                }
            }
            if (p_fp >= 0.90) {
                global_hist.bins[1] = 0ULL;
            } else {
                const double q = 1.0 - p_fp;
                const double num = static_cast<double>(est1x) - static_cast<double>(total_tbl) * q;
                global_hist.bins[1] = (num > 0.0) ? static_cast<uint64_t>(std::llround(num / (q * q))) : 0ULL;
            }
        }
        return global_hist;
    }

    // Dead-end-guided 1x Mercy k-mer gap rescue (k >= 31, works even when Bloom filters 1x).
    // Only bridges pairs of solid dead-end k-mers connected by a read with majority-consensus gap (<= max(k + 20, 150) bp).
    // Uses a compact L1/L2 dead-end anchor Bloom filter (256 KB-2 MB) to skip >99% reads with zero false negatives.
    // When snr_ptr supplies a clear valley strictly above min_cov, filters error-valley dead ends by distribution.
    size_t rescue_deadend_1x_mercy_kmers(
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        uint32_t min_cov,
        const std::string& mode,
        const ReadPairPool* pool = nullptr,
        int main_peak = 0,
        double mean_read_len = 0.0,
        const SnrEstimate* snr_ptr = nullptr,
        const MergeReport* merged_pool = nullptr
    ) {
        if (k < 31 || min_cov < 2u) return 0;
        const bool is_meta = (mode == "metagenome" || mode == "meta");
        const size_t max_gap_len = static_cast<size_t>(std::max(k + 20, 150));
        const uint32_t target_cov = std::min(min_cov, COUNT_MASK);
        const bool valley_is_pure_error = (snr_ptr != nullptr && main_peak >= 20 &&
                                           poisson_lower_tail(static_cast<double>(main_peak), snr_ptr->valley) <= 1e-3);
        const bool has_valley_guard = (snr_ptr != nullptr && snr_ptr->has_clear_valley &&
                                       snr_ptr->valley > static_cast<int>(min_cov) &&
                                       valley_is_pure_error);
        const uint32_t valley_cov = has_valley_guard ? static_cast<uint32_t>(snr_ptr->valley) : 0u;
        (void)main_peak;
        (void)mean_read_len;

        auto is_solid_ck = [&](const IntType& ck) -> bool {
            uint64_t h = KmerHasher<IntType>{}(ck);
            int p = part_of_hash(h);
            const uint32_t* ptr = parts[static_cast<size_t>(p)].find_by_hash(ck, h);
            return ptr != nullptr && (*ptr & COUNT_MASK) >= target_cov;
        };
        auto is_solid_pair = [&](const IntType& fwd_n, const IntType& rc_n) -> bool {
            return is_solid_ck((fwd_n < rc_n) ? fwd_n : rc_n);
        };

        // 1. Collect solid dead-end k-mers (bit0: fwd right-dead, bit1: fwd left-dead, bit2: rc right-dead, bit3: rc left-dead)
        // Precompute ck_rc once per k-mer to eliminate 15/16 redundant rev_comp calls.
        FlatRobinHoodMap<IntType, uint8_t> dead_ends(4096, 0.72f);
        auto check_right_dead_pair = [&](const IntType& km, const IntType& km_rc) -> bool {
            for (uint8_t b = 0; b < 4; ++b) {
                const IntType nf = codec.shift_left(km, b);
                const IntType nr = codec.shift_right(km_rc, static_cast<uint8_t>(b ^ 3u));
                if (is_solid_pair(nf, nr)) return false;
            }
            return true;
        };
        auto check_left_dead_pair = [&](const IntType& km, const IntType& km_rc) -> bool {
            for (uint8_t b = 0; b < 4; ++b) {
                const IntType nf = codec.shift_right(km, b);
                const IntType nr = codec.shift_left(km_rc, static_cast<uint8_t>(b ^ 3u));
                if (is_solid_pair(nf, nr)) return false;
            }
            return true;
        };
        // Parallel dead-end collection across all NUM_PARTS shards
        std::vector<std::vector<std::pair<IntType, uint8_t>>> t_dead(static_cast<size_t>(std::max(1, threads)));
        #pragma omp parallel num_threads(std::max(1, threads))
        {
            int tid = omp_get_thread_num();
            auto& local_dead = t_dead[static_cast<size_t>(tid)];
            #pragma omp for schedule(dynamic, 1)
            for (int p = 0; p < NUM_PARTS; ++p) {
                parts[static_cast<size_t>(p)].for_each([&](const IntType& ck, uint32_t raw_val) {
                    uint32_t cv = raw_val & COUNT_MASK;
                    if (cv < target_cov) return;
                    if (has_valley_guard && !is_meta && cv < valley_cov) return;
                    const IntType rc = codec.rev_comp(ck);
                    uint8_t mask = 0u;
                    if (check_right_dead_pair(ck, rc)) mask |= 1u;
                    if (check_left_dead_pair(ck, rc)) mask |= 2u;
                    if (rc != ck) {
                        if (check_right_dead_pair(rc, ck)) mask |= 4u;
                        if (check_left_dead_pair(rc, ck)) mask |= 8u;
                    }
                    if (mask != 0u) local_dead.emplace_back(ck, mask);
                });
            }
        }
        size_t tot_dead = 0;
        for (const auto& v : t_dead) tot_dead += v.size();
        if (tot_dead == 0 || tot_dead > 500000u) return 0;

        // Build compact L1/L2 3-bit dead-end anchor Bloom filter (256 KB..2 MB)
        const size_t dead_bloom_words = next_pow2_size(
            std::clamp<size_t>((tot_dead * 16u + 63u) / 64u, 32768u, 262144u)
        );
        const size_t dead_bloom_mask = dead_bloom_words - 1u;
        std::vector<uint64_t> dead_bloom(dead_bloom_words, 0ULL);
        auto dead_bloom_bits = [&](uint64_t h, size_t& widx_out) noexcept -> uint64_t {
            const uint64_t bh = splitmix64(h ^ 0x9E3779B97F4A7C15ULL);
            widx_out = static_cast<size_t>(bh >> 6) & dead_bloom_mask;
            const uint32_t b1 = static_cast<uint32_t>(bh & 63u);
            const uint32_t d1 = 1u + static_cast<uint32_t>((((bh >> 26) & 0xFFFFu) * 63u) >> 16);
            const uint32_t d2 = 1u + static_cast<uint32_t>((((bh >> 42) & 0xFFFFu) * 62u) >> 16);
            const uint32_t off3 = d2 + static_cast<uint32_t>(d2 >= d1);
            const uint32_t b2 = (b1 + d1) & 63u;
            const uint32_t b3 = (b1 + off3) & 63u;
            return (1ULL << b1) | (1ULL << b2) | (1ULL << b3);
        };
        auto dead_bloom_add = [&](uint64_t h) noexcept {
            size_t wi = 0u;
            const uint64_t bm = dead_bloom_bits(h, wi);
            dead_bloom[wi] |= bm;
        };
        auto dead_bloom_may_contain = [&](uint64_t h) noexcept -> bool {
            size_t wi = 0u;
            const uint64_t bm = dead_bloom_bits(h, wi);
            return (dead_bloom[wi] & bm) == bm;
        };

        dead_ends.reserve(tot_dead + 64u);
        for (auto& v : t_dead) {
            for (const auto& kv : v) {
                dead_ends.set(kv.first, kv.second);
                dead_bloom_add(KmerHasher<IntType>{}(kv.first));
            }
            v.clear();
            v.shrink_to_fit();
        }

        struct DeadPairKey {
            IntType l_km;
            IntType r_km;
            bool operator==(const DeadPairKey& o) const noexcept {
                return l_km == o.l_km && r_km == o.r_km;
            }
        };
        struct DeadPairHash {
            size_t operator()(const DeadPairKey& x) const noexcept {
                uint64_t h1 = KmerHasher<IntType>{}(x.l_km);
                uint64_t h2 = KmerHasher<IntType>{}(x.r_km);
                return static_cast<size_t>(splitmix64(h1 ^ splitmix64(h2 + 0x9E3779B97F4A7C15ULL)));
            }
        };
        constexpr size_t MAX_CANDS_PER_THREAD = 100000u;
        static constexpr size_t MAX_GAP_CANDS = 4u;
        struct GapCand {
            std::string seq;
            uint32_t votes;
            GapCand() : seq(), votes(0u) {}
        };
        struct GapVotes {
            GapCand cands[MAX_GAP_CANDS];
            uint8_t count;
            bool overflow;
            GapVotes() : count(0u), overflow(false) {}

            void add(std::string&& s, uint32_t v = 1u) {
                if (overflow || v == 0u) return;
                for (uint8_t idx = 0; idx < count; ++idx) {
                    if (cands[idx].seq == s) {
                        cands[idx].votes += v;
                        return;
                    }
                }
                if (count >= MAX_GAP_CANDS) {
                    overflow = true;
                    count = 0;
                    for (auto& c : cands) { c.seq.clear(); c.votes = 0u; }
                    return;
                }
                cands[count].seq = std::move(s);
                cands[count].votes = v;
                count++;
            }

            void merge_from(GapVotes&& other) {
                if (overflow) return;
                if (other.overflow) {
                    overflow = true;
                    count = 0;
                    for (auto& c : cands) { c.seq.clear(); c.votes = 0u; }
                    return;
                }
                for (uint8_t idx = 0; idx < other.count; ++idx) {
                    add(std::move(other.cands[idx].seq), other.cands[idx].votes);
                    if (overflow) return;
                }
            }
        };
        using CandMap = std::unordered_map<DeadPairKey, GapVotes, DeadPairHash>;

        auto has_right_dead = [&](const IntType& km) -> bool {
            IntType ck = codec.canonical(km);
            const uint8_t* m = dead_ends.find(ck);
            if (!m) return false;
            return (km == ck) ? ((*m & 1u) != 0u) : ((*m & 4u) != 0u);
        };
        auto has_left_dead = [&](const IntType& km) -> bool {
            IntType ck = codec.canonical(km);
            const uint8_t* m = dead_ends.find(ck);
            if (!m) return false;
            return (km == ck) ? ((*m & 2u) != 0u) : ((*m & 8u) != 0u);
        };
        auto vote_cand = [&](CandMap& cmap, const IntType& l_km, const IntType& r_km, const std::string& gap_seq) {
            IntType r_rc = codec.rev_comp(r_km);
            IntType l_rc = codec.rev_comp(l_km);
            DeadPairKey key{l_km, r_km};
            std::string gseq = gap_seq;
            bool use_rc = false;
            if (r_rc < l_km || (r_rc == l_km && l_rc < r_km)) {
                use_rc = true;
                key = DeadPairKey{r_rc, l_rc};
            }
            if (use_rc) gseq = rev_comp_str(gap_seq);
            auto it = cmap.find(key);
            if (it == cmap.end()) {
                if (cmap.size() >= MAX_CANDS_PER_THREAD) return;
                GapVotes gv;
                gv.add(std::move(gseq), 1u);
                cmap.emplace(key, std::move(gv));
            } else {
                it->second.add(std::move(gseq), 1u);
            }
        };

        auto scan_read = [&](std::string_view sv, CandMap& local_map) {
            const size_t L = sv.size();
            if (L < static_cast<size_t>(k) + 3u) return;

            // Fast pre-screen: skip entire read if zero k-mers hit the compact dead-end Bloom filter
            bool maybe_hits = false;
            {
                IntType pf = codec.zero();
                IntType pr = codec.zero();
                int pv = 0;
                for (size_t i = 0; i < L; ++i) {
                    uint8_t b = char_to_2bit(sv[i]);
                    if (b == 0xFF) { pf = codec.zero(); pr = codec.zero(); pv = 0; continue; }
                    if (pv < k) {
                        pf = codec.shift_left(pf, b);
                        pv++;
                        if (pv < k) continue;
                        pr = codec.rev_comp(pf);
                    } else {
                        codec.shift_left_pair(pf, pr, b);
                    }
                    const IntType ck = (pf < pr) ? pf : pr;
                    if (dead_bloom_may_contain(KmerHasher<IntType>{}(ck))) {
                        maybe_hits = true;
                        break;
                    }
                }
            }
            if (!maybe_hits) return;

            struct PosKm { IntType km; uint32_t solid; size_t pos; };
            std::vector<PosKm> seg;
            seg.reserve(L);

            auto flush = [&]() {
                const size_t m = seg.size();
                if (m < 5) { seg.clear(); return; }
                size_t run = 0;
                bool in_gap = false;
                size_t gap_start = 0;
                IntType l_anchor = codec.zero();
                for (size_t i = 0; i < m; ++i) {
                    if (seg[i].solid) {
                        run++;
                        if (in_gap && run >= 2) {
                            size_t gap_end = i - run + 1;
                            size_t gap_len = gap_end - gap_start;
                            if (gap_len >= 1 && gap_len <= max_gap_len && has_left_dead(seg[gap_end].km)) {
                                // gap_seq covers bases starting at seg[gap_start].pos through seg[gap_end].pos + k - 1
                                size_t sub_pos = seg[gap_start].pos;
                                size_t sub_len = (seg[gap_end].pos - seg[gap_start].pos) + static_cast<size_t>(k);
                                if (sub_pos + sub_len <= L) {
                                    vote_cand(local_map, l_anchor, seg[gap_end].km, std::string(sv.substr(sub_pos, sub_len)));
                                }
                            }
                            in_gap = false;
                        }
                    } else {
                        if (!in_gap && run >= 2 && has_right_dead(seg[i - 1].km)) {
                            in_gap = true;
                            gap_start = i;
                            l_anchor = seg[i - 1].km;
                        } else if (in_gap && (i - gap_start + 1 > max_gap_len || run > 0)) {
                            in_gap = false;
                        }
                        run = 0;
                    }
                }
                seg.clear();
            };

            IntType fwd = codec.zero();
            IntType rc = codec.zero();
            int valid = 0;
            for (size_t i = 0; i < L; ++i) {
                uint8_t b = char_to_2bit(sv[i]);
                if (b == 0xFF) { flush(); fwd = codec.zero(); rc = codec.zero(); valid = 0; continue; }
                if (valid < k) {
                    fwd = codec.shift_left(fwd, b);
                    valid++;
                    if (valid < k) continue;
                    rc = codec.rev_comp(fwd);
                } else {
                    codec.shift_left_pair(fwd, rc, b);
                }
                const IntType ck = (fwd < rc) ? fwd : rc;
                seg.push_back({fwd, is_solid_ck(ck) ? 1u : 0u, i + 1 - static_cast<size_t>(k)});
            }
            flush();
        };

        std::vector<CandMap> t_maps(static_cast<size_t>(std::max(1, threads)));
        if (pool && pool->loaded) {
            const size_t nslots = pool->slot_count();
            #pragma omp parallel num_threads(std::max(1, threads))
            {
                int tid = omp_get_thread_num();
                auto& lm = t_maps[static_cast<size_t>(tid)];
                std::string buf;
                struct PosKm { IntType km; uint32_t solid; size_t pos; };
                std::vector<PosKm> seg;
                seg.reserve(512);
                #pragma omp for schedule(static, 2048)
                for (size_t slot = 0; slot < nslots; ++slot) {
                    const size_t L = pool->seq_len(slot);
                    if (L < static_cast<size_t>(k) + 3u) continue;

                    // Pre-screen with compact dead-end Bloom filter (zero false negatives)
                    bool maybe_hits = false;
                    {
                        IntType pf = codec.zero();
                        IntType pr = codec.zero();
                        int pv = 0;
                        pool->for_each_base_in_slot(
                            slot,
                            [&](uint8_t b) {
                                if (maybe_hits) return;
                                if (pv < k) {
                                    pf = codec.shift_left(pf, b);
                                    pv++;
                                    if (pv < k) return;
                                    pr = codec.rev_comp(pf);
                                } else {
                                    codec.shift_left_pair(pf, pr, b);
                                }
                                const IntType ck = (pf < pr) ? pf : pr;
                                if (dead_bloom_may_contain(KmerHasher<IntType>{}(ck))) {
                                    maybe_hits = true;
                                }
                            },
                            [&]() {
                                pf = codec.zero();
                                pr = codec.zero();
                                pv = 0;
                            }
                        );
                    }
                    if (!maybe_hits) continue;

                    seg.clear();
                    bool decoded = false;
                    auto flush_slot = [&]() {
                        const size_t m = seg.size();
                        if (m < 5) { seg.clear(); return; }
                        size_t run = 0;
                        bool in_gap = false;
                        size_t gap_start = 0;
                        IntType l_anchor = codec.zero();
                        for (size_t i = 0; i < m; ++i) {
                            if (seg[i].solid) {
                                run++;
                                if (in_gap && run >= 2) {
                                    size_t gap_end = i - run + 1;
                                    size_t gap_len = gap_end - gap_start;
                                    if (gap_len >= 1 && gap_len <= max_gap_len && has_left_dead(seg[gap_end].km)) {
                                        size_t sub_pos = seg[gap_start].pos;
                                        size_t sub_len = (seg[gap_end].pos - seg[gap_start].pos) + static_cast<size_t>(k);
                                        if (sub_pos + sub_len <= L) {
                                            if (!decoded) {
                                                pool->decode_slot_into(slot, buf);
                                                decoded = true;
                                            }
                                            vote_cand(lm, l_anchor, seg[gap_end].km, buf.substr(sub_pos, sub_len));
                                        }
                                    }
                                    in_gap = false;
                                }
                            } else {
                                if (!in_gap && run >= 2 && has_right_dead(seg[i - 1].km)) {
                                    in_gap = true;
                                    gap_start = i;
                                    l_anchor = seg[i - 1].km;
                                } else if (in_gap && (i - gap_start + 1 > max_gap_len || run > 0)) {
                                    in_gap = false;
                                }
                                run = 0;
                            }
                        }
                        seg.clear();
                    };

                    IntType fwd = codec.zero();
                    IntType rc = codec.zero();
                    int valid = 0;
                    size_t rel_i = 0;
                    pool->for_each_base_in_slot(
                        slot,
                        [&](uint8_t b) {
                            if (valid < k) {
                                fwd = codec.shift_left(fwd, b);
                                valid++;
                                if (valid >= k) {
                                    rc = codec.rev_comp(fwd);
                                    const IntType ck = (fwd < rc) ? fwd : rc;
                                    seg.push_back({fwd, is_solid_ck(ck) ? 1u : 0u, rel_i + 1u - static_cast<size_t>(k)});
                                }
                            } else {
                                codec.shift_left_pair(fwd, rc, b);
                                const IntType ck = (fwd < rc) ? fwd : rc;
                                seg.push_back({fwd, is_solid_ck(ck) ? 1u : 0u, rel_i + 1u - static_cast<size_t>(k)});
                            }
                            ++rel_i;
                        },
                        [&]() {
                            flush_slot();
                            fwd = codec.zero();
                            rc = codec.zero();
                            valid = 0;
                            ++rel_i;
                        }
                    );
                    flush_slot();
                }
            }
        } else {
            FastqFileReader r1(fq1);
            bool has_r2 = (!fq2.empty() && fq2 != "-");
            FastqFileReader r2(has_r2 ? fq2 : "");
            if (!r1.is_open()) return 0;
            constexpr size_t BS = 16384;
            std::vector<std::string> batch;
            batch.reserve(BS);
            std::string s1, s2;
            size_t pairs = 0;
            auto flush_b = [&]() {
                int nb = static_cast<int>(batch.size());
                if (nb == 0) return;
                #pragma omp parallel num_threads(threads)
                {
                    int tid = omp_get_thread_num();
                    auto& lm = t_maps[static_cast<size_t>(tid)];
                    #pragma omp for schedule(dynamic, 256)
                    for (int i = 0; i < nb; ++i) scan_read(batch[static_cast<size_t>(i)], lm);
                }
            };
            while (true) {
                if (max_pairs > 0 && pairs >= max_pairs) break;
                bool ok1 = r1.next_seq(s1);
                bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
                if (!ok1 && !ok2) break;
                pairs++;
                if (ok1 && s1.size() >= static_cast<size_t>(k) + 3u) batch.push_back(std::move(s1));
                if (ok2 && s2.size() >= static_cast<size_t>(k) + 3u) batch.push_back(std::move(s2));
                if (batch.size() >= BS) { flush_b(); batch.clear(); }
            }
            if (!batch.empty()) { flush_b(); batch.clear(); }
        }

        // Also scan non-ambiguous merged pseudo-long reads with the same dead-end Bloom pre-screen
        // to extend 1x gap rescue across longer merged spans (~146 bp).
        if (merged_pool && merged_pool->size() > 0u) {
            const size_t mn = merged_pool->size();
            #pragma omp parallel num_threads(std::max(1, threads))
            {
                int tid = omp_get_thread_num();
                auto& lm = t_maps[static_cast<size_t>(tid)];
                std::string mseq;
                #pragma omp for schedule(static, 2048)
                for (size_t midx = 0; midx < mn; ++midx) {
                    if (merged_pool->is_periodic_or_indel(midx)) continue;
                    const size_t L = merged_pool->seq_len(midx);
                    if (L < static_cast<size_t>(k) + 3u) continue;
                    const uint64_t b0 = merged_pool->base_offsets[midx];
                    const uint64_t b1 = merged_pool->base_offsets[midx + 1u];

                    bool maybe_hits = false;
                    {
                        IntType pf = codec.zero();
                        IntType pr = codec.zero();
                        int pv = 0;
                        for (uint64_t i = b0; i < b1; ++i) {
                            const uint8_t b = merged_pool->base_2bit_at(i);
                            if (b == 0xFFu) { pf = codec.zero(); pr = codec.zero(); pv = 0; continue; }
                            if (pv < k) {
                                pf = codec.shift_left(pf, b);
                                pv++;
                                if (pv < k) continue;
                                pr = codec.rev_comp(pf);
                            } else {
                                codec.shift_left_pair(pf, pr, b);
                            }
                            const IntType ck = (pf < pr) ? pf : pr;
                            if (dead_bloom_may_contain(KmerHasher<IntType>{}(ck))) {
                                maybe_hits = true;
                                break;
                            }
                        }
                    }
                    if (!maybe_hits) continue;
                    merged_pool->decode_into(midx, mseq);
                    scan_read(mseq, lm);
                }
            }
        }

        CandMap global_cands;
        for (auto& lm : t_maps) {
            for (auto& kv : lm) {
                auto it = global_cands.find(kv.first);
                if (it == global_cands.end()) {
                    global_cands.emplace(kv.first, std::move(kv.second));
                } else {
                    it->second.merge_from(std::move(kv.second));
                }
            }
            lm.clear();
        }

        size_t rescued_kmers = 0;
        for (const auto& kv : global_cands) {
            const auto& gv = kv.second;
            if (gv.overflow || gv.count == 0u) continue;
            uint32_t tot_v = 0u;
            uint32_t best_v = 0u;
            size_t best_idx = 0u;
            for (uint8_t idx = 0u; idx < gv.count; ++idx) {
                uint32_t v = gv.cands[idx].votes;
                tot_v += v;
                if (v > best_v) {
                    best_v = v;
                    best_idx = idx;
                }
            }
            if (tot_v == 0u) continue;
            const std::string& best_seq = gv.cands[best_idx].seq;
            if (best_seq.size() < static_cast<size_t>(k)) continue;
            // Require >= 80% majority consensus across observed gap sequences
            if (static_cast<double>(best_v) < 0.80 * static_cast<double>(tot_v)) continue;

            uint32_t c_l = get_count(codec.canonical(kv.first.l_km));
            uint32_t c_r = get_count(codec.canonical(kv.first.r_km));
            uint32_t cov_end = std::min(c_l, c_r);
            uint32_t cov_max = std::max(c_l, c_r);
            const bool compat_pair = (cov_end >= target_cov && static_cast<double>(cov_max) <= 2.5 * static_cast<double>(cov_end));

            if (has_valley_guard) {
                if (!is_meta) {
                    if (cov_end < valley_cov) continue;
                    if (valley_cov >= 30u && best_v < 3u) continue;
                    if (valley_cov >= 15u && best_v < 2u) continue;
                } else {
                    if (!compat_pair) continue;
                    // In metagenome mode, compatible low-coverage dead-end pairs (e.g. 6x companion)
                    // naturally have 1x gaps with best_v == 1; only require >=2 votes on higher-depth backbones.
                    if (cov_end >= valley_cov && best_v < 2u) continue;
                }
            }
            // Reject extreme asymmetric error-tip-to-backbone junctions
            if (cov_max >= 50u && cov_end * 20u < cov_max && best_v < 3u) {
                continue;
            }
            uint32_t min_votes = (cov_end >= 60u) ? 2u : ((is_meta && cov_end > 20u) ? 2u : 1u);
            if (best_v < min_votes) continue;

            IntType curr = codec.zero();
            int valid = 0;
            for (size_t i = 0; i < best_seq.size(); ++i) {
                uint8_t b = char_to_2bit(best_seq[i]);
                if (b == 0xFF) { curr = codec.zero(); valid = 0; continue; }
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid >= k) {
                    IntType ck = codec.canonical(curr);
                    uint64_t h = KmerHasher<IntType>{}(ck);
                    int p = part_of_hash(h);
                    auto& mp = parts[static_cast<size_t>(p)];
                    uint32_t* ptr = mp.find_by_hash(ck, h);
                    uint32_t cur_c = ptr ? (*ptr & COUNT_MASK) : 0u;
                    if (cur_c < target_cov) {
                        mp.raise_min(ck, target_cov);
                        rescued_kmers++;
                    }
                }
            }
        }
        return rescued_kmers;
    }

    void clear_visited_bits() {
        for (int p = 0; p < NUM_PARTS; ++p) {
            parts[static_cast<size_t>(p)].for_each_mut([](const IntType&, uint32_t& val) {
                val &= COUNT_MASK;
            });
        }
    }

    size_t total_entries() const noexcept {
        size_t s = 0;
        for (int p = 0; p < NUM_PARTS; ++p) s += parts[static_cast<size_t>(p)].size();
        return s;
    }

    static inline uint32_t atomic_fetch_or_u32(uint32_t* ptr, uint32_t mask) noexcept {
#if defined(__cpp_lib_atomic_ref) && __cpp_lib_atomic_ref >= 201806L
        return std::atomic_ref<uint32_t>(*ptr).fetch_or(mask, std::memory_order_acq_rel);
#elif defined(__GNUC__) || defined(__clang__)
        return __atomic_fetch_or(ptr, mask, __ATOMIC_ACQ_REL);
#else
        uint32_t old = *ptr;
        *ptr = old | mask;
        return old;
#endif
    }

    static inline uint32_t atomic_load_u32(const uint32_t* ptr) noexcept {
#if defined(__cpp_lib_atomic_ref) && __cpp_lib_atomic_ref >= 201806L
        return std::atomic_ref<const uint32_t>(*ptr).load(std::memory_order_acquire);
#elif defined(__GNUC__) || defined(__clang__)
        return __atomic_load_n(ptr, __ATOMIC_ACQUIRE);
#else
        return *ptr;
#endif
    }

    // Strict bidirected non-branching compacted unitig extraction with parallel 8-bit degree bitmap.
    // Phase 1: 64-shard parallel computation of (in_mask << 4 | out_mask) per solid canonical k-mer.
    // Phase 2: Parallel walk from non-1-in-1-out endpoints; canonical-endpoint ownership prevents
    //          splitting linear chains, with atomic VISITED_BIT guarding concurrent claims.
    // Phase 3: Residual isolated pure-cycle scan (zero missed cycles).
    std::vector<Unitig> extract_compacted_unitigs(uint32_t min_cov) {
        std::vector<Unitig> out;
        if (k < 2) return out;
        const size_t max_edges_guard = total_entries() + 2u;
        if (max_edges_guard <= 2u) return out;

        auto lookup_slot_deg = [&](const IntType& ck, int& part_out, size_t& sidx_out) -> uint32_t* {
            uint64_t h = KmerHasher<IntType>{}(ck);
            int p = part_of_hash(h);
            part_out = p;
            return parts[static_cast<size_t>(p)].find_index_by_hash(ck, h, sidx_out);
        };

        auto is_solid_ck_nonatomic = [&](const IntType& ck) -> bool {
            const uint64_t h = KmerHasher<IntType>{}(ck);
            const int p = part_of_hash(h);
            const uint32_t* ptr = parts[static_cast<size_t>(p)].find_by_hash(ck, h);
            return ptr != nullptr && (*ptr & COUNT_MASK) >= min_cov;
        };

        auto is_palindrome_k1 = [&](const IntType& k1) -> bool {
            if ((k & 1) == 0) return false; // odd (k-1)-mer can never equal its reverse complement
            if ((codec.first_base_k1(k1) ^ codec.last_base(k1)) != 3u) return false;
            return k1 == codec.rev_comp_k1(k1);
        };

        // Phase 1: 64-shard parallel 8-bit degree bitmap (low 4 bits = fwd out_mask, high 4 bits = fwd in_mask).
        // Precomputes ck_rc once per solid k-mer to eliminate 87.5% of rev_comp calls; no concurrent writes in Phase 1.
        std::array<std::vector<uint8_t>, NUM_PARTS> deg_masks;
        #pragma omp parallel for num_threads(threads) schedule(dynamic, 1)
        for (int p = 0; p < NUM_PARTS; ++p) {
            auto& mp = parts[static_cast<size_t>(p)];
            const size_t live_n = mp.size();
            if (live_n == 0u) continue;
            const size_t nslots = mp.slot_count();
            auto& dm_vec = deg_masks[static_cast<size_t>(p)];
            dm_vec.assign(nslots, 0u);
            size_t seen_live = 0u;
            for (size_t s = 0; s < nslots; ++s) {
                const auto& slot = mp.slot_at(s);
                if (slot.dist == 0) continue;
                if ((slot.val & COUNT_MASK) >= min_cov) {
                    const IntType& ck = slot.key;
                    const IntType ck_rc = codec.rev_comp(ck);
                    uint8_t dm = 0u;
                    for (uint8_t b = 0; b < 4; ++b) {
                        const uint8_t b_comp = static_cast<uint8_t>(b ^ 3u);
                        const IntType r_fwd = codec.shift_left(ck, b);
                        const IntType r_rc = codec.shift_right(ck_rc, b_comp);
                        if (is_solid_ck_nonatomic((r_fwd < r_rc) ? r_fwd : r_rc)) {
                            dm |= static_cast<uint8_t>(1u << b);
                        }
                        const IntType l_fwd = codec.shift_right(ck, b);
                        const IntType l_rc = codec.shift_left(ck_rc, b_comp);
                        if (is_solid_ck_nonatomic((l_fwd < l_rc) ? l_fwd : l_rc)) {
                            dm |= static_cast<uint8_t>(1u << (4u + b));
                        }
                    }
                    dm_vec[s] = dm;
                }
                if (++seen_live == live_n) break;
            }
        }

        auto orient_out_mask = [](uint8_t dm_ck, bool is_fwd) noexcept -> uint8_t {
            return is_fwd ? static_cast<uint8_t>(dm_ck & 0x0Fu) : static_cast<uint8_t>((dm_ck >> 4) & 0x0Fu);
        };

        auto orient_in_mask = [](uint8_t dm_ck, bool is_fwd) noexcept -> uint8_t {
            return is_fwd ? static_cast<uint8_t>((dm_ck >> 4) & 0x0Fu) : static_cast<uint8_t>(dm_ck & 0x0Fu);
        };

        auto single_base_from_mask = [](uint8_t m, bool is_fwd_slot) noexcept -> uint8_t {
            uint8_t idx = static_cast<uint8_t>(std::countr_zero(static_cast<unsigned>(m)));
            return is_fwd_slot ? idx : static_cast<uint8_t>(idx ^ 3u);
        };

        auto next_unique_out_dm = [&](
            const IntType& curr_edge,
            const IntType& curr_rc,
            const IntType& curr_ck,
            uint8_t curr_dm,
            IntType& out_edge,
            IntType& out_rc,
            IntType& out_ck,
            uint8_t& out_dm,
            uint32_t*& out_ptr
        ) -> bool {
            const IntType v = codec.suffix_k1(curr_edge);
            if (is_palindrome_k1(v)) return false;
            const bool is_fwd = (curr_edge == curr_ck);
            const uint8_t om = orient_out_mask(curr_dm, is_fwd);
            if (std::popcount(static_cast<unsigned>(om)) != 1) return false;
            const uint8_t b_out = single_base_from_mask(om, is_fwd);
            const IntType nxt = codec.shift_left(curr_edge, b_out);
            if (nxt == curr_rc) return false;
            const IntType nrc = codec.shift_right(curr_rc, static_cast<uint8_t>(b_out ^ 3u));
            const IntType nck = (nxt < nrc) ? nxt : nrc;
            int np = 0;
            size_t ns = 0;
            uint32_t* nptr = lookup_slot_deg(nck, np, ns);
            if (!nptr || (atomic_load_u32(nptr) & COUNT_MASK) < min_cov) return false;
            const uint8_t ndm = deg_masks[static_cast<size_t>(np)][ns];
            const uint8_t nim = orient_in_mask(ndm, nxt == nck);
            if (std::popcount(static_cast<unsigned>(nim)) != 1) return false;
            out_edge = nxt;
            out_rc = nrc;
            out_ck = nck;
            out_dm = ndm;
            out_ptr = nptr;
            return true;
        };

        auto prev_unique_in_dm = [&](
            const IntType& curr_edge,
            const IntType& curr_rc,
            const IntType& curr_ck,
            uint8_t curr_dm,
            IntType& in_edge,
            IntType& in_rc,
            IntType& in_ck,
            uint8_t& in_dm,
            uint32_t*& in_ptr
        ) -> bool {
            const IntType u = codec.prefix_k1(curr_edge);
            if (is_palindrome_k1(u)) return false;
            const bool is_fwd = (curr_edge == curr_ck);
            const uint8_t im = orient_in_mask(curr_dm, is_fwd);
            if (std::popcount(static_cast<unsigned>(im)) != 1) return false;
            const uint8_t b_in = single_base_from_mask(im, is_fwd);
            const IntType prv = codec.shift_right(curr_edge, b_in);
            if (prv == curr_rc) return false;
            const IntType prc = codec.shift_left(curr_rc, static_cast<uint8_t>(b_in ^ 3u));
            const IntType pck = (prv < prc) ? prv : prc;
            int pp = 0;
            size_t ps = 0;
            uint32_t* pptr = lookup_slot_deg(pck, pp, ps);
            if (!pptr || (atomic_load_u32(pptr) & COUNT_MASK) < min_cov) return false;
            const uint8_t pdm = deg_masks[static_cast<size_t>(pp)][ps];
            const uint8_t pom = orient_out_mask(pdm, prv == pck);
            if (std::popcount(static_cast<unsigned>(pom)) != 1) return false;
            in_edge = prv;
            in_rc = prc;
            in_ck = pck;
            in_dm = pdm;
            in_ptr = pptr;
            return true;
        };

        auto materialize_unitig = [&](const std::vector<IntType>& clean_edges, const std::vector<uint32_t>& clean_covs, bool is_cycle) -> Unitig {
            std::string seq;
            if (is_cycle) {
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
            double cov_sum = 0.0;
            size_t cov_n = 0;
            if (!is_cycle && clean_covs.size() >= 3) {
                for (size_t i = 1; i + 1 < clean_covs.size(); ++i) {
                    cov_sum += static_cast<double>(clean_covs[i]);
                    cov_n++;
                }
            } else {
                for (uint32_t cv : clean_covs) {
                    cov_sum += static_cast<double>(cv);
                    cov_n++;
                }
            }
            Unitig u;
            u.seq = std::move(seq);
            u.cov = (cov_n > 0) ? (cov_sum / static_cast<double>(cov_n)) : static_cast<double>(min_cov);
            u.is_circular = is_cycle;
            u.active = true;
            return u;
        };

        struct WalkStep {
            IntType edge;
            uint32_t* ptr;
        };

        // Helper: try claiming a list of edges via cached slot pointers + atomic VISITED_BIT,
        // truncating strictly on collision without secondary hash lookups.
        auto claim_edges = [&](const std::vector<WalkStep>& full_edges, bool is_cycle, std::vector<Unitig>& dst) {
            std::vector<IntType> clean_edges;
            std::vector<uint32_t> clean_covs;
            clean_edges.reserve(full_edges.size());
            clean_covs.reserve(full_edges.size());
            for (const auto& st : full_edges) {
                if (!st.ptr) {
                    is_cycle = false;
                    break;
                }
                uint32_t old = atomic_fetch_or_u32(st.ptr, VISITED_BIT);
                if ((old & VISITED_BIT) != 0u) {
                    if (!clean_edges.empty()) {
                        is_cycle = false;
                        break;
                    }
                    continue;
                }
                clean_edges.push_back(st.edge);
                clean_covs.push_back(old & COUNT_MASK);
            }
            if (clean_edges.empty()) return;
            if (is_cycle) {
                IntType first_e = clean_edges.front();
                IntType last_e = clean_edges.back();
                if (codec.suffix_k1(last_e) != codec.prefix_k1(first_e)) is_cycle = false;
                if (first_e == codec.rev_comp(first_e) && clean_edges.size() == 1) is_cycle = false;
                if (clean_edges.size() < 500) is_cycle = false;
            }
            dst.push_back(materialize_unitig(clean_edges, clean_covs, is_cycle));
        };

        // Phase 2: Parallel endpoint-seeded walks across all 64 shards
        std::array<std::vector<Unitig>, NUM_PARTS> shard_unitigs;
        #pragma omp parallel num_threads(threads)
        {
            std::vector<WalkStep> full_edges;
            #pragma omp for schedule(dynamic, 1)
            for (int p = 0; p < NUM_PARTS; ++p) {
                auto& mp = parts[static_cast<size_t>(p)];
                const size_t live_n = mp.size();
                if (live_n == 0u) continue;
                const auto& dm_vec = deg_masks[static_cast<size_t>(p)];
                const size_t nslots = mp.slot_count();
                auto& local_out = shard_unitigs[static_cast<size_t>(p)];
                size_t seen_live = 0u;

                for (size_t s = 0; s < nslots; ++s) {
                    auto& slot = mp.slot_at(s);
                    if (slot.dist == 0) continue;
                    const bool done_shard = (++seen_live == live_n);
                    uint32_t raw = atomic_load_u32(&slot.val);
                    if ((raw & VISITED_BIT) != 0u || (raw & COUNT_MASK) < min_cov) {
                        if (done_shard) break;
                        continue;
                    }

                    const IntType seed_ck = slot.key;
                    const IntType seed_rc = codec.rev_comp(seed_ck);
                    const uint8_t seed_dm = dm_vec[s];
                    IntType dummy_e = codec.zero(), dummy_rc = codec.zero(), dummy_ck = codec.zero();
                    uint8_t dummy_dm = 0u;
                    uint32_t* dummy_ptr = nullptr;
                    const bool can_r = next_unique_out_dm(seed_ck, seed_rc, seed_ck, seed_dm, dummy_e, dummy_rc, dummy_ck, dummy_dm, dummy_ptr);
                    const bool can_l = prev_unique_in_dm(seed_ck, seed_rc, seed_ck, seed_dm, dummy_e, dummy_rc, dummy_ck, dummy_dm, dummy_ptr);
                    if (can_r && can_l) {
                        if (done_shard) break;
                        continue; // interior 1-in-1-out k-mer; wait for endpoint or cycle pass
                    }

                    // Choose orientation pointing inward from the blocked end.
                    const IntType start_e = can_r ? seed_ck : seed_rc;
                    const IntType start_rc = can_r ? seed_rc : seed_ck;
                    full_edges.clear();
                    full_edges.push_back(WalkStep{start_e, &slot.val});
                    bool is_cycle = false;
                    IntType curr = start_e;
                    IntType curr_rc = start_rc;
                    IntType curr_ck = seed_ck;
                    uint8_t curr_dm = seed_dm;

                    if (can_r || can_l) {
                        while (true) {
                            IntType nxt = codec.zero(), nrc = codec.zero(), nck = codec.zero();
                            uint8_t ndm = 0u;
                            uint32_t* nptr = nullptr;
                            if (!next_unique_out_dm(curr, curr_rc, curr_ck, curr_dm, nxt, nrc, nck, ndm, nptr)) break;
                            if (nxt == start_e) {
                                is_cycle = true;
                                break;
                            }
                            if (nck == seed_ck) break;
                            if (nxt == curr) {
                                is_cycle = true;
                                break;
                            }
                            if (full_edges.size() >= 2 && nck == curr_ck) break;
                            full_edges.push_back(WalkStep{nxt, nptr});
                            curr = nxt;
                            curr_rc = nrc;
                            curr_ck = nck;
                            curr_dm = ndm;
                            if (full_edges.size() > max_edges_guard) break;
                        }
                    }

                    // Canonical endpoint ownership: avoid two threads splitting the same linear chain.
                    if (!is_cycle && full_edges.size() >= 2) {
                        const IntType& f_end = full_edges.front().edge;
                        const IntType& r_end = curr_rc;
                        if (r_end < f_end) {
                            if (done_shard) break;
                            continue;
                        }
                    }
                    claim_edges(full_edges, is_cycle, local_out);
                    if (done_shard) break;
                }
            }
        }

        // Phase 3: Parallel collection of unvisited solid nodes; skip entirely if none remain
        std::array<std::vector<std::pair<int, size_t>>, NUM_PARTS> unvisited_per_part;
        #pragma omp parallel for num_threads(threads) schedule(dynamic, 1)
        for (int p = 0; p < NUM_PARTS; ++p) {
            auto& mp = parts[static_cast<size_t>(p)];
            const size_t live_n = mp.size();
            if (live_n == 0u) continue;
            const size_t nslots = mp.slot_count();
            auto& vec = unvisited_per_part[static_cast<size_t>(p)];
            size_t seen_live = 0u;
            for (size_t s = 0; s < nslots; ++s) {
                const auto& slot = mp.slot_at(s);
                if (slot.dist == 0) continue;
                const uint32_t raw = slot.val;
                if ((raw & VISITED_BIT) == 0u && (raw & COUNT_MASK) >= min_cov) {
                    vec.emplace_back(p, s);
                }
                if (++seen_live == live_n) break;
            }
        }

        size_t total_unvisited = 0u;
        for (int p = 0; p < NUM_PARTS; ++p) total_unvisited += unvisited_per_part[static_cast<size_t>(p)].size();

        std::vector<Unitig> residual_out;
        if (total_unvisited > 0u) {
            std::vector<WalkStep> right_edges, left_edges, full_edges;
            for (int p = 0; p < NUM_PARTS; ++p) {
                const auto& uvec = unvisited_per_part[static_cast<size_t>(p)];
                if (uvec.empty()) continue;
                auto& mp = parts[static_cast<size_t>(p)];
                const auto& dm_vec = deg_masks[static_cast<size_t>(p)];
                for (const auto& ps_item : uvec) {
                    const size_t s = ps_item.second;
                    auto& slot = mp.slot_at(s);
                    const uint32_t raw = slot.val;
                    if ((raw & VISITED_BIT) != 0u || (raw & COUNT_MASK) < min_cov) continue;

                    const IntType seed_ck = slot.key;
                    const IntType seed_rc = codec.rev_comp(seed_ck);
                    const uint8_t seed_dm = dm_vec[s];
                    right_edges.clear();
                    left_edges.clear();
                    full_edges.clear();
                    bool is_cycle = false;

                    IntType curr = seed_ck, curr_rc = seed_rc, curr_ck = seed_ck;
                    uint8_t curr_dm = seed_dm;
                    while (true) {
                        IntType nxt = codec.zero(), nrc = codec.zero(), nck = codec.zero();
                        uint8_t ndm = 0u;
                        uint32_t* nptr = nullptr;
                        if (!next_unique_out_dm(curr, curr_rc, curr_ck, curr_dm, nxt, nrc, nck, ndm, nptr)) break;
                        if (nxt == seed_ck) { is_cycle = true; break; }
                        if (nck == seed_ck) break;
                        if ((*nptr & VISITED_BIT) != 0u) break;
                        if (nxt == curr) { is_cycle = true; break; }
                        if (!right_edges.empty() && nck == curr_ck) break;
                        right_edges.push_back(WalkStep{nxt, nptr});
                        curr = nxt; curr_rc = nrc; curr_ck = nck; curr_dm = ndm;
                        if (right_edges.size() > max_edges_guard) break;
                    }

                    if (!is_cycle) {
                        curr = seed_ck; curr_rc = seed_rc; curr_ck = seed_ck; curr_dm = seed_dm;
                        while (true) {
                            IntType prv = codec.zero(), prc = codec.zero(), pck = codec.zero();
                            uint8_t pdm = 0u;
                            uint32_t* pptr = nullptr;
                            if (!prev_unique_in_dm(curr, curr_rc, curr_ck, curr_dm, prv, prc, pck, pdm, pptr)) break;
                            if (prv == seed_ck) { is_cycle = true; break; }
                            if (pck == seed_ck) break;
                            if ((*pptr & VISITED_BIT) != 0u) break;
                            if (prv == curr) { is_cycle = true; break; }
                            if (!left_edges.empty() && pck == curr_ck) break;
                            left_edges.push_back(WalkStep{prv, pptr});
                            curr = prv; curr_rc = prc; curr_ck = pck; curr_dm = pdm;
                            if (left_edges.size() > max_edges_guard) break;
                        }
                    }

                    full_edges.reserve(left_edges.size() + 1u + right_edges.size());
                    for (int i = static_cast<int>(left_edges.size()) - 1; i >= 0; --i) {
                        full_edges.push_back(left_edges[static_cast<size_t>(i)]);
                    }
                    full_edges.push_back(WalkStep{seed_ck, &slot.val});
                    for (const auto& e : right_edges) full_edges.push_back(e);
                    claim_edges(full_edges, is_cycle, residual_out);
                }
            }
        }

        size_t total_u = residual_out.size();
        for (int p = 0; p < NUM_PARTS; ++p) total_u += shard_unitigs[static_cast<size_t>(p)].size();
        out.reserve(total_u);
        uint32_t next_id = 1;
        for (int p = 0; p < NUM_PARTS; ++p) {
            for (auto& u : shard_unitigs[static_cast<size_t>(p)]) {
                u.id = next_id++;
                out.push_back(std::move(u));
            }
        }
        for (auto& u : residual_out) {
            u.id = next_id++;
            out.push_back(std::move(u));
        }
        return out;
    }
};

// Banded Levenshtein edit distance for Bubble similarity check (reusable scratch buffers)

} // namespace ngcs_v2

#endif // NGCS_KMER_TABLE_V2_HPP
