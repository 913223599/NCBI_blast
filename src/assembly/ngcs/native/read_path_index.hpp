// -*- coding: utf-8 -*-
// NGCS v3 Graph Seed Index, Empirical Insert Distribution & Full Read-to-Graph Path Store
// Pure standard C++20, single-responsibility module depending only on compact_dbg_v2.hpp.
#ifndef NGCS_READ_PATH_INDEX_HPP
#define NGCS_READ_PATH_INDEX_HPP

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include "compact_dbg_v2.hpp"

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

    InsertDist() noexcept {
        prob.fill(0.0f);
    }

    inline double max_span() const noexcept {
        return static_cast<double>(NUM_BINS * bin_w);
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

// Temporary compact CSR multi-value 25-mer seed index over all active graph nodes.
// Pass 1 counts true graph-wide frequency at step 1 across all active nodes so
// short-node k-mers that also occur inside long nodes at p % 3 != 0 are never
// misclassified as unique (cnt == 1). Only interior single-copy k-mers on long
// nodes (> 500 bp, outside 250 bp flanks and p % 3 != 0) are omitted from postings.
class GraphSeedIndex {
public:
    static constexpr int SK = 25;
    static constexpr uint32_t MAX_POSTINGS = 16u;
    static constexpr uint64_t COUNT_MASK = 0x1FULL;
    static constexpr uint64_t KEEP_FLAG = 0x20ULL;
    static constexpr uint64_t SKIP_SINGLE = 30ULL;
    static constexpr uint64_t OVERFLOW_CNT = 31ULL;

    struct SeedPosting {
        uint32_t u = 0;
        uint32_t pos = 0;
        uint8_t is_rc = 0;
    };

    KmerCodec<uint64_t> codec{SK};
    FlatRobinHoodMap<uint64_t, uint64_t> meta{16384, 0.72f};
    std::vector<SeedPosting> postings;

    void build(const BidirectedUnitigGraph& g) {
        meta.clear();
        postings.clear();
        // Pass 1: count true graph-wide frequencies at step=1 while flagging whether any sampled position exists.
        // To avoid inflating 25-mer table overhead on multi-Mb genomes, reserve moderately based on total node bases.
        size_t est_all_seeds = 0u;
        for (const auto& nd : g.nodes) {
            if (!nd.active || nd.seq.size() < static_cast<size_t>(SK)) continue;
            est_all_seeds += nd.seq.size() - static_cast<size_t>(SK) + 1u;
        }
        meta.reserve(std::max<size_t>(4096u, est_all_seeds + 64u));

        auto visit_node_all = [&](uint32_t u, const std::string& s, auto&& fn) {
            const size_t L = s.size();
            if (L < static_cast<size_t>(SK)) return;
            const size_t max_p = L - static_cast<size_t>(SK);
            const bool is_short = (L <= 500u);
            uint64_t curr = 0;
            int valid = 0;
            for (size_t i = 0; i < L; ++i) {
                uint8_t b = char_to_2bit(s[i]);
                if (b == 0xFF) { curr = 0; valid = 0; continue; }
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid >= SK) {
                    size_t p = i + 1 - static_cast<size_t>(SK);
                    bool keep = is_short || p < 250u || p + 250u > max_p || ((p % 3u) == 0u);
                    uint64_t rc = codec.rev_comp(curr);
                    uint64_t ck = (curr < rc) ? curr : rc;
                    uint8_t is_rc = (curr < rc) ? 0u : 1u;
                    fn(ck, u, static_cast<uint32_t>(p), is_rc, keep);
                }
            }
        };

        // Pass 1: count true step-1 occurrences per canonical 25-mer (cap at MAX_POSTINGS)
        // and track whether at least one occurrence satisfies the sampling rule.
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active) continue;
            visit_node_all(u, g.nodes[u].seq, [&](uint64_t ck, uint32_t, uint32_t, uint8_t, bool keep) {
                uint64_t* ptr = meta.find(ck);
                if (!ptr) {
                    meta.set(ck, 1ULL | (keep ? KEEP_FLAG : 0ULL));
                    return;
                }
                uint64_t c = *ptr & COUNT_MASK;
                if (c == OVERFLOW_CNT) return;
                if (c >= MAX_POSTINGS) {
                    *ptr = OVERFLOW_CNT;
                } else {
                    *ptr = (c + 1ULL) | (*ptr & KEEP_FLAG) | (keep ? KEEP_FLAG : 0ULL);
                }
            });
        }

        // Compute CSR prefix sums:
        // - OVERFLOW_CNT (> MAX_POSTINGS): keep sentinel
        // - true single-copy only appearing at unsampled interior positions: mark SKIP_SINGLE
        // - all retained single-copy and ALL 2..MAX_POSTINGS multi-copy k-mers: store every coordinate
        //   so lookup() always returns the exact graph-wide frequency (zero false cnt == 1 seeds).
        size_t total_postings = 0;
        meta.for_each_mut([&](uint64_t, uint64_t& val) {
            uint64_t c = val & COUNT_MASK;
            if (c == OVERFLOW_CNT) {
                val = OVERFLOW_CNT;
                return;
            }
            if (c == 1ULL && (val & KEEP_FLAG) == 0ULL) {
                val = SKIP_SINGLE;
                return;
            }
            uint64_t off = static_cast<uint64_t>(total_postings);
            total_postings += static_cast<size_t>(c);
            val = (off << 5); // low 5 bits = write cursor
        });
        postings.resize(total_postings);

        // Pass 2: fill CSR postings at step 1 for every non-overflow, non-skipped canonical 25-mer
        for (uint32_t u = 0; u < static_cast<uint32_t>(g.nodes.size()); ++u) {
            if (!g.nodes[u].active) continue;
            visit_node_all(u, g.nodes[u].seq, [&](uint64_t ck, uint32_t nu, uint32_t pos, uint8_t is_rc, bool) {
                uint64_t* ptr = meta.find(ck);
                if (!ptr) return;
                uint64_t cur = *ptr & COUNT_MASK;
                if (cur == OVERFLOW_CNT || cur == SKIP_SINGLE) return;
                uint64_t off = *ptr >> 5;
                if (cur < MAX_POSTINGS) {
                    postings[static_cast<size_t>(off + cur)] = SeedPosting{nu, pos, is_rc};
                    *ptr = (off << 5) | (cur + 1ULL);
                }
            });
        }
    }

    inline bool is_overflow(uint64_t ck) const noexcept {
        const uint64_t* ptr = meta.find(ck);
        return ptr != nullptr && *ptr == OVERFLOW_CNT;
    }

    inline size_t lookup(uint64_t ck, const SeedPosting*& out_ptr) const noexcept {
        const uint64_t* ptr = meta.find(ck);
        if (!ptr) {
            out_ptr = nullptr;
            return 0u;
        }
        uint64_t cnt = *ptr & COUNT_MASK;
        if (cnt == 0ULL || cnt == SKIP_SINGLE || cnt == OVERFLOW_CNT) {
            out_ptr = nullptr;
            return 0u;
        }
        uint64_t off = *ptr >> 5;
        out_ptr = postings.data() + off;
        return static_cast<size_t>(cnt);
    }

    void clear() {
        meta.clear();
        postings.clear();
        postings.shrink_to_fit();
    }
};

// Compact flat read-to-graph path store (zero FASTQ re-scanning across dead-end / phasing / exSPAnder stages)
class ReadPathStore {
public:
    static constexpr uint8_t FLAG_MAPPED = 1u;
    static constexpr uint8_t FLAG_UNIQUE = 2u;
    static constexpr uint8_t FLAG_MULTI  = 4u;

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
    std::vector<std::vector<uint32_t>> node_to_slots; // sparse inverted index for branching / bubble / end reads
    InsertDist ins;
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

    static inline char orient_base_at(const BidirectedUnitigGraph& g, OrientNode n, size_t pos) noexcept {
        const std::string& s = g.nodes[n.u].seq;
        if (n.dir == 0) return s[pos];
        char c = s[s.size() - 1u - pos];
        switch (c) {
            case 'A': case 'a': return 'T';
            case 'C': case 'c': return 'G';
            case 'G': case 'g': return 'C';
            case 'T': case 't': return 'A';
            default: return 'N';
        }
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
        int& best_mm
    ) {
        const size_t L = rseq.size();
        const int64_t La = static_cast<int64_t>(g.nodes[anchor.u].seq.size());
        const size_t ol = static_cast<size_t>(g.overlap);

        // Fast path: read completely contained inside a single unitig
        if (r_start_on_anchor >= 0 && r_start_on_anchor + static_cast<int64_t>(L) <= La) {
            int mm = 0;
            size_t base_p = static_cast<size_t>(r_start_on_anchor);
            for (size_t i = 0; i < L; ++i) {
                if (std::toupper(static_cast<unsigned char>(rseq[i])) !=
                    std::toupper(static_cast<unsigned char>(orient_base_at(g, anchor, base_p + i)))) {
                    if (++mm > max_mm) return 0;
                }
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
        for (int64_t ri = seg_r_lo; ri < seg_r_hi; ++ri) {
            size_t np = static_cast<size_t>(r_start_on_anchor + ri);
            if (std::toupper(static_cast<unsigned char>(rseq[static_cast<size_t>(ri)])) !=
                std::toupper(static_cast<unsigned char>(orient_base_at(g, anchor, np)))) {
                if (++anchor_mm > max_mm) return 0;
            }
        }

        struct ExtState {
            std::array<OrientNode, 12> nodes{};
            uint8_t n_nodes = 0;
            uint32_t end_off = 0;
            int mm = 0;
        };

        auto copy_ext = [](const std::array<OrientNode, 12>& src, uint8_t n, uint32_t eoff, int mm) noexcept -> ExtState {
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
            std::array<OrientNode, 12>& cur_path,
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
            if (++visits > 64 || cur_len >= 12u) return;
            for (const auto& nxt : g.outs(cur)) {
                if (!g.nodes[nxt.u].active) continue;
                const size_t Ln = g.nodes[nxt.u].seq.size();
                if (Ln <= ol) continue;
                size_t avail = Ln - ol;
                size_t take = std::min(avail, L - r_pos);
                int add_mm = 0;
                for (size_t i = 0; i < take; ++i) {
                    if (std::toupper(static_cast<unsigned char>(rseq[r_pos + i])) !=
                        std::toupper(static_cast<unsigned char>(orient_base_at(g, nxt, ol + i)))) {
                        if (cur_mm + (++add_mm) > best_found_mm) break;
                    }
                }
                int tot_mm = cur_mm + add_mm;
                if (tot_mm > best_found_mm) continue;
                cur_path[cur_len] = nxt;
                uint8_t next_len = static_cast<uint8_t>(cur_len + 1u);
                if (r_pos + take >= L) {
                    uint32_t eoff = static_cast<uint32_t>(Ln - (ol + take));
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
            std::array<OrientNode, 12>& rev_path,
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
            if (++visits > 64 || rev_len >= 12u) return;
            for (const auto& prv : g.ins(cur)) {
                if (!g.nodes[prv.u].active) continue;
                const size_t Lp = g.nodes[prv.u].seq.size();
                if (Lp <= ol) continue;
                size_t avail = Lp - ol;
                size_t take = std::min(avail, static_cast<size_t>(r_pos_end));
                size_t r_start = static_cast<size_t>(r_pos_end) - take;
                size_t p_start = avail - take;
                int add_mm = 0;
                for (size_t i = 0; i < take; ++i) {
                    if (std::toupper(static_cast<unsigned char>(rseq[r_start + i])) !=
                        std::toupper(static_cast<unsigned char>(orient_base_at(g, prv, p_start + i)))) {
                        if (cur_mm + (++add_mm) > best_found_mm) break;
                    }
                }
                int tot_mm = cur_mm + add_mm;
                if (tot_mm > best_found_mm) continue;
                rev_path[rev_len] = prv;
                uint8_t next_len = static_cast<uint8_t>(rev_len + 1u);
                if (r_start == 0) {
                    uint32_t soff = static_cast<uint32_t>(p_start);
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
            std::array<OrientNode, 12> rpath{};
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
            std::array<OrientNode, 12> lpath{};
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
        AlignScratch() {
            cands.reserve(32);
            cur_path.reserve(12);
        }
    };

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

        auto& cands = scratch.cands;
        cands.clear();
        bool cands_overflow = false;
        bool multi_copy_probe = false;
        size_t overflow_probes = 0u;
        size_t hit_probes = 0u;
        constexpr size_t MAX_CANDS = 64u;

        const size_t max_pos = L - static_cast<size_t>(GraphSeedIndex::SK);
        constexpr size_t N_PROBES = 10u;
        size_t step = (max_pos > 0) ? std::max<size_t>(1u, max_pos / (N_PROBES - 1u)) : 1u;

        auto probe = [&](size_t pos) {
            uint64_t km = 0;
            if (!idx.codec.encode(rseq, pos, km)) return;
            uint64_t rc = idx.codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_is_rc = (km < rc) ? 0u : 1u;
            if (idx.is_overflow(ck)) {
                multi_copy_probe = true;
                overflow_probes++;
                hit_probes++;
                return;
            }
            const GraphSeedIndex::SeedPosting* ptr = nullptr;
            size_t cnt = idx.lookup(ck, ptr);
            if (cnt == 0) return;
            hit_probes++;
            const bool is_unique_seed = (cnt == 1u);
            if (cnt >= 2u) multi_copy_probe = true;
            for (size_t j = 0; j < cnt; ++j) {
                const auto& sp = ptr[j];
                bool fwd = (r_is_rc == sp.is_rc);
                uint8_t dir = fwd ? 0u : 1u;
                int64_t Lu = static_cast<int64_t>(g.nodes[sp.u].seq.size());
                int64_t r_start = fwd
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
                        cands_overflow = true;
                    } else {
                        cands_overflow = true;
                    }
                }
            }
        };

        for (size_t p = 0; p <= max_pos; p += step) probe(p);
        if (max_pos > 0 && (max_pos % step) != 0) probe(max_pos);
        if (cands.empty()) return false;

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

        for (size_t i = 0; i < try_n; ++i) {
            const auto& c = cands[i];
            int n_sol = extend_from_anchor(
                g, rseq, OrientNode{c.u, c.dir}, c.r_start, max_mm,
                cur_path, cur_soff, cur_eoff, cur_mm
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
        // GraphSeedIndex now counts true step-1 frequencies across all active nodes, so this guard
        // protects against rare near-repeat probes while preserving FLAG_UNIQUE on well-anchored reads.
        const bool single_copy_exact_lock = (
            have_best && best_mm == 0 && best_has_unique_seed && best_unique_votes >= 2 &&
            best_votes >= 2 && all_priority_checked && overflow_probes == 0u
        );
        if (!single_copy_exact_lock) {
            // 重复区多映射截断防御：候选溢出或未全部验证且存在多拷贝探针命中时，显式清零 FLAG_UNIQUE
            if ((cands_overflow || try_n < cands.size()) && multi_copy_probe) {
                unique_best = false;
            }
            // 高拷贝探针溢出且缺乏足够单拷贝锚点投票时，同样清零 FLAG_UNIQUE
            if (overflow_probes > 0u && (best_votes <= 2 || overflow_probes * 2u >= hit_probes)) {
                unique_best = false;
            }
            // mm==1 映射若伴随多拷贝探针且最佳锚点仅获单种子支持，降级为非唯一以保障 mm<=1 准确度
            if (have_best && out_mm >= 1 && multi_copy_probe && best_votes < 2) {
                unique_best = false;
            }
        }
        out_unique = unique_best;
        return have_best;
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

    void build(
        const BidirectedUnitigGraph& g,
        const std::string& fq1,
        const std::string& fq2,
        size_t max_pairs,
        int threads,
        const ReadPairPool* pool = nullptr
    ) {
        mappings.clear();
        path_pool.clear();
        node_to_slots.clear();
        ins = InsertDist{};

        const int n_threads = std::max(1, threads);
        const bool use_pool = (pool != nullptr && pool->loaded && pool->pair_count() > 0);
        has_r2 = use_pool ? pool->has_r2 : (!fq2.empty() && fq2 != "-");

        GraphSeedIndex idx;
        idx.build(g);

        struct ThreadOut {
            std::vector<std::pair<uint32_t, ReadMapping>> recs;
            std::vector<OrientNode> paths;
            std::vector<int64_t> ins_samples;
        };
        std::vector<ThreadOut> touts(static_cast<size_t>(n_threads));
        constexpr size_t MAX_INS = 50000u;
        const size_t max_ins_per_t = std::max<size_t>(1000u, (MAX_INS + static_cast<size_t>(n_threads) - 1u) / static_cast<size_t>(n_threads));

        auto map_one_slot = [&](size_t slot, std::string_view sv, ThreadOut& to, std::vector<OrientNode>& pbuf, AlignScratch& scratch) {
            if (sv.size() < static_cast<size_t>(GraphSeedIndex::SK)) return;
            uint32_t soff = 0, eoff = 0;
            int mm = 0;
            bool uniq = false;
            if (!align_read_with_scratch(g, idx, sv, scratch, pbuf, soff, eoff, mm, uniq)) return;
            if (pbuf.empty() || pbuf.size() > 65535u) return;

            ReadMapping rm;
            rm.path_off = static_cast<uint32_t>(to.paths.size());
            rm.start_off = soff;
            rm.end_off = eoff;
            rm.path_len = static_cast<uint16_t>(pbuf.size());
            rm.flags = FLAG_MAPPED | (uniq ? FLAG_UNIQUE : 0u) | (pbuf.size() >= 2u ? FLAG_MULTI : 0u);
            rm.mm = static_cast<uint8_t>(std::min(255, mm));
            to.paths.insert(to.paths.end(), pbuf.begin(), pbuf.end());
            to.recs.emplace_back(static_cast<uint32_t>(slot), rm);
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
            const size_t est_slots_per_t = std::min<size_t>(
                1000000u,
                (total_slots / static_cast<size_t>(n_threads)) + 64u
            );
            for (auto& to : touts) {
                to.recs.reserve(est_slots_per_t);
                to.paths.reserve(est_slots_per_t + est_slots_per_t / 4u);
                to.ins_samples.reserve(std::min<size_t>(max_ins_per_t, 4096u));
            }
            #pragma omp parallel num_threads(n_threads)
            {
                int tid = omp_get_thread_num();
                auto& to = touts[static_cast<size_t>(tid)];
                std::string b1, b2;
                b1.reserve(256);
                b2.reserve(256);
                std::vector<OrientNode> pbuf;
                pbuf.reserve(12);
                AlignScratch scratch;
                #pragma omp for schedule(static, 512)
                for (size_t pi = 0; pi < n_pairs; ++pi) {
                    if (has_r2) {
                        size_t s1_idx = pi << 1;
                        size_t s2_idx = s1_idx + 1u;
                        pool->decode_slot_into(s1_idx, b1);
                        pool->decode_slot_into(s2_idx, b2);
                        size_t prev_cnt = to.recs.size();
                        map_one_slot(s1_idx, b1, to, pbuf, scratch);
                        bool got1 = (to.recs.size() > prev_cnt);
                        size_t idx1 = to.recs.size() - 1u;
                        prev_cnt = to.recs.size();
                        map_one_slot(s2_idx, b2, to, pbuf, scratch);
                        bool got2 = (to.recs.size() > prev_cnt);
                        if (got1 && got2) {
                            sample_pair_ins(to, to.recs[idx1].second, to.recs.back().second, b1.size(), b2.size(), to.ins_samples);
                        }
                    } else {
                        pool->decode_slot_into(pi, b1);
                        map_one_slot(pi, b1, to, pbuf, scratch);
                    }
                }
            }
        } else {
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
                    pbuf.reserve(12);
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

        // Merge mappings, paths & insert samples
        size_t total_paths = 0;
        std::vector<int64_t> all_ins;
        for (auto& to : touts) {
            total_paths += to.paths.size();
            if (all_ins.size() < MAX_INS) {
                size_t take = std::min(to.ins_samples.size(), MAX_INS - all_ins.size());
                all_ins.insert(all_ins.end(), to.ins_samples.begin(), to.ins_samples.begin() + static_cast<ptrdiff_t>(take));
            }
        }
        ins.build_from_samples(all_ins);

        mappings.assign(total_slots, ReadMapping{});
        path_pool.reserve(total_paths);
        for (auto& to : touts) {
            uint32_t base_off = static_cast<uint32_t>(path_pool.size());
            path_pool.insert(path_pool.end(), to.paths.begin(), to.paths.end());
            for (const auto& rec : to.recs) {
                ReadMapping m = rec.second;
                m.path_off += base_off;
                mappings[rec.first] = m;
            }
            to.recs.clear();
            to.paths.clear();
            to.ins_samples.clear();
        }

        // Build sparse node_to_slots for multi-node reads, branching/short nodes, and flank windows
        const uint32_t edge_win = static_cast<uint32_t>(std::max(1000.0, ins.p99 + 2.5 * ins.sigma));
        const size_t n_nodes = g.nodes.size();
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
        node_to_slots.resize(n_nodes);
        for (size_t s = 0; s < total_slots; ++s) {
            if (!is_mapped(s)) continue;
            const auto& m = mappings[s];
            const OrientNode* p = path_pool.data() + m.path_off;
            const bool multi = (m.path_len >= 2u);
            const bool near_edge = (m.start_off <= edge_win || m.end_off <= edge_win);
            for (uint16_t j = 0; j < m.path_len; ++j) {
                uint32_t u = p[j].u;
                if (u >= n_nodes || node_active[u] == 0u) continue;
                bool keep = multi || node_keep_always[u] != 0u || near_edge;
                if (keep) {
                    auto& lst = node_to_slots[u];
                    if (lst.empty() || lst.back() != static_cast<uint32_t>(s)) {
                        lst.push_back(static_cast<uint32_t>(s));
                    }
                }
            }
        }
    }
};

} // namespace ngcs_v2

#endif // NGCS_READ_PATH_INDEX_HPP
