// -*- coding: utf-8 -*-
// NGCS v3 Graph Seed Index, Empirical Insert Distribution & Full Read-to-Graph Path Store
// Pure standard C++20, single-responsibility module depending only on compact_dbg_v2.hpp.
#ifndef NGCS_READ_PATH_INDEX_HPP
#define NGCS_READ_PATH_INDEX_HPP

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <limits>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#include <omp.h>

#include "compact_dbg_v2.hpp"
#include "read_ec_merger.hpp"

namespace ngcs_v2 {

// Empirical FR insert-size distribution (adaptive bin width covering [0, 20000+) bp)
struct InsertDist {
    static constexpr int DEFAULT_BIN_W = 5;
    static constexpr int NUM_BINS = 400;
    static constexpr int64_t MAX_SAMPLE_INSERT = 20000;

    bool estimated = false;
    int bin_w = DEFAULT_BIN_W;
    double mu = 400.0;
    double sigma = 100.0;
    double p01 = 150.0;
    double p99 = 650.0;
    std::array<float, NUM_BINS> prob{};
    std::array<double, NUM_BINS + 1> cdf{};
    std::array<double, NUM_BINS + 1> cdf_int{};

    InsertDist() noexcept {
        prob.fill(0.0f);
        finalize_integrals();
    }

    inline double max_span() const noexcept {
        return static_cast<double>(NUM_BINS * bin_w);
    }

    // Precompute piecewise-constant density CDF F(x) and exact second integral G(x) = \int_0^x F(t) dt
    void finalize_integrals() noexcept {
        const double w = static_cast<double>(std::max(1, bin_w));
        std::array<double, NUM_BINS> mass{};
        double sum = 0.0;

        if (estimated) {
            for (int i = 0; i < NUM_BINS; ++i) {
                const double v = static_cast<double>(std::max(0.0f, prob[static_cast<size_t>(i)]));
                mass[static_cast<size_t>(i)] = v;
                sum += v;
            }
        }
        // Unestimated fallback or zero-mass empirical histogram: evaluate N(mu, sigma^2) at bin centers
        if (!estimated || sum <= 0.0) {
            sum = 0.0;
            const double sig = std::max(25.0, sigma);
            for (int i = 0; i < NUM_BINS; ++i) {
                const double xc = (static_cast<double>(i) + 0.5) * w;
                const double z = (xc - mu) / sig;
                const double v = std::exp(-0.5 * z * z);
                mass[static_cast<size_t>(i)] = v;
                sum += v;
            }
            if (sum <= 0.0) {
                const int b = std::clamp(static_cast<int>(mu / w), 0, NUM_BINS - 1);
                mass[static_cast<size_t>(b)] = 1.0;
                sum = 1.0;
            }
        }

        const double inv_sum = 1.0 / sum;
        cdf[0] = 0.0;
        double acc = 0.0;
        for (int i = 0; i < NUM_BINS; ++i) {
            acc += mass[static_cast<size_t>(i)] * inv_sum;
            cdf[static_cast<size_t>(i + 1)] = std::min(1.0, acc);
        }
        cdf[static_cast<size_t>(NUM_BINS)] = 1.0;

        cdf_int[0] = 0.0;
        for (int i = 0; i < NUM_BINS; ++i) {
            cdf_int[static_cast<size_t>(i + 1)] =
                cdf_int[static_cast<size_t>(i)] +
                0.5 * w * (cdf[static_cast<size_t>(i)] + cdf[static_cast<size_t>(i + 1)]);
        }
    }

    inline double eval_G(double x) const noexcept {
        if (x <= 0.0) return 0.0;
        const double w = static_cast<double>(std::max(1, bin_w));
        const double x_max = static_cast<double>(NUM_BINS) * w;
        if (x >= x_max) {
            return cdf_int[static_cast<size_t>(NUM_BINS)] + (x - x_max);
        }
        const int i = std::clamp(static_cast<int>(x / w), 0, NUM_BINS - 1);
        const double d = x - static_cast<double>(i) * w;
        const double f_i = (cdf[static_cast<size_t>(i + 1)] - cdf[static_cast<size_t>(i)]) / w;
        return cdf_int[static_cast<size_t>(i)] + cdf[static_cast<size_t>(i)] * d + 0.5 * f_i * d * d;
    }

    // Exact expected paired-end capture area A(g, l_h, l_t) = \int_0^{l_h} \int_0^{l_t} f(g + u + v) dv du
    // Satisfies additivity A(g, l_h, l1+l2) = A(g, l_h, l1) + A(g+l1, l_h, l2) and symmetry A(g, l_h, l_t) = A(g, l_t, l_h).
    inline double expected_pair_area(double g, double l_h, double l_t) const noexcept {
        if (l_h <= 0.0 || l_t <= 0.0) return 0.0;
        const double g0 = std::max(0.0, g);
        return std::max(
            0.0,
            eval_G(g0 + l_h + l_t) - eval_G(g0 + l_h) - eval_G(g0 + l_t) + eval_G(g0)
        );
    }

    void build_from_samples(std::vector<int64_t>& samples) {
        prob.fill(0.0f);
        bin_w = DEFAULT_BIN_W;
        if (samples.size() < 20) {
            estimated = false;
            mu = 400.0;
            sigma = 100.0;
            p01 = 150.0;
            p99 = 650.0;
            finalize_integrals();
            return;
        }
        std::sort(samples.begin(), samples.end());
        const size_t n = samples.size();
        double med = static_cast<double>(samples[n / 2]);
        std::vector<double> devs;
        devs.reserve(n);
        for (int64_t x : samples) devs.push_back(std::fabs(static_cast<double>(x) - med));
        std::sort(devs.begin(), devs.end());
        double mad = devs[n / 2];

        mu = med;
        sigma = std::max(25.0, 1.4826 * mad);
        p01 = static_cast<double>(samples[static_cast<size_t>(0.01 * static_cast<double>(n - 1))]);
        p99 = static_cast<double>(samples[static_cast<size_t>(0.99 * static_cast<double>(n - 1))]);
        if (p01 > mu - sigma) p01 = std::max(0.0, mu - sigma);
        const double span_cap = std::max(2000.0, p99 + 3.5 * sigma);
        bin_w = std::max(DEFAULT_BIN_W, static_cast<int>(std::ceil(span_cap / static_cast<double>(NUM_BINS))));
        if (p99 < mu + sigma) p99 = std::min(static_cast<double>(NUM_BINS * bin_w - 1), mu + sigma);

        std::array<double, NUM_BINS> raw{};
        for (int64_t x : samples) {
            if (x < 0) continue;
            int b = static_cast<int>(x / bin_w);
            if (b >= NUM_BINS) b = NUM_BINS - 1;
            raw[static_cast<size_t>(b)] += 1.0;
        }
        // Smooth with [0.1, 0.2, 0.4, 0.2, 0.1] kernel
        std::array<double, NUM_BINS> sm{};
        double max_v = 0.0;
        for (int i = 0; i < NUM_BINS; ++i) {
            double acc = 0.0;
            double wsum = 0.0;
            static constexpr double K[5] = {0.1, 0.2, 0.4, 0.2, 0.1};
            for (int d = -2; d <= 2; ++d) {
                int j = i + d;
                if (j >= 0 && j < NUM_BINS) {
                    acc += raw[static_cast<size_t>(j)] * K[d + 2];
                    wsum += K[d + 2];
                }
            }
            sm[static_cast<size_t>(i)] = (wsum > 0.0) ? (acc / wsum) : 0.0;
            if (sm[static_cast<size_t>(i)] > max_v) max_v = sm[static_cast<size_t>(i)];
        }
        if (max_v > 0.0) {
            for (int i = 0; i < NUM_BINS; ++i) {
                prob[static_cast<size_t>(i)] = static_cast<float>(sm[static_cast<size_t>(i)] / max_v);
            }
        }
        estimated = true;
        finalize_integrals();
    }

    inline bool in_range(double d) const noexcept {
        double lo = std::max(0.0, p01 - 2.5 * sigma);
        double hi = std::min(static_cast<double>(NUM_BINS * bin_w), p99 + 2.5 * sigma);
        return d >= lo && d <= hi;
    }

    inline float weight(double d) const noexcept {
        if (!in_range(d)) return 0.0f;
        if (!estimated) {
            double z = (d - mu) / std::max(25.0, sigma);
            return static_cast<float>(std::clamp(std::exp(-0.5 * z * z), 0.05, 1.0));
        }
        int b = static_cast<int>(d / static_cast<double>(bin_w));
        b = std::clamp(b, 0, NUM_BINS - 1);
        float p = prob[static_cast<size_t>(b)];
        if (p <= 0.0f) {
            double z = (d - mu) / std::max(25.0, sigma);
            p = static_cast<float>(std::exp(-0.5 * z * z));
        }
        return std::clamp(p, 0.05f, 1.0f);
    }
};

// Temporary compact 64-sharded CSR multi-value 25-mer seed index over all active graph nodes.
// Pass 1 counts true graph-wide frequency at step 1 across all active nodes so
// short-node k-mers that also occur inside long nodes at p % 3 != 0 are never
// misclassified as unique (cnt == 1). Only interior single-copy k-mers on long
// nodes (> 500 bp, outside 250 bp flanks and p % 3 != 0) are omitted from postings.
class GraphSeedIndex {
public:
    static constexpr int SK = 25;
    static constexpr int NUM_PARTS = 64;
    static constexpr uint32_t MAX_POSTINGS = 24u;
    static constexpr uint64_t COUNT_MASK = 0x1FULL;
    static constexpr uint64_t KEEP_FLAG = 0x20ULL;
    static constexpr uint64_t SKIP_SINGLE = 30ULL;
    static constexpr uint64_t OVERFLOW_CNT = 31ULL;

    struct SeedPosting {
        uint32_t u = 0;
        uint32_t pos = 0;
        uint8_t is_rc = 0;
    };

private:
    static FlatRobinHoodMap<uint64_t, uint64_t> make_one_part(size_t) {
        return FlatRobinHoodMap<uint64_t, uint64_t>(64u, 0.72f);
    }

    template <size_t... Is>
    static std::array<FlatRobinHoodMap<uint64_t, uint64_t>, NUM_PARTS>
    make_meta_parts_impl(std::index_sequence<Is...>) {
        return {{make_one_part(Is)...}};
    }

    static inline uint64_t atomic_load_u64_relaxed(uint64_t& v) noexcept {
#if defined(__cpp_lib_atomic_ref) && __cpp_lib_atomic_ref >= 201806L
        return std::atomic_ref<uint64_t>(v).load(std::memory_order_relaxed);
#elif defined(__GNUC__) || defined(__clang__)
        return __atomic_load_n(&v, __ATOMIC_RELAXED);
#else
        return std::atomic_ref<uint64_t>(v).load(std::memory_order_relaxed);
#endif
    }

    static inline uint64_t atomic_fetch_add_u64_relaxed(uint64_t& v, uint64_t delta) noexcept {
#if defined(__cpp_lib_atomic_ref) && __cpp_lib_atomic_ref >= 201806L
        return std::atomic_ref<uint64_t>(v).fetch_add(delta, std::memory_order_relaxed);
#elif defined(__GNUC__) || defined(__clang__)
        return __atomic_fetch_add(&v, delta, __ATOMIC_RELAXED);
#else
        return std::atomic_ref<uint64_t>(v).fetch_add(delta, std::memory_order_relaxed);
#endif
    }

public:
    KmerCodec<uint64_t> codec{SK};
    std::array<FlatRobinHoodMap<uint64_t, uint64_t>, NUM_PARTS> meta_parts;
    std::array<std::vector<SeedPosting>, NUM_PARTS> posting_parts;

    GraphSeedIndex()
        : meta_parts(make_meta_parts_impl(std::make_index_sequence<static_cast<size_t>(NUM_PARTS)>{})) {}

    static inline int part_of_hash(uint64_t h) noexcept {
        return static_cast<int>((h >> 58) & static_cast<uint64_t>(NUM_PARTS - 1));
    }

    void build(const BidirectedUnitigGraph& g, int threads = 1) {
        for (int p = 0; p < NUM_PARTS; ++p) {
            meta_parts[static_cast<size_t>(p)].clear();
            posting_parts[static_cast<size_t>(p)].clear();
        }

        struct NodeSlice {
            uint32_t u = 0;
            size_t p_begin = 0;
            size_t p_end = 0;
        };
        constexpr size_t CHUNK_BP = 65536u;

        std::vector<NodeSlice> slices;
        slices.reserve(g.nodes.size());
        size_t est_all_seeds = 0u;
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            const auto& nd = g.nodes[u];
            if (!nd.active || nd.seq.size() < static_cast<size_t>(SK)) continue;
            const size_t total_p = nd.seq.size() - static_cast<size_t>(SK) + 1u;
            est_all_seeds += total_p;
            for (size_t pb = 0; pb < total_p; pb += CHUNK_BP) {
                const size_t pe = std::min(total_p, pb + CHUNK_BP);
                slices.push_back(NodeSlice{u, pb, pe});
            }
        }
        if (est_all_seeds == 0u) return;

        const int n_threads = std::max(1, threads);
        const size_t est_per_part = std::max<size_t>(
            64u,
            (est_all_seeds / static_cast<size_t>(NUM_PARTS)) +
            (est_all_seeds / (static_cast<size_t>(NUM_PARTS) * 4u)) + 64u
        );

        auto visit_slice = [&](const NodeSlice& sl, auto&& fn) {
            const std::string& s = g.nodes[sl.u].seq;
            const size_t L = s.size();
            const size_t max_p = L - static_cast<size_t>(SK);
            const bool is_short = (L <= 500u);
            const size_t i_end = sl.p_end + static_cast<size_t>(SK) - 1u;
            uint64_t fwd = 0ULL;
            uint64_t rc = 0ULL;
            int valid = 0;
            for (size_t i = sl.p_begin; i < i_end; ++i) {
                const uint8_t b = char_to_2bit(s[i]);
                if (b == 0xFFu) {
                    fwd = 0ULL;
                    rc = 0ULL;
                    valid = 0;
                    continue;
                }
                if (valid < SK) {
                    fwd = codec.shift_left(fwd, b);
                    valid++;
                    if (valid < SK) continue;
                    rc = codec.rev_comp(fwd);
                } else {
                    codec.shift_left_pair(fwd, rc, b);
                }
                const size_t p = i + 1u - static_cast<size_t>(SK);
                const bool keep = is_short || p < 250u || p + 250u > max_p || ((p % 3u) == 0u);
                const uint64_t ck = (fwd < rc) ? fwd : rc;
                const uint8_t is_rc = (fwd < rc) ? 0u : 1u;
                fn(ck, sl.u, static_cast<uint32_t>(p), is_rc, keep);
            }
        };

        auto finalize_part_prefix = [&](int p) {
            size_t local_total = 0u;
            meta_parts[static_cast<size_t>(p)].for_each_mut([&](uint64_t, uint64_t& val) {
                const uint64_t c = val & COUNT_MASK;
                if (c == OVERFLOW_CNT) {
                    val = OVERFLOW_CNT;
                    return;
                }
                if (c == 1ULL && (val & KEEP_FLAG) == 0ULL) {
                    val = SKIP_SINGLE;
                    return;
                }
                const uint64_t off = static_cast<uint64_t>(local_total);
                local_total += static_cast<size_t>(c);
                val = (off << 5); // low 5 bits = write cursor
            });
            posting_parts[static_cast<size_t>(p)].resize(local_total);
        };

        if (est_all_seeds < 200000u || n_threads <= 1) {
            for (int p = 0; p < NUM_PARTS; ++p) {
                meta_parts[static_cast<size_t>(p)].reserve(est_per_part);
            }
            for (const auto& sl : slices) {
                visit_slice(sl, [&](uint64_t ck, uint32_t, uint32_t, uint8_t, bool keep) {
                    const uint64_t h = splitmix64(ck);
                    const int part = part_of_hash(h);
                    meta_parts[static_cast<size_t>(part)].upsert_seed_count_with_hash(
                        ck, h, keep, MAX_POSTINGS, COUNT_MASK, KEEP_FLAG, OVERFLOW_CNT
                    );
                });
            }
            for (int p = 0; p < NUM_PARTS; ++p) {
                finalize_part_prefix(p);
            }
            for (const auto& sl : slices) {
                visit_slice(sl, [&](uint64_t ck, uint32_t nu, uint32_t pos, uint8_t is_rc, bool) {
                    const uint64_t h = splitmix64(ck);
                    const int part = part_of_hash(h);
                    uint64_t* ptr = meta_parts[static_cast<size_t>(part)].find_by_hash(ck, h);
                    if (!ptr) return;
                    const uint64_t v = *ptr;
                    const uint64_t cur = v & COUNT_MASK;
                    if (cur == OVERFLOW_CNT || cur == SKIP_SINGLE) return;
                    const uint64_t off = v >> 5;
                    if (cur < MAX_POSTINGS) {
                        posting_parts[static_cast<size_t>(part)][static_cast<size_t>(off + cur)] =
                            SeedPosting{nu, pos, is_rc};
                        *ptr = (off << 5) | (cur + 1ULL);
                    }
                });
            }
            return;
        }

        // Parallel 64-sharded build path (>= 200k seeds && threads > 1)
        #pragma omp parallel for num_threads(n_threads) schedule(static)
        for (int p = 0; p < NUM_PARTS; ++p) {
            meta_parts[static_cast<size_t>(p)].reserve(est_per_part);
        }

        std::array<SpinLock, NUM_PARTS> part_locks;
        const size_t n_slices = slices.size();

        // Pass 1: thread-local 64-way batching -> SpinLock flush into meta_parts[p]
        #pragma omp parallel num_threads(n_threads)
        {
            struct BufItem {
                uint64_t ck_keep;
                uint64_t h;
            };
            constexpr size_t FLUSH_THRESH = 256u;
            std::array<std::vector<BufItem>, NUM_PARTS> tbufs;
            for (int p = 0; p < NUM_PARTS; ++p) {
                tbufs[static_cast<size_t>(p)].reserve(FLUSH_THRESH);
            }
            auto flush_part = [&](int p) {
                auto& vec = tbufs[static_cast<size_t>(p)];
                if (vec.empty()) return;
                SpinLockGuard guard(part_locks[static_cast<size_t>(p)]);
                auto& mp = meta_parts[static_cast<size_t>(p)];
                for (const auto& item : vec) {
                    const uint64_t ck = item.ck_keep & ~(1ULL << 63);
                    const bool keep = (item.ck_keep >> 63) != 0ULL;
                    mp.upsert_seed_count_with_hash(
                        ck, item.h, keep, MAX_POSTINGS, COUNT_MASK, KEEP_FLAG, OVERFLOW_CNT
                    );
                }
                vec.clear();
            };

            #pragma omp for schedule(dynamic, 1)
            for (size_t si = 0; si < n_slices; ++si) {
                visit_slice(slices[si], [&](uint64_t ck, uint32_t, uint32_t, uint8_t, bool keep) {
                    const uint64_t h = splitmix64(ck);
                    const int p = part_of_hash(h);
                    const uint64_t ck_keep = ck | (keep ? (1ULL << 63) : 0ULL);
                    auto& vec = tbufs[static_cast<size_t>(p)];
                    vec.push_back(BufItem{ck_keep, h});
                    if (vec.size() >= FLUSH_THRESH) {
                        flush_part(p);
                    }
                });
            }
            for (int p = 0; p < NUM_PARTS; ++p) {
                flush_part(p);
            }
        }

        // CSR prefix sums independently per shard (lock-free)
        #pragma omp parallel for num_threads(n_threads) schedule(dynamic, 1)
        for (int p = 0; p < NUM_PARTS; ++p) {
            finalize_part_prefix(p);
        }

        // Pass 2: completely lock-free atomic cursor fill on frozen meta_parts
        #pragma omp parallel for num_threads(n_threads) schedule(dynamic, 1)
        for (size_t si = 0; si < n_slices; ++si) {
            visit_slice(slices[si], [&](uint64_t ck, uint32_t nu, uint32_t pos, uint8_t is_rc, bool) {
                const uint64_t h = splitmix64(ck);
                const int p = part_of_hash(h);
                uint64_t* ptr = meta_parts[static_cast<size_t>(p)].find_by_hash(ck, h);
                if (!ptr) return;
                const uint64_t cur_val = atomic_load_u64_relaxed(*ptr);
                const uint64_t cur_cnt = cur_val & COUNT_MASK;
                if (cur_cnt == OVERFLOW_CNT || cur_cnt == SKIP_SINGLE) return;
                const uint64_t prev = atomic_fetch_add_u64_relaxed(*ptr, 1ULL);
                const uint64_t dst = (prev >> 5) + (prev & COUNT_MASK);
                posting_parts[static_cast<size_t>(p)][static_cast<size_t>(dst)] =
                    SeedPosting{nu, pos, is_rc};
            });
        }

        // Deterministic small-segment sort (2..24 items) guarantees 1T == NT bit-exact ordering
        #pragma omp parallel for num_threads(n_threads) schedule(dynamic, 1)
        for (int p = 0; p < NUM_PARTS; ++p) {
            auto& post = posting_parts[static_cast<size_t>(p)];
            meta_parts[static_cast<size_t>(p)].for_each([&](uint64_t, uint64_t val) {
                const uint64_t cnt = val & COUNT_MASK;
                if (cnt >= 2ULL && cnt <= static_cast<uint64_t>(MAX_POSTINGS)) {
                    const size_t off = static_cast<size_t>(val >> 5);
                    SeedPosting* beg = post.data() + off;
                    SeedPosting* end = beg + static_cast<size_t>(cnt);
                    std::sort(beg, end, [](const SeedPosting& a, const SeedPosting& b) noexcept {
                        if (a.u != b.u) return a.u < b.u;
                        if (a.pos != b.pos) return a.pos < b.pos;
                        return a.is_rc < b.is_rc;
                    });
                }
            });
        }
    }

    inline size_t lookup_with_overflow(uint64_t ck, const SeedPosting*& out_ptr) const noexcept {
        const uint64_t h = splitmix64(ck);
        const int p = part_of_hash(h);
        const uint64_t* ptr = meta_parts[static_cast<size_t>(p)].find_by_hash(ck, h);
        if (!ptr) {
            out_ptr = nullptr;
            return 0u;
        }
        const uint64_t v = *ptr;
        const uint64_t cnt = v & COUNT_MASK;
        if (cnt == OVERFLOW_CNT) {
            out_ptr = nullptr;
            return SIZE_MAX;
        }
        if (cnt == 0ULL || cnt == SKIP_SINGLE) {
            out_ptr = nullptr;
            return 0u;
        }
        out_ptr = posting_parts[static_cast<size_t>(p)].data() + static_cast<size_t>(v >> 5);
        return static_cast<size_t>(cnt);
    }

    inline bool is_overflow(uint64_t ck) const noexcept {
        const uint64_t h = splitmix64(ck);
        const int p = part_of_hash(h);
        const uint64_t* ptr = meta_parts[static_cast<size_t>(p)].find_by_hash(ck, h);
        return ptr != nullptr && *ptr == OVERFLOW_CNT;
    }

    inline size_t lookup(uint64_t ck, const SeedPosting*& out_ptr) const noexcept {
        const size_t c = lookup_with_overflow(ck, out_ptr);
        return (c == SIZE_MAX) ? 0u : c;
    }

    void clear() {
        for (int p = 0; p < NUM_PARTS; ++p) {
            meta_parts[static_cast<size_t>(p)].clear();
            posting_parts[static_cast<size_t>(p)].clear();
            posting_parts[static_cast<size_t>(p)].shrink_to_fit();
        }
    }
};

// Full-sequence + adjacency node signature for exact incremental ReadPathStore invalidation
struct GraphNodeSig {
    uint64_t seq_hash = 0;
    uint64_t adj_hash = 0;
    uint32_t seq_len = 0;
    uint8_t flags = 0;
    bool operator==(const GraphNodeSig&) const noexcept = default;
};

struct GraphSnapshot {
    std::vector<GraphNodeSig> sigs;

    static inline uint64_t hash_seq_full(const std::string& s) noexcept {
        const size_t n = s.size();
        uint64_t h = splitmix64(static_cast<uint64_t>(n) ^ 0x243f6a8885a308d3ULL);
        const char* data = s.data();
        size_t i = 0;
        while (i + 8u <= n) {
            uint64_t w = 0;
            std::memcpy(&w, data + i, 8u);
            h = splitmix64(h ^ w);
            i += 8u;
        }
        if (i < n) {
            uint64_t tail = 0;
            std::memcpy(&tail, data + i, n - i);
            h = splitmix64(h ^ tail ^ (static_cast<uint64_t>(n - i) << 56));
        }
        return h;
    }

    static GraphSnapshot capture(const BidirectedUnitigGraph& g) {
        GraphSnapshot snap;
        const size_t n = g.nodes.size();
        snap.sigs.resize(n);
        const bool has_adj = (g.out_adj.size() >= n * 2u);
        for (size_t u = 0; u < n; ++u) {
            const auto& nd = g.nodes[u];
            GraphNodeSig sig;
            sig.flags = static_cast<uint8_t>(
                (nd.active ? 1u : 0u) | (nd.is_circular ? 2u : 0u)
            );
            if (nd.active) {
                sig.seq_len = static_cast<uint32_t>(nd.seq.size());
                sig.seq_hash = hash_seq_full(nd.seq);
            }
            uint64_t ah = 0x9e3779b97f4a7c15ULL;
            if (has_adj) {
                for (uint8_t d = 0; d < 2; ++d) {
                    const auto& edges = g.outs(OrientNode{static_cast<uint32_t>(u), d});
                    ah = splitmix64(ah ^ (static_cast<uint64_t>(d + 1u) << 48) ^ static_cast<uint64_t>(edges.size()));
                    for (const auto& nx : edges) {
                        const uint64_t ecode =
                            (static_cast<uint64_t>(nx.u) << 2) |
                            (static_cast<uint64_t>(nx.dir & 1u) << 1) |
                            static_cast<uint64_t>(d);
                        ah = splitmix64(ah ^ ecode);
                    }
                }
            }
            sig.adj_hash = ah;
            snap.sigs[u] = sig;
        }
        return snap;
    }
};

inline constexpr std::array<uint8_t, 256> make_rps_upper_lut() noexcept {
    std::array<uint8_t, 256> t{};
    for (size_t i = 0; i < 256u; ++i) {
        t[i] = (i >= static_cast<size_t>('a') && i <= static_cast<size_t>('z'))
            ? static_cast<uint8_t>(i - static_cast<size_t>('a') + static_cast<size_t>('A'))
            : static_cast<uint8_t>(i);
    }
    return t;
}

inline constexpr std::array<uint8_t, 256> make_rps_comp_upper_lut() noexcept {
    std::array<uint8_t, 256> t{};
    for (size_t i = 0; i < 256u; ++i) t[i] = static_cast<uint8_t>('N');
    t[static_cast<unsigned char>('A')] = static_cast<uint8_t>('T');
    t[static_cast<unsigned char>('a')] = static_cast<uint8_t>('T');
    t[static_cast<unsigned char>('C')] = static_cast<uint8_t>('G');
    t[static_cast<unsigned char>('c')] = static_cast<uint8_t>('G');
    t[static_cast<unsigned char>('G')] = static_cast<uint8_t>('C');
    t[static_cast<unsigned char>('g')] = static_cast<uint8_t>('C');
    t[static_cast<unsigned char>('T')] = static_cast<uint8_t>('A');
    t[static_cast<unsigned char>('t')] = static_cast<uint8_t>('A');
    return t;
}

// Compact flat read-to-graph path store (zero FASTQ re-scanning across dead-end / phasing / exSPAnder stages)
class ReadPathStore {
public:
    static constexpr uint8_t FLAG_MAPPED          = 1u;
    static constexpr uint8_t FLAG_UNIQUE          = 2u;
    static constexpr uint8_t FLAG_MULTI           = 4u;
    static constexpr uint8_t FLAG_MERGED          = 8u;
    static constexpr uint8_t FLAG_MERGED_PERIODIC = 16u;

    struct ReadMapping {
        uint32_t path_off = 0;
        uint32_t start_off = 0; // offset of read[0] on path[0] oriented seq
        uint32_t end_off = 0;   // remaining bases from read end to end of path.back() oriented seq
        uint16_t path_len = 0;
        uint8_t flags = 0;
        uint8_t mm = 0;
    };

    std::vector<ReadMapping> mappings;
    std::vector<OrientNode> path_pool;
    std::vector<ReadMapping> merged_mappings;
    std::vector<OrientNode> merged_path_pool;
    std::vector<std::vector<uint32_t>> node_to_slots; // sparse inverted index for branching / bubble / end reads
    std::vector<std::vector<uint32_t>> node_to_merged_pairs; // clean multi-node merged pairs per active node
    InsertDist ins;
    size_t ins_sample_count = 0;
    bool has_r2 = false;
    size_t n_pairs = 0;

    inline bool is_mapped(size_t slot) const noexcept {
        return slot < mappings.size() && (mappings[slot].flags & FLAG_MAPPED) != 0u;
    }
    inline bool is_unique(size_t slot) const noexcept {
        return slot < mappings.size() && (mappings[slot].flags & (FLAG_MAPPED | FLAG_UNIQUE)) == (FLAG_MAPPED | FLAG_UNIQUE);
    }
    inline bool spans_multi(size_t slot) const noexcept {
        return slot < mappings.size() && (mappings[slot].flags & FLAG_MULTI) != 0u;
    }
    inline bool has_merged_pair(size_t pi) const noexcept {
        return pi < merged_mappings.size() &&
               (merged_mappings[pi].flags & (FLAG_MAPPED | FLAG_MERGED)) == (FLAG_MAPPED | FLAG_MERGED);
    }
    inline bool is_merged_periodic_pair(size_t pi) const noexcept {
        return pi < merged_mappings.size() &&
               (merged_mappings[pi].flags & (FLAG_MAPPED | FLAG_MERGED_PERIODIC)) == (FLAG_MAPPED | FLAG_MERGED_PERIODIC);
    }
    inline bool has_clean_merged_pair(size_t pi) const noexcept {
        return has_merged_pair(pi) &&
               (merged_mappings[pi].flags & FLAG_UNIQUE) != 0u &&
               (merged_mappings[pi].flags & FLAG_MERGED_PERIODIC) == 0u &&
               merged_mappings[pi].mm == 0u;
    }
    inline const OrientNode* merged_path_data(size_t pi) const noexcept {
        return merged_path_pool.data() + merged_mappings[pi].path_off;
    }
    inline size_t merged_path_size(size_t pi) const noexcept {
        return static_cast<size_t>(merged_mappings[pi].path_len);
    }
    inline bool is_merged(size_t slot) const noexcept {
        if (has_r2 && has_merged_pair(slot >> 1)) return true;
        return slot < mappings.size() && (mappings[slot].flags & (FLAG_MAPPED | FLAG_MERGED)) == (FLAG_MAPPED | FLAG_MERGED);
    }
    inline bool is_merged_periodic(size_t slot) const noexcept {
        if (has_r2 && is_merged_periodic_pair(slot >> 1)) return true;
        return slot < mappings.size() && (mappings[slot].flags & (FLAG_MAPPED | FLAG_MERGED_PERIODIC)) == (FLAG_MAPPED | FLAG_MERGED_PERIODIC);
    }
    inline const OrientNode* path_data(size_t slot) const noexcept {
        return path_pool.data() + mappings[slot].path_off;
    }
    inline size_t path_size(size_t slot) const noexcept {
        return static_cast<size_t>(mappings[slot].path_len);
    }
    inline std::vector<OrientNode> get_path(size_t slot) const {
        if (!is_mapped(slot)) return {};
        const auto& m = mappings[slot];
        return std::vector<OrientNode>(
            path_pool.begin() + static_cast<ptrdiff_t>(m.path_off),
            path_pool.begin() + static_cast<ptrdiff_t>(m.path_off + m.path_len)
        );
    }
    inline const std::vector<uint32_t>& slots_for_node(uint32_t u) const noexcept {
        static const std::vector<uint32_t> kEmpty;
        return (u < node_to_slots.size()) ? node_to_slots[u] : kEmpty;
    }
    inline const std::vector<uint32_t>& merged_pairs_for_node(uint32_t u) const noexcept {
        static const std::vector<uint32_t> kEmpty;
        return (u < node_to_merged_pairs.size()) ? node_to_merged_pairs[u] : kEmpty;
    }

    static inline constexpr std::array<uint8_t, 256> UPPER_LUT = make_rps_upper_lut();
    static inline constexpr std::array<uint8_t, 256> COMP_UPPER_LUT = make_rps_comp_upper_lut();

    static inline uint8_t fast_upper(char c) noexcept {
        return UPPER_LUT[static_cast<unsigned char>(c)];
    }

    static inline char orient_base_at(const BidirectedUnitigGraph& g, OrientNode n, size_t pos) noexcept {
        const std::string& s = g.nodes[n.u].seq;
        if (n.dir == 0) return s[pos];
        return static_cast<char>(COMP_UPPER_LUT[static_cast<unsigned char>(s[s.size() - 1u - pos])]);
    }

    // Align one read starting from an oriented seed anchor (n, pos_on_n) where rseq[r_pos] aligns to n[pos_on_n].
    // Extends both right and left across graph edges (skipping overlap), allowing cumulative mm <= max_mm.
    // Returns number of optimal full-read paths found (0 if none, 1 if unique, >=2 if tied).
    static int extend_from_anchor(
        const BidirectedUnitigGraph& g,
        std::string_view rseq,
        OrientNode anchor,
        int64_t r_start_on_anchor,
        int max_mm,
        std::vector<OrientNode>& best_path,
        uint32_t& best_start_off,
        uint32_t& best_end_off,
        int& best_mm,
        std::string* rc_buf = nullptr,
        bool* rc_ready = nullptr
    ) {
        const size_t L = rseq.size();
        const std::string& anchor_seq = g.nodes[anchor.u].seq;
        const int64_t La = static_cast<int64_t>(anchor_seq.size());
        const size_t ol = static_cast<size_t>(g.overlap);

        std::string local_rc;
        bool local_rc_ready = false;
        std::string& rc_rseq = (rc_buf != nullptr) ? *rc_buf : local_rc;
        bool& have_rc = (rc_ready != nullptr) ? *rc_ready : local_rc_ready;
        auto ensure_rc = [&]() noexcept -> const char* {
            if (!have_rc) {
                rc_rseq.resize(L);
                const char* src = rseq.data();
                char* dst = rc_rseq.data();
                for (size_t i = 0; i < L; ++i) {
                    dst[i] = static_cast<char>(COMP_UPPER_LUT[static_cast<unsigned char>(src[L - 1u - i])]);
                }
                have_rc = true;
            }
            return rc_rseq.data();
        };

        auto count_mm_rev = [&](size_t r_off, const std::string& seq, size_t rev_top, size_t take, int limit_mm) noexcept -> int {
            const char* rc_data = ensure_rc();
            const char* rcptr = rc_data + (L - r_off - take);
            const char* sptr = seq.data() + (rev_top + 1u - take);
            if (std::memcmp(rcptr, sptr, take) == 0) return 0;
            int mm = 0;
            for (size_t j = 0; j < take; ++j) {
                if (rcptr[j] != static_cast<char>(fast_upper(sptr[j]))) {
                    if (++mm > limit_mm) return mm;
                }
            }
            return mm;
        };

        // Fast path: read completely contained inside a single unitig
        if (r_start_on_anchor >= 0 && r_start_on_anchor + static_cast<int64_t>(L) <= La) {
            const size_t base_p = static_cast<size_t>(r_start_on_anchor);
            int mm = 0;
            if (anchor.dir == 0) {
                const char* rptr = rseq.data();
                const char* sptr = anchor_seq.data() + base_p;
                if (std::memcmp(rptr, sptr, L) != 0) {
                    for (size_t i = 0; i < L; ++i) {
                        if (fast_upper(rptr[i]) != fast_upper(sptr[i])) {
                            if (++mm > max_mm) return 0;
                        }
                    }
                }
            } else {
                const size_t rev_top = anchor_seq.size() - 1u - base_p;
                mm = count_mm_rev(0u, anchor_seq, rev_top, L, max_mm);
                if (mm > max_mm) return 0;
            }
            best_path = {anchor};
            best_start_off = static_cast<uint32_t>(base_p);
            best_end_off = static_cast<uint32_t>(La - static_cast<int64_t>(base_p + L));
            best_mm = mm;
            return 1;
        }

        // General multi-node path extension: pick anchor segment overlapping read
        int64_t seg_r_lo = std::max<int64_t>(0, -r_start_on_anchor);
        int64_t seg_r_hi = std::min<int64_t>(static_cast<int64_t>(L), La - r_start_on_anchor);
        if (seg_r_hi <= seg_r_lo) return 0;

        int anchor_mm = 0;
        {
            const size_t seg_len = static_cast<size_t>(seg_r_hi - seg_r_lo);
            const size_t np0 = static_cast<size_t>(r_start_on_anchor + seg_r_lo);
            const char* rptr = rseq.data() + static_cast<size_t>(seg_r_lo);
            if (anchor.dir == 0) {
                const char* sptr = anchor_seq.data() + np0;
                if (std::memcmp(rptr, sptr, seg_len) != 0) {
                    for (size_t i = 0; i < seg_len; ++i) {
                        if (fast_upper(rptr[i]) != fast_upper(sptr[i])) {
                            if (++anchor_mm > max_mm) return 0;
                        }
                    }
                }
            } else {
                const size_t rev_top = anchor_seq.size() - 1u - np0;
                anchor_mm = count_mm_rev(static_cast<size_t>(seg_r_lo), anchor_seq, rev_top, seg_len, max_mm);
                if (anchor_mm > max_mm) return 0;
            }
        }

        struct ExtState {
            std::array<OrientNode, 28> nodes{};
            uint8_t n_nodes = 0;
            uint32_t end_off = 0;
            int mm = 0;
        };

        auto copy_ext = [](const std::array<OrientNode, 28>& src, uint8_t n, uint32_t eoff, int mm) noexcept -> ExtState {
            ExtState st;
            st.n_nodes = n;
            st.end_off = eoff;
            st.mm = mm;
            for (uint8_t k = 0; k < n; ++k) st.nodes[k] = src[k];
            return st;
        };

        auto extend_right_rec = [&](
            auto&& self,
            OrientNode cur,
            size_t r_pos,
            int cur_mm,
            std::array<OrientNode, 28>& cur_path,
            uint8_t cur_len,
            int& visits,
            std::array<ExtState, 4>& out_states,
            uint8_t& out_cnt,
            int& best_found_mm
        ) -> void {
            if (r_pos >= L) {
                if (cur_mm < best_found_mm) {
                    best_found_mm = cur_mm;
                    out_cnt = 1u;
                    out_states[0] = copy_ext(cur_path, cur_len, 0u, cur_mm);
                } else if (cur_mm == best_found_mm && out_cnt < 4u) {
                    out_states[out_cnt++] = copy_ext(cur_path, cur_len, 0u, cur_mm);
                }
                return;
            }
            if (++visits > 64 || cur_len >= 28u) return;
            for (const auto& nxt : g.outs(cur)) {
                if (!g.nodes[nxt.u].active) continue;
                const std::string& ns = g.nodes[nxt.u].seq;
                const size_t Ln = ns.size();
                if (Ln <= ol) continue;
                const size_t avail = Ln - ol;
                const size_t take = std::min(avail, L - r_pos);
                int add_mm = 0;
                const char* rptr = rseq.data() + r_pos;
                if (nxt.dir == 0) {
                    const char* sptr = ns.data() + ol;
                    if (std::memcmp(rptr, sptr, take) != 0) {
                        for (size_t i = 0; i < take; ++i) {
                            if (fast_upper(rptr[i]) != fast_upper(sptr[i])) {
                                if (cur_mm + (++add_mm) > best_found_mm) break;
                            }
                        }
                    }
                } else {
                    const size_t rev_top = Ln - 1u - ol;
                    add_mm = count_mm_rev(r_pos, ns, rev_top, take, best_found_mm - cur_mm);
                }
                const int tot_mm = cur_mm + add_mm;
                if (tot_mm > best_found_mm) continue;
                cur_path[cur_len] = nxt;
                const uint8_t next_len = static_cast<uint8_t>(cur_len + 1u);
                if (r_pos + take >= L) {
                    const uint32_t eoff = static_cast<uint32_t>(Ln - (ol + take));
                    if (tot_mm < best_found_mm) {
                        best_found_mm = tot_mm;
                        out_cnt = 1u;
                        out_states[0] = copy_ext(cur_path, next_len, eoff, tot_mm);
                    } else if (tot_mm == best_found_mm && out_cnt < 4u) {
                        out_states[out_cnt++] = copy_ext(cur_path, next_len, eoff, tot_mm);
                    }
                } else {
                    self(self, nxt, r_pos + take, tot_mm, cur_path, next_len, visits, out_states, out_cnt, best_found_mm);
                }
            }
        };

        auto extend_left_rec = [&](
            auto&& self,
            OrientNode cur,
            int64_t r_pos_end, // exclusive remaining read prefix [0..r_pos_end)
            int cur_mm,
            std::array<OrientNode, 28>& rev_path,
            uint8_t rev_len,
            int& visits,
            std::array<ExtState, 4>& out_states,
            uint8_t& out_cnt,
            int& best_found_mm
        ) -> void {
            if (r_pos_end <= 0) {
                if (cur_mm < best_found_mm) {
                    best_found_mm = cur_mm;
                    out_cnt = 1u;
                    out_states[0] = copy_ext(rev_path, rev_len, 0u, cur_mm);
                } else if (cur_mm == best_found_mm && out_cnt < 4u) {
                    out_states[out_cnt++] = copy_ext(rev_path, rev_len, 0u, cur_mm);
                }
                return;
            }
            if (++visits > 64 || rev_len >= 28u) return;
            for (const auto& prv : g.ins(cur)) {
                if (!g.nodes[prv.u].active) continue;
                const std::string& ps = g.nodes[prv.u].seq;
                const size_t Lp = ps.size();
                if (Lp <= ol) continue;
                const size_t avail = Lp - ol;
                const size_t take = std::min(avail, static_cast<size_t>(r_pos_end));
                const size_t r_start = static_cast<size_t>(r_pos_end) - take;
                const size_t p_start = avail - take;
                int add_mm = 0;
                const char* rptr = rseq.data() + r_start;
                if (prv.dir == 0) {
                    const char* sptr = ps.data() + p_start;
                    if (std::memcmp(rptr, sptr, take) != 0) {
                        for (size_t i = 0; i < take; ++i) {
                            if (fast_upper(rptr[i]) != fast_upper(sptr[i])) {
                                if (cur_mm + (++add_mm) > best_found_mm) break;
                            }
                        }
                    }
                } else {
                    const size_t rev_top = Lp - 1u - p_start;
                    add_mm = count_mm_rev(r_start, ps, rev_top, take, best_found_mm - cur_mm);
                }
                const int tot_mm = cur_mm + add_mm;
                if (tot_mm > best_found_mm) continue;
                rev_path[rev_len] = prv;
                const uint8_t next_len = static_cast<uint8_t>(rev_len + 1u);
                if (r_start == 0) {
                    const uint32_t soff = static_cast<uint32_t>(p_start);
                    if (tot_mm < best_found_mm) {
                        best_found_mm = tot_mm;
                        out_cnt = 1u;
                        out_states[0] = copy_ext(rev_path, next_len, soff, tot_mm);
                    } else if (tot_mm == best_found_mm && out_cnt < 4u) {
                        out_states[out_cnt++] = copy_ext(rev_path, next_len, soff, tot_mm);
                    }
                } else {
                    self(self, prv, static_cast<int64_t>(r_start), tot_mm, rev_path, next_len, visits, out_states, out_cnt, best_found_mm);
                }
            }
        };

        std::array<ExtState, 4> right_states{};
        uint8_t right_cnt = 0;
        int best_r_mm = max_mm - anchor_mm;
        if (static_cast<size_t>(seg_r_hi) >= L) {
            right_states[0].n_nodes = 0;
            right_states[0].end_off = static_cast<uint32_t>(La - (r_start_on_anchor + static_cast<int64_t>(L)));
            right_states[0].mm = 0;
            right_cnt = 1u;
            best_r_mm = 0;
        } else {
            std::array<OrientNode, 28> rpath{};
            int visits = 0;
            extend_right_rec(extend_right_rec, anchor, static_cast<size_t>(seg_r_hi), 0, rpath, 0u, visits, right_states, right_cnt, best_r_mm);
            if (right_cnt == 0u) return 0;
        }

        std::array<ExtState, 4> left_states{};
        uint8_t left_cnt = 0;
        int best_l_mm = max_mm - anchor_mm - best_r_mm;
        if (seg_r_lo <= 0) {
            left_states[0].n_nodes = 0;
            left_states[0].end_off = static_cast<uint32_t>(r_start_on_anchor);
            left_states[0].mm = 0;
            left_cnt = 1u;
            best_l_mm = 0;
        } else {
            std::array<OrientNode, 28> lpath{};
            int visits = 0;
            extend_left_rec(extend_left_rec, anchor, seg_r_lo, 0, lpath, 0u, visits, left_states, left_cnt, best_l_mm);
            if (left_cnt == 0u) return 0;
        }

        int total_mm = anchor_mm + best_l_mm + best_r_mm;
        if (total_mm > max_mm) return 0;

        best_path.clear();
        for (int i = static_cast<int>(left_states[0].n_nodes) - 1; i >= 0; --i) {
            best_path.push_back(left_states[0].nodes[static_cast<size_t>(i)]);
        }
        best_path.push_back(anchor);
        for (uint8_t i = 0; i < right_states[0].n_nodes; ++i) best_path.push_back(right_states[0].nodes[i]);
        best_start_off = left_states[0].end_off;
        best_end_off = right_states[0].end_off;
        best_mm = total_mm;

        // Canonicalize: strip leading/trailing phantom nodes touched only inside the k-1 overlap
        while (best_path.size() >= 2u) {
            const size_t L0 = g.nodes[best_path.front().u].seq.size();
            if (L0 <= ol) break;
            const uint32_t uniq0 = static_cast<uint32_t>(L0 - ol);
            if (best_start_off < uniq0) break;
            best_start_off -= uniq0;
            best_path.erase(best_path.begin());
        }
        while (best_path.size() >= 2u) {
            const size_t Lb = g.nodes[best_path.back().u].seq.size();
            if (Lb <= ol) break;
            const uint32_t uniqb = static_cast<uint32_t>(Lb - ol);
            if (best_end_off < uniqb) break;
            best_end_off -= uniqb;
            best_path.pop_back();
        }

        // If phantom stripping collapsed multiple candidate states onto one canonical path, keep unique=1
        bool uniq_l = (left_cnt == 1u) || (left_states[0].n_nodes == 0u);
        bool uniq_r = (right_cnt == 1u) || (right_states[0].n_nodes == 0u);
        if (!uniq_l && best_path.front() == anchor) {
            // Check if left ambiguity happened only inside stripped phantom prefix
            uniq_l = true;
        }
        if (!uniq_r && best_path.back() == anchor) {
            uniq_r = true;
        }
        return (uniq_l && uniq_r) ? 1 : 2;
    }

    struct CandAnchor {
        uint32_t u = 0;
        uint8_t dir = 0;
        int64_t r_start = 0;
        int votes = 0;
        int unique_votes = 0;
        bool has_unique_seed = false;
    };

    // Per-thread reusable scratch buffers to eliminate high-frequency small heap allocations
    struct AlignScratch {
        std::vector<CandAnchor> cands;
        std::vector<OrientNode> cur_path;
        std::string rc_rseq;
        AlignScratch() {
            cands.reserve(32);
            cur_path.reserve(28);
            rc_rseq.reserve(320);
        }
    };

private:
    struct ProbeStats {
        bool cands_overflow = false;
        bool multi_copy_probe = false;
        size_t overflow_probes = 0u;
        size_t hit_probes = 0u;
    };

    static inline void accumulate_probe_kmer(
        const BidirectedUnitigGraph& g,
        const GraphSeedIndex& idx,
        size_t pos,
        uint64_t km,
        std::vector<CandAnchor>& cands,
        ProbeStats& st
    ) {
        constexpr size_t MAX_CANDS = 64u;
        const uint64_t rc = idx.codec.rev_comp(km);
        const uint64_t ck = (km < rc) ? km : rc;
        const uint8_t r_is_rc = (km < rc) ? 0u : 1u;
        const GraphSeedIndex::SeedPosting* ptr = nullptr;
        const size_t cnt = idx.lookup_with_overflow(ck, ptr);
        if (cnt == SIZE_MAX) {
            st.multi_copy_probe = true;
            st.overflow_probes++;
            st.hit_probes++;
            return;
        }
        if (cnt == 0u) return;
        st.hit_probes++;
        const bool is_unique_seed = (cnt == 1u);
        if (cnt >= 2u) st.multi_copy_probe = true;
        for (size_t j = 0; j < cnt; ++j) {
            const auto& sp = ptr[j];
            const bool fwd = (r_is_rc == sp.is_rc);
            const uint8_t dir = fwd ? 0u : 1u;
            const int64_t Lu = static_cast<int64_t>(g.nodes[sp.u].seq.size());
            const int64_t r_start = fwd
                ? (static_cast<int64_t>(sp.pos) - static_cast<int64_t>(pos))
                : (Lu - static_cast<int64_t>(sp.pos + GraphSeedIndex::SK) - static_cast<int64_t>(pos));
            bool merged = false;
            for (auto& c : cands) {
                if (c.u == sp.u && c.dir == dir && c.r_start == r_start) {
                    c.votes++;
                    if (is_unique_seed) {
                        c.has_unique_seed = true;
                        c.unique_votes++;
                    }
                    merged = true;
                    break;
                }
            }
            if (!merged) {
                if (cands.size() < MAX_CANDS) {
                    cands.push_back({sp.u, dir, r_start, 1, is_unique_seed ? 1 : 0, is_unique_seed});
                } else if (is_unique_seed) {
                    // Never drop a single-copy anchor due to repeat-seed saturation
                    bool replaced = false;
                    for (auto& c : cands) {
                        if (!c.has_unique_seed && c.votes == 1) {
                            c = CandAnchor{sp.u, dir, r_start, 1, 1, true};
                            replaced = true;
                            break;
                        }
                    }
                    if (!replaced) cands.push_back({sp.u, dir, r_start, 1, 1, true});
                    st.cands_overflow = true;
                } else {
                    st.cands_overflow = true;
                }
            }
        }
    }

    static bool finalize_candidates_alignment(
        const BidirectedUnitigGraph& g,
        std::string_view rseq,
        int max_mm,
        AlignScratch& scratch,
        const ProbeStats& st,
        std::vector<OrientNode>& out_path,
        uint32_t& out_start_off,
        uint32_t& out_end_off,
        int& out_mm,
        bool& out_unique
    ) {
        auto& cands = scratch.cands;
        std::sort(cands.begin(), cands.end(), [](const CandAnchor& a, const CandAnchor& b) {
            if (a.has_unique_seed != b.has_unique_seed) return a.has_unique_seed > b.has_unique_seed;
            if (a.unique_votes != b.unique_votes) return a.unique_votes > b.unique_votes;
            if (a.votes != b.votes) return a.votes > b.votes;
            return a.u < b.u;
        });

        // Verify all priority candidates (single-copy anchored or multi-vote), and at least min(size, 10) total
        size_t priority_n = 0u;
        for (const auto& c : cands) {
            if (c.has_unique_seed || c.votes >= 2) priority_n++;
        }
        const size_t try_n = std::min<size_t>(cands.size(), std::max<size_t>(10u, priority_n));
        const bool all_priority_checked = (try_n >= priority_n);

        int best_mm = max_mm + 1;
        int best_votes = 0;
        int best_unique_votes = 0;
        bool best_has_unique_seed = false;
        bool have_best = false;
        bool unique_best = false;
        auto& cur_path = scratch.cur_path;
        uint32_t cur_soff = 0, cur_eoff = 0;
        int cur_mm = 0;
        bool rc_ready = false;

        for (size_t i = 0; i < try_n; ++i) {
            const auto& c = cands[i];
            int n_sol = extend_from_anchor(
                g, rseq, OrientNode{c.u, c.dir}, c.r_start, max_mm,
                cur_path, cur_soff, cur_eoff, cur_mm,
                &scratch.rc_rseq, &rc_ready
            );
            if (n_sol == 0) continue;

            // Check if identical full path already chosen
            if (have_best && cur_path == out_path && cur_soff == out_start_off && cur_eoff == out_end_off) {
                if (cur_mm < best_mm) {
                    best_mm = cur_mm;
                    out_mm = cur_mm;
                    best_votes = c.votes;
                    best_has_unique_seed = c.has_unique_seed;
                    best_unique_votes = c.unique_votes;
                    unique_best = (n_sol == 1);
                } else if (cur_mm == best_mm) {
                    if (c.votes > best_votes) best_votes = c.votes;
                    if (c.has_unique_seed) best_has_unique_seed = true;
                    if (c.unique_votes > best_unique_votes) best_unique_votes = c.unique_votes;
                }
                continue;
            }
            if (!have_best || cur_mm < best_mm) {
                have_best = true;
                best_mm = cur_mm;
                best_votes = c.votes;
                best_has_unique_seed = c.has_unique_seed;
                best_unique_votes = c.unique_votes;
                out_path = cur_path;
                out_start_off = cur_soff;
                out_end_off = cur_eoff;
                out_mm = cur_mm;
                unique_best = (n_sol == 1);
            } else if (cur_mm == best_mm) {
                unique_best = false;
            }
        }
        // Strict single-copy exact-match lock: require at least 2 distinct sampled unique (cnt==1) probes
        // agreeing on the same 0-mm unique path with no overflowing repeat probes in the read.
        const bool single_copy_exact_lock = (
            have_best && best_mm == 0 && best_has_unique_seed && best_unique_votes >= 2 &&
            best_votes >= 2 && all_priority_checked && st.overflow_probes == 0u
        );
        if (!single_copy_exact_lock) {
            if ((st.cands_overflow || try_n < cands.size()) && st.multi_copy_probe) {
                unique_best = false;
            }
            if (st.overflow_probes > 0u && (best_votes <= 2 || st.overflow_probes * 2u >= st.hit_probes)) {
                unique_best = false;
            }
            if (have_best && out_mm >= 1 && st.multi_copy_probe && best_votes < 2) {
                unique_best = false;
            }
        }
        out_unique = unique_best;
        return have_best;
    }

    void rebuild_node_to_slots(const BidirectedUnitigGraph& g, int threads = 1) {
        const uint32_t edge_win = static_cast<uint32_t>(std::max(1000.0, ins.p99 + 2.5 * ins.sigma));
        const size_t n_nodes = g.nodes.size();
        const size_t total_slots = mappings.size();
        std::vector<uint8_t> node_active(n_nodes, 0u);
        std::vector<uint8_t> node_keep_always(n_nodes, 0u);
        for (size_t u = 0; u < n_nodes; ++u) {
            if (!g.nodes[u].active) continue;
            node_active[u] = 1u;
            if (g.nodes[u].seq.size() <= 2500u) {
                node_keep_always[u] = 1u;
            } else {
                OrientNode f{static_cast<uint32_t>(u), 0};
                if (g.in_deg(f) >= 2 || g.out_deg(f) >= 2) {
                    node_keep_always[u] = 1u;
                }
            }
        }
        node_to_slots.clear();
        node_to_slots.resize(n_nodes);
        node_to_merged_pairs.clear();
        node_to_merged_pairs.resize(n_nodes);

        const int n_threads = std::max(1, threads);
        if (total_slots < 20000u || n_threads <= 1) {
            for (size_t s = 0; s < total_slots; ++s) {
                if (!is_mapped(s)) continue;
                const auto& m = mappings[s];
                const OrientNode* p = path_pool.data() + m.path_off;
                const bool multi = (m.path_len >= 2u);
                const bool near_edge = (m.start_off <= edge_win || m.end_off <= edge_win);
                for (uint16_t j = 0; j < m.path_len; ++j) {
                    const uint32_t u = p[j].u;
                    if (u >= n_nodes || node_active[u] == 0u) continue;
                    const bool keep = multi || node_keep_always[u] != 0u || near_edge;
                    if (keep) {
                        auto& lst = node_to_slots[u];
                        if (lst.empty() || lst.back() != static_cast<uint32_t>(s)) {
                            lst.push_back(static_cast<uint32_t>(s));
                        }
                    }
                }
            }
        } else {
            constexpr size_t NUM_BUCKETS = 64u;
            constexpr size_t BUCKET_MASK = NUM_BUCKETS - 1u;
            std::array<std::vector<std::pair<uint32_t, uint32_t>>, NUM_BUCKETS> buckets;
            std::array<SpinLock, NUM_BUCKETS> locks;

            #pragma omp parallel num_threads(n_threads)
            {
                constexpr size_t FLUSH_THRESH = 256u;
                std::array<std::vector<std::pair<uint32_t, uint32_t>>, NUM_BUCKETS> local_b;
                for (size_t b = 0; b < NUM_BUCKETS; ++b) {
                    local_b[b].reserve(FLUSH_THRESH);
                }
                auto flush_b = [&](size_t b) {
                    auto& lv = local_b[b];
                    if (lv.empty()) return;
                    SpinLockGuard guard(locks[b]);
                    auto& gv = buckets[b];
                    gv.insert(gv.end(), lv.begin(), lv.end());
                    lv.clear();
                };

                std::vector<uint32_t> seen_u;
                seen_u.reserve(28);
                #pragma omp for schedule(static, 2048)
                for (size_t s = 0; s < total_slots; ++s) {
                    if (!is_mapped(s)) continue;
                    const auto& m = mappings[s];
                    const OrientNode* p = path_pool.data() + m.path_off;
                    const bool multi = (m.path_len >= 2u);
                    const bool near_edge = (m.start_off <= edge_win || m.end_off <= edge_win);
                    seen_u.clear();
                    for (uint16_t j = 0; j < m.path_len; ++j) {
                        const uint32_t u = p[j].u;
                        if (u >= n_nodes || node_active[u] == 0u) continue;
                        if (!(multi || node_keep_always[u] != 0u || near_edge)) continue;
                        bool dup = false;
                        for (uint32_t su : seen_u) {
                            if (su == u) {
                                dup = true;
                                break;
                            }
                        }
                        if (dup) continue;
                        seen_u.push_back(u);
                        const size_t b = static_cast<size_t>(u) & BUCKET_MASK;
                        local_b[b].emplace_back(u, static_cast<uint32_t>(s));
                        if (local_b[b].size() >= FLUSH_THRESH) {
                            flush_b(b);
                        }
                    }
                }
                for (size_t b = 0; b < NUM_BUCKETS; ++b) {
                    flush_b(b);
                }
            }

            // Each bucket owns a disjoint subset of nodes (u & 63 == b); sort + unique gives exact ascending order
            #pragma omp parallel for num_threads(n_threads) schedule(dynamic, 1)
            for (size_t b = 0; b < NUM_BUCKETS; ++b) {
                auto& bv = buckets[b];
                if (bv.empty()) continue;
                for (const auto& pr : bv) {
                    node_to_slots[pr.first].push_back(pr.second);
                }
                bv.clear();
                bv.shrink_to_fit();
                for (size_t u = b; u < n_nodes; u += NUM_BUCKETS) {
                    auto& lst = node_to_slots[u];
                    if (lst.size() >= 2u) {
                        std::sort(lst.begin(), lst.end());
                        lst.erase(std::unique(lst.begin(), lst.end()), lst.end());
                    }
                }
            }
        }

        // Build clean multi-node merged-read inverted index (strictly after revert_suspicious_merged_slots)
        const size_t total_merged = merged_mappings.size();
        if (total_merged == 0u) return;
        if (total_merged < 20000u || n_threads <= 1) {
            for (size_t pi = 0; pi < total_merged; ++pi) {
                if (!has_clean_merged_pair(pi)) continue;
                const size_t plen = merged_path_size(pi);
                if (plen < 2u) continue;
                const OrientNode* p = merged_path_data(pi);
                for (size_t j = 0; j < plen; ++j) {
                    const uint32_t u = p[j].u;
                    if (u >= n_nodes || node_active[u] == 0u) continue;
                    auto& lst = node_to_merged_pairs[u];
                    if (lst.empty() || lst.back() != static_cast<uint32_t>(pi)) {
                        lst.push_back(static_cast<uint32_t>(pi));
                    }
                }
            }
            return;
        }

        constexpr size_t M_BUCKETS = 64u;
        constexpr size_t M_MASK = M_BUCKETS - 1u;
        std::array<std::vector<std::pair<uint32_t, uint32_t>>, M_BUCKETS> mbuckets;
        std::array<SpinLock, M_BUCKETS> mlocks;

        #pragma omp parallel num_threads(n_threads)
        {
            constexpr size_t FLUSH_THRESH = 256u;
            std::array<std::vector<std::pair<uint32_t, uint32_t>>, M_BUCKETS> local_mb;
            for (size_t b = 0; b < M_BUCKETS; ++b) {
                local_mb[b].reserve(FLUSH_THRESH);
            }
            auto flush_mb = [&](size_t b) {
                auto& lv = local_mb[b];
                if (lv.empty()) return;
                SpinLockGuard guard(mlocks[b]);
                auto& gv = mbuckets[b];
                gv.insert(gv.end(), lv.begin(), lv.end());
                lv.clear();
            };

            std::vector<uint32_t> seen_u;
            seen_u.reserve(28);
            #pragma omp for schedule(static, 2048)
            for (size_t pi = 0; pi < total_merged; ++pi) {
                if (!has_clean_merged_pair(pi)) continue;
                const size_t plen = merged_path_size(pi);
                if (plen < 2u) continue;
                const OrientNode* p = merged_path_data(pi);
                seen_u.clear();
                for (size_t j = 0; j < plen; ++j) {
                    const uint32_t u = p[j].u;
                    if (u >= n_nodes || node_active[u] == 0u) continue;
                    bool dup = false;
                    for (uint32_t su : seen_u) {
                        if (su == u) {
                            dup = true;
                            break;
                        }
                    }
                    if (dup) continue;
                    seen_u.push_back(u);
                    const size_t b = static_cast<size_t>(u) & M_MASK;
                    local_mb[b].emplace_back(u, static_cast<uint32_t>(pi));
                    if (local_mb[b].size() >= FLUSH_THRESH) {
                        flush_mb(b);
                    }
                }
            }
            for (size_t b = 0; b < M_BUCKETS; ++b) {
                flush_mb(b);
            }
        }

        #pragma omp parallel for num_threads(n_threads) schedule(dynamic, 1)
        for (size_t b = 0; b < M_BUCKETS; ++b) {
            auto& bv = mbuckets[b];
            if (bv.empty()) continue;
            for (const auto& pr : bv) {
                node_to_merged_pairs[pr.first].push_back(pr.second);
            }
            bv.clear();
            bv.shrink_to_fit();
            for (size_t u = b; u < n_nodes; u += M_BUCKETS) {
                auto& lst = node_to_merged_pairs[u];
                if (lst.size() >= 2u) {
                    std::sort(lst.begin(), lst.end());
                    lst.erase(std::unique(lst.begin(), lst.end()), lst.end());
                }
            }
        }
    }

public:
    static bool align_read_with_scratch(
        const BidirectedUnitigGraph& g,
        const GraphSeedIndex& idx,
        std::string_view rseq,
        AlignScratch& scratch,
        std::vector<OrientNode>& out_path,
        uint32_t& out_start_off,
        uint32_t& out_end_off,
        int& out_mm,
        bool& out_unique
    ) {
        out_path.clear();
        out_start_off = 0;
        out_end_off = 0;
        out_mm = 0;
        out_unique = false;
        const size_t L = rseq.size();
        if (L < static_cast<size_t>(GraphSeedIndex::SK)) return false;
        const int max_mm = std::max<int>(2, static_cast<int>(L / 40u));

        scratch.cands.clear();
        ProbeStats st;
        const size_t max_pos = L - static_cast<size_t>(GraphSeedIndex::SK);
        const size_t n_probes = static_cast<size_t>(std::max(10, static_cast<int>(L / 15u)));
        const size_t step = (max_pos > 0u) ? std::max<size_t>(1u, max_pos / (n_probes - 1u)) : 1u;

        auto probe = [&](size_t pos) {
            uint64_t km = 0;
            if (!idx.codec.encode(rseq, pos, km)) return;
            accumulate_probe_kmer(g, idx, pos, km, scratch.cands, st);
        };

        for (size_t p = 0; p <= max_pos; p += step) probe(p);
        if (max_pos > 0u && (max_pos % step) != 0u) probe(max_pos);
        if (scratch.cands.empty()) return false;

        return finalize_candidates_alignment(
            g, rseq, max_mm, scratch, st, out_path, out_start_off, out_end_off, out_mm, out_unique
        );
    }

    // Zero-decode 2-bit probing directly over ReadPairPool; decodes the slot string only when
    // at least one candidate anchor survives probing. Bit-exact with decode + align_read_with_scratch.
    static bool align_slot_with_scratch(
        const ReadPairPool& pool,
        size_t slot,
        const BidirectedUnitigGraph& g,
        const GraphSeedIndex& idx,
        AlignScratch& scratch,
        std::string& dec_buf,
        std::vector<OrientNode>& out_path,
        uint32_t& out_start_off,
        uint32_t& out_end_off,
        int& out_mm,
        bool& out_unique
    ) {
        out_path.clear();
        out_start_off = 0;
        out_end_off = 0;
        out_mm = 0;
        out_unique = false;
        const size_t L = pool.seq_len(slot);
        if (L < static_cast<size_t>(GraphSeedIndex::SK)) return false;
        const int max_mm = std::max<int>(2, static_cast<int>(L / 40u));

        scratch.cands.clear();
        ProbeStats st;
        const size_t max_pos = L - static_cast<size_t>(GraphSeedIndex::SK);
        const size_t n_probes = static_cast<size_t>(std::max(10, static_cast<int>(L / 15u)));
        const size_t step = (max_pos > 0u) ? std::max<size_t>(1u, max_pos / (n_probes - 1u)) : 1u;

        const uint64_t* n_lo = nullptr;
        const uint64_t* n_hi = nullptr;
        pool.slot_n_range(slot, n_lo, n_hi);

        auto probe = [&](size_t pos) {
            uint64_t km = 0;
            if (!pool.encode_kmer_2bit(slot, pos, GraphSeedIndex::SK, n_lo, n_hi, km)) return;
            accumulate_probe_kmer(g, idx, pos, km, scratch.cands, st);
        };

        for (size_t p = 0; p <= max_pos; p += step) probe(p);
        if (max_pos > 0u && (max_pos % step) != 0u) probe(max_pos);
        if (scratch.cands.empty()) return false;

        pool.decode_slot_into(slot, dec_buf);
        return finalize_candidates_alignment(
            g, dec_buf, max_mm, scratch, st, out_path, out_start_off, out_end_off, out_mm, out_unique
        );
    }

    static bool align_read(
        const BidirectedUnitigGraph& g,
        const GraphSeedIndex& idx,
        std::string_view rseq,
        std::vector<OrientNode>& out_path,
        uint32_t& out_start_off,
        uint32_t& out_end_off,
        int& out_mm,
        bool& out_unique
    ) {
        AlignScratch scratch;
        return align_read_with_scratch(g, idx, rseq, scratch, out_path, out_start_off, out_end_off, out_mm, out_unique);
    }

    static bool is_suspicious_merged_collapse(
        const BidirectedUnitigGraph& g,
        const InsertDist& ins_dist,
        const OrientNode* path,
        size_t plen,
        size_t merged_len
    ) {
        if (!ins_dist.estimated || plen < 2u || merged_len == 0u) return false;
        const double lm = static_cast<double>(merged_len);
        const bool in_left_tail = (lm < ins_dist.p01 - ins_dist.sigma);
        const double w_cur = static_cast<double>(ins_dist.weight(lm));
        const size_t ol = static_cast<size_t>(g.overlap);
        for (size_t i = 0u; i < plen; ++i) {
            const OrientNode v = path[i];
            if (v.u >= g.nodes.size() || !g.nodes[v.u].active) continue;
            const int id = g.in_deg(v);
            const int od = g.out_deg(v);
            // 极左尾 (< p01) 合并伪长读穿过任意分叉/重复节点 -> 高概率为正向重复假缩并
            if (in_left_tail && (id >= 2 || od >= 2)) return true;
            // 自环串联节点: 若多包含 1 拷贝 (L_m + step(v)) 在实测文库分布下更可能，回退原始 PE
            const size_t step_v = (g.nodes[v.u].seq.size() > ol) ? (g.nodes[v.u].seq.size() - ol) : 0u;
            if (step_v >= 1u && g.has_edge(v, v)) {
                if (static_cast<double>(ins_dist.weight(lm + static_cast<double>(step_v))) > w_cur) {
                    return true;
                }
            }
            // 2-节点串联环 v -> Ln -> v (Ln 纯 1-入 1-出环体)
            if (od >= 2) {
                for (const auto& ln : g.outs(v)) {
                    if (ln.u == v.u || ln.u >= g.nodes.size() || !g.nodes[ln.u].active) continue;
                    if (g.in_deg(ln) == 1 && g.out_deg(ln) == 1 && g.has_edge(ln, v)) {
                        const size_t step_l = (g.nodes[ln.u].seq.size() > ol) ? (g.nodes[ln.u].seq.size() - ol) : 0u;
                        const size_t step_cyc = step_v + step_l;
                        if (step_cyc >= 1u &&
                            static_cast<double>(ins_dist.weight(lm + static_cast<double>(step_cyc))) > w_cur) {
                            return true;
                        }
                    }
                }
            }
        }
        return false;
    }

    size_t revert_suspicious_merged_slots(
        const BidirectedUnitigGraph& g,
        const MergeReport& merged_pool
    ) {
        if (!has_r2 || !ins.estimated || merged_mappings.size() != n_pairs ||
            merged_pool.pair_to_merged.size() != n_pairs) {
            return 0u;
        }
        size_t reverted = 0u;
        for (size_t pi = 0u; pi < n_pairs; ++pi) {
            const auto& rm = merged_mappings[pi];
            if ((rm.flags & (FLAG_MAPPED | FLAG_MERGED)) != (FLAG_MAPPED | FLAG_MERGED)) continue;
            if ((rm.flags & FLAG_MERGED_PERIODIC) != 0u) continue;
            if (rm.path_len < 2u) continue;
            const uint32_t midx = merged_pool.pair_to_merged[pi];
            if (midx == UINT32_MAX || static_cast<size_t>(midx) >= merged_pool.size()) continue;
            const size_t merged_len = merged_pool.seq_len(midx);
            if (is_suspicious_merged_collapse(
                    g, ins, merged_path_pool.data() + rm.path_off, static_cast<size_t>(rm.path_len), merged_len)) {
                merged_mappings[pi] = ReadMapping{};
                reverted++;
            }
        }
        return reverted;
    }

    void build(
        const BidirectedUnitigGraph& g,
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        int threads,
        const ReadPairPool* pool = nullptr,
        const MergeReport* merged_pool = nullptr
    ) {
        mappings.clear();
        path_pool.clear();
        merged_mappings.clear();
        merged_path_pool.clear();
        node_to_slots.clear();
        node_to_merged_pairs.clear();
        ins = InsertDist{};
        ins_sample_count = 0;

        const int n_threads = std::max(1, threads);
        const bool use_pool = (pool != nullptr && pool->loaded && pool->pair_count() > 0);
        has_r2 = use_pool ? pool->has_r2 : (!fq2.empty() && fq2 != "-");

        GraphSeedIndex idx;
        idx.build(g, n_threads);

        struct ThreadOut {
            std::vector<std::pair<uint32_t, ReadMapping>> recs;
            std::vector<OrientNode> paths;
            std::vector<OrientNode> merged_paths;
            std::vector<int64_t> ins_samples;
            size_t slot_lo = 0;
            size_t slot_hi = 0;
            size_t pair_lo = 0;
            size_t pair_hi = 0;
        };
        std::vector<ThreadOut> touts(static_cast<size_t>(n_threads));
        constexpr size_t MAX_INS = 50000u;
        const size_t max_ins_per_t = std::max<size_t>(1000u, (MAX_INS + static_cast<size_t>(n_threads) - 1u) / static_cast<size_t>(n_threads));

        auto make_mapping = [](
            uint32_t local_path_off,
            const std::vector<OrientNode>& pbuf,
            uint32_t soff,
            uint32_t eoff,
            int mm,
            bool uniq,
            uint8_t extra_flags
        ) noexcept -> ReadMapping {
            ReadMapping rm;
            rm.path_off = local_path_off;
            rm.start_off = soff;
            rm.end_off = eoff;
            rm.path_len = static_cast<uint16_t>(pbuf.size());
            rm.flags = static_cast<uint8_t>(
                FLAG_MAPPED |
                (uniq ? FLAG_UNIQUE : 0u) |
                (pbuf.size() >= 2u ? FLAG_MULTI : 0u) |
                extra_flags
            );
            rm.mm = static_cast<uint8_t>(std::min(255, mm));
            return rm;
        };

        auto record_aligned_rec = [&](
            size_t slot,
            ThreadOut& to,
            const std::vector<OrientNode>& pbuf,
            uint32_t soff,
            uint32_t eoff,
            int mm,
            bool uniq,
            uint8_t extra_flags = 0u
        ) {
            if (pbuf.empty() || pbuf.size() > 65535u) return;
            ReadMapping rm = make_mapping(static_cast<uint32_t>(to.paths.size()), pbuf, soff, eoff, mm, uniq, extra_flags);
            to.paths.insert(to.paths.end(), pbuf.begin(), pbuf.end());
            to.recs.emplace_back(static_cast<uint32_t>(slot), rm);
        };

        auto map_one_slot = [&](size_t slot, std::string_view sv, ThreadOut& to, std::vector<OrientNode>& pbuf, AlignScratch& scratch) {
            if (sv.size() < static_cast<size_t>(GraphSeedIndex::SK)) return;
            uint32_t soff = 0, eoff = 0;
            int mm = 0;
            bool uniq = false;
            if (!align_read_with_scratch(g, idx, sv, scratch, pbuf, soff, eoff, mm, uniq)) return;
            record_aligned_rec(slot, to, pbuf, soff, eoff, mm, uniq);
        };

        auto sample_pair_ins = [&](const ThreadOut& to_ref, const ReadMapping& m1, const ReadMapping& m2, size_t l1, size_t l2, std::vector<int64_t>& out_ins) {
            if (out_ins.size() >= max_ins_per_t) return;
            if ((m1.flags & FLAG_UNIQUE) == 0u || (m2.flags & FLAG_UNIQUE) == 0u) return;
            if (m1.path_len != 1u || m2.path_len != 1u) return;
            OrientNode n1 = to_ref.paths[m1.path_off];
            OrientNode n2 = to_ref.paths[m2.path_off];
            if (n1.u != n2.u || n1.dir == n2.dir) return;
            size_t ulen = g.nodes[n1.u].seq.size();
            if (ulen < 1000u) return;
            if (ulen < 2000u && out_ins.size() >= 400u) return;
            // FR distance on n1 orientation: d1 = len - m1.start_off; d2 = len - m2.start_off; frag = d1 + d2 - ulen
            int64_t ins_v = static_cast<int64_t>(ulen) - static_cast<int64_t>(m1.start_off) - static_cast<int64_t>(m2.start_off);
            if (ins_v >= static_cast<int64_t>(std::max(l1, l2)) && ins_v <= InsertDist::MAX_SAMPLE_INSERT) {
                out_ins.push_back(ins_v);
            }
        };

        size_t total_slots = 0;
        if (use_pool) {
            n_pairs = pool->pair_count();
            total_slots = pool->slot_count();
            const bool use_merged = (
                has_r2 &&
                merged_pool != nullptr &&
                merged_pool->pair_to_merged.size() == n_pairs
            );
            mappings.assign(total_slots, ReadMapping{});
            if (use_merged) {
                merged_mappings.assign(n_pairs, ReadMapping{});
            }

            const size_t est_slots_per_t = std::min<size_t>(
                1000000u,
                (total_slots / static_cast<size_t>(n_threads)) + 64u
            );
            for (auto& to : touts) {
                to.paths.reserve(est_slots_per_t + est_slots_per_t / 4u);
                if (use_merged) {
                    to.merged_paths.reserve(est_slots_per_t / 2u + 32u);
                }
                to.ins_samples.reserve(std::min<size_t>(max_ins_per_t, 4096u));
            }

            // Disjoint contiguous pair intervals enable lock-free direct writes into preallocated mappings[slot]
            const size_t chunk = (n_pairs + static_cast<size_t>(n_threads) - 1u) / static_cast<size_t>(n_threads);
            #pragma omp parallel num_threads(n_threads)
            {
                const int tid = omp_get_thread_num();
                auto& to = touts[static_cast<size_t>(tid)];
                const size_t p_lo = std::min(n_pairs, static_cast<size_t>(tid) * chunk);
                const size_t p_hi = std::min(n_pairs, p_lo + chunk);
                to.pair_lo = p_lo;
                to.pair_hi = p_hi;
                to.slot_lo = has_r2 ? (p_lo << 1) : p_lo;
                to.slot_hi = has_r2 ? (p_hi << 1) : p_hi;

                std::string dec_buf;
                dec_buf.reserve(320);
                std::vector<OrientNode> pbuf;
                pbuf.reserve(28);
                AlignScratch scratch;

                auto map_direct_pool_slot = [&](size_t slot) -> bool {
                    uint32_t soff = 0, eoff = 0;
                    int mm = 0;
                    bool uniq = false;
                    if (!align_slot_with_scratch(*pool, slot, g, idx, scratch, dec_buf, pbuf, soff, eoff, mm, uniq)) {
                        return false;
                    }
                    if (pbuf.empty() || pbuf.size() > 65535u) return false;
                    ReadMapping rm = make_mapping(static_cast<uint32_t>(to.paths.size()), pbuf, soff, eoff, mm, uniq, 0u);
                    to.paths.insert(to.paths.end(), pbuf.begin(), pbuf.end());
                    mappings[slot] = rm;
                    return true;
                };

                for (size_t pi = p_lo; pi < p_hi; ++pi) {
                    if (has_r2) {
                        const size_t s1_idx = pi << 1;
                        const size_t s2_idx = s1_idx + 1u;
                        const bool got1 = map_direct_pool_slot(s1_idx);
                        const bool got2 = map_direct_pool_slot(s2_idx);
                        bool sampled_merged_ins = false;
                        if (use_merged) {
                            const uint32_t midx = merged_pool->pair_to_merged[pi];
                            if (midx != UINT32_MAX && static_cast<size_t>(midx) < merged_pool->size()) {
                                merged_pool->decode_into(midx, dec_buf);
                                uint32_t soff = 0, eoff = 0;
                                int mm = 0;
                                bool uniq = false;
                                if (dec_buf.size() >= static_cast<size_t>(GraphSeedIndex::SK) &&
                                    align_read_with_scratch(g, idx, dec_buf, scratch, pbuf, soff, eoff, mm, uniq) &&
                                    !pbuf.empty() && pbuf.size() <= 65535u) {
                                    uint8_t extra = FLAG_MERGED;
                                    if (merged_pool->is_periodic_or_indel(midx)) {
                                        extra |= FLAG_MERGED_PERIODIC;
                                    }
                                    ReadMapping rm = make_mapping(
                                        static_cast<uint32_t>(to.merged_paths.size()), pbuf, soff, eoff, mm, uniq, extra
                                    );
                                    to.merged_paths.insert(to.merged_paths.end(), pbuf.begin(), pbuf.end());
                                    merged_mappings[pi] = rm;
                                    if (uniq && rm.path_len == 1u && to.ins_samples.size() < max_ins_per_t) {
                                        const int64_t merged_len = static_cast<int64_t>(dec_buf.size());
                                        if (merged_len >= 1 && merged_len <= InsertDist::MAX_SAMPLE_INSERT) {
                                            to.ins_samples.push_back(merged_len);
                                            sampled_merged_ins = true;
                                        }
                                    }
                                }
                            }
                        }
                        if (!sampled_merged_ins && got1 && got2) {
                            sample_pair_ins(
                                to, mappings[s1_idx], mappings[s2_idx],
                                pool->seq_len(s1_idx), pool->seq_len(s2_idx), to.ins_samples
                            );
                        }
                    } else {
                        map_direct_pool_slot(pi);
                    }
                }
            }
            // Prefix sum + parallel memcpy of paths and slot path_off relocation
            std::vector<uint32_t> path_bases(static_cast<size_t>(n_threads), 0u);
            std::vector<uint32_t> m_path_bases(static_cast<size_t>(n_threads), 0u);
            size_t total_paths = 0u;
            size_t total_m_paths = 0u;
            std::vector<int64_t> all_ins;
            for (int tid = 0; tid < n_threads; ++tid) {
                auto& to = touts[static_cast<size_t>(tid)];
                path_bases[static_cast<size_t>(tid)] = static_cast<uint32_t>(total_paths);
                total_paths += to.paths.size();
                m_path_bases[static_cast<size_t>(tid)] = static_cast<uint32_t>(total_m_paths);
                total_m_paths += to.merged_paths.size();
                if (all_ins.size() < MAX_INS) {
                    size_t take = std::min(to.ins_samples.size(), MAX_INS - all_ins.size());
                    all_ins.insert(all_ins.end(), to.ins_samples.begin(), to.ins_samples.begin() + static_cast<ptrdiff_t>(take));
                }
                to.ins_samples.clear();
            }
            ins.build_from_samples(all_ins);
            ins_sample_count = all_ins.size();

            path_pool.resize(total_paths);
            if (use_merged) {
                merged_path_pool.resize(total_m_paths);
            }
            #pragma omp parallel for num_threads(n_threads) schedule(static, 1)
            for (int tid = 0; tid < n_threads; ++tid) {
                auto& to = touts[static_cast<size_t>(tid)];
                const uint32_t base_off = path_bases[static_cast<size_t>(tid)];
                if (!to.paths.empty()) {
                    std::memcpy(
                        path_pool.data() + base_off,
                        to.paths.data(),
                        to.paths.size() * sizeof(OrientNode)
                    );
                    to.paths.clear();
                    to.paths.shrink_to_fit();
                }
                if (base_off != 0u) {
                    for (size_t s = to.slot_lo; s < to.slot_hi; ++s) {
                        if ((mappings[s].flags & FLAG_MAPPED) != 0u) {
                            mappings[s].path_off += base_off;
                        }
                    }
                }
                if (use_merged) {
                    const uint32_t m_base = m_path_bases[static_cast<size_t>(tid)];
                    if (!to.merged_paths.empty()) {
                        std::memcpy(
                            merged_path_pool.data() + m_base,
                            to.merged_paths.data(),
                            to.merged_paths.size() * sizeof(OrientNode)
                        );
                        to.merged_paths.clear();
                        to.merged_paths.shrink_to_fit();
                    }
                    if (m_base != 0u) {
                        for (size_t p = to.pair_lo; p < to.pair_hi; ++p) {
                            if ((merged_mappings[p].flags & FLAG_MAPPED) != 0u) {
                                merged_mappings[p].path_off += m_base;
                            }
                        }
                    }
                }
            }
            idx.clear();
            if (use_merged && merged_pool != nullptr) {
                revert_suspicious_merged_slots(g, *merged_pool);
            }
            rebuild_node_to_slots(g, n_threads);
            return;
        }

        // Streaming FASTQ fallback
        {
            FastqFileReader r1(fq1);
            FastqFileReader r2(has_r2 ? fq2 : "");
            if (!r1.is_open()) return;
            constexpr size_t BS = 8192;
            std::vector<std::pair<std::string, std::string>> batch;
            batch.reserve(BS);
            std::string s1, s2;
            size_t base_pair = 0;
            auto flush_b = [&]() {
                int nb = static_cast<int>(batch.size());
                if (nb == 0) return;
                #pragma omp parallel num_threads(n_threads)
                {
                    int tid = omp_get_thread_num();
                    auto& to = touts[static_cast<size_t>(tid)];
                    std::vector<OrientNode> pbuf;
                    pbuf.reserve(28);
                    AlignScratch scratch;
                    #pragma omp for schedule(static, 256)
                    for (int i = 0; i < nb; ++i) {
                        size_t pi = base_pair + static_cast<size_t>(i);
                        const auto& pr = batch[static_cast<size_t>(i)];
                        if (has_r2) {
                            size_t s1_idx = pi << 1;
                            size_t prev_cnt = to.recs.size();
                            map_one_slot(s1_idx, pr.first, to, pbuf, scratch);
                            bool got1 = (to.recs.size() > prev_cnt);
                            size_t idx1 = to.recs.size() - 1u;
                            prev_cnt = to.recs.size();
                            map_one_slot(s1_idx + 1u, pr.second, to, pbuf, scratch);
                            bool got2 = (to.recs.size() > prev_cnt);
                            if (got1 && got2) {
                                sample_pair_ins(to, to.recs[idx1].second, to.recs.back().second, pr.first.size(), pr.second.size(), to.ins_samples);
                            }
                        } else {
                            map_one_slot(pi, pr.first, to, pbuf, scratch);
                        }
                    }
                }
                base_pair += static_cast<size_t>(nb);
            };
            while (true) {
                if (max_pairs > 0 && base_pair + batch.size() >= max_pairs) break;
                bool ok1 = r1.next_seq(s1);
                bool ok2 = has_r2 && r2.is_open() ? r2.next_seq(s2) : false;
                if (!ok1 && !ok2) break;
                batch.emplace_back(std::move(s1), std::move(s2));
                if (batch.size() >= BS) { flush_b(); batch.clear(); }
            }
            if (!batch.empty()) { flush_b(); batch.clear(); }
            n_pairs = base_pair;
            total_slots = has_r2 ? (n_pairs << 1) : n_pairs;
        }
        idx.clear(); // free seed index immediately!

        // Prefix sum + parallel memcpy merge of mappings, paths & insert samples
        std::vector<uint32_t> path_bases(static_cast<size_t>(n_threads), 0u);
        size_t total_paths = 0u;
        std::vector<int64_t> all_ins;
        for (int tid = 0; tid < n_threads; ++tid) {
            auto& to = touts[static_cast<size_t>(tid)];
            path_bases[static_cast<size_t>(tid)] = static_cast<uint32_t>(total_paths);
            total_paths += to.paths.size();
            if (all_ins.size() < MAX_INS) {
                size_t take = std::min(to.ins_samples.size(), MAX_INS - all_ins.size());
                all_ins.insert(all_ins.end(), to.ins_samples.begin(), to.ins_samples.begin() + static_cast<ptrdiff_t>(take));
            }
            to.ins_samples.clear();
        }
        ins.build_from_samples(all_ins);
        ins_sample_count = all_ins.size();

        mappings.assign(total_slots, ReadMapping{});
        path_pool.resize(total_paths);
        #pragma omp parallel for num_threads(n_threads) schedule(static, 1)
        for (int tid = 0; tid < n_threads; ++tid) {
            auto& to = touts[static_cast<size_t>(tid)];
            const uint32_t base_off = path_bases[static_cast<size_t>(tid)];
            if (!to.paths.empty()) {
                std::memcpy(
                    path_pool.data() + base_off,
                    to.paths.data(),
                    to.paths.size() * sizeof(OrientNode)
                );
            }
            for (const auto& rec : to.recs) {
                ReadMapping m = rec.second;
                m.path_off += base_off;
                mappings[rec.first] = m;
            }
            to.recs.clear();
            to.paths.clear();
        }

        rebuild_node_to_slots(g, n_threads);
    }

    // Exact incremental rebuild after local graph mutations (dead-end bridge, bubble phasing, superbubble pop).
    // Scans all mapping slots linearly (never sparse node_to_slots), remapping unmapped, non-unique,
    // dirty-path, and cross-seed-affected slots using the exact same alignment kernel as full build().
    void incremental_rebuild(
        const BidirectedUnitigGraph& g,
        const GraphSnapshot& before,
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        int threads,
        const ReadPairPool* pool = nullptr,
        const MergeReport* merged_pool = nullptr
    ) {
        const size_t old_n = before.sigs.size();
        const size_t new_n = g.nodes.size();
        if (mappings.empty() || new_n < old_n || pool == nullptr || !pool->loaded ||
            pool->slot_count() != mappings.size()) {
            build(g, fq1, fq2, max_pairs, threads, pool, merged_pool);
            return;
        }

        const int n_threads = std::max(1, threads);
        const bool use_merged = (
            pool->has_r2 &&
            merged_pool != nullptr &&
            merged_pool->pair_to_merged.size() == pool->pair_count()
        );
        GraphSnapshot after = GraphSnapshot::capture(g);
        std::vector<uint8_t> dirty_node(new_n, 0u);
        size_t dirty_cnt = 0u;
        for (size_t u = 0; u < old_n; ++u) {
            if (!(after.sigs[u] == before.sigs[u])) {
                dirty_node[u] = 1u;
                dirty_cnt++;
            }
        }
        for (size_t u = old_n; u < new_n; ++u) {
            dirty_node[u] = 1u;
            dirty_cnt++;
        }
        if (dirty_cnt == 0u) {
            return;
        }

        const size_t total_slots = mappings.size();
        std::vector<uint8_t> need_remap(total_slots, 0u);
        #pragma omp parallel for num_threads(n_threads) schedule(static, 4096)
        for (size_t s = 0; s < total_slots; ++s) {
            if (!is_mapped(s) || !is_unique(s)) {
                need_remap[s] = 1u;
                continue;
            }
            const auto& m = mappings[s];
            const OrientNode* p = path_pool.data() + m.path_off;
            for (uint16_t j = 0; j < m.path_len; ++j) {
                const uint32_t u = p[j].u;
                if (u >= old_n || dirty_node[u] != 0u) {
                    need_remap[s] = 1u;
                    break;
                }
            }
        }

        std::vector<uint32_t> remap_slots;
        remap_slots.reserve(total_slots / 4u + 64u);
        for (size_t s = 0; s < total_slots; ++s) {
            if (need_remap[s] != 0u) {
                remap_slots.push_back(static_cast<uint32_t>(s));
            }
        }
        if (remap_slots.size() * 100u > total_slots * 65u) {
            build(g, fq1, fq2, max_pairs, threads, pool, merged_pool);
            return;
        }

        GraphSeedIndex idx;
        idx.build(g, n_threads);

        // Propagate dirtiness to unchanged nodes sharing non-overflow 25-mers with added/modified sequences
        // so 1->2 copy inflation or mm=1 -> mm=0 relocation never causes drift vs full build().
        bool any_seq_added_or_changed = false;
        for (size_t u = 0; u < new_n; ++u) {
            if (!g.nodes[u].active) continue;
            if (u >= old_n || after.sigs[u].seq_hash != before.sigs[u].seq_hash) {
                any_seq_added_or_changed = true;
                break;
            }
        }
        if (any_seq_added_or_changed) {
            size_t extra_dirty = 0u;
            for (size_t u = 0; u < new_n; ++u) {
                if (!g.nodes[u].active) continue;
                if (u < old_n && after.sigs[u].seq_hash == before.sigs[u].seq_hash) continue;
                const std::string& s = g.nodes[u].seq;
                const size_t L = s.size();
                if (L < static_cast<size_t>(GraphSeedIndex::SK)) continue;
                uint64_t fwd = 0ULL;
                uint64_t rc = 0ULL;
                int valid = 0;
                for (size_t i = 0; i < L; ++i) {
                    const uint8_t b = char_to_2bit(s[i]);
                    if (b == 0xFFu) {
                        fwd = 0ULL;
                        rc = 0ULL;
                        valid = 0;
                        continue;
                    }
                    if (valid < GraphSeedIndex::SK) {
                        fwd = idx.codec.shift_left(fwd, b);
                        valid++;
                        if (valid < GraphSeedIndex::SK) continue;
                        rc = idx.codec.rev_comp(fwd);
                    } else {
                        idx.codec.shift_left_pair(fwd, rc, b);
                    }
                    const uint64_t ck = (fwd < rc) ? fwd : rc;
                    const GraphSeedIndex::SeedPosting* ptr = nullptr;
                    const size_t cnt = idx.lookup_with_overflow(ck, ptr);
                    if (cnt >= 2u && cnt != SIZE_MAX) {
                        for (size_t j = 0; j < cnt; ++j) {
                            const uint32_t v = ptr[j].u;
                            if (v < new_n && dirty_node[v] == 0u) {
                                dirty_node[v] = 1u;
                                extra_dirty++;
                            }
                        }
                    }
                }
            }
            if (extra_dirty > 0u) {
                #pragma omp parallel for num_threads(n_threads) schedule(static, 4096)
                for (size_t s = 0; s < total_slots; ++s) {
                    if (need_remap[s] != 0u) continue;
                    const auto& m = mappings[s];
                    const OrientNode* p = path_pool.data() + m.path_off;
                    for (uint16_t j = 0; j < m.path_len; ++j) {
                        const uint32_t u = p[j].u;
                        if (u >= old_n || dirty_node[u] != 0u) {
                            need_remap[s] = 1u;
                            break;
                        }
                    }
                }
                remap_slots.clear();
                for (size_t s = 0; s < total_slots; ++s) {
                    if (need_remap[s] != 0u) {
                        remap_slots.push_back(static_cast<uint32_t>(s));
                    }
                }
            }
        }

        struct RemapOut {
            std::vector<std::pair<uint32_t, ReadMapping>> recs;
            std::vector<OrientNode> paths;
        };
        std::vector<RemapOut> touts(static_cast<size_t>(n_threads));
        const size_t n_remap = remap_slots.size();
        const size_t est_per_t = std::min<size_t>(1000000u, (n_remap / static_cast<size_t>(n_threads)) + 64u);
        for (auto& to : touts) {
            to.recs.reserve(est_per_t);
            to.paths.reserve(est_per_t + est_per_t / 4u);
        }

        #pragma omp parallel num_threads(n_threads)
        {
            const int tid = omp_get_thread_num();
            auto& to = touts[static_cast<size_t>(tid)];
            std::string dec_buf;
            dec_buf.reserve(320);
            std::vector<OrientNode> pbuf;
            pbuf.reserve(28);
            AlignScratch scratch;
            #pragma omp for schedule(static, 512)
            for (size_t ri = 0; ri < n_remap; ++ri) {
                const size_t s = static_cast<size_t>(remap_slots[ri]);
                uint32_t soff = 0, eoff = 0;
                int mm = 0;
                bool uniq = false;
                const bool ok = align_slot_with_scratch(*pool, s, g, idx, scratch, dec_buf, pbuf, soff, eoff, mm, uniq);
                if (!ok || pbuf.empty() || pbuf.size() > 65535u) continue;
                ReadMapping rm;
                rm.path_off = static_cast<uint32_t>(to.paths.size());
                rm.start_off = soff;
                rm.end_off = eoff;
                rm.path_len = static_cast<uint16_t>(pbuf.size());
                rm.flags = static_cast<uint8_t>(
                    FLAG_MAPPED |
                    (uniq ? FLAG_UNIQUE : 0u) |
                    (pbuf.size() >= 2u ? FLAG_MULTI : 0u)
                );
                rm.mm = static_cast<uint8_t>(std::min(255, mm));
                to.paths.insert(to.paths.end(), pbuf.begin(), pbuf.end());
                to.recs.emplace_back(static_cast<uint32_t>(s), rm);
            }
        }

        // Parallel prefix-sum compact rebuild of path_pool: keep untouched mapped slots + append remapped slots
        const size_t slot_chunk = (total_slots + static_cast<size_t>(n_threads) - 1u) / static_cast<size_t>(n_threads);
        std::vector<size_t> keep_lens(static_cast<size_t>(n_threads), 0u);
        #pragma omp parallel for num_threads(n_threads) schedule(static, 1)
        for (int tid = 0; tid < n_threads; ++tid) {
            const size_t s_lo = std::min(total_slots, static_cast<size_t>(tid) * slot_chunk);
            const size_t s_hi = std::min(total_slots, s_lo + slot_chunk);
            size_t local_len = 0u;
            for (size_t s = s_lo; s < s_hi; ++s) {
                if (need_remap[s] != 0u) {
                    mappings[s] = ReadMapping{};
                } else if (is_mapped(s)) {
                    local_len += static_cast<size_t>(mappings[s].path_len);
                }
            }
            keep_lens[static_cast<size_t>(tid)] = local_len;
        }

        std::vector<uint32_t> keep_bases(static_cast<size_t>(n_threads), 0u);
        std::vector<uint32_t> remap_bases(static_cast<size_t>(n_threads), 0u);
        size_t new_total_paths = 0u;
        for (int tid = 0; tid < n_threads; ++tid) {
            keep_bases[static_cast<size_t>(tid)] = static_cast<uint32_t>(new_total_paths);
            new_total_paths += keep_lens[static_cast<size_t>(tid)];
        }
        for (int tid = 0; tid < n_threads; ++tid) {
            remap_bases[static_cast<size_t>(tid)] = static_cast<uint32_t>(new_total_paths);
            new_total_paths += touts[static_cast<size_t>(tid)].paths.size();
        }

        std::vector<OrientNode> new_path_pool(new_total_paths);
        #pragma omp parallel for num_threads(n_threads) schedule(static, 1)
        for (int tid = 0; tid < n_threads; ++tid) {
            const size_t s_lo = std::min(total_slots, static_cast<size_t>(tid) * slot_chunk);
            const size_t s_hi = std::min(total_slots, s_lo + slot_chunk);
            uint32_t dst_off = keep_bases[static_cast<size_t>(tid)];
            for (size_t s = s_lo; s < s_hi; ++s) {
                if (need_remap[s] == 0u && is_mapped(s)) {
                    auto& m = mappings[s];
                    const OrientNode* old_p = path_pool.data() + m.path_off;
                    std::memcpy(
                        new_path_pool.data() + dst_off,
                        old_p,
                        static_cast<size_t>(m.path_len) * sizeof(OrientNode)
                    );
                    m.path_off = dst_off;
                    dst_off += static_cast<uint32_t>(m.path_len);
                }
            }
        }
        #pragma omp parallel for num_threads(n_threads) schedule(static, 1)
        for (int tid = 0; tid < n_threads; ++tid) {
            auto& to = touts[static_cast<size_t>(tid)];
            const uint32_t base_off = remap_bases[static_cast<size_t>(tid)];
            if (!to.paths.empty()) {
                std::memcpy(
                    new_path_pool.data() + base_off,
                    to.paths.data(),
                    to.paths.size() * sizeof(OrientNode)
                );
            }
            for (const auto& rec : to.recs) {
                ReadMapping m = rec.second;
                m.path_off += base_off;
                mappings[rec.first] = m;
            }
            to.recs.clear();
            to.paths.clear();
        }
        path_pool.swap(new_path_pool);

        has_r2 = pool->has_r2;
        n_pairs = pool->pair_count();

        // Incrementally refresh auxiliary merged_mappings view when present
        if (use_merged && merged_pool != nullptr) {
            if (merged_mappings.size() != n_pairs) {
                merged_mappings.assign(n_pairs, ReadMapping{});
                merged_path_pool.clear();
            }
            std::vector<uint32_t> remap_m;
            std::vector<uint8_t> need_m(n_pairs, 0u);
            for (size_t pi = 0; pi < n_pairs; ++pi) {
                const uint32_t midx = merged_pool->pair_to_merged[pi];
                if (midx == UINT32_MAX || static_cast<size_t>(midx) >= merged_pool->size()) {
                    merged_mappings[pi] = ReadMapping{};
                    continue;
                }
                const auto& mm_rec = merged_mappings[pi];
                const bool m_mapped = (mm_rec.flags & FLAG_MAPPED) != 0u;
                const bool m_uniq = (mm_rec.flags & FLAG_UNIQUE) != 0u;
                if (!m_mapped || !m_uniq) {
                    need_m[pi] = 1u;
                    remap_m.push_back(static_cast<uint32_t>(pi));
                    continue;
                }
                const OrientNode* mp = merged_path_pool.data() + mm_rec.path_off;
                for (uint16_t j = 0; j < mm_rec.path_len; ++j) {
                    if (mp[j].u >= old_n || dirty_node[mp[j].u] != 0u) {
                        need_m[pi] = 1u;
                        remap_m.push_back(static_cast<uint32_t>(pi));
                        break;
                    }
                }
            }
            if (!remap_m.empty()) {
                std::vector<RemapOut> mouts(static_cast<size_t>(n_threads));
                #pragma omp parallel num_threads(n_threads)
                {
                    const int tid = omp_get_thread_num();
                    auto& mo = mouts[static_cast<size_t>(tid)];
                    std::string dec_buf;
                    dec_buf.reserve(320);
                    std::vector<OrientNode> pbuf;
                    pbuf.reserve(28);
                    AlignScratch scratch;
                    #pragma omp for schedule(static, 256)
                    for (size_t ri = 0; ri < remap_m.size(); ++ri) {
                        const size_t pi = static_cast<size_t>(remap_m[ri]);
                        const uint32_t midx = merged_pool->pair_to_merged[pi];
                        if (midx == UINT32_MAX || static_cast<size_t>(midx) >= merged_pool->size()) continue;
                        merged_pool->decode_into(midx, dec_buf);
                        if (dec_buf.size() < static_cast<size_t>(GraphSeedIndex::SK)) continue;
                        uint32_t soff = 0, eoff = 0;
                        int mm = 0;
                        bool uniq = false;
                        if (!align_read_with_scratch(g, idx, dec_buf, scratch, pbuf, soff, eoff, mm, uniq)) continue;
                        if (pbuf.empty() || pbuf.size() > 65535u) continue;
                        uint8_t extra = FLAG_MERGED;
                        if (merged_pool->is_periodic_or_indel(midx)) extra |= FLAG_MERGED_PERIODIC;
                        ReadMapping rm;
                        rm.path_off = static_cast<uint32_t>(mo.paths.size());
                        rm.start_off = soff;
                        rm.end_off = eoff;
                        rm.path_len = static_cast<uint16_t>(pbuf.size());
                        rm.flags = static_cast<uint8_t>(
                            FLAG_MAPPED | (uniq ? FLAG_UNIQUE : 0u) | (pbuf.size() >= 2u ? FLAG_MULTI : 0u) | extra
                        );
                        rm.mm = static_cast<uint8_t>(std::min(255, mm));
                        mo.paths.insert(mo.paths.end(), pbuf.begin(), pbuf.end());
                        mo.recs.emplace_back(static_cast<uint32_t>(pi), rm);
                    }
                }
                std::vector<OrientNode> next_mpool;
                for (size_t pi = 0; pi < n_pairs; ++pi) {
                    if (need_m[pi] != 0u) {
                        merged_mappings[pi] = ReadMapping{};
                    } else if ((merged_mappings[pi].flags & FLAG_MAPPED) != 0u) {
                        auto& m = merged_mappings[pi];
                        const uint32_t new_off = static_cast<uint32_t>(next_mpool.size());
                        next_mpool.insert(
                            next_mpool.end(),
                            merged_path_pool.begin() + static_cast<ptrdiff_t>(m.path_off),
                            merged_path_pool.begin() + static_cast<ptrdiff_t>(m.path_off + m.path_len)
                        );
                        m.path_off = new_off;
                    }
                }
                for (int tid = 0; tid < n_threads; ++tid) {
                    auto& mo = mouts[static_cast<size_t>(tid)];
                    const uint32_t base_off = static_cast<uint32_t>(next_mpool.size());
                    next_mpool.insert(next_mpool.end(), mo.paths.begin(), mo.paths.end());
                    for (const auto& rec : mo.recs) {
                        ReadMapping m = rec.second;
                        m.path_off += base_off;
                        merged_mappings[rec.first] = m;
                    }
                }
                merged_path_pool.swap(next_mpool);
            }
        } else {
            merged_mappings.clear();
            merged_path_pool.clear();
        }

        // Reuse InsertDist when already solidly estimated (>= 2000 samples); otherwise resample from memory mappings
        if (!(ins.estimated && ins_sample_count >= 2000u)) {
            constexpr size_t MAX_INS = 50000u;
            std::vector<int64_t> all_ins;
            if (has_r2) {
                all_ins.reserve(std::min<size_t>(MAX_INS, n_pairs));
                for (size_t pi = 0; pi < n_pairs && all_ins.size() < MAX_INS; ++pi) {
                    const size_t s1 = pi << 1;
                    const size_t s2 = s1 + 1u;
                    if (use_merged && merged_pool != nullptr) {
                        const uint32_t midx = merged_pool->pair_to_merged[pi];
                        if (midx != UINT32_MAX && static_cast<size_t>(midx) < merged_pool->size() &&
                            has_merged_pair(pi) && (merged_mappings[pi].flags & FLAG_UNIQUE) != 0u &&
                            merged_mappings[pi].path_len == 1u) {
                            const int64_t merged_len = static_cast<int64_t>(merged_pool->seq_len(midx));
                            if (merged_len >= 1 && merged_len <= InsertDist::MAX_SAMPLE_INSERT) {
                                all_ins.push_back(merged_len);
                                continue;
                            }
                        }
                    }
                    if (!is_unique(s1) || !is_unique(s2)) continue;
                    const auto& m1 = mappings[s1];
                    const auto& m2 = mappings[s2];
                    if (m1.path_len != 1u || m2.path_len != 1u) continue;
                    const OrientNode n1 = path_pool[m1.path_off];
                    const OrientNode n2 = path_pool[m2.path_off];
                    if (n1.u != n2.u || n1.dir == n2.dir) continue;
                    const size_t ulen = g.nodes[n1.u].seq.size();
                    if (ulen < 1000u) continue;
                    if (ulen < 2000u && all_ins.size() >= 400u) continue;
                    const int64_t ins_v =
                        static_cast<int64_t>(ulen) -
                        static_cast<int64_t>(m1.start_off) -
                        static_cast<int64_t>(m2.start_off);
                    const size_t min_len = std::max(pool->seq_len(s1), pool->seq_len(s2));
                    if (ins_v >= static_cast<int64_t>(min_len) && ins_v <= InsertDist::MAX_SAMPLE_INSERT) {
                        all_ins.push_back(ins_v);
                    }
                }
            }
            ins.build_from_samples(all_ins);
            ins_sample_count = all_ins.size();
        }

        idx.clear();
        if (use_merged && merged_pool != nullptr) {
            revert_suspicious_merged_slots(g, *merged_pool);
        }
        rebuild_node_to_slots(g, n_threads);
    }
};

} // namespace ngcs_v2

#endif // NGCS_READ_PATH_INDEX_HPP
