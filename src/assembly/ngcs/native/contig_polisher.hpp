// -*- coding: utf-8 -*-
// NGCS v3 Unambiguous Read-Backed Contig SNP Polisher
// Pure standard C++20 header-only module; depends only on compact_kmer_v2.hpp, read_path_index.hpp & OpenMP.
#ifndef NGCS_CONTIG_POLISHER_HPP
#define NGCS_CONTIG_POLISHER_HPP

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

#include <omp.h>

#include "compact_kmer_v2.hpp"
#include "read_path_index.hpp"

namespace ngcs_v2 {

struct PolishReport {
    size_t snps_corrected = 0;
    size_t mapped_reads = 0;
    double elapsed_sec = 0.0;
};

class ContigPolisher {
public:
    static PolishReport polish_contigs(
        std::vector<Unitig>& contigs,
        const ReadPairPool& pool,
        int threads,
        int seed_k = 25
    ) {
        auto t0 = std::chrono::steady_clock::now();
        PolishReport rep;
        if (contigs.empty() || !pool.loaded || pool.slot_count() == 0u) return rep;

        const int sk = std::clamp(seed_k, 17, 31);
        const int n_threads = std::max(1, threads);
        const size_t n_slots = pool.slot_count();

        // 收集活跃且长度 >= 200 bp 的 contig，并按总碱基 <= 120 Mbp 分批以控制内存峰值
        constexpr size_t MAX_BATCH_BASES = 120000000ULL;
        constexpr size_t MIN_CONTIG_LEN = 200u;

        std::vector<size_t> active_idxs;
        active_idxs.reserve(contigs.size());
        for (size_t i = 0; i < contigs.size(); ++i) {
            if (contigs[i].active && contigs[i].seq.size() >= MIN_CONTIG_LEN) {
                active_idxs.push_back(i);
            }
        }
        if (active_idxs.empty()) return rep;

        KmerCodec<uint64_t> codec(sk);

        struct UniqueSeedPos {
            uint32_t local_ci = 0;
            uint32_t pos = 0;
            uint8_t is_rc = 0;
        };
        static constexpr uint32_t DUP_MARK = UINT32_MAX;

        size_t cursor = 0;
        while (cursor < active_idxs.size()) {
            std::vector<size_t> batch;
            size_t batch_bases = 0;
            while (cursor < active_idxs.size()) {
                size_t ci = active_idxs[cursor];
                size_t L = contigs[ci].seq.size();
                if (!batch.empty() && batch_bases + L > MAX_BATCH_BASES) break;
                batch.push_back(ci);
                batch_bases += L;
                cursor++;
            }
            const size_t nb = batch.size();

            // 为本批构建 25-mer 唯一位置索引（重复出现两次及以上的 k-mer 显式标记 DUP_MARK 并丢弃）
            size_t est_kmers = std::max<size_t>(4096u, batch_bases);
            FlatRobinHoodMap<uint64_t, UniqueSeedPos> seed_idx(est_kmers, 0.72f);
            for (size_t bi = 0; bi < nb; ++bi) {
                const std::string& seq = contigs[batch[bi]].seq;
                const size_t L = seq.size();
                if (L < static_cast<size_t>(sk)) continue;
                uint64_t curr = 0;
                int valid = 0;
                for (size_t p = 0; p < L; ++p) {
                    uint8_t b = char_to_2bit(seq[p]);
                    if (b == 0xFF) { curr = 0; valid = 0; continue; }
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid >= sk) {
                        uint64_t rc = codec.rev_comp(curr);
                        uint64_t ck = (curr < rc) ? curr : rc;
                        uint8_t is_rc = (curr < rc) ? 0u : 1u;
                        uint32_t start_p = static_cast<uint32_t>(p + 1u - static_cast<size_t>(sk));
                        UniqueSeedPos* ptr = seed_idx.find(ck);
                        if (!ptr) {
                            seed_idx.set(ck, UniqueSeedPos{static_cast<uint32_t>(bi), start_p, is_rc});
                        } else {
                            ptr->local_ci = DUP_MARK;
                        }
                    }
                }
            }

            // 为每条 contig 维护扁平 4 x L 双链碱基计数数组（低 32 位存 fwd，高 32 位存 rev；用 atomic uint32_t 分链存储）
            std::vector<size_t> base_off(nb + 1u, 0u);
            for (size_t bi = 0; bi < nb; ++bi) {
                base_off[bi + 1u] = base_off[bi] + contigs[batch[bi]].seq.size();
            }
            // 每位点 8 个 uint32_t：[0..3]=fwd A/C/G/T，[4..7]=rev A/C/G/T，避免锁竞争与伪共享放大
            // 使用 packed 16-bit 原子递增前先确认无溢出；此处改用独立 uint32_t 原子向量兼顾大深度准确度
            std::vector<std::atomic<uint32_t>> fwd_cnt(batch_bases * 4u);
            std::vector<std::atomic<uint32_t>> rev_cnt(batch_bases * 4u);
            for (size_t i = 0; i < batch_bases * 4u; ++i) {
                fwd_cnt[i].store(0u, std::memory_order_relaxed);
                rev_cnt[i].store(0u, std::memory_order_relaxed);
            }

            std::vector<size_t> t_mapped(static_cast<size_t>(n_threads), 0u);

            // 并行扫描读段并仅接受双端同偏移一致且无歧义的唯一比对（容忍 <= 2 错配）
            #pragma omp parallel num_threads(n_threads)
            {
                int tid = omp_get_thread_num();
                std::string rbuf;
                rbuf.reserve(256);
                size_t local_mapped = 0u;

                struct SeedVote {
                    uint32_t local_ci = 0;
                    uint8_t fwd = 1;
                    int64_t r_start = 0;
                    int votes = 0;
                };
                std::vector<SeedVote> votes;
                votes.reserve(16);

                #pragma omp for schedule(static, 1024)
                for (size_t si = 0; si < n_slots; ++si) {
                    pool.decode_slot_into(si, rbuf);
                    const size_t rlen = rbuf.size();
                    if (rlen < static_cast<size_t>(sk + 8)) continue;

                    votes.clear();
                    const size_t max_pos = rlen - static_cast<size_t>(sk);
                    // 均匀抽取最多 10 个探针（覆盖首尾两端以实现双端锚定）
                    constexpr size_t N_PROBES = 10u;
                    const size_t step = (max_pos > 0u) ? std::max<size_t>(1u, max_pos / (N_PROBES - 1u)) : 1u;
                    bool hit_dup = false;
                    size_t dup_hits = 0u;
                    size_t total_probes = 0u;

                    auto probe = [&](size_t p) {
                        uint64_t km = 0;
                        if (!codec.encode(rbuf, p, km)) return;
                        total_probes++;
                        uint64_t rc = codec.rev_comp(km);
                        uint64_t ck = (km < rc) ? km : rc;
                        uint8_t r_is_rc = (km < rc) ? 0u : 1u;
                        const UniqueSeedPos* sp = seed_idx.find(ck);
                        if (!sp) return;
                        if (sp->local_ci == DUP_MARK) {
                            hit_dup = true;
                            dup_hits++;
                            return;
                        }
                        bool fwd = (r_is_rc == sp->is_rc);
                        int64_t r_start = fwd
                            ? (static_cast<int64_t>(sp->pos) - static_cast<int64_t>(p))
                            : (static_cast<int64_t>(sp->pos + static_cast<uint32_t>(sk) + p) - static_cast<int64_t>(rlen));
                        bool merged = false;
                        for (auto& v : votes) {
                            if (v.local_ci == sp->local_ci && v.fwd == (fwd ? 1u : 0u) && v.r_start == r_start) {
                                v.votes++;
                                merged = true;
                                break;
                            }
                        }
                        if (!merged && votes.size() < 16u) {
                            votes.push_back(SeedVote{sp->local_ci, static_cast<uint8_t>(fwd ? 1u : 0u), r_start, 1});
                        }
                    };

                    for (size_t p = 0; p <= max_pos; p += step) probe(p);
                    if (max_pos > 0u && (max_pos % step) != 0u) probe(max_pos);

                    // 严格过滤重复区与歧义比对：要求至少 2 个同偏移一致唯一 25-mer 种子且无竞争候选
                    if (votes.size() != 1u || votes[0].votes < 2) continue;
                    if (hit_dup && total_probes > 0u && dup_hits * 2u >= total_probes) continue;

                    const SeedVote& v = votes[0];
                    const std::string& cseq = contigs[batch[v.local_ci]].seq;
                    if (v.r_start < 0) continue;
                    const size_t start_pos = static_cast<size_t>(v.r_start);
                    if (start_pos + rlen > cseq.size()) continue;

                    // 无插入缺失校验，容忍 <= 2 错配
                    int mm = 0;
                    const bool fwd = (v.fwd != 0u);
                    for (size_t i = 0; i < rlen; ++i) {
                        char rb = fwd ? rbuf[i] : BidirectedUnitigGraph::comp_base_char(rbuf[rlen - 1u - i]);
                        uint8_t r2 = char_to_2bit(rb);
                        uint8_t c2 = char_to_2bit(cseq[start_pos + i]);
                        if (r2 == 0xFF || c2 == 0xFF) { mm = 99; break; }
                        if (r2 != c2 && ++mm > 2) break;
                    }
                    if (mm > 2) continue;

                    // 累加 4 x L 双链碱基计数
                    const size_t c_off = base_off[v.local_ci];
                    auto& target = fwd ? fwd_cnt : rev_cnt;
                    for (size_t i = 0; i < rlen; ++i) {
                        char rb = fwd ? rbuf[i] : BidirectedUnitigGraph::comp_base_char(rbuf[rlen - 1u - i]);
                        uint8_t r2 = char_to_2bit(rb);
                        if (r2 > 3u) continue;
                        const size_t idx = (c_off + start_pos + i) * 4u + static_cast<size_t>(r2);
                        target[idx].fetch_add(1u, std::memory_order_relaxed);
                    }
                    local_mapped++;
                }
                t_mapped[static_cast<size_t>(tid)] = local_mapped;
            }

            for (size_t c : t_mapped) rep.mapped_reads += c;

            // 原地修正高置信 SNP：深度 >= 5x、双链各 >= 1 条（或总深 >= 10x）且非参考碱基占比 >= 0.80
            for (size_t bi = 0; bi < nb; ++bi) {
                std::string& cseq = contigs[batch[bi]].seq;
                const size_t L = cseq.size();
                const size_t c_off = base_off[bi];
                for (size_t pos = 0; pos < L; ++pos) {
                    uint8_t ref_b = char_to_2bit(cseq[pos]);
                    if (ref_b > 3u) continue;
                    const size_t base_idx = (c_off + pos) * 4u;
                    uint32_t tot_f = 0u, tot_r = 0u;
                    uint32_t best_b = ref_b;
                    uint32_t best_cnt = 0u;
                    std::array<uint32_t, 4> f_arr{}, r_arr{}, tot_arr{};
                    for (uint32_t b = 0; b < 4u; ++b) {
                        uint32_t fc = fwd_cnt[base_idx + b].load(std::memory_order_relaxed);
                        uint32_t rc = rev_cnt[base_idx + b].load(std::memory_order_relaxed);
                        f_arr[b] = fc;
                        r_arr[b] = rc;
                        uint32_t tc = fc + rc;
                        tot_arr[b] = tc;
                        tot_f += fc;
                        tot_r += rc;
                        if (tc > best_cnt) {
                            best_cnt = tc;
                            best_b = b;
                        }
                    }
                    const uint32_t depth = tot_f + tot_r;
                    if (depth < 5u || best_b == ref_b) continue;
                    // 要求双链支持（fwd>=1 && rev>=1），或总深度 >= 10x
                    bool strand_ok = (f_arr[best_b] >= 1u && r_arr[best_b] >= 1u) || (depth >= 10u);
                    if (!strand_ok) continue;
                    // 非参考最优碱基占比 >= 0.80 且压倒参考碱基（防止等比例杂合位点误改）
                    if (static_cast<double>(best_cnt) >= 0.80 * static_cast<double>(depth) &&
                        best_cnt > tot_arr[ref_b] * 3u) {
                        cseq[pos] = bit2_to_char(static_cast<uint8_t>(best_b));
                        rep.snps_corrected++;
                    }
                }
            }
        }

        auto t1 = std::chrono::steady_clock::now();
        rep.elapsed_sec = std::chrono::duration<double>(t1 - t0).count();
        return rep;
    }
};

} // namespace ngcs_v2

#endif // NGCS_CONTIG_POLISHER_HPP
