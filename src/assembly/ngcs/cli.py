# -*- coding: utf-8 -*-
# NGCS Command-Line Interface (CLI) Entrypoint

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

# 兼容直接脚本运行与 python -m src.assembly.ngcs.cli 两种方式
_REPO_ROOT = str(Path(__file__).resolve().parents[3])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.assembly.ngcs.pipeline import NGCSAssembler  # noqa: E402
from src.assembly.ngcs.utils.depth_estimator import compute_assembly_summary  # noqa: E402
from src.assembly.ngcs.utils.evaluate import circular_shift_align, load_gold_standards  # noqa: E402

def read_fasta_contigs(fasta_path: str):
    """Parses FASTA file into a list of (header, sequence) tuples."""
    contigs = []
    if not os.path.exists(fasta_path):
        return contigs
    with open(fasta_path, 'r', encoding='utf-8', errors='ignore') as f:
        cur_h, cur_s = "", []
        for raw_line in f:
            line = raw_line.strip()
            if line.startswith('>'):
                if cur_h and cur_s:
                    contigs.append((cur_h, ''.join(cur_s)))
                cur_h = line[1:]
                cur_s = []
            else:
                cur_s.append(line)
        if cur_h and cur_s:
            contigs.append((cur_h, ''.join(cur_s)))
    return contigs

def evaluate_against_gold(contigs, gold_path: str, report_path: Optional[str] = None, title: Optional[str] = None):
    """Evaluates assembled contigs against gold standard references."""
    gold_dict = load_gold_standards(gold_path)
    if not gold_dict:
        print(f"\n  [WARNING] No gold standard FASTA found at: {gold_path}")
        return []

    eval_results = []
    header_title = title if title else f"BENCHMARK EVALUATION vs {gold_path}"
    print("\n" + "="*80)
    print(f"  {header_title}")
    print("="*80)
    print(f"  {'Gold Reference':<40} | {'Gold bp':<8} | {'Identity %':<10} | {'LenRec %':<9} | {'Status'}")
    print("  " + "-"*76)
    
    for g_info in gold_dict.values():
        g_name = g_info['name']
        g_seq = g_info['sequence']
        best_match, best_id, best_m = None, -1.0, None
        for c_item in contigs:
            if isinstance(c_item, dict):
                c_hdr = c_item.get('name', 'contig')
                c_seq = c_item.get('sequence', '')
            else:
                c_hdr, c_seq = c_item
            m = circular_shift_align(c_seq, g_seq)
            ident = float(m.get('identity_percent', 0.0))
            if ident > best_id:
                best_id = ident
                best_match = c_hdr
                best_m = m
        eval_results.append({
            "gold_name": g_name,
            "gold_len": len(g_seq),
            "matched_contig": best_match,
            "metrics": best_m
        })
        if best_m is not None:
            ident_val = float(best_m.get('identity_percent', 0.0))
            len_rec_val = float(best_m.get('length_recovery_percent', 0.0))
            status = "Q40 PASS" if ident_val >= 99.8 else ("Q30 PASS" if ident_val >= 99.0 else "FAIL")
            print(f"  {g_name[:40]:<40} | {len(g_seq):<8} | {ident_val:>9.4f}% | {len_rec_val:>8.2f}% | {status}")
        else:
            print(f"  {g_name[:40]:<40} | {len(g_seq):<8} |      N/A |      N/A | NO_MATCH")
        
    print("="*80 + "\n")
    if report_path:
        os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
        with open(report_path, 'w', encoding='utf-8') as f_r:
            json.dump(eval_results, f_r, indent=2, ensure_ascii=False)
        print(f"  Evaluation Report Saved: {report_path}")
    return eval_results

def _pick_existing_fq(*cands: Optional[str]) -> Optional[str]:
    """按优先级选取第一个存在的 FASTQ 路径，均不存在时回退首个非空候选。"""
    for cand in cands:
        if cand and cand != "-" and os.path.exists(cand):
            return cand
    for cand in cands:
        if cand and cand != "-":
            return cand
    return None


def _estimate_fastq_n50_and_bp(fq_path: str) -> tuple[int, float]:
    """流式估算 FASTQ/FASTQ.GZ 的总碱基数与读长 N50，供混合组装策略路由使用。"""
    if not fq_path or not os.path.exists(fq_path):
        return 0, 0.0
    import gzip

    opener = gzip.open if fq_path.endswith(".gz") else open
    lengths: list[int] = []
    total_bp = 0
    try:
        with opener(fq_path, "rt", encoding="utf-8", errors="ignore") as fh:
            while True:
                hdr = fh.readline()
                if not hdr:
                    break
                seq = fh.readline().strip()
                fh.readline()
                fh.readline()
                if (hdr.startswith("@") or hdr.startswith(">")) and seq:
                    slen = len(seq)
                    lengths.append(slen)
                    total_bp += slen
    except OSError:
        return 0, 0.0
    if not lengths or total_bp <= 0:
        return 0, 0.0
    lengths.sort(reverse=True)
    half = total_bp * 0.5
    acc = 0
    n50 = float(lengths[0])
    for slen in lengths:
        acc += slen
        if acc >= half:
            n50 = float(slen)
            break
    return total_bp, n50


def _estimate_fasta_total_bp(fa_path: str) -> int:
    """快速统计 FASTA 序列总碱基数作为初估基因组规模。"""
    if not fa_path or not os.path.exists(fa_path):
        return 0
    total = 0
    try:
        with open(fa_path, "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                s = line.strip()
                if s and not s.startswith(">"):
                    total += len(s)
    except OSError:
        return 0
    return total


def main():
    import random
    import numpy as np
    random.seed(42)
    np.random.seed(42)

    parser = argparse.ArgumentParser(
        prog="ngcs",
        description="Neural Genome Coordinate System (NGCS) - Unified Long-Read Genome Assembler"
    )
    subparsers = parser.add_subparsers(dest="command", help="Sub-commands")
    
    # Subcommand: assemble
    p_asm = subparsers.add_parser("assemble", help="Assemble single-molecule long-read or paired-end short-read FASTQ")
    p_asm.add_argument("-i", "--input", default=None, help="Input single FASTQ file path (for Long-Read Nanopore/PacBio)")
    p_asm.add_argument("--ont", default=None, help="Input Long-Read FASTQ file path (alias for -i)")
    p_asm.add_argument("-1", "--r1", default=None, help="Input R1 FASTQ file path (for Paired-End Illumina/MGI)")
    p_asm.add_argument("-2", "--r2", default=None, help="Input R2 FASTQ file path (for Paired-End Illumina/MGI)")
    p_asm.add_argument("-o", "--outdir", default="ngcs_assembly_output", help="Output directory path")
    p_asm.add_argument("-t", "--threads", type=int, default=None, help="Number of CPU worker threads (default: auto-detected, safe core allocation)")
    p_asm.add_argument("--mode", default="isolate", choices=["isolate", "metagenome", "metagenome_deep", "unconstrained", "hybrid"], help="Assembly mode ('isolate', 'metagenome', 'metagenome_deep', 'unconstrained', 'hybrid')")
    p_asm.add_argument("--sr-mode", choices=["isolate", "metagenome", "metagenome_deep", "unconstrained"], default=None, help="Short-read unitig assembly mode when running hybrid assembly")
    p_asm.add_argument("--hybrid-strategy", choices=("auto", "sr_first", "ont_first"), default="auto", help="Hybrid assembly strategy: auto (adaptive by ONT N50/coverage), sr_first, or ont_first")
    p_asm.add_argument("--sr-engine", choices=["native", "paired"], default="native", help="Short-read core: native residual-flow engine (default) or paired-end multi-k graph solver")
    p_asm.add_argument("--max-reads", type=int, default=None, help="Maximum number of reads to ingest (default: None for full throttle)")
    p_asm.add_argument("--max-backbone-reads", type=int, default=None, help="Maximum number of longest reads for backbone graph construction")
    p_asm.add_argument("--min-len", type=int, default=1000, help="Minimum read length filter (for long-read, default: 1000)")
    p_asm.add_argument("--min-containment-identity", type=float, default=None, help="Minimum identity threshold for purging redundant/bubble contigs (default: auto-tuned by mode)")
    p_asm.add_argument("--min-contig-len", type=int, default=None, help="Minimum contig length filter in output FASTA (default: auto-tuned by mode)")
    p_asm.add_argument("--gold", default=None, help="Optional gold standard reference directory for auto-evaluation")
    p_asm.add_argument("--no-qc", action="store_true", help="Disable fastp quality control and process raw reads directly")
    p_asm.add_argument("--no-error-correction", action="store_true", help="Disable SPAdes BayesHammer read error correction")
    p_asm.add_argument("--scaffold-gaps", action="store_true", help="Enable optional PE N-gap scaffolding (keeps gap-free contigs separately)")
    p_asm.add_argument("--polypolish", action="store_true", help="Enable optional Polypolish-lite short-read polishing when minimap2 is available")
    p_asm.add_argument("--meta-consensus", action="store_true", help="Collapse high-similarity SNP bubbles in metagenome short-read mode while preserving SVs and exporting strain_variants.gfa")
    p_asm.add_argument("--quiet", action="store_true", help="Suppress verbose logging")
    
    # Subcommand: evaluate
    p_eval = subparsers.add_parser("evaluate", help="Evaluate assembly FASTA against gold standard references")
    p_eval.add_argument("-a", "--assembly", required=True, help="Assembled FASTA file path")
    p_eval.add_argument("-g", "--gold", required=True, help="Gold standard directory or FASTA file")
    p_eval.add_argument("-o", "--report", default=None, help="Output JSON report path (optional)")
    
    args = parser.parse_args()
    
    if args.command == "assemble" or (args.command is None and len(sys.argv) > 1 and not sys.argv[1].startswith("-")):
        out_dir = getattr(args, "outdir", "ngcs_assembly_output")
        os.makedirs(out_dir, exist_ok=True)
        verbose = not getattr(args, "quiet", False)
        threads = getattr(args, "threads", None)
        mode = getattr(args, "mode", "isolate")
        sr_engine = getattr(args, "sr_engine", "native")
        max_reads = getattr(args, "max_reads", None)
        max_backbone_reads = getattr(args, "max_backbone_reads", None)
        enable_qc = not getattr(args, "no_qc", False)
        enable_ec = not getattr(args, "no_error_correction", False)
        scaffold_gaps = bool(getattr(args, "scaffold_gaps", False))
        enable_polypolish = bool(getattr(args, "polypolish", False))
        meta_consensus = bool(getattr(args, "meta_consensus", False))
        min_identity = getattr(args, "min_containment_identity", None)
        min_contig_len = getattr(args, "min_contig_len", None)
        gold_target = getattr(args, "gold", None)
        
        r1_val = getattr(args, "r1", None)
        r2_val = getattr(args, "r2", None) or ""
        long_val = getattr(args, "input", None) or getattr(args, "ont", None)
        
        # 1. Hybrid (二代短读长 + 三代长读长) 混合组装模式
        is_hybrid = (mode == "hybrid") or (bool(r1_val) and bool(long_val))
        if is_hybrid:
            if not r1_val or not long_val:
                print("  [ERROR] Hybrid 混合组装模式必须同时提供二代短读长 (--r1/--r2) 与三代长读长 (-i/--ont) 测序数据。")
                sys.exit(1)
            
            if verbose:
                print("="*80)
                print("  [NGCS PRODUCTION HYBRID ENGINE] 0-Indel High-Fidelity Unitigs + Long-Read Physical Bridging")
                print(f"  Short-Read R1   : {r1_val}")
                if r2_val:
                    print(f"  Short-Read R2   : {r2_val}")
                print(f"  Long-Read       : {long_val}")
                print(f"  Output Directory: {out_dir}")
                print(f"  Quality Control : {'Enabled (fastp)' if enable_qc else 'Disabled (--no-qc)'}")
                print(f"  Error Correction: {'Enabled (SPAdes BayesHammer)' if enable_ec else 'Disabled (--no-error-correction)'}")
                print("="*80)
                
            t_hybrid_start = time.time()
            
            # Phase 1: 短读长高保真 0-Indel Unitig 组装
            sr_out = os.path.join(out_dir, "sr_unitigs")
            os.makedirs(sr_out, exist_ok=True)
            from src.assembly.ngcs.pipeline_sr import assemble_short_reads
            sr_mode_arg = getattr(args, "sr_mode", None)
            sr_mode = sr_mode_arg if sr_mode_arg else ("isolate" if mode == "hybrid" else mode)
            sr_res = assemble_short_reads(
                r1_val,
                r2_val,
                sr_out,
                threads=threads if threads else 0,
                mode=sr_mode,
                max_reads=max_reads,
                enable_qc=enable_qc,
                enable_error_correction=enable_ec,
                min_containment_identity=min_identity,
                min_contig_len=min_contig_len,
                verbose=verbose,
                engine=sr_engine
            )
            unitigs_fa = sr_res.get('output_fasta', os.path.join(sr_out, "assembly.fasta"))
            
            # Phase 2: 根据 ONT N50/覆盖率自适应路由 ONT-first 或 SR-first 混合组装
            from src.assembly.ngcs.pipeline_hybrid import (
                assemble_hybrid_from_unitigs,
                assemble_hybrid_ont_first,
                select_hybrid_strategy,
            )
            final_fa = os.path.join(out_dir, "assembly.fasta")

            sr_r1_pass = _pick_existing_fq(
                sr_res.get("clean_fastq1"),
                sr_res.get("clean_r1"),
                sr_res.get("qc_r1"),
                r1_val,
            )
            sr_r2_pass = _pick_existing_fq(
                sr_res.get("clean_fastq2"),
                sr_res.get("clean_r2"),
                sr_res.get("qc_r2"),
                r2_val,
            )
            hybrid_strategy_req = getattr(args, "hybrid_strategy", "auto")
            ont_total_bp, ont_n50 = _estimate_fastq_n50_and_bp(long_val)
            est_genome_bp = int(sr_res.get("total_length_bp") or sr_res.get("total_bp") or 0)
            if est_genome_bp <= 0:
                est_genome_bp = _estimate_fasta_total_bp(unitigs_fa)
            ont_est_cov = ont_total_bp / float(max(1, est_genome_bp)) if est_genome_bp > 0 else 0.0
            chosen_strategy = select_hybrid_strategy(
                ont_n50=ont_n50,
                ont_est_cov=ont_est_cov,
                sr_mode=sr_mode,
                strategy=hybrid_strategy_req,
                unitigs_fa=unitigs_fa,
            )
            if verbose:
                print(
                    f"  Hybrid Strategy : {chosen_strategy} "
                    f"(requested={hybrid_strategy_req}, ONT_N50={int(ont_n50)} bp, ONT_cov_est={ont_est_cov:.1f}x)"
                )

            if chosen_strategy == "ont_first":
                hybrid_res = assemble_hybrid_ont_first(
                    unitigs_fa=unitigs_fa,
                    ont_fq=long_val,
                    output_fasta=final_fa,
                    threads=threads if threads else 0,
                    sr_r1=sr_r1_pass,
                    sr_r2=sr_r2_pass,
                    min_read_len=getattr(args, "min_len", 1000),
                    mode=sr_mode,
                    max_reads=max_reads,
                    max_backbone_reads=max_backbone_reads,
                    min_contig_len=min_contig_len,
                    min_containment_identity=min_identity,
                    verbose=verbose,
                )
            else:
                hybrid_res = assemble_hybrid_from_unitigs(
                    unitigs_fa=unitigs_fa,
                    ont_fq=long_val,
                    output_fasta=final_fa,
                    threads=threads if threads else 0,
                    sr_r1=sr_r1_pass,
                    sr_r2=sr_r2_pass,
                )
            
            # Phase 3: 生成标准 assembly_manifest.json 与评估指标（严格反映抛光后的长度与深度）
            scaffolds = hybrid_res.get("scaffolds", [])
            fasta_contigs = read_fasta_contigs(final_fa)
            fa_len_by_name = {}
            gc_by_name = {}
            for hdr, seq in fasta_contigs:
                c_name = hdr.split()[0]
                seq_u = seq.upper()
                fa_len_by_name[c_name] = len(seq_u)
                gc_by_name[c_name] = round((seq_u.count("G") + seq_u.count("C")) / max(1, len(seq_u)) * 100.0, 2) if seq_u else 0.0

            contigs_meta = []
            for s in scaffolds:
                c_name = s.get("name")
                c_seq = s.get("sequence", "").upper()
                c_len = fa_len_by_name.get(c_name, len(c_seq) if c_seq else int(s.get("length", 0) or 0))
                c_gc = gc_by_name.get(
                    c_name,
                    round((c_seq.count("G") + c_seq.count("C")) / max(1, len(c_seq)) * 100.0, 2) if c_seq else 0.0,
                )
                d_raw = s.get("depth") if s.get("depth") is not None else s.get("mean_depth", 0.0)
                d_val = round(float(d_raw or 0.0), 1)
                contigs_meta.append({
                    "id": c_name,
                    "name": c_name,
                    "length": c_len,
                    "circular": bool(s.get("circular", False)),
                    "depth": d_val,
                    "mean_depth": d_val,
                    "span_reads": s.get("span_reads", 0),
                    "is_primary": bool(s.get("is_primary", True)),
                    "classification": s.get("classification", "Contig"),
                    "gc": c_gc,
                })

            summary = compute_assembly_summary(contigs_meta)
            total_bp = summary["total_length_bp"] if contigs_meta else hybrid_res.get("total_length_bp", 0)
            dur_total = round(time.time() - t_hybrid_start, 2)
            manifest = {
                "task_id": os.path.basename(out_dir),
                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "engine": "NGCS_HybridEngine_UnitigLongReadBridge",
                "assembly_mode": "hybrid",
                "hybrid_strategy": chosen_strategy,
                "hybrid_strategy_requested": hybrid_strategy_req,
                "ont_n50_est": round(ont_n50, 1),
                "ont_cov_est": round(ont_est_cov, 2),
                "input_fastq1": r1_val,
                "input_fastq2": r2_val,
                "input_long_reads": long_val,
                "polished_short_read_r1": sr_r1_pass or "",
                "polished_short_read_r2": sr_r2_pass or "",
                "polypolish_stats": hybrid_res.get("polypolish_stats", {}),
                "output_fasta": final_fa,
                "total_contigs": len(scaffolds),
                "total_length_bp": total_bp,
                "avg_depth": summary["avg_depth"],
                "n50": summary["n50"],
                "max_contig_length": summary["max_contig_length"],
                "gc_percent": summary["gc_percent"],
                "is_circular": summary["is_circular"],
                "duration_seconds": dur_total,
                "contigs": contigs_meta,
            }
            manifest_path = os.path.join(out_dir, "assembly_manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f_m:
                json.dump(manifest, f_m, indent=2, ensure_ascii=False)
                
            if verbose:
                print("\n  [SUCCESS] Hybrid Assembly complete!")
                print(f"  FASTA Output: {final_fa}")
                print(f"  Total Length: {total_bp:,} bp across {len(scaffolds)} scaffolds.")
            
            if gold_target and os.path.exists(gold_target):
                contigs = read_fasta_contigs(final_fa)
                eval_path = os.path.join(out_dir, "gold_evaluation_report.json")
                evaluate_against_gold(contigs, gold_target, report_path=eval_path, title="EVALUATING AGAINST GOLD STANDARDS...")
            return

        # 2. 纯二代短读长双端组装 (Paired-End Short-Read routing)
        if r1_val:
            from src.assembly.ngcs.pipeline_sr import assemble_short_reads
            r2_val = getattr(args, "r2", None) or ""
            if verbose:
                print("="*80)
                engine_label = "Eulerian Residual Network Flow" if sr_engine == "native" else "Paired-End Multi-k Graph"
                print(f"  [NGCS SHORT-READ ENGINE] {engine_label}")
                print(f"  Mode            : {mode.upper()}")
                print(f"  R1              : {r1_val}")
                if r2_val:
                    print(f"  R2              : {r2_val}")
                print(f"  Output Directory: {out_dir}")
                print(f"  Quality Control : {'Enabled (fastp)' if enable_qc else 'Disabled (--no-qc)'}")
                print(f"  Error Correction: {'Enabled (SPAdes BayesHammer)' if enable_ec else 'Disabled (--no-error-correction)'}")
                print("="*80)
            result = assemble_short_reads(
                r1_val,
                r2_val,
                out_dir,
                threads=threads if threads else 0,
                mode=mode,
                max_reads=max_reads,
                enable_qc=enable_qc,
                enable_error_correction=enable_ec,
                enable_polypolish=enable_polypolish,
                meta_consensus=meta_consensus,
                allow_gap_n=scaffold_gaps,
                min_containment_identity=min_identity,
                min_contig_len=min_contig_len,
                verbose=verbose,
                engine=sr_engine
            )
            if verbose:
                total_bp_val = result.get('total_length_bp', result.get('total_bp', 0))
                print("\n  [SUCCESS] Assembly complete!")
                print(f"  FASTA Output: {result.get('output_fasta', '')}")
                print(f"  Total Length: {total_bp_val:,} bp across {result.get('total_contigs', 0)} contigs.")
            
            if gold_target and os.path.exists(gold_target):
                asm_fasta = result.get('output_fasta', os.path.join(out_dir, "assembly.fasta"))
                contigs = read_fasta_contigs(asm_fasta)
                eval_path = os.path.join(out_dir, "gold_evaluation_report.json")
                evaluate_against_gold(contigs, gold_target, report_path=eval_path, title="EVALUATING AGAINST GOLD STANDARDS...")
            return
            
        # Default Long-Read Nanopore routing
        fastq_path = getattr(args, "input", None) or getattr(args, "ont", None)
        if not fastq_path:
            for arg_item in sys.argv[2:]:
                if not arg_item.startswith("-") and os.path.isfile(arg_item):
                    fastq_path = arg_item
                    break
        if not fastq_path:
            print("  [ERROR] Missing input FASTQ file. Please specify via -i / --input.")
            p_asm.print_help()
            sys.exit(1)

        min_len = getattr(args, "min_len", 1000)
        
        assembler = NGCSAssembler(
            min_read_len=min_len,
            mode=mode,
            max_reads=max_reads,
            max_backbone_reads=max_backbone_reads,
            min_contig_len=min_contig_len,
            min_containment_identity=min_identity,
            threads=threads,
            verbose=verbose
        )
        result = assembler.assemble(fastq_path, out_dir)

        if verbose:
            total_bp_val = result.get('total_length_bp', 0)
            print("\n  [SUCCESS] Assembly complete!")
            print(f"  FASTA Output: {result.get('assembly_fasta', '')}")
            print(f"  Total Length: {total_bp_val:,} bp across {result.get('total_contigs', 0)} contigs.")
        
        if gold_target and os.path.exists(gold_target):
            eval_path = os.path.join(out_dir, "gold_evaluation_report.json")
            evaluate_against_gold(result.get('contigs', []), gold_target, report_path=eval_path, title="EVALUATING AGAINST GOLD STANDARDS...")
                
    elif args.command == "evaluate":
        asm_path = args.assembly
        gold_path = args.gold
        
        contigs = read_fasta_contigs(asm_path)
        evaluate_against_gold(contigs, gold_path, report_path=args.report, title=f"BENCHMARK EVALUATION: {asm_path} vs {gold_path}")
    else:
        parser.print_help()

if __name__ == '__main__':
    main()

