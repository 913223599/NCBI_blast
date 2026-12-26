// -*- coding: utf-8 -*-
#include "circularizer_scaffolder.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <functional>
#include <limits>
#include <queue>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

#include <omp.h>

namespace ngcs_v2 {

size_t verify_and_close_circular_contigs(
    std::vector<Unitig>& unitigs,
    int k,
    const ReadPairPool* pool,
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const InsertDist& ins
) {
    if (unitigs.empty()) return 0;
    const bool use_pool = (pool != nullptr && pool->loaded && pool->has_r2 && pool->pair_count() > 0);
    const bool has_r2 = use_pool || (!fq2.empty() && fq2 != "-");
    if (!has_r2) return 0;

    static constexpr size_t NO_JSLOT = std::numeric_limits<size_t>::max();
    static constexpr uint32_t DUP_MARK = UINT32_MAX;
    struct CandCirc {
        size_t uidx = 0;
        size_t ovlp = 0;       // >= 15 for long self-overlap path; 0 for Stage 2 ML over [0, 14]
        size_t trim_head = 0;  // 0..15 bp terminal glitch trimmed before circular overlap
        size_t trim_tail = 0;  // 0..15 bp terminal glitch trimmed before circular overlap
        size_t jslot = NO_JSLOT;
        bool ov_shared_other = false;
        std::string head_win;
        std::string tail_win;
        std::string jseq;
        size_t j_break = 0;
    };
    std::vector<CandCirc> cands;
    size_t long_ov_cnt = 0u;
    size_t short_cand_cnt = 0u;
    const size_t min_long_ov = 15u;
    const size_t max_trim_cap = 15u;
    const size_t max_ov_cap = 3000u;
    const size_t win_len = std::clamp<size_t>(
        static_cast<size_t>(std::ceil(ins.p99 + 2.5 * ins.sigma)), 1200u, 8000u
    );
    const int64_t max_circ_span = std::max<int64_t>(
        2000, static_cast<int64_t>(std::ceil(ins.p99 + 4.0 * ins.sigma))
    );
    (void)k;

    for (size_t i = 0; i < unitigs.size(); ++i) {
        const auto& u = unitigs[i];
        if (!u.active || u.is_circular || u.seq.size() < 1000u) continue;
        size_t max_ov = std::min(max_ov_cap, u.seq.size() / 4u);
        size_t long_ov = 0u;
        size_t trim_h = 0u;
        size_t trim_t = 0u;
        if (max_ov >= min_long_ov) {
            // Exact suffix-prefix match first (no trim)
            for (size_t ov = max_ov; ov >= min_long_ov; --ov) {
                if (std::memcmp(u.seq.data() + (u.seq.size() - ov), u.seq.data(), ov) == 0) {
                    long_ov = ov;
                    break;
                }
            }
            // Fallback: banded edit distance <= 1 (mismatch or single indel)
            if (long_ov == 0u) {
                std::vector<int> dp_prev, dp_curr;
                std::string_view sv(u.seq);
                for (size_t ov = max_ov; ov >= min_long_ov; --ov) {
                    int ed = banded_edit_distance(
                        sv.substr(sv.size() - ov, ov),
                        sv.substr(0u, ov),
                        1,
                        dp_prev,
                        dp_curr
                    );
                    if (ed <= 1) { long_ov = ov; break; }
                }
            }
            // 末端微毛刺 (<= 15 bp) 裁剪后探测 >= 15 bp 精确首尾重叠（如 TEST 62）
            if (long_ov == 0u) {
                size_t best_ov_t = 0u;
                size_t best_th = 0u, best_tt = 0u;
                for (size_t t_sum = 1u; t_sum <= max_trim_cap && best_ov_t == 0u; ++t_sum) {
                    for (size_t th = 0u; th <= t_sum; ++th) {
                        size_t tt = t_sum - th;
                        if (u.seq.size() <= th + tt + min_long_ov * 2u) continue;
                        size_t core_len = u.seq.size() - th - tt;
                        size_t mo = std::min(max_ov_cap, core_len / 4u);
                        const char* core = u.seq.data() + th;
                        for (size_t ov = mo; ov >= min_long_ov; --ov) {
                            if (ov <= best_ov_t) break;
                            if (std::memcmp(core + (core_len - ov), core, ov) == 0) {
                                best_ov_t = ov;
                                best_th = th;
                                best_tt = tt;
                                break;
                            }
                        }
                    }
                }
                if (best_ov_t >= min_long_ov) {
                    long_ov = best_ov_t;
                    trim_h = best_th;
                    trim_t = best_tt;
                }
            }
        }
        const size_t core_len = u.seq.size() - trim_h - trim_t;
        size_t half_len = core_len / 2u;
        size_t ovlp_clamped = std::min(long_ov, half_len);
        size_t w = std::min(half_len, std::max(win_len, ovlp_clamped + win_len));
        if (w <= ovlp_clamped) continue;
        std::string head_win = u.seq.substr(trim_h, w);
        std::string tail_win = u.seq.substr(trim_h + core_len - w, w);
        std::string jseq;
        size_t j_break = 0u;
        size_t jslot = NO_JSLOT;
        if (long_ov >= min_long_ov) {
            jseq = tail_win + head_win.substr(ovlp_clamped);
            j_break = tail_win.size();
            long_ov_cnt++;
        } else {
            jslot = short_cand_cnt++;
        }
        cands.push_back({i, long_ov, trim_h, trim_t, jslot, false, std::move(head_win), std::move(tail_win), std::move(jseq), j_break});
    }
    if (cands.empty()) return 0;

    std::vector<uint32_t> cand_of_uidx(unitigs.size(), DUP_MARK);
    for (size_t ci = 0; ci < cands.size(); ++ci) cand_of_uidx[cands[ci].uidx] = static_cast<uint32_t>(ci);

    // Detect whether a >=25 bp terminal self-overlap is also present in any other active contig
    // (e.g. a chromosomal segment flanked by two copies of a shared repeat such as IS elements).
    constexpr int CK = 25;
    KmerCodec<uint64_t> codec(CK);
    if (long_ov_cnt > 0u && unitigs.size() > 1u) {
        FlatRobinHoodMap<uint64_t, uint32_t> ov_kmer_owner(4096, 0.72f);
        for (size_t ci = 0; ci < cands.size(); ++ci) {
            const auto& cc = cands[ci];
            if (cc.ovlp < static_cast<size_t>(CK)) continue;
            const std::string& s = cc.head_win;
            size_t lim = std::min(cc.ovlp, s.size());
            size_t max_p = lim - static_cast<size_t>(CK);
            size_t step = std::max<size_t>(1u, max_p / 8u);
            for (size_t p = 0; p <= max_p; p += step) {
                uint64_t km = 0;
                if (!codec.encode(s, p, km)) continue;
                uint64_t rc = codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                const uint32_t* prev = ov_kmer_owner.find(ck);
                if (!prev) {
                    ov_kmer_owner.set(ck, static_cast<uint32_t>(ci));
                } else if (*prev != static_cast<uint32_t>(ci)) {
                    cands[*prev].ov_shared_other = true;
                    cands[ci].ov_shared_other = true;
                }
            }
        }
        if (ov_kmer_owner.size() > 0u) {
            for (size_t ui = 0; ui < unitigs.size(); ++ui) {
                const auto& u = unitigs[ui];
                if (!u.active || u.seq.size() < static_cast<size_t>(CK)) continue;
                uint32_t self_ci = cand_of_uidx[ui];
                uint64_t curr = 0;
                int valid = 0;
                for (size_t i = 0; i < u.seq.size(); ++i) {
                    uint8_t b = char_to_2bit(u.seq[i]);
                    if (b == 0xFF) { curr = 0; valid = 0; continue; }
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid >= CK) {
                        uint64_t rc = codec.rev_comp(curr);
                        uint64_t ck = (curr < rc) ? curr : rc;
                        const uint32_t* owner = ov_kmer_owner.find(ck);
                        if (owner && *owner != self_ci) {
                            cands[*owner].ov_shared_other = true;
                        }
                    }
                }
            }
        }
    }

    // Build DUP_MARK-guarded 25-mer index over candidate head/tail windows (genome-wide repeat masking)
    struct WinLoc { uint32_t cidx; uint32_t pos; uint8_t is_tail; uint8_t is_rc; };
    FlatRobinHoodMap<uint64_t, WinLoc> widx(4096, 0.72f);
    widx.reserve(std::min<size_t>(cands.size() * 2500u, 2000000u));

    auto index_win = [&](uint32_t ci, const std::string& w, uint8_t is_tail, size_t start_off, size_t max_len) {
        size_t lim = std::min(w.size(), max_len);
        if (start_off >= lim) return;
        uint64_t curr = 0, rc = 0;
        int valid = 0;
        for (size_t i = start_off; i < lim; ++i) {
            uint8_t b = char_to_2bit(w[i]);
            if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
            if (valid < CK) {
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid < CK) continue;
                rc = codec.rev_comp(curr);
            } else {
                codec.shift_left_pair(curr, rc, b);
            }
            uint64_t ck = (curr < rc) ? curr : rc;
            uint8_t irc = (curr < rc) ? 0u : 1u;
            uint32_t p = static_cast<uint32_t>(i + 1u - static_cast<size_t>(CK));
            WinLoc* existing = widx.find(ck);
            if (!existing) {
                widx.set(ck, WinLoc{ci, p, is_tail, irc});
            } else if (existing->cidx != ci || existing->is_tail != is_tail) {
                existing->cidx = DUP_MARK;
            } else if (existing->pos != p) {
                existing->cidx = DUP_MARK;
            }
        }
    };
    for (size_t ci = 0; ci < cands.size(); ++ci) {
        const size_t ov = cands[ci].ovlp;
        size_t tail_non_ov = (cands[ci].tail_win.size() > ov)
            ? (cands[ci].tail_win.size() - ov)
            : 0u;
        size_t head_start = (ov >= min_long_ov && cands[ci].ov_shared_other)
            ? std::min(ov, cands[ci].head_win.size())
            : 0u;
        index_win(static_cast<uint32_t>(ci), cands[ci].head_win, 0u, head_start, cands[ci].head_win.size());
        index_win(static_cast<uint32_t>(ci), cands[ci].tail_win, 1u, 0u, tail_non_ov);
    }

    // Build DUP_MARK-guarded junction 25-mer seed index ONLY for long_ov >= 15 candidates
    struct JLoc { uint32_t cidx; uint32_t pos; uint8_t is_rc; };
    FlatRobinHoodMap<uint64_t, JLoc> jidx(2048, 0.72f);
    if (long_ov_cnt > 0u) {
        jidx.reserve(std::min<size_t>(long_ov_cnt * 650u, 1000000u));
        for (size_t ci = 0; ci < cands.size(); ++ci) {
            const auto& cc = cands[ci];
            if (cc.ovlp < min_long_ov) continue;
            size_t j_lo = (cc.j_break > 300u) ? (cc.j_break - 300u) : 0u;
            size_t j_hi = std::min(cc.jseq.size(), cc.j_break + 300u);
            uint64_t curr = 0, rc = 0;
            int valid = 0;
            for (size_t i = j_lo; i < j_hi; ++i) {
                uint8_t b = char_to_2bit(cc.jseq[i]);
                if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
                if (valid < CK) {
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid < CK) continue;
                    rc = codec.rev_comp(curr);
                } else {
                    codec.shift_left_pair(curr, rc, b);
                }
                uint64_t ck = (curr < rc) ? curr : rc;
                uint8_t irc = (curr < rc) ? 0u : 1u;
                uint32_t p = static_cast<uint32_t>(i + 1u - static_cast<size_t>(CK));
                JLoc* existing = jidx.find(ck);
                if (!existing) {
                    jidx.set(ck, JLoc{static_cast<uint32_t>(ci), p, irc});
                } else if (existing->cidx != static_cast<uint32_t>(ci) || existing->pos != p) {
                    existing->cidx = DUP_MARK;
                }
            }
        }
    }

    // 全基因组重复 25-mer 掩蔽：其他 contig 任意位置、及本 contig 非头尾内部区域的共享 25-mer 均标记 DUP_MARK
    for (size_t ui = 0; ui < unitigs.size(); ++ui) {
        const auto& u = unitigs[ui];
        if (!u.active || u.seq.size() < static_cast<size_t>(CK)) continue;
        const uint32_t self_ci = cand_of_uidx[ui];
        const size_t sk_u = static_cast<size_t>(CK);
        auto scan_mask = [&](size_t off, size_t len, bool mask_self_w, bool mask_self_j) {
            if (len < sk_u) return;
            uint64_t curr = 0, rc = 0;
            int valid = 0;
            for (size_t i = 0; i < len; ++i) {
                uint8_t b = char_to_2bit(u.seq[off + i]);
                if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
                if (valid < CK) {
                    curr = codec.shift_left(curr, b);
                    valid++;
                    if (valid < CK) continue;
                    rc = codec.rev_comp(curr);
                } else {
                    codec.shift_left_pair(curr, rc, b);
                }
                uint64_t ck = (curr < rc) ? curr : rc;
                if (WinLoc* wp = widx.find(ck)) {
                    if (wp->cidx != DUP_MARK && (wp->cidx != self_ci || mask_self_w)) {
                        wp->cidx = DUP_MARK;
                    }
                }
                if (long_ov_cnt > 0u) {
                    if (JLoc* jp = jidx.find(ck)) {
                        if (jp->cidx != DUP_MARK && (jp->cidx != self_ci || mask_self_j)) {
                            jp->cidx = DUP_MARK;
                        }
                    }
                }
            }
        };
        if (self_ci == DUP_MARK) {
            scan_mask(0u, u.seq.size(), true, true);
        } else {
            const auto& cc = cands[self_ci];
            const size_t core_len = u.seq.size() - cc.trim_head - cc.trim_tail;
            const size_t hw = cc.head_win.size();
            const size_t tw = cc.tail_win.size();
            // 扫描 head_win 与 tail_win 之外的严格内部区域
            if (core_len > hw + tw) {
                size_t int_st = cc.trim_head + hw;
                size_t int_en = cc.trim_head + core_len - tw;
                if (int_en > int_st) scan_mask(int_st, int_en - int_st, true, true);
            }
            // 对 head_win/tail_win 仅掩蔽与其它 contig 共享的 25-mer（不误掩自身窗口唯一 k-mer）
            scan_mask(cc.trim_head, hw, false, false);
            scan_mask(cc.trim_head + core_len - tw, tw, false, false);
        }
    }

    auto verify_win_mm = [&](std::string_view sv, const WinLoc& loc, bool fwd, int64_t r_st) -> bool {
        const auto& cc = cands[loc.cidx];
        const std::string& w = (loc.is_tail != 0u) ? cc.tail_win : cc.head_win;
        const int64_t ov_lo = std::max<int64_t>(0, r_st);
        const int64_t ov_hi = std::min<int64_t>(static_cast<int64_t>(w.size()), r_st + static_cast<int64_t>(sv.size()));
        if (ov_hi - ov_lo < static_cast<int64_t>(CK)) return false;
        const int max_mm = std::max(1, static_cast<int>((ov_hi - ov_lo) / 50));
        int mm = 0;
        for (int64_t wp = ov_lo; wp < ov_hi; ++wp) {
            size_t si = static_cast<size_t>(wp - r_st);
            char rb = fwd ? sv[si] : BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - si]);
            if (rb != w[static_cast<size_t>(wp)] && ++mm > max_mm) return false;
        }
        return true;
    };

    struct ProbeWHit { WinLoc loc{}; bool fwd = false; int64_t r_st = 0; uint8_t hits = 0; };
    struct ProbeJHit { uint32_t cidx = 0; uint32_t pos = 0; uint16_t r_pos = 0; uint8_t is_rc = 0; uint8_t r_rc = 0; };

    auto map_win_from_hits = [&](std::string_view sv, const std::array<ProbeWHit, 2>& slots, size_t n_slots,
                                 WinLoc& out_loc, bool& out_fwd, int64_t& out_r_start, int64_t& out_r_end) -> bool {
        if (n_slots == 0u) return false;
        size_t order[2] = {0u, 1u};
        if (n_slots == 2u && slots[1].hits > slots[0].hits) { order[0] = 1u; order[1] = 0u; }
        for (size_t k_o = 0u; k_o < n_slots; ++k_o) {
            const auto& sl = slots[order[k_o]];
            if (sl.hits < 2u || sl.loc.cidx == DUP_MARK) continue;
            if (!verify_win_mm(sv, sl.loc, sl.fwd, sl.r_st)) continue;
            out_loc = sl.loc;
            out_fwd = sl.fwd;
            out_r_start = sl.r_st;
            out_r_end = sl.r_st + static_cast<int64_t>(sv.size());
            return true;
        }
        return false;
    };

    // Track up to 2 candidate (cidx, is_tail, fwd) windows so boundary-straddling reads pick the stronger side
    auto map_win = [&](std::string_view sv, WinLoc& out_loc, bool& out_fwd, int64_t& out_r_start, int64_t& out_r_end) -> bool {
        if (sv.size() < static_cast<size_t>(CK)) return false;
        std::array<ProbeWHit, 2> slots{};
        size_t n_slots = 0u;
        for (size_t p = 0; p + static_cast<size_t>(CK) <= sv.size(); p += 10u) {
            uint64_t km = 0;
            if (!codec.encode(sv, p, km)) continue;
            uint64_t rc = codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_rc = (km < rc) ? 0u : 1u;
            const WinLoc* wl = widx.find(ck);
            if (!wl || wl->cidx == DUP_MARK) continue;
            bool fwd = (r_rc == wl->is_rc);
            bool matched = false;
            for (size_t si = 0u; si < n_slots; ++si) {
                if (slots[si].loc.cidx == wl->cidx &&
                    slots[si].loc.is_tail == wl->is_tail &&
                    slots[si].fwd == fwd) {
                    if (slots[si].hits < 255u) slots[si].hits++;
                    matched = true;
                    break;
                }
            }
            if (!matched && n_slots < 2u) {
                int64_t r_st = fwd
                    ? (static_cast<int64_t>(wl->pos) - static_cast<int64_t>(p))
                    : (static_cast<int64_t>(wl->pos + static_cast<uint32_t>(CK) + p) - static_cast<int64_t>(sv.size()));
                slots[n_slots++] = ProbeWHit{*wl, fwd, r_st, 1u};
            }
        }
        return map_win_from_hits(sv, slots, n_slots, out_loc, out_fwd, out_r_start, out_r_end);
    };

    const int n_threads = std::max(1, threads);
    std::vector<std::vector<std::vector<int64_t>>> t_spans(static_cast<size_t>(n_threads), std::vector<std::vector<int64_t>>(cands.size()));
    std::vector<std::vector<std::vector<int64_t>>> t_uniq_spans(static_cast<size_t>(n_threads), std::vector<std::vector<int64_t>>(cands.size()));
    std::vector<std::vector<size_t>> t_direct(static_cast<size_t>(n_threads), std::vector<size_t>(cands.size(), 0u));
    std::vector<std::vector<size_t>> t_full_span(static_cast<size_t>(n_threads), std::vector<size_t>(cands.size(), 0u));
    std::vector<std::vector<size_t>> t_ext_fork(static_cast<size_t>(n_threads), std::vector<size_t>(cands.size(), 0u));
    // 确定性离断口距离优先保留候选 junction reads（消除线程先到先得硬截断偏置）
    static constexpr size_t MAX_JREADS_PER_CONTIG = 2000u;
    struct JReadCand {
        int32_t dist_to_end = 0;
        uint32_t order_key = 0;
        std::string seq;
    };
    std::vector<std::vector<std::vector<JReadCand>>> t_jreads;
    if (short_cand_cnt > 0u) {
        t_jreads.assign(static_cast<size_t>(n_threads), std::vector<std::vector<JReadCand>>(short_cand_cnt));
    }

    auto maybe_collect_jread = [&](std::string_view sv, const WinLoc& loc, bool fwd, int64_t r_st, int64_t r_en, int tid, uint32_t order_key) {
        if (sv.size() < 50u || loc.cidx == DUP_MARK) return;
        const auto& cc = cands[loc.cidx];
        if (cc.jslot == NO_JSLOT) return;
        auto& buf = t_jreads[static_cast<size_t>(tid)][cc.jslot];
        const int64_t tw = static_cast<int64_t>(cc.tail_win.size());
        const int64_t slen = static_cast<int64_t>(sv.size());
        bool overhang_tail = (loc.is_tail != 0u && r_en > tw + 20 && r_st >= tw - 300 - slen);
        bool overhang_head = (loc.is_tail == 0u && r_st < -20 && r_en <= 300 + slen);
        if (!overhang_tail && !overhang_head) return;
        int32_t d_end = overhang_tail
            ? static_cast<int32_t>(std::max<int64_t>(0, tw - r_st))
            : static_cast<int32_t>(std::max<int64_t>(0, r_en));
        if (buf.size() >= MAX_JREADS_PER_CONTIG) {
            // 仅替换最远端候选，确保跨线程无偏
            size_t worst_i = 0u;
            for (size_t i = 1u; i < buf.size(); ++i) {
                if (buf[i].dist_to_end > buf[worst_i].dist_to_end ||
                    (buf[i].dist_to_end == buf[worst_i].dist_to_end && buf[i].order_key > buf[worst_i].order_key)) {
                    worst_i = i;
                }
            }
            if (d_end > buf[worst_i].dist_to_end ||
                (d_end == buf[worst_i].dist_to_end && order_key >= buf[worst_i].order_key)) {
                return;
            }
            buf[worst_i] = JReadCand{d_end, order_key, fwd ? std::string(sv) : rev_comp_str(sv)};
            return;
        }
        buf.push_back(JReadCand{d_end, order_key, fwd ? std::string(sv) : rev_comp_str(sv)});
    };

    auto verify_one_jhit = [&](std::string_view sv, uint32_t ci, uint32_t j_pos, size_t r_pos, uint8_t is_rc, uint8_t r_rc, int tid) -> bool {
        if (ci == DUP_MARK || ci >= cands.size()) return false;
        const auto& cc = cands[ci];
        const size_t jb = cc.j_break;
        bool fwd = (r_rc == is_rc);
        int64_t r_st = fwd
            ? (static_cast<int64_t>(j_pos) - static_cast<int64_t>(r_pos))
            : (static_cast<int64_t>(j_pos + static_cast<uint32_t>(CK) + static_cast<uint32_t>(r_pos)) - static_cast<int64_t>(sv.size()));
        if (r_st < 0) return false;
        size_t ur_st = static_cast<size_t>(r_st);
        size_t ur_en = ur_st + sv.size();
        if (ur_en > cc.jseq.size()) return false;
        if (ur_st + 20u > jb || ur_en < jb + 20u) {
            if (cc.ovlp >= min_long_ov && ur_st + 20u <= jb && ur_en >= jb - cc.ovlp + 20u) {
                int mm_ext = 0;
                if (fwd) {
                    for (size_t i = 0; i < sv.size(); ++i) {
                        if (sv[i] != cc.jseq[ur_st + i]) mm_ext++;
                    }
                } else {
                    for (size_t i = 0; i < sv.size(); ++i) {
                        if (BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - i]) != cc.jseq[ur_st + i]) mm_ext++;
                    }
                }
                if (mm_ext >= 6) {
                    t_ext_fork[static_cast<size_t>(tid)][ci]++;
                    return true;
                }
            }
            return false;
        }
        int mm = 0;
        if (fwd) {
            for (size_t i = 0; i < sv.size(); ++i) {
                if (sv[i] != cc.jseq[ur_st + i]) mm++;
            }
        } else {
            for (size_t i = 0; i < sv.size(); ++i) {
                if (BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - i]) != cc.jseq[ur_st + i]) mm++;
            }
        }
        if (mm <= 1) {
            t_direct[static_cast<size_t>(tid)][ci]++;
            if (ur_st + cc.ovlp + 20u <= jb) {
                t_full_span[static_cast<size_t>(tid)][ci]++;
            }
            return true;
        } else if (mm >= 6 && cc.ovlp >= min_long_ov) {
            t_ext_fork[static_cast<size_t>(tid)][ci]++;
            return true;
        }
        return false;
    };

    auto check_direct_span_from_hits = [&](std::string_view sv, const std::array<ProbeJHit, 4>& jhits, size_t n_jh, int tid) {
        if (long_ov_cnt == 0u || n_jh == 0u || sv.size() < 40u) return;
        std::array<uint32_t, 4> seen_ci{};
        size_t seen_n = 0u;
        for (size_t hi = 0u; hi < n_jh; ++hi) {
            const auto& jh = jhits[hi];
            bool dup = false;
            for (size_t k_s = 0u; k_s < seen_n; ++k_s) {
                if (seen_ci[k_s] == jh.cidx) { dup = true; break; }
            }
            if (dup) continue;
            if (verify_one_jhit(sv, jh.cidx, jh.pos, static_cast<size_t>(jh.r_pos), jh.is_rc, jh.r_rc, tid)) {
                if (seen_n < seen_ci.size()) seen_ci[seen_n++] = jh.cidx;
            }
        }
    };

    auto check_direct_span = [&](std::string_view sv, int tid) {
        if (long_ov_cnt == 0u || sv.size() < 40u || sv.size() < static_cast<size_t>(CK)) return;
        std::array<uint32_t, 4> seen_ci{};
        size_t seen_n = 0;
        for (size_t p = 0; p + static_cast<size_t>(CK) <= sv.size(); p += 15u) {
            uint64_t km = 0;
            if (!codec.encode(sv, p, km)) continue;
            uint64_t rc = codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_rc = (km < rc) ? 0u : 1u;
            const JLoc* jl = jidx.find(ck);
            if (!jl || jl->cidx == DUP_MARK) continue;
            uint32_t ci = jl->cidx;
            bool dup = false;
            for (size_t k_s = 0; k_s < seen_n; ++k_s) {
                if (seen_ci[k_s] == ci) { dup = true; break; }
            }
            if (dup) continue;
            if (verify_one_jhit(sv, ci, jl->pos, p, jl->is_rc, r_rc, tid)) {
                if (seen_n < seen_ci.size()) seen_ci[seen_n++] = ci;
            }
        }
    };

    auto record_circ_pair_span = [&](std::string_view s1, const WinLoc& l1, bool f1, int64_t st1, int64_t en1,
                                     std::string_view s2, const WinLoc& l2, bool f2, int64_t st2, int64_t en2, int tid) {
        if (l1.cidx != l2.cidx || l1.is_tail == l2.is_tail || l1.cidx == DUP_MARK) return;
        auto matches_unique_flank = [&](std::string_view sv, bool is_tail, bool fwd, int64_t r_st, const CandCirc& cand) -> bool {
            const std::string& w = is_tail ? cand.tail_win : cand.head_win;
            const int64_t uniq_lo = is_tail ? 0 : static_cast<int64_t>(cand.ovlp);
            const int64_t uniq_hi = is_tail ? (static_cast<int64_t>(w.size()) - static_cast<int64_t>(cand.ovlp)) : static_cast<int64_t>(w.size());
            const int64_t ov_lo = std::max(r_st, uniq_lo);
            const int64_t ov_hi = std::min(r_st + static_cast<int64_t>(sv.size()), uniq_hi);
            if (ov_hi - ov_lo < 25) return false;
            int mm = 0;
            for (int64_t wp = ov_lo; wp < ov_hi; ++wp) {
                size_t si = static_cast<size_t>(wp - r_st);
                char cb = fwd ? sv[si] : BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - si]);
                if (cb != w[static_cast<size_t>(wp)] && ++mm > 1) return false;
            }
            return true;
        };
        const auto& cc = cands[l1.cidx];
        if (l1.is_tail && f1 && !l2.is_tail && !f2) {
            int64_t span = (static_cast<int64_t>(cc.tail_win.size()) - st1) + en2 - static_cast<int64_t>(cc.ovlp);
            if (span >= 50 && span <= max_circ_span) {
                t_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
                if (cc.ovlp < min_long_ov ||
                    (matches_unique_flank(s1, true, f1, st1, cc) && matches_unique_flank(s2, false, f2, st2, cc))) {
                    t_uniq_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
                }
            }
        } else if (l2.is_tail && f2 && !l1.is_tail && !f1) {
            int64_t span = (static_cast<int64_t>(cc.tail_win.size()) - st2) + en1 - static_cast<int64_t>(cc.ovlp);
            if (span >= 50 && span <= max_circ_span) {
                t_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
                if (cc.ovlp < min_long_ov ||
                    (matches_unique_flank(s2, true, f2, st2, cc) && matches_unique_flank(s1, false, f1, st1, cc))) {
                    t_uniq_spans[static_cast<size_t>(tid)][l1.cidx].push_back(span);
                }
            }
        }
    };

    auto handle_pair = [&](std::string_view s1, std::string_view s2, int tid, uint32_t order_key) {
        check_direct_span(s1, tid);
        check_direct_span(s2, tid);
        WinLoc l1{}, l2{};
        bool f1 = true, f2 = true;
        int64_t st1 = 0, en1 = 0, st2 = 0, en2 = 0;
        bool ok1 = map_win(s1, l1, f1, st1, en1);
        bool ok2 = map_win(s2, l2, f2, st2, en2);
        if (ok1 && short_cand_cnt > 0u) maybe_collect_jread(s1, l1, f1, st1, en1, tid, order_key << 1);
        if (ok2 && short_cand_cnt > 0u) maybe_collect_jread(s2, l2, f2, st2, en2, tid, (order_key << 1) | 1u);
        if (!ok1 || !ok2) return;
        record_circ_pair_span(s1, l1, f1, st1, en1, s2, l2, f2, st2, en2, tid);
    };

    if (use_pool) {
        const size_t np = pool->pair_count();
        // 2-bit 探针结果透传：收集 jhits 与 whits，解码后直接做碱基校验，不再重查 widx/jidx
        auto probe_circ_slot = [&](size_t slot, std::array<ProbeJHit, 4>& jhits, size_t& n_jh,
                                   std::array<ProbeWHit, 2>& whits, size_t& n_wh, bool& has_w_ok) {
            n_jh = 0u;
            n_wh = 0u;
            has_w_ok = false;
            const size_t rlen = pool->seq_len(slot);
            if (rlen < static_cast<size_t>(CK)) return;
            const uint64_t* n_lo = nullptr;
            const uint64_t* n_hi = nullptr;
            pool->slot_n_range(slot, n_lo, n_hi);
            if (long_ov_cnt > 0u && rlen >= 40u) {
                for (size_t p = 0u; p + static_cast<size_t>(CK) <= rlen && n_jh < jhits.size(); p += 15u) {
                    uint64_t km = 0;
                    if (!pool->encode_kmer_2bit(slot, p, CK, n_lo, n_hi, km)) continue;
                    uint64_t rc = codec.rev_comp(km);
                    uint64_t ck = (km < rc) ? km : rc;
                    uint8_t r_rc = (km < rc) ? 0u : 1u;
                    const JLoc* jl = jidx.find(ck);
                    if (!jl || jl->cidx == DUP_MARK) continue;
                    bool dup = false;
                    for (size_t k_s = 0u; k_s < n_jh; ++k_s) {
                        if (jhits[k_s].cidx == jl->cidx && jhits[k_s].pos == jl->pos) { dup = true; break; }
                    }
                    if (!dup) {
                        jhits[n_jh++] = ProbeJHit{jl->cidx, jl->pos, static_cast<uint16_t>(p), jl->is_rc, r_rc};
                    }
                }
            }
            for (size_t p = 0u; p + static_cast<size_t>(CK) <= rlen; p += 10u) {
                uint64_t km = 0;
                if (!pool->encode_kmer_2bit(slot, p, CK, n_lo, n_hi, km)) continue;
                uint64_t rc = codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                uint8_t r_rc = (km < rc) ? 0u : 1u;
                const WinLoc* wl = widx.find(ck);
                if (!wl || wl->cidx == DUP_MARK) continue;
                bool fwd = (r_rc == wl->is_rc);
                bool matched = false;
                for (size_t si = 0u; si < n_wh; ++si) {
                    if (whits[si].loc.cidx == wl->cidx &&
                        whits[si].loc.is_tail == wl->is_tail &&
                        whits[si].fwd == fwd) {
                        if (whits[si].hits < 255u) whits[si].hits++;
                        if (whits[si].hits >= 2u) has_w_ok = true;
                        matched = true;
                        break;
                    }
                }
                if (!matched && n_wh < 2u) {
                    int64_t r_st = fwd
                        ? (static_cast<int64_t>(wl->pos) - static_cast<int64_t>(p))
                        : (static_cast<int64_t>(wl->pos + static_cast<uint32_t>(CK) + p) - static_cast<int64_t>(rlen));
                    whits[n_wh++] = ProbeWHit{*wl, fwd, r_st, 1u};
                }
            }
        };

        #pragma omp parallel num_threads(n_threads)
        {
            int tid = omp_get_thread_num();
            std::string b1, b2;
            #pragma omp for schedule(static, 1024)
            for (size_t i = 0; i < np; ++i) {
                const size_t s1 = pool->r1_slot(i);
                const size_t s2 = pool->r2_slot(i);
                std::array<ProbeJHit, 4> jh1{}, jh2{};
                std::array<ProbeWHit, 2> wh1{}, wh2{};
                size_t nj1 = 0u, nj2 = 0u, nw1 = 0u, nw2 = 0u;
                bool w1 = false, w2 = false;
                probe_circ_slot(s1, jh1, nj1, wh1, nw1, w1);
                probe_circ_slot(s2, jh2, nj2, wh2, nw2, w2);
                const bool need_pair = (w1 && w2);
                const bool need_s1 = need_pair || (nj1 > 0u) || (w1 && short_cand_cnt > 0u);
                const bool need_s2 = need_pair || (nj2 > 0u) || (w2 && short_cand_cnt > 0u);
                if (!need_s1 && !need_s2) continue;
                uint32_t ok_key = static_cast<uint32_t>(i & 0x7FFFFFFFULL);
                if (need_s1) {
                    pool->decode_slot_into(s1, b1);
                    if (nj1 > 0u) check_direct_span_from_hits(b1, jh1, nj1, tid);
                }
                if (need_s2) {
                    pool->decode_slot_into(s2, b2);
                    if (nj2 > 0u) check_direct_span_from_hits(b2, jh2, nj2, tid);
                }
                WinLoc l1{}, l2{};
                bool f1 = true, f2 = true;
                int64_t st1 = 0, en1 = 0, st2 = 0, en2 = 0;
                bool ok1 = w1 && map_win_from_hits(b1, wh1, nw1, l1, f1, st1, en1);
                bool ok2 = w2 && map_win_from_hits(b2, wh2, nw2, l2, f2, st2, en2);
                if (ok1 && short_cand_cnt > 0u) maybe_collect_jread(b1, l1, f1, st1, en1, tid, ok_key << 1);
                if (ok2 && short_cand_cnt > 0u) maybe_collect_jread(b2, l2, f2, st2, en2, tid, (ok_key << 1) | 1u);
                if (ok1 && ok2) record_circ_pair_span(b1, l1, f1, st1, en1, b2, l2, f2, st2, en2, tid);
            }
        }
    } else {
        FastqFileReader r1(fq1), r2(fq2);
        std::string s1, s2;
        size_t cnt = 0;
        while (r1.is_open() && r2.is_open()) {
            if (max_pairs > 0 && cnt >= max_pairs) break;
            if (!r1.next_seq(s1) || !r2.next_seq(s2)) break;
            handle_pair(s1, s2, 0, static_cast<uint32_t>(cnt & 0x7FFFFFFFULL));
            cnt++;
        }
    }

    // Stage 2 helper: count candidate forward junction reads spanning j_break with >=25 bp flanks and mm <= 1
    auto count_ml_direct_reads = [&](
        const std::string& jseq,
        size_t j_break,
        const std::vector<std::string>& jreads
    ) -> uint64_t {
        if (jreads.empty() || jseq.size() < 50u) return 0u;
        size_t j_lo = (j_break > 300u) ? (j_break - 300u) : 0u;
        size_t j_hi = std::min(jseq.size(), j_break + 300u);
        FlatRobinHoodMap<uint64_t, uint32_t> local_idx(1024, 0.72f);
        uint64_t curr = 0;
        int valid = 0;
        for (size_t i = j_lo; i < j_hi; ++i) {
            uint8_t b = char_to_2bit(jseq[i]);
            if (b == 0xFF) { curr = 0; valid = 0; continue; }
            curr = codec.shift_left(curr, b);
            valid++;
            if (valid >= CK) {
                uint32_t pos = static_cast<uint32_t>(i + 1u - static_cast<size_t>(CK));
                if (!local_idx.find(curr)) local_idx.set(curr, pos);
            }
        }
        uint64_t direct = 0u;
        for (const auto& jr : jreads) {
            if (jr.size() < 50u || jr.size() < static_cast<size_t>(CK)) continue;
            bool matched = false;
            std::array<int64_t, 4> tried{};
            size_t tried_n = 0u;
            for (size_t p = 0; p + static_cast<size_t>(CK) <= jr.size(); p += 15u) {
                uint64_t km = 0;
                if (!codec.encode(jr, p, km)) continue;
                const uint32_t* pos_ptr = local_idx.find(km);
                if (!pos_ptr) continue;
                int64_t r_st = static_cast<int64_t>(*pos_ptr) - static_cast<int64_t>(p);
                if (r_st < 0) continue;
                bool dup = false;
                for (size_t ti = 0u; ti < tried_n; ++ti) {
                    if (tried[ti] == r_st) { dup = true; break; }
                }
                if (dup) continue;
                if (tried_n < tried.size()) tried[tried_n++] = r_st;
                size_t ur_st = static_cast<size_t>(r_st);
                size_t ur_en = ur_st + jr.size();
                if (ur_en > jseq.size()) continue;
                if (ur_st + 25u > j_break || ur_en < j_break + 25u) continue;
                int mm = 0;
                for (size_t i = 0; i < jr.size(); ++i) {
                    if (jr[i] != jseq[ur_st + i] && ++mm > 1) break;
                }
                if (mm <= 1) {
                    matched = true;
                    break;
                }
            }
            if (matched) direct++;
        }
        return direct;
    };

    auto apply_circ_trim = [](Unitig& u, const CandCirc& cc, size_t ov_use) {
        size_t keep_len = (u.seq.size() > cc.trim_head + cc.trim_tail + ov_use)
            ? (u.seq.size() - cc.trim_head - cc.trim_tail - ov_use)
            : 0u;
        if (keep_len > 0u) {
            if (cc.trim_head > 0u) {
                u.seq = u.seq.substr(cc.trim_head, keep_len);
            } else {
                u.seq.resize(keep_len);
            }
        }
        u.is_circular = true;
    };

    size_t closed = 0;
    for (size_t ci = 0; ci < cands.size(); ++ci) {
        const auto& cc = cands[ci];
        std::vector<int64_t> all;
        size_t direct_span = 0u;
        size_t ext_fork = 0u;
        for (int t = 0; t < n_threads; ++t) {
            ext_fork += t_ext_fork[static_cast<size_t>(t)][ci];
        }
        const bool strict_repeat_guard = (cc.ovlp >= min_long_ov) && (cc.ov_shared_other || ext_fork >= 3u);
        for (int t = 0; t < n_threads; ++t) {
            const auto& v = strict_repeat_guard
                ? t_uniq_spans[static_cast<size_t>(t)][ci]
                : t_spans[static_cast<size_t>(t)][ci];
            all.insert(all.end(), v.begin(), v.end());
            direct_span += strict_repeat_guard
                ? t_full_span[static_cast<size_t>(t)][ci]
                : t_direct[static_cast<size_t>(t)][ci];
        }
        auto& u = unitigs[cc.uidx];
        size_t min_req = std::clamp(static_cast<size_t>(std::floor(0.05 * u.cov)), size_t(5), size_t(50));
        if (all.size() < min_req) {
            // 高深兜底分支补回 med 插入尺寸范围校验
            if (cc.ovlp >= min_long_ov && direct_span >= 5u && all.size() >= 3u) {
                std::sort(all.begin(), all.end());
                double med_fb = static_cast<double>(all[all.size() / 2u]);
                if (med_fb >= ins.p01 - ins.sigma && med_fb <= ins.p99 + ins.sigma) {
                    apply_circ_trim(u, cc, cc.ovlp);
                    closed++;
                }
            }
            continue;
        }
        std::sort(all.begin(), all.end());
        double med = static_cast<double>(all[all.size() / 2]);

        if (cc.ovlp >= min_long_ov) {
            bool pe_ok = (med >= ins.p01 - ins.sigma && med <= ins.p99 + ins.sigma);
            bool close_ok = (cc.ovlp >= 60u) ? (pe_ok || direct_span >= 5u) : (pe_ok && direct_span >= 3u);
            if (close_ok) {
                apply_circ_trim(u, cc, cc.ovlp);
                closed++;
            }
            continue;
        }

        // Stage 2: outward FR pre-filter (raw_span without ov subtraction), then ML over compatible ov in [0, 14]
        if (med < ins.p01 - ins.sigma || med > ins.p99 + ins.sigma + 250.0) continue;
        std::vector<JReadCand> merged_jr;
        if (cc.jslot != NO_JSLOT) {
            for (int t = 0; t < n_threads; ++t) {
                auto& src = t_jreads[static_cast<size_t>(t)][cc.jslot];
                for (auto& jr : src) merged_jr.push_back(std::move(jr));
            }
            std::sort(merged_jr.begin(), merged_jr.end(), [](const JReadCand& a, const JReadCand& b) {
                if (a.dist_to_end != b.dist_to_end) return a.dist_to_end < b.dist_to_end;
                return a.order_key < b.order_key;
            });
            if (merged_jr.size() > MAX_JREADS_PER_CONTIG) merged_jr.resize(MAX_JREADS_PER_CONTIG);
        }
        std::vector<std::string> jreads;
        if (med <= ins.p99 + ins.sigma + 20.0 && merged_jr.size() >= 5u) {
            jreads.reserve(merged_jr.size());
            for (auto& jr : merged_jr) jreads.push_back(std::move(jr.seq));

            size_t best_ov = 0u;
            uint64_t best_direct = 0u;
            uint64_t second_direct = 0u;
            const size_t max_short_ov = std::min<size_t>(14u, u.seq.size() / 4u);
            for (size_t ov = 0u; ov <= max_short_ov; ++ov) {
                if (ov > 0u && std::memcmp(u.seq.data() + (u.seq.size() - ov), u.seq.data(), ov) != 0) {
                    continue;
                }
                std::string jseq = (ov == 0u) ? (cc.tail_win + cc.head_win) : (cc.tail_win + cc.head_win.substr(ov));
                uint64_t d = count_ml_direct_reads(jseq, cc.tail_win.size(), jreads);
                if (d > best_direct) {
                    second_direct = best_direct;
                    best_direct = d;
                    best_ov = ov;
                } else if (d > second_direct) {
                    second_direct = d;
                }
            }
            double med_adj = med - static_cast<double>(best_ov);
            double z_diff = (static_cast<double>(best_direct) - static_cast<double>(second_direct)) /
                std::sqrt(std::max(1.0, static_cast<double>(best_direct + second_direct)));
            if (best_direct >= 5u &&
                z_diff >= 2.0 &&
                med_adj >= ins.p01 - ins.sigma &&
                med_adj <= ins.p99 + ins.sigma) {
                apply_circ_trim(u, cc, best_ov);
                closed++;
                continue;
            }
        } else {
            jreads.reserve(merged_jr.size());
            for (auto& jr : merged_jr) jreads.push_back(std::move(jr.seq));
        }

        // Stage 3: local mini-dBG (k=31 -> 25) seam reassembly for contigs with stable outward FR pairs
        // across positive gaps (1..300 bp) or terminal low-coverage false tails (>15 bp).
        // When a false tail (>15 bp) breaks verify_win_mm on overhang reads, re-collect local reads via
        // safe interior tail/head 25-mer anchors (offset 60..450 bp inward) directly from the read pool.
        if (!cc.ov_shared_other && ext_fork < 3u &&
            all.size() >= std::max<size_t>(5u, min_req) &&
            med >= ins.p01 - ins.sigma &&
            med <= ins.p99 + ins.sigma + 250.0) {
            std::vector<std::string> s3_reads = jreads;
            if (use_pool && cc.tail_win.size() > 160u && cc.head_win.size() > 160u) {
                FlatRobinHoodMap<uint64_t, uint8_t> anc_idx(2048, 0.72f);
                auto index_anchor_band = [&](const std::string& w, size_t off, size_t len, uint8_t tag) {
                    if (off >= w.size()) return;
                    const size_t end = std::min(w.size(), off + len);
                    uint64_t km = 0ULL;
                    int v = 0;
                    for (size_t i = off; i < end; ++i) {
                        uint8_t b = char_to_2bit(w[i]);
                        if (b == 0xFFu) { km = 0ULL; v = 0; continue; }
                        km = codec.shift_left(km, b);
                        if (++v >= CK) {
                            uint64_t rc = codec.rev_comp(km);
                            anc_idx.set((km < rc) ? km : rc, tag);
                        }
                    }
                };
                const size_t tw_sz = cc.tail_win.size();
                const size_t tail_band_off = (tw_sz > 460u) ? (tw_sz - 460u) : 0u;
                const size_t tail_band_len = (tw_sz > 60u) ? (tw_sz - 60u - tail_band_off) : 0u;
                index_anchor_band(cc.tail_win, tail_band_off, tail_band_len, 1u);
                index_anchor_band(cc.head_win, 60u, 400u, 2u);

                const size_t np_s3 = pool->pair_count();
                std::vector<std::vector<std::string>> t_s3(static_cast<size_t>(n_threads));
                #pragma omp parallel num_threads(n_threads)
                {
                    int tid = omp_get_thread_num();
                    auto& out_r = t_s3[static_cast<size_t>(tid)];
                    std::string buf;
                    #pragma omp for schedule(static, 2048)
                    for (size_t pi = 0; pi < np_s3; ++pi) {
                        if (out_r.size() >= 1000u) continue;
                        for (int side = 0; side < 2; ++side) {
                            size_t sl = (side == 0) ? pool->r1_slot(pi) : pool->r2_slot(pi);
                            size_t rl = pool->seq_len(sl);
                            if (rl < static_cast<size_t>(CK)) continue;
                            const uint64_t* n_lo = nullptr;
                            const uint64_t* n_hi = nullptr;
                            pool->slot_n_range(sl, n_lo, n_hi);
                            uint8_t hit_tag = 0u;
                            for (size_t p = 0u; p + static_cast<size_t>(CK) <= rl; p += 15u) {
                                uint64_t km = 0ULL;
                                if (!pool->encode_kmer_2bit(sl, p, CK, n_lo, n_hi, km)) continue;
                                uint64_t rc = codec.rev_comp(km);
                                if (const uint8_t* tp = anc_idx.find((km < rc) ? km : rc)) {
                                    hit_tag = *tp;
                                    break;
                                }
                            }
                            if (hit_tag != 0u) {
                                pool->decode_slot_into(sl, buf);
                                if (!buf.empty()) {
                                    out_r.push_back(buf);
                                    out_r.push_back(rev_comp_str(buf));
                                }
                                size_t msl = (side == 0) ? pool->r2_slot(pi) : pool->r1_slot(pi);
                                pool->decode_slot_into(msl, buf);
                                if (!buf.empty()) {
                                    out_r.push_back(buf);
                                    out_r.push_back(rev_comp_str(buf));
                                }
                            }
                        }
                    }
                }
                s3_reads.clear();
                for (int t = 0; t < n_threads; ++t) {
                    for (auto& r : t_s3[static_cast<size_t>(t)]) {
                        if (s3_reads.size() >= 2500u) break;
                        s3_reads.push_back(std::move(r));
                    }
                }
            }
            if (s3_reads.size() >= 6u) {
            auto try_stage3_k = [&](int kl, size_t& out_back_t, size_t& out_back_h, std::string& out_gap) -> bool {
                KmerCodec<uint64_t> lcodec(kl);
                FlatRobinHoodMap<uint64_t, uint32_t> ktab(1024, 0.70f);
                auto add_k = [&](const std::string& s) {
                    if (s.size() < static_cast<size_t>(kl)) return;
                    uint64_t km = 0ULL;
                    int v = 0;
                    for (char ch : s) {
                        uint8_t b = char_to_2bit(ch);
                        if (b == 0xFFu) { km = 0ULL; v = 0; continue; }
                        km = lcodec.shift_left(km, b);
                        if (++v >= kl) ktab.add_sat_capped(km, 1u, 10000u);
                    }
                };
                for (const auto& jr : s3_reads) {
                    add_k(jr);
                }
                const size_t max_bt = std::min<size_t>(60u, cc.tail_win.size() > static_cast<size_t>(kl + 20) ? 60u : 0u);
                const size_t max_bh = std::min<size_t>(60u, cc.head_win.size() > static_cast<size_t>(kl + 20) ? 60u : 0u);
                if (max_bt == 0u || max_bh == 0u) return false;
                auto kmer_cov = [&](const std::string& s, size_t pos, uint64_t& km_out) -> uint32_t {
                    if (!lcodec.encode(s, pos, km_out)) return 0u;
                    const uint32_t* p = ktab.find(km_out);
                    return p ? *p : 0u;
                };
                uint64_t start_km = 0ULL, goal_km = 0ULL;
                size_t bt = max_bt + 1u, bh = max_bh + 1u;
                for (size_t t_off = 0u; t_off <= max_bt; ++t_off) {
                    uint64_t km = 0ULL;
                    if (kmer_cov(cc.tail_win, cc.tail_win.size() - static_cast<size_t>(kl) - t_off, km) >= 3u) {
                        start_km = km;
                        bt = t_off;
                        break;
                    }
                }
                for (size_t h_off = 0u; h_off <= max_bh; ++h_off) {
                    uint64_t km = 0ULL;
                    if (kmer_cov(cc.head_win, h_off, km) >= 3u) {
                        goal_km = km;
                        bh = h_off;
                        break;
                    }
                }
                if (bt > max_bt || bh > max_bh || start_km == goal_km) return false;

                struct S3State {
                    uint32_t min_cov = 0u;
                    int dist = 0;
                    uint64_t km = 0ULL;
                    bool operator<(const S3State& o) const noexcept {
                        if (min_cov != o.min_cov) return min_cov < o.min_cov;
                        return dist > o.dist;
                    }
                };
                std::priority_queue<S3State> pq;
                std::unordered_map<uint64_t, uint32_t> best_cov;
                std::unordered_map<uint64_t, int> best_dist;
                std::unordered_map<uint64_t, std::pair<uint64_t, char>> parent;
                constexpr int MAX_STEPS = 420;
                constexpr size_t MAX_STATES = 6000u;
                best_cov[start_km] = UINT32_MAX;
                best_dist[start_km] = 0;
                pq.push({UINT32_MAX, 0, start_km});
                int goal_found = 0;
                uint32_t best_gcov = 0u, sec_gcov = 0u;
                int best_gdist = MAX_STEPS + 1;
                std::pair<uint64_t, char> gparent{0ULL, 'A'};
                size_t popped = 0u;
                while (!pq.empty() && popped < MAX_STATES) {
                    S3State st = pq.top();
                    pq.pop();
                    auto ic = best_cov.find(st.km);
                    auto id = best_dist.find(st.km);
                    if (ic == best_cov.end() || id == best_dist.end()) continue;
                    if (st.min_cov < ic->second || (st.min_cov == ic->second && st.dist > id->second)) continue;
                    if (goal_found >= 1 && static_cast<double>(st.min_cov) < 0.35 * static_cast<double>(best_gcov)) break;
                    popped++;
                    if (st.dist >= MAX_STEPS) continue;
                    for (uint8_t b = 0u; b < 4u; ++b) {
                        uint64_t nxt = lcodec.shift_left(st.km, b);
                        const uint32_t* cp = ktab.find(nxt);
                        if (!cp || *cp < 2u) continue;
                        uint32_t cc_cov = (nxt == goal_km)
                            ? ((st.min_cov == UINT32_MAX) ? *cp : st.min_cov)
                            : std::min(st.min_cov, *cp);
                        int cd = st.dist + 1;
                        if (nxt == goal_km) {
                            if (goal_found == 0) {
                                goal_found = 1; best_gcov = cc_cov; best_gdist = cd; gparent = {st.km, bit2_to_char(b)};
                            } else if (cc_cov > best_gcov || (cc_cov == best_gcov && cd < best_gdist)) {
                                if (st.km != gparent.first) { sec_gcov = std::max(sec_gcov, best_gcov); goal_found = 2; }
                                best_gcov = cc_cov; best_gdist = cd; gparent = {st.km, bit2_to_char(b)};
                            } else if (st.km != gparent.first) {
                                sec_gcov = std::max(sec_gcov, cc_cov); goal_found = 2;
                            }
                            continue;
                        }
                        auto nc = best_cov.find(nxt);
                        if (nc != best_cov.end() && (cc_cov < nc->second || (cc_cov == nc->second && cd >= best_dist[nxt]))) continue;
                        best_cov[nxt] = cc_cov;
                        best_dist[nxt] = cd;
                        parent[nxt] = {st.km, bit2_to_char(b)};
                        pq.push({cc_cov, cd, nxt});
                    }
                }
                if (goal_found == 0 || best_gcov < 3u) return false;
                if (goal_found >= 2 && static_cast<double>(sec_gcov) >= 0.35 * static_cast<double>(best_gcov)) return false;
                std::string walk;
                walk.push_back(gparent.second);
                uint64_t cur = gparent.first;
                int tr = 0;
                while (cur != start_km) {
                    if (++tr > MAX_STEPS + 5) return false;
                    auto it = parent.find(cur);
                    if (it == parent.end()) return false;
                    walk.push_back(it->second.second);
                    cur = it->second.first;
                }
                std::reverse(walk.begin(), walk.end());
                if (walk.size() < static_cast<size_t>(kl)) return false;
                out_back_t = bt;
                out_back_h = bh;
                out_gap = walk.substr(0u, walk.size() - static_cast<size_t>(kl));
                return true;
            };
            size_t bt_use = 0u, bh_use = 0u;
            std::string gap_seq;
            if (try_stage3_k(31, bt_use, bh_use, gap_seq) || try_stage3_k(25, bt_use, bh_use, gap_seq)) {
                const size_t total_trim_h = cc.trim_head + bh_use;
                const size_t total_trim_t = cc.trim_tail + bt_use;
                if (u.seq.size() > total_trim_h + total_trim_t + 200u) {
                    const size_t core_l = u.seq.size() - total_trim_h - total_trim_t;
                    u.seq = u.seq.substr(total_trim_h, core_l) + gap_seq;
                    u.is_circular = true;
                    closed++;
                }
            }
            }
        }
    }
    return closed;
}

GapScaffoldReport scaffold_contigs_with_pe_gaps(
    const std::vector<Unitig>& contigs,
    const ReadPairPool* pool,
    const std::string& fq1,
    const std::string& fq2,
    size_t max_pairs,
    int threads,
    const InsertDist& ins,
    const std::string& mode,
    std::vector<Unitig>& out_scaffolds
) {
    GapScaffoldReport rep;
    rep.contigs_before = contigs.size();
    out_scaffolds.clear();
    out_scaffolds.reserve(contigs.size());
    if (contigs.empty()) return rep;

    const bool use_pool = (pool != nullptr && pool->loaded && pool->has_r2 && pool->pair_count() > 0);
    const bool has_r2 = use_pool || (!fq2.empty() && fq2 != "-");
    if (!has_r2) {
        out_scaffolds = contigs;
        rep.scaffolds_after = out_scaffolds.size();
        return rep;
    }

    const bool is_meta = (mode == "metagenome" || mode == "meta");
    const double cov_lo = is_meta ? 0.50 : 0.33;
    const double cov_hi = is_meta ? 2.00 : 3.00;
    constexpr size_t MIN_SCAF_CONTIG = 500u;
    constexpr int SK = 25;
    const size_t win_len = std::clamp<size_t>(
        static_cast<size_t>(std::ceil(ins.p99 + 2.5 * ins.sigma)), 1000u, 8000u
    );
    const double max_gap_cap = std::max(2000.0, ins.p99);
    const double min_gap_cap = -std::max(200.0, 2.0 * ins.sigma);
    const double max_mad = std::max(150.0, 2.0 * ins.sigma);

    // Select eligible linear contigs (>= 500 bp); pass circular & short contigs straight through
    std::vector<size_t> elig;
    std::vector<uint8_t> is_elig(contigs.size(), 0u);
    for (size_t i = 0; i < contigs.size(); ++i) {
        if (contigs[i].active && !contigs[i].is_circular && contigs[i].seq.size() >= MIN_SCAF_CONTIG) {
            is_elig[i] = 1u;
            elig.push_back(i);
        }
    }
    if (elig.size() < 2u) {
        out_scaffolds = contigs;
        rep.scaffolds_after = out_scaffolds.size();
        return rep;
    }

    // Build unique 25-mer end index (head & tail windows of eligible contigs) using unified global contig coordinates
    KmerCodec<uint64_t> codec(SK);
    struct EndSeed {
        uint32_t eidx = 0;
        uint32_t g_pos = 0; // unified global coordinate on contigs[elig[eidx]].seq
        uint8_t is_rc = 0;
    };
    static constexpr uint32_t DUP_MARK = UINT32_MAX;
    FlatRobinHoodMap<uint64_t, EndSeed> eidx_map(8192, 0.72f);

    auto index_win = [&](uint32_t ei, const std::string& s, size_t off, size_t len) {
        if (len < static_cast<size_t>(SK)) return;
        uint64_t curr = 0, rc = 0;
        int valid = 0;
        for (size_t i = 0; i < len; ++i) {
            uint8_t b = char_to_2bit(s[off + i]);
            if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
            if (valid < SK) {
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid < SK) continue;
                rc = codec.rev_comp(curr);
            } else {
                codec.shift_left_pair(curr, rc, b);
            }
            uint64_t ck = (curr < rc) ? curr : rc;
            uint8_t irc = (curr < rc) ? 0u : 1u;
            uint32_t gp = static_cast<uint32_t>(off + i + 1u - static_cast<size_t>(SK));
            EndSeed* ptr = eidx_map.find(ck);
            if (!ptr) eidx_map.set(ck, EndSeed{ei, gp, irc});
            else ptr->eidx = DUP_MARK;
        }
    };
    auto mask_non_end_region = [&](const std::string& s, size_t off, size_t len) {
        if (len < static_cast<size_t>(SK)) return;
        uint64_t curr = 0, rc = 0;
        int valid = 0;
        for (size_t i = 0; i < len; ++i) {
            uint8_t b = char_to_2bit(s[off + i]);
            if (b == 0xFF) { curr = 0; rc = 0; valid = 0; continue; }
            if (valid < SK) {
                curr = codec.shift_left(curr, b);
                valid++;
                if (valid < SK) continue;
                rc = codec.rev_comp(curr);
            } else {
                codec.shift_left_pair(curr, rc, b);
            }
            uint64_t ck = (curr < rc) ? curr : rc;
            EndSeed* ptr = eidx_map.find(ck);
            if (ptr != nullptr) ptr->eidx = DUP_MARK;
        }
    };
    for (uint32_t ei = 0; ei < static_cast<uint32_t>(elig.size()); ++ei) {
        const std::string& s = contigs[elig[ei]].seq;
        size_t w = std::min(s.size(), win_len);
        if (w * 2u <= s.size()) {
            index_win(ei, s, 0u, w);
            index_win(ei, s, s.size() - w, w);
        } else {
            // Contig shorter than 2*win_len: index full sequence once in unified coordinates (no midpoint split loss)
            index_win(ei, s, 0u, s.size());
        }
    }
    // Genome-wide repeat masking: any 25-mer appearing in short (<500 bp) contigs, circular contigs,
    // or interior regions of eligible contigs cannot serve as a unique scaffolding anchor.
    for (size_t i = 0; i < contigs.size(); ++i) {
        if (!contigs[i].active) continue;
        const std::string& s = contigs[i].seq;
        if (!is_elig[i]) {
            mask_non_end_region(s, 0u, s.size());
        } else if (s.size() > 2u * win_len) {
            const size_t sk_u = static_cast<size_t>(SK);
            const size_t int_start = (win_len >= sk_u) ? (win_len - sk_u + 1u) : 0u;
            const size_t int_end = std::min(s.size(), s.size() - win_len + sk_u - 1u);
            if (int_end > int_start && (int_end - int_start) >= sk_u) {
                mask_non_end_region(s, int_start, int_end - int_start);
            }
        }
    }

    auto map_end = [&](std::string_view sv, uint32_t& out_ei, bool& out_fwd, double& out_dist_to_end) -> bool {
        if (sv.size() < static_cast<size_t>(SK) + 8u) return false;
        struct Vote { uint32_t ei; uint8_t fwd; int64_t g_st; int hits; };
        Vote vs[4]{};
        size_t nv = 0u;
        const size_t max_p = sv.size() - static_cast<size_t>(SK);
        const size_t step = (max_p > 0u) ? std::max<size_t>(1u, max_p / 7u) : 1u;
        auto probe = [&](size_t p) {
            uint64_t km = 0;
            if (!codec.encode(sv, p, km)) return;
            uint64_t rc = codec.rev_comp(km);
            uint64_t ck = (km < rc) ? km : rc;
            uint8_t r_rc = (km < rc) ? 0u : 1u;
            const EndSeed* sp = eidx_map.find(ck);
            if (!sp || sp->eidx == DUP_MARK) return;
            bool fwd = (r_rc == sp->is_rc);
            int64_t g_st = fwd
                ? (static_cast<int64_t>(sp->g_pos) - static_cast<int64_t>(p))
                : (static_cast<int64_t>(sp->g_pos + static_cast<uint32_t>(SK) + p) - static_cast<int64_t>(sv.size()));
            for (size_t i = 0; i < nv; ++i) {
                if (vs[i].ei == sp->eidx && vs[i].fwd == (fwd ? 1u : 0u) && vs[i].g_st == g_st) {
                    vs[i].hits++;
                    return;
                }
            }
            if (nv < 4u) vs[nv++] = Vote{sp->eidx, static_cast<uint8_t>(fwd ? 1u : 0u), g_st, 1};
        };
        for (size_t p = 0; p <= max_p; p += step) probe(p);
        if (max_p > 0u && (max_p % step) != 0u) probe(max_p);
        if (nv != 1u || vs[0].hits < 2) return false;
        const auto& v = vs[0];
        const std::string& cseq = contigs[elig[v.ei]].seq;
        const int64_t g_st = v.g_st;
        if (g_st < 0 || static_cast<size_t>(g_st) + sv.size() > cseq.size()) return false;
        int mm = 0;
        bool fwd = (v.fwd != 0u);
        for (size_t i = 0; i < sv.size(); ++i) {
            char rb = fwd ? sv[i] : BidirectedUnitigGraph::comp_base_char(sv[sv.size() - 1u - i]);
            if (rb != cseq[static_cast<size_t>(g_st) + i] && ++mm > 1) return false;
        }
        out_ei = v.ei;
        out_fwd = fwd;
        // Outward distance from read's 5' end to the contig exit end it faces
        out_dist_to_end = fwd
            ? static_cast<double>(cseq.size() - static_cast<size_t>(g_st))
            : static_cast<double>(static_cast<size_t>(g_st) + sv.size());
        return true;
    };

    const int n_threads = std::max(1, threads);
    auto okey = [](uint32_t ei, uint8_t dir) noexcept -> uint64_t {
        return (static_cast<uint64_t>(ei) << 1) | static_cast<uint64_t>(dir);
    };
    auto make_lkey = [](uint64_t a, uint64_t b) noexcept -> uint64_t {
        return (a << 32) | b;
    };
    std::vector<std::unordered_map<uint64_t, std::vector<double>>> t_gaps(static_cast<size_t>(n_threads));

    auto record_pair = [&](std::string_view s1, std::string_view s2, int tid) {
        uint32_t e1 = 0, e2 = 0;
        bool f1 = true, f2 = true;
        double d1 = 0.0, d2 = 0.0;
        if (!map_end(s1, e1, f1, d1) || !map_end(s2, e2, f2, d2)) return;
        if (e1 == e2) return;
        // Orient read1 facing outward (dir1 = f1 ? 0 : 1) and rc(read2) entering B (dir2 = f2 ? 1 : 0)
        uint8_t dir1 = f1 ? 0u : 1u;
        uint8_t dir2 = f2 ? 1u : 0u;
        double gap = ins.mu - (d1 + d2);
        if (gap < min_gap_cap || gap > max_gap_cap) return;
        auto& mp = t_gaps[static_cast<size_t>(tid)];
        uint64_t k1 = okey(e1, dir1);
        uint64_t k2 = okey(e2, dir2);
        uint64_t k1r = okey(e1, dir1 ^ 1u);
        uint64_t k2r = okey(e2, dir2 ^ 1u);
        mp[make_lkey(k1, k2)].push_back(gap);
        mp[make_lkey(k2r, k1r)].push_back(gap);
    };

    if (use_pool) {
        const size_t np = pool->pair_count();
        auto probe_scaf_slot = [&](size_t slot) -> bool {
            const size_t rlen = pool->seq_len(slot);
            if (rlen < static_cast<size_t>(SK) + 8u) return false;
            const uint64_t* n_lo = nullptr;
            const uint64_t* n_hi = nullptr;
            pool->slot_n_range(slot, n_lo, n_hi);
            const size_t max_p = rlen - static_cast<size_t>(SK);
            const size_t step = (max_p > 0u) ? std::max<size_t>(1u, max_p / 7u) : 1u;
            int hits = 0;
            auto check_p = [&](size_t p) -> bool {
                uint64_t km = 0;
                if (!pool->encode_kmer_2bit(slot, p, SK, n_lo, n_hi, km)) return false;
                uint64_t rc = codec.rev_comp(km);
                uint64_t ck = (km < rc) ? km : rc;
                const EndSeed* sp = eidx_map.find(ck);
                if (sp != nullptr && sp->eidx != DUP_MARK) {
                    if (++hits >= 2) return true;
                }
                return false;
            };
            for (size_t p = 0u; p <= max_p; p += step) {
                if (check_p(p)) return true;
            }
            if (max_p > 0u && (max_p % step) != 0u) {
                if (check_p(max_p)) return true;
            }
            return false;
        };

        #pragma omp parallel num_threads(n_threads)
        {
            int tid = omp_get_thread_num();
            std::string b1, b2;
            #pragma omp for schedule(static, 1024)
            for (size_t i = 0; i < np; ++i) {
                const size_t s1 = pool->r1_slot(i);
                const size_t s2 = pool->r2_slot(i);
                if (!probe_scaf_slot(s1) || !probe_scaf_slot(s2)) continue;
                pool->decode_slot_into(s1, b1);
                pool->decode_slot_into(s2, b2);
                record_pair(b1, b2, tid);
            }
        }
    } else {
        FastqFileReader r1(fq1), r2(fq2);
        std::string s1, s2;
        size_t cnt = 0;
        while (r1.is_open() && r2.is_open()) {
            if (max_pairs > 0 && cnt >= max_pairs) break;
            if (!r1.next_seq(s1) || !r2.next_seq(s2)) break;
            record_pair(s1, s2, 0);
            cnt++;
        }
    }

    // Aggregate directed links
    std::unordered_map<uint64_t, std::vector<double>> all_gaps;
    for (auto& mp : t_gaps) {
        for (auto& kv : mp) {
            auto& dst = all_gaps[kv.first];
            dst.insert(dst.end(), kv.second.begin(), kv.second.end());
        }
    }

    struct ScafLink {
        uint64_t src = 0;
        uint64_t dst = 0;
        size_t support = 0;
        double med_gap = 0.0;
    };
    std::unordered_map<uint64_t, std::vector<ScafLink>> out_links;
    for (auto& kv : all_gaps) {
        uint64_t src = kv.first >> 32;
        uint64_t dst = kv.first & 0xFFFFFFFFULL;
        uint32_t e_a = static_cast<uint32_t>(src >> 1);
        uint32_t e_b = static_cast<uint32_t>(dst >> 1);
        auto& gv = kv.second;
        double cov_a = contigs[elig[e_a]].cov;
        double cov_b = contigs[elig[e_b]].cov;
        if (cov_a > 0.0 && cov_b > 0.0) {
            double r = cov_a / cov_b;
            if (r < cov_lo || r > cov_hi) continue;
        }
        size_t min_sup = static_cast<size_t>(std::clamp(
            static_cast<int>(std::ceil(0.08 * std::min(cov_a, cov_b))), 5, 15
        ));
        if (gv.size() < min_sup) continue;
        std::sort(gv.begin(), gv.end());
        double med = gv[gv.size() / 2u];
        std::vector<double> devs;
        devs.reserve(gv.size());
        for (double x : gv) devs.push_back(std::fabs(x - med));
        std::sort(devs.begin(), devs.end());
        double mad = devs[devs.size() / 2u];
        if (mad > max_mad) continue;
        out_links[src].push_back(ScafLink{src, dst, gv.size(), med});
    }

    // Keep only reciprocal unique best links (best >= 3 * second on both ends)
    auto find_unique_best = [&](uint64_t node, uint64_t& out_dst, ScafLink& out_lk) -> bool {
        auto it = out_links.find(node);
        if (it == out_links.end() || it->second.empty()) return false;
        const auto& v = it->second;
        size_t best_i = 0, best_s = 0, sec_s = 0;
        for (size_t i = 0; i < v.size(); ++i) {
            if (v[i].support > best_s) { sec_s = best_s; best_s = v[i].support; best_i = i; }
            else if (v[i].support > sec_s) { sec_s = v[i].support; }
        }
        if (best_s < 3u * sec_s) return false;
        out_dst = v[best_i].dst;
        out_lk = v[best_i];
        return true;
    };

    std::vector<ScafLink> recip;
    for (const auto& kv : out_links) {
        uint64_t src = kv.first;
        uint64_t dst = 0, back_dst = 0;
        ScafLink lk{}, blk{};
        if (!find_unique_best(src, dst, lk)) continue;
        if (!find_unique_best(dst ^ 1ULL, back_dst, blk)) continue;
        if (back_dst != (src ^ 1ULL)) continue;
        if (src < (dst ^ 1ULL)) recip.push_back(lk);
    }
    std::sort(recip.begin(), recip.end(), [](const ScafLink& a, const ScafLink& b) {
        if (a.support != b.support) return a.support > b.support;
        return a.src < b.src;
    });

    // Acyclic chain linking using union-find on eligible contig indices
    const size_t ne = elig.size();
    std::vector<uint32_t> uf(ne);
    for (size_t i = 0; i < ne; ++i) uf[i] = static_cast<uint32_t>(i);
    std::function<uint32_t(uint32_t)> find_uf = [&](uint32_t x) -> uint32_t {
        while (uf[x] != x) { uf[x] = uf[uf[x]]; x = uf[x]; }
        return x;
    };

    std::unordered_map<uint64_t, std::pair<uint64_t, double>> next_edge;
    std::unordered_map<uint64_t, std::pair<uint64_t, double>> prev_edge;
    for (const auto& lk : recip) {
        if (next_edge.count(lk.src) || prev_edge.count(lk.dst)) continue;
        if (prev_edge.count(lk.src ^ 1ULL) || next_edge.count(lk.dst ^ 1ULL)) continue;
        uint32_t ea = static_cast<uint32_t>(lk.src >> 1);
        uint32_t eb = static_cast<uint32_t>(lk.dst >> 1);
        uint32_t ra = find_uf(ea), rb = find_uf(eb);
        if (ra == rb) continue;
        uf[ra] = rb;
        next_edge[lk.src] = {lk.dst, lk.med_gap};
        prev_edge[lk.dst] = {lk.src, lk.med_gap};
        next_edge[lk.dst ^ 1ULL] = {lk.src ^ 1ULL, lk.med_gap};
        prev_edge[lk.src ^ 1ULL] = {lk.dst ^ 1ULL, lk.med_gap};
        rep.joins++;
    }

    auto orient_contig = [&](uint32_t ei, uint8_t dir) -> std::string {
        const std::string& s = contigs[elig[ei]].seq;
        return (dir == 0u) ? s : rev_comp_str(s);
    };

    std::vector<uint8_t> emitted(ne, 0u);
    for (uint32_t ei = 0; ei < static_cast<uint32_t>(ne); ++ei) {
        if (emitted[ei]) continue;
        // Pick start end with no predecessor (try dir=0 then dir=1)
        uint64_t cur = okey(ei, 0u);
        if (prev_edge.count(cur)) {
            uint64_t alt = okey(ei, 1u);
            if (!prev_edge.count(alt)) cur = alt;
            else continue; // interior node; will be emitted from its chain head
        }
        std::string seq = orient_contig(static_cast<uint32_t>(cur >> 1), static_cast<uint8_t>(cur & 1ULL));
        double wsum = static_cast<double>(seq.size());
        double cwsum = contigs[elig[cur >> 1]].cov * wsum;
        emitted[cur >> 1] = 1u;

        while (true) {
            auto it = next_edge.find(cur);
            if (it == next_edge.end()) break;
            uint64_t nxt = it->second.first;
            double mgap = it->second.second;
            uint32_t n_ei = static_cast<uint32_t>(nxt >> 1);
            if (emitted[n_ei]) break;
            std::string nseq = orient_contig(n_ei, static_cast<uint8_t>(nxt & 1ULL));
            size_t ov = 0u;
            if (mgap <= 10.0) {
                const double ov_tol = std::max(80.0, 2.5 * ins.sigma);
                size_t max_ov = std::min<size_t>({static_cast<size_t>(200), seq.size(), nseq.size()});
                for (size_t cand = max_ov; cand >= 15u; --cand) {
                    if (std::fabs(static_cast<double>(cand) + mgap) > ov_tol) continue;
                    if (std::memcmp(seq.data() + seq.size() - cand, nseq.data(), cand) == 0) {
                        ov = cand;
                        break;
                    }
                }
            }
            if (ov >= 15u) {
                seq.append(nseq.data() + ov, nseq.size() - ov);
            } else {
                size_t n_len = ins.estimated
                    ? static_cast<size_t>(std::clamp(std::llround(mgap), 10LL, static_cast<long long>(max_gap_cap)))
                    : 100u;
                seq.append(n_len, 'N');
                rep.total_n_bases += n_len;
                seq.append(nseq);
            }
            double nw = static_cast<double>(nseq.size());
            wsum += nw;
            cwsum += contigs[elig[n_ei]].cov * nw;
            emitted[n_ei] = 1u;
            cur = nxt;
        }
        Unitig su;
        su.id = static_cast<uint32_t>(out_scaffolds.size());
        su.seq = std::move(seq);
        su.cov = (wsum > 0.0) ? (cwsum / wsum) : contigs[elig[ei]].cov;
        su.is_circular = false;
        su.active = true;
        out_scaffolds.push_back(std::move(su));
    }

    // Preserve all non-eligible (circular or short) contigs unchanged
    for (size_t i = 0; i < contigs.size(); ++i) {
        if (is_elig[i]) continue;
        Unitig u = contigs[i];
        u.id = static_cast<uint32_t>(out_scaffolds.size());
        out_scaffolds.push_back(std::move(u));
    }
    rep.scaffolds_after = out_scaffolds.size();
    return rep;
}

} // namespace ngcs_v2
