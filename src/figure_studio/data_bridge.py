# -*- coding: utf-8 -*-
"""
Figure Studio 数据桥接、跨模块只读加载、内置科研演示数据集与产物归档管理。
"""
import csv
import io
import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from Bio import SeqIO

from ..analysis.annotation.manager import get_annotation_manager
from ..analysis.synteny.manager import get_synteny_manager
from ..phylo.runtime.tool_registry import get_project_root
from ..phylo.storage.archive_store import PhyloArchiveStore
from .models import (
    GeneAbundanceRow,
    GenomeFeatureItem,
    ParsedGenomeInput,
    StudioFigureFile,
    StudioHistoryItem,
)
from .palette import PHROG_LEGEND_ORDER, normalize_phrog_category
import logging
logger = logging.getLogger(__name__)


def get_studio_root_dir() -> Path:
    root = get_project_root() / "results" / "figure_studio"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _build_demo_genomes() -> List[ParsedGenomeInput]:
    """构造贴近实际噬菌体模块化结构的内置演示基因组（含尾丝变异与抗防御缺失）。"""
    templates = [
        ("T5-E1_asm (Query)", True, False),
        ("Escherichia phage T5 (AY587007)", True, False),
        ("Escherichia phage EPS7 (EF204940)", True, True),
        ("Enterobacter phage vB_EhoP (Variant)", False, True),
    ]
    gene_defs = [
        ("terminase small subunit", "head and packaging", 120, 620, "+", "MKLQRVVLLPGAGKSTLLQAAARLLGVDVY"),
        ("terminase large subunit", "head and packaging", 660, 2180, "+", "MKTLLVFGDDRAVLQQLAEHYGKPVDLTRD"),
        ("portal protein", "head and packaging", 2240, 3680, "+", "MAVRLKPQQWTGDAILLSRNFEKQVAGLPA"),
        ("head maturation protease", "head and packaging", 3740, 4520, "+", "MSDVLAQVIKDGKTVFYPLSGTRQAELLKR"),
        ("major capsid protein", "head and packaging", 4600, 5880, "+", "MSKVGTLAAIVNQPLDERFYKATGQIVSML"),
        ("head-tail adaptor", "connector", 5960, 6580, "+", "MPRTSLQGDLVFAINQKSVATRLGDWVEYQ"),
        ("tail completion protein", "connector", 6640, 7280, "+", "MTKIVLAPGQVTSLEQWRKLAAGDTVSFEN"),
        ("major tail protein", "tail", 7380, 8420, "+", "MGFDVIKLASGQPLYTTRELAQKVTGVSLD"),
        ("tail length tape measure protein", "tail", 8520, 11800, "+", "MAVSLGQKTLAEQLAARVTGKLSDEVQKMA"),
        ("minor tail protein", "tail", 11880, 12960, "+", "MQLTVRKDGSIVAVPTQLLKDAEGNYVWRS"),
        ("tail fiber protein", "tail", 13060, 14820, "+", "MATSGDFNKLPTVYQWRGHLSADTVGKLVP"),
        ("anti-defence protein (Acr)", "anti-defence", 14920, 15540, "-", "MNKPQRLTVSSDDYFAAQKLVEAGYTPQDR"),
        ("DNA helicase", "DNA, RNA and nucleotide metabolism", 15680, 17200, "-", "MTRILVDGPHAGKSTFLQELVKLYGQPRVF"),
        ("DNA polymerase", "DNA, RNA and nucleotide metabolism", 17280, 19440, "-", "MKVVFADFETLGRQAVDKLRQAGYDVVLVG"),
        ("transcription regulator", "transcription regulation", 19540, 20280, "+", "MPQKRSVAELAGVTPQTVSRWLNGKDLVEP"),
        ("holin", "lysis", 20380, 20860, "+", "MLGIILVVVALLLSKKKQAAELAKRGVTVQ"),
        ("endolysin", "lysis", 20920, 21780, "+", "MRIFDGVTGHKLQPSWNAYKELLGRVPKDS"),
    ]
    out: List[ParsedGenomeInput] = []
    base_unit = "ATGCTAGCTAGCATCGATCGTAGCTAGCATGCATGCTAGCTAGCATCGAT"
    for g_idx, (name, has_acr, alt_tail) in enumerate(templates):
        feats: List[GenomeFeatureItem] = []
        for idx, (prod, cat, st, en, strand, aa_base) in enumerate(gene_defs):
            if not has_acr and "anti-defence" in cat:
                continue
            aa = aa_base
            prod_use = prod
            if alt_tail and "tail fiber" in prod:
                aa = "MVWXYZQKRSTUVWHKLMNPDQRS" + aa_base[-8:]
                prod_use = "divergent tail fiber / RBP"
            elif g_idx > 0:
                aa = aa_base[:-2] + "KA"
            feats.append(
                GenomeFeatureItem(
                    locus_tag=f"G{g_idx + 1}_CDS_{idx + 1:03d}",
                    start=st + (g_idx * 40 if idx > 8 else 0),
                    end=en + (g_idx * 40 if idx > 8 else 0),
                    strand=strand,
                    feature_type="CDS",
                    product=prod_use,
                    category=cat,
                    translation=aa,
                )
            )
        seq_len = 22400
        seq_chars = list((base_unit * (seq_len // len(base_unit) + 2))[:seq_len])
        # 在头部(2000-4000)制造高 GC 波，尾部(13000-15600)制造低 GC / skew 转换
        for pos in range(2000, 4200):
            seq_chars[pos] = "G" if pos % 3 else "C"
        for pos in range(13000, 15500):
            seq_chars[pos] = "A" if (pos + g_idx) % 2 else "T"
        out.append(
            ParsedGenomeInput(
                name=name,
                sequence="".join(seq_chars),
                length=seq_len,
                features=feats,
            )
        )
    return out


def get_demo_viridic_payload() -> Dict[str, Any]:
    labels = [
        "T5-E1_asm",
        "T5-E2_asm",
        "AY692264 (T5)",
        "EF204940 (EPS7)",
        "NC_005859 (T5_ref)",
        "MK373780 (Vequinta)",
        "NC_055913 (Outgroup)",
    ]
    wg = [
        [100.0, 98.4, 97.5, 86.2, 81.4, 34.5, 11.2],
        [98.4, 100.0, 96.9, 85.8, 80.9, 34.1, 11.0],
        [97.5, 96.9, 100.0, 86.9, 82.0, 35.0, 11.5],
        [86.2, 85.8, 86.9, 100.0, 79.5, 33.8, 10.9],
        [81.4, 80.9, 82.0, 79.5, 100.0, 34.2, 11.4],
        [34.5, 34.1, 35.0, 33.8, 34.2, 100.0, 14.8],
        [11.2, 11.0, 11.5, 10.9, 11.4, 14.8, 100.0],
    ]
    af = [
        [100.0, 97.0, 96.0, 85.0, 80.0, 42.0, 15.0],
        [97.0, 100.0, 95.5, 84.0, 79.5, 41.0, 14.5],
        [96.0, 95.5, 100.0, 86.0, 81.0, 43.0, 15.5],
        [85.0, 84.0, 86.0, 100.0, 78.0, 40.0, 14.0],
        [80.0, 79.5, 81.0, 78.0, 100.0, 41.5, 14.8],
        [42.0, 41.0, 43.0, 40.0, 41.5, 100.0, 19.0],
        [15.0, 14.5, 15.5, 14.0, 14.8, 19.0, 100.0],
    ]
    lengths = [121400, 120900, 121750, 111382, 121300, 139000, 128300]
    return {"labels": labels, "wgani_matrix": wg, "af_matrix": af, "genome_lengths": lengths}


def truncate_viridic_items(
    labels: List[str],
    wgani_matrix: List[List[float]],
    af_matrix: List[List[float]],
    genome_lengths: List[int],
    max_items: int,
) -> Tuple[List[str], List[List[float]], List[List[float]], List[int]]:
    """
    按前 N 个条目截断 VIRIDIC 矩阵，返回严格同序的 (labels, wgANI, AF, lengths)。

    矩阵条目顺序为“查询株 -> 最相近参考株”，因此前 N 个即查询株与最相近的前若干参考株。
    max_items <= 0 或大于等于现有条目数时原样返回；仅 1 个条目无法构成成对矩阵，直接报错。
    """
    total = len(labels)
    if max_items <= 0 or max_items >= total:
        return labels, wgani_matrix, af_matrix, genome_lengths
    if max_items < 2:
        raise ValueError("VIRIDIC 矩阵数据条目数至少为 2")
    n = max_items
    truncated_wg = [list(row[:n]) for row in wgani_matrix[:n]]
    truncated_af = [list(row[:n]) for row in af_matrix[:n]] if af_matrix else []
    truncated_lengths = list(genome_lengths[:n]) if genome_lengths else []
    return list(labels[:n]), truncated_wg, truncated_af, truncated_lengths


def list_available_sources() -> Dict[str, Any]:
    phylo_jobs: List[Dict[str, Any]] = []
    try:
        for job in PhyloArchiveStore().list_jobs(limit=50):
            has_ani = bool(job.ani_result and (job.ani_result.wgani_matrix or job.ani_result.top_hits))
            has_nwk = bool(job.newick)
            if not has_ani and not has_nwk:
                continue
            phylo_jobs.append(
                {
                    "job_id": job.job_id,
                    "title": job.title,
                    "status": job.status,
                    "leaf_count": job.metrics.leaf_count if job.metrics else 0,
                    "has_ani_matrix": bool(job.ani_result and len(job.ani_result.wgani_matrix) >= 2),
                    "matrix_label_count": len(job.ani_result.matrix_labels) if job.ani_result else 0,
                    "top_hits_count": len(job.ani_result.top_hits) if job.ani_result else 0,
                    "has_newick": has_nwk,
                    "created_at": job.created_at,
                }
            )
    except Exception as exc:
        logger.warning("读取进化树任务数据源失败: %s", exc)

    annotation_tasks: List[Dict[str, Any]] = []
    try:
        for t in get_annotation_manager().list_history(limit=100):
            if t.get("status") != "completed":
                continue
            summary = t.get("summary") or {}
            annotation_tasks.append(
                {
                    "task_id": t["task_id"],
                    "task_name": t["task_name"],
                    "sample_type": t.get("sample_type", "PHAGE"),
                    "feature_count": t.get("feature_count", summary.get("cds_count", 0)),
                    "genome_length": summary.get("total_length") or summary.get("genome_length") or 0,
                    "created_at": t.get("created_at", ""),
                }
            )
    except Exception as exc:
        logger.warning("读取注释任务数据源失败: %s", exc)

    synteny_tasks: List[Dict[str, Any]] = []
    assembly_tasks: List[Dict[str, Any]] = []
    try:
        syn_mgr = get_synteny_manager()
        for st in syn_mgr.list_history(limit=80):
            if st.get("status") != "completed":
                continue
            raw_summary = st.get("summary")
            summary: Dict[str, Any] = raw_summary if isinstance(raw_summary, dict) else {}
            synteny_tasks.append(
                {
                    "task_id": st["task_id"],
                    "task_name": st["task_name"],
                    "genome_count": int(st.get("genome_count") or summary.get("genome_count") or 0),
                    "total_blocks": int(summary.get("total_blocks") or 0),
                    "inversion_blocks": int(summary.get("inversion_blocks") or 0),
                    "align_mode": str(summary.get("align_mode_used") or "blastn"),
                    "created_at": st.get("created_at", ""),
                }
            )
        src_pool = syn_mgr.list_sources()
        assembly_tasks = list(src_pool.get("assemblies") or [])
    except Exception as exc:
        logger.warning("读取共线性与拼接数据源失败: %s", exc)

    return {
        "phylo_jobs": phylo_jobs,
        "annotation_tasks": annotation_tasks,
        "synteny_tasks": synteny_tasks,
        "assembly_tasks": assembly_tasks,
        "sample_presets": [
            {"id": "tequintavirus", "label": "Tequintavirus 同种/近缘示范集"},
            {"id": "depocatalog", "label": "Klebsiella 荚膜解聚酶特异性示范集"},
        ],
    }


def load_annotation_genome(task_id: str) -> ParsedGenomeInput:
    mgr = get_annotation_manager()
    res = mgr.get_task_result(task_id)
    if not res:
        raise ValueError(f"未找到注释任务: {task_id}")
    task_name = str(res.get("task_name") or task_id)
    gbk_path = mgr.get_task_file_path(task_id, "gbk")
    seq_full = ""
    total_len = 0
    if gbk_path and gbk_path.is_file():
        seqs: List[str] = []
        for rec in SeqIO.parse(str(gbk_path), "genbank"):
            seqs.append(str(rec.seq))
            total_len += len(rec.seq)
        seq_full = "".join(seqs)

    raw_feats = res.get("features") or []
    feats: List[GenomeFeatureItem] = []
    max_end = 0
    for f in raw_feats:
        st = int(f.get("start") or 0)
        en = int(f.get("end") or st)
        max_end = max(max_end, en)
        feats.append(
            GenomeFeatureItem(
                locus_tag=str(f.get("locus_tag") or f.get("id") or ""),
                start=st,
                end=en,
                strand="-" if str(f.get("strand") or "+") in ("-", "-1") else "+",
                feature_type=str(f.get("feature_type") or "CDS"),
                product=str(f.get("product") or "hypothetical protein"),
                category=str(f.get("category") or ""),
                function=str(f.get("function") or ""),
                phrog=str(f.get("phrog")) if f.get("phrog") else None,
                translation=str(f.get("translation") or ""),
                nucleotide_seq=str(f.get("nucleotide_seq") or ""),
            )
        )
    if not seq_full:
        seq_full = "".join(f.nucleotide_seq for f in feats if f.nucleotide_seq)
    if total_len <= 0:
        total_len = max(len(seq_full), max_end, 1000)

    return ParsedGenomeInput(
        name=task_name,
        sequence=seq_full.upper(),
        length=total_len,
        features=feats,
    )


def parse_gbk_source(gbk_path: Optional[str] = None, gbk_content: Optional[str] = None) -> ParsedGenomeInput:
    handle: Any
    name_fallback = "Uploaded_Genome"
    if gbk_content and gbk_content.strip():
        handle = io.StringIO(gbk_content)
        records = list(SeqIO.parse(handle, "genbank"))
    elif gbk_path and Path(gbk_path).is_file():
        p = Path(gbk_path)
        name_fallback = p.stem
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            records = list(SeqIO.parse(fh, "genbank"))
    else:
        raise ValueError("未提供有效的 GenBank 文件路径或文本内容")

    if not records:
        raise ValueError("无法从 GenBank 输入中解析出序列记录")

    feats: List[GenomeFeatureItem] = []
    seqs: List[str] = []
    offset = 0
    for rec in records:
        rseq = str(rec.seq).upper()
        seqs.append(rseq)
        for idx, feat in enumerate(rec.features, start=1):
            if feat.type not in ("CDS", "tRNA", "tmRNA", "CRISPR", "repeat_region"):
                continue
            quals = feat.qualifiers
            prod = str((quals.get("product") or ["hypothetical protein"])[0])
            ltag = str((quals.get("locus_tag") or quals.get("gene") or [f"F_{idx:03d}"])[0])
            cat = str((quals.get("category") or quals.get("function") or [""])[0])
            trans = str((quals.get("translation") or [""])[0])
            st = int(feat.location.start) + offset + 1
            en = int(feat.location.end) + offset
            strand = "-" if feat.location.strand == -1 else "+"
            feats.append(
                GenomeFeatureItem(
                    locus_tag=ltag,
                    start=st,
                    end=en,
                    strand=strand,
                    feature_type=feat.type,
                    product=prod,
                    category=cat,
                    translation=trans,
                )
            )
        offset += len(rseq)

    merged_seq = "".join(seqs)
    return ParsedGenomeInput(
        name=str(records[0].description or records[0].id or name_fallback)[:64],
        sequence=merged_seq,
        length=max(len(merged_seq), 1),
        features=feats,
    )


def parse_fasta_text(fasta_text: str) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    handle = io.StringIO(fasta_text.strip())
    for rec in SeqIO.parse(handle, "fasta"):
        out.append((str(rec.id), str(rec.seq).upper()))
    return out


def parse_numeric_matrix_csv(
    csv_text: str,
) -> Tuple[List[str], List[str], List[List[float]], List[str], List[str]]:
    lines = [ln for ln in csv_text.strip().splitlines() if ln.strip()]
    if len(lines) < 2:
        raise ValueError("矩阵文本至少需要包含表头与 1 行数据")
    delim = "\t" if ("\t" in lines[0] and "," not in lines[0]) else ","
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
    header = [c.strip() for c in rows[0]]
    col_labels = header[1:]
    row_labels: List[str] = []
    values: List[List[float]] = []
    for row in rows[1:]:
        if not row or not row[0].strip():
            continue
        row_labels.append(row[0].strip())
        vec: List[float] = []
        for idx in range(1, len(col_labels) + 1):
            raw_v = row[idx].strip() if idx < len(row) else "0"
            try:
                vec.append(float(raw_v))
            except ValueError:
                vec.append(0.0)
        values.append(vec)
    return row_labels, col_labels, values, [], []


_SUMMARY_ROW_TOKENS = {"total", "sum", "all", "合计", "总计", "总和"}

_PHROG_SUPERGROUP_MAP: Dict[str, str] = {
    "head and packaging": "Structural & Morphogenesis",
    "connector": "Structural & Morphogenesis",
    "tail": "Structural & Morphogenesis",
    "DNA, RNA and nucleotide metabolism": "Replication & Regulation",
    "transcription regulation": "Replication & Regulation",
    "integration and excision": "Replication & Regulation",
    "lysis": "Lysis & Host Interaction",
    "anti-defence": "Lysis & Host Interaction",
    "moron, auxiliary metabolic gene and host takeover": "Lysis & Host Interaction",
    "other": "Other & Uncharacterized",
    "unknown function": "Other & Uncharacterized",
    "tRNA": "Other & Uncharacterized",
}

_PHROG_DISPLAY_LABELS: Dict[str, str] = {k: lbl for k, lbl in PHROG_LEGEND_ORDER}
_PHROG_DISPLAY_LABELS["other"] = "Other functional"


def _parse_float_cell(raw: str) -> Optional[float]:
    cleaned = raw.strip().replace(",", "").replace("%", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_gene_abundance_csv(csv_text: str) -> Tuple[List[str], List[GeneAbundanceRow]]:
    """
    解析基因丰度 CSV / TSV 表格，兼容两种常见结构：
    1. 带行分组列（3+ 列）：Group, Term, Metric1, Metric2, ...
    2. 无行分组列（2+ 列）：Term, Sample1, Sample2, ...（自动识别数值列起始位置）
    自动跳过“合计/Total”汇总行并清洗千分位逗号。
    """
    text = csv_text.lstrip("\ufeff").strip()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise ValueError("基因丰度表格至少需要包含表头与 1 行数据")
    delim = "\t" if ("\t" in lines[0] and "," not in lines[0]) else ","
    raw_rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
    header = [c.strip() for c in raw_rows[0]]
    data_rows = [r for r in raw_rows[1:] if any(c.strip() for c in r)]
    if not data_rows or len(header) < 2:
        raise ValueError("表格至少需要包含 1 个条目列与 1 个数值列")

    # 自动判定是否存在第 1 列分组列：若 >=3 列且第 2 列几乎不全是数值、第 3 列起是数值，则为 Group + Term + Values
    has_group_col = False
    if len(header) >= 3:
        col1_num = sum(1 for r in data_rows if len(r) > 1 and _parse_float_cell(r[1]) is not None)
        col2_num = sum(1 for r in data_rows if len(r) > 2 and _parse_float_cell(r[2]) is not None)
        if col1_num == 0 and col2_num > 0:
            has_group_col = True

    val_start = 2 if has_group_col else 1
    col_names = [c or f"Series_{idx + 1}" for idx, c in enumerate(header[val_start:])]
    if not col_names:
        raise ValueError("未检测到有效的丰度数值列")

    parsed: List[GeneAbundanceRow] = []
    for row in data_rows:
        group = row[0].strip() if has_group_col and len(row) > 0 else ""
        term = (row[1] if has_group_col else row[0]).strip() if len(row) > (1 if has_group_col else 0) else ""
        if not term:
            continue
        if term.lower() in _SUMMARY_ROW_TOKENS:
            continue
        vals: List[float] = []
        for c_idx in range(val_start, val_start + len(col_names)):
            raw_v = row[c_idx] if c_idx < len(row) else "0"
            num = _parse_float_cell(raw_v)
            vals.append(max(0.0, num) if num is not None else 0.0)
        parsed.append(GeneAbundanceRow(group=group, term=term, values=vals))

    if not parsed:
        raise ValueError("未能从表格中解析出有效的基因丰度数据行")
    return col_names, parsed


def _normalize_product_name(product: str) -> str:
    cleaned = " ".join(product.strip().split())
    return cleaned or "hypothetical protein"


def build_gene_abundance_from_genomes(
    genomes: List[ParsedGenomeInput],
    granularity: str = "category",
    include_hypothetical: bool = True,
) -> Tuple[List[str], List[GeneAbundanceRow], str, str]:
    """
    从 1 至多份注释基因组构建分面水平条形图所需的丰度矩阵：
    - 多基因组（>=2）：每列为 1 株样本，展示各功能分类或高频基因产物的丰度对比；
    - 单基因组（==1）：生成双指标分面（Unique Products | Gene Count），还原经典双栏分布图。
    """
    if not genomes:
        raise ValueError("至少需要提供 1 份已注释基因组")

    is_single = len(genomes) == 1
    if granularity == "product":
        # 按 PHROGs 大类分组，统计具体基因产物丰度
        prod_group: Dict[str, str] = {}
        counts_by_sample: List[Dict[str, int]] = [{} for _ in genomes]
        for g_idx, genome in enumerate(genomes):
            for feat in genome.features:
                if feat.feature_type not in ("CDS", "tRNA"):
                    continue
                cat = normalize_phrog_category(feat.category, feat.function, feat.product, feat.feature_type)
                if not include_hypothetical and cat == "unknown function":
                    continue
                pname = _normalize_product_name(feat.product)
                if not include_hypothetical and "hypothetical" in pname.lower():
                    continue
                grp_label = _PHROG_DISPLAY_LABELS.get(cat, cat)
                prod_group.setdefault(pname, grp_label)
                counts_by_sample[g_idx][pname] = counts_by_sample[g_idx].get(pname, 0) + 1

        rows: List[GeneAbundanceRow] = []
        if is_single:
            total_genes = max(1, sum(counts_by_sample[0].values()))
            for pname, cnt in counts_by_sample[0].items():
                pct = round(cnt / total_genes * 100.0, 1)
                rows.append(
                    GeneAbundanceRow(
                        group=prod_group[pname],
                        term=pname,
                        values=[float(cnt), float(pct)],
                    )
                )
            return (
                ["Gene Number", "Proportion (%)"],
                rows,
                f"Gene Product Distribution of {genomes[0].name}",
                "Abundance",
            )
        col_names = [g.name for g in genomes]
        for pname, grp_label in prod_group.items():
            vals = [float(sample_map.get(pname, 0)) for sample_map in counts_by_sample]
            rows.append(GeneAbundanceRow(group=grp_label, term=pname, values=vals))
        return (
            col_names,
            rows,
            f"Comparative Gene Product Abundance ({len(genomes)} Genomes)",
            "Gene Number",
        )

    # granularity == "category": 按 PHROGs 功能大类统计并归入生理功能模块分组
    ordered_cats = [k for k, _ in PHROG_LEGEND_ORDER] + ["other"]
    per_sample_counts: List[Dict[str, int]] = [{c: 0 for c in ordered_cats} for _ in genomes]
    per_sample_unique: List[Dict[str, set[str]]] = [{c: set() for c in ordered_cats} for _ in genomes]
    for g_idx, genome in enumerate(genomes):
        for feat in genome.features:
            if feat.feature_type not in ("CDS", "tRNA"):
                continue
            cat = normalize_phrog_category(feat.category, feat.function, feat.product, feat.feature_type)
            if cat not in per_sample_counts[g_idx]:
                cat = "other"
            per_sample_counts[g_idx][cat] += 1
            per_sample_unique[g_idx][cat].add(_normalize_product_name(feat.product).lower())

    rows = []
    for cat in ordered_cats:
        if not include_hypothetical and cat == "unknown function":
            continue
        grp = _PHROG_SUPERGROUP_MAP.get(cat, "Other & Uncharacterized")
        term = _PHROG_DISPLAY_LABELS.get(cat, cat)
        if is_single:
            g_cnt = per_sample_counts[0][cat]
            u_cnt = len(per_sample_unique[0][cat])
            rows.append(GeneAbundanceRow(group=grp, term=term, values=[float(u_cnt), float(g_cnt)]))
        else:
            vals = [float(m[cat]) for m in per_sample_counts]
            rows.append(GeneAbundanceRow(group=grp, term=term, values=vals))

    if is_single:
        return (
            ["Unique Functions", "Gene Number"],
            rows,
            f"Functional Gene Distribution of {genomes[0].name}",
            "Number",
        )
    return (
        [g.name for g in genomes],
        rows,
        f"Functional Gene Category Abundance ({len(genomes)} Genomes)",
        "Gene Number",
    )


def get_demo_gene_abundance_payload(preset: str = "go_distribution") -> Dict[str, Any]:
    """提供两套内置示范数据集：GO 双指标分面分布（对齐示例图）与三株噬菌体功能分类对比。"""
    if preset == "phage_functions":
        return {
            "title": "Phage Functional Gene Category Abundance (Pharokka)",
            "x_label": "Gene Number",
            "x_scale_mode": "shared",
            "column_names": ["z4-27", "k13-2", "3-12"],
            "highlight_terms": ["Tail & Host Interaction", "Lysis"],
            "rows": [
                {"group": "Structural & Morphogenesis", "term": "Tail & Host Interaction", "values": [20, 12, 31]},
                {"group": "Structural & Morphogenesis", "term": "Head & Packaging", "values": [9, 10, 24]},
                {"group": "Replication & Regulation", "term": "Replication & Repair", "values": [8, 9, 33]},
                {"group": "Replication & Regulation", "term": "Transcription & Regulation", "values": [2, 3, 23]},
                {"group": "Lysis & Host Interaction", "term": "Lysis", "values": [6, 3, 11]},
                {"group": "Lysis & Host Interaction", "term": "Defense & Host Interaction", "values": [1, 3, 11]},
                {"group": "Metabolism & Other", "term": "Metabolism & AMG", "values": [2, 3, 28]},
                {"group": "Metabolism & Other", "term": "Other Functional", "values": [5, 2, 8]},
                {"group": "Metabolism & Other", "term": "Hypothetical", "values": [82, 43, 121]},
            ],
        }

    return {
        "title": "GO and Gene distribution of LP124",
        "x_label": "Number",
        "x_scale_mode": "free",
        "column_names": ["GO Number", "Gene Number"],
        "highlight_terms": ["antioxidant activity"],
        "rows": [
            {"group": "biological process", "term": "metabolic process", "values": [217, 722]},
            {"group": "biological process", "term": "cellular process", "values": [135, 452]},
            {"group": "biological process", "term": "localization", "values": [48, 301]},
            {"group": "biological process", "term": "biological regulation", "values": [20, 205]},
            {"group": "biological process", "term": "cellular component organization", "values": [17, 27]},
            {"group": "biological process", "term": "response to stimulus", "values": [13, 48]},
            {"group": "biological process", "term": "multi-organism process", "values": [2, 2]},
            {"group": "biological process", "term": "developmental process", "values": [1, 4]},
            {"group": "biological process", "term": "biological adhesion", "values": [1, 7]},
            {"group": "biological process", "term": "carbon utilization", "values": [1, 1]},
            {"group": "biological process", "term": "detoxification", "values": [1, 1]},
            {"group": "molecular function", "term": "catalytic activity", "values": [457, 1043]},
            {"group": "molecular function", "term": "binding", "values": [65, 746]},
            {"group": "molecular function", "term": "transporter activity", "values": [45, 210]},
            {"group": "molecular function", "term": "antioxidant activity", "values": [12, 140]},
            {"group": "molecular function", "term": "translation regulator activity", "values": [4, 9]},
            {"group": "molecular function", "term": "transcription regulator activity", "values": [3, 104]},
            {"group": "molecular function", "term": "structural molecule activity", "values": [1, 50]},
            {"group": "molecular function", "term": "molecular function regulator", "values": [1, 1]},
            {"group": "molecular function", "term": "small molecule sensor activity", "values": [1, 10]},
            {"group": "molecular function", "term": "molecular carrier activity", "values": [1, 2]},
            {"group": "molecular function", "term": "molecular transducer activity", "values": [1, 2]},
            {"group": "cellular component", "term": "cell part", "values": [27, 182]},
            {"group": "cellular component", "term": "protein-containing complex", "values": [24, 111]},
            {"group": "cellular component", "term": "organelle", "values": [3, 54]},
            {"group": "cellular component", "term": "membrane part", "values": [3, 232]},
            {"group": "cellular component", "term": "organelle part", "values": [2, 3]},
            {"group": "cellular component", "term": "membrane", "values": [2, 204]},
            {"group": "cellular component", "term": "extracellular region", "values": [1, 1]},
            {"group": "cellular component", "term": "extracellular region part", "values": [1, 4]},
        ],
    }


def create_render_dir(tool_id: str) -> Tuple[str, Path]:
    render_id = f"{tool_id}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    out_dir = get_studio_root_dir() / render_id
    out_dir.mkdir(parents=True, exist_ok=True)
    return render_id, out_dir


def _read_png_dimensions(path: Path) -> Tuple[Optional[int], Optional[int]]:
    """安全读取 PNG 原图真实像素尺寸；缺失 Pillow 或损坏文件时优雅返回 (None, None)。"""
    if path.suffix.lower() != ".png":
        return None, None
    try:
        from PIL import Image

        with Image.open(path) as img:
            w, h = img.size
            return int(w), int(h)
    except Exception as exc:
        logger.debug("读取 PNG 尺寸失败 (%s): %s", path.name, exc)
        return None, None


def render_preview_png_bytes(target: Path, max_dim: int) -> bytes:
    """
    为浏览器预览生成等比降采样 PNG 并落盘缓存至同级 `_previews/` 目录。
    原图文件始终保持无损不变；若原图最大边已不超过 max_dim 或缺少 Pillow 则直接返回原图字节。
    """
    if target.suffix.lower() != ".png" or max_dim <= 0:
        return target.read_bytes()
    safe_max = max(64, min(4096, int(max_dim)))
    preview_dir = (target.parent / "_previews").resolve()
    if preview_dir.parent != target.parent.resolve():
        return target.read_bytes()
    stat = target.stat()
    cache_path = (preview_dir / f"{target.stem}_{safe_max}_{stat.st_mtime_ns}_{stat.st_size}.png").resolve()
    if cache_path.is_file() and cache_path.parent == preview_dir:
        return cache_path.read_bytes()
    try:
        from PIL import Image

        with Image.open(target) as img:
            w, h = img.size
            if max(w, h) <= safe_max:
                return target.read_bytes()
            scale = safe_max / float(max(w, h))
            new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
            resized = img.resize(new_size, resample=Image.Resampling.LANCZOS)
            preview_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = cache_path.with_suffix(".tmp.png")
            resized.save(tmp_path, format="PNG", optimize=True)
            tmp_path.replace(cache_path)
            return cache_path.read_bytes()
    except Exception as exc:
        logger.warning("生成预览降采样图失败 (%s, max_dim=%s)，回退原图: %s", target.name, safe_max, exc)
        return target.read_bytes()


def build_figure_files_and_save_meta(
    render_id: str,
    tool_id: str,
    title: str,
    out_dir: Path,
    paths: List[Path],
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    created_at = time.time()
    figs: List[StudioFigureFile] = []
    for p in paths:
        w, h = _read_png_dimensions(p)
        figs.append(
            StudioFigureFile(
                filename=p.name,
                format=p.suffix.lstrip(".").lower(),
                size_bytes=p.stat().st_size,
                download_url=f"/api/figure-studio/files/{render_id}/{p.name}",
                width=w,
                height=h,
            )
        )
    payload = {
        "render_id": render_id,
        "tool_id": tool_id,
        "title": title,
        "created_at": created_at,
        "figures": [f.model_dump() for f in figs],
        "metadata": metadata or {},
    }
    (out_dir / "meta.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def list_render_history(limit: int = 30) -> List[StudioHistoryItem]:
    root = get_studio_root_dir()
    items: List[StudioHistoryItem] = []
    for meta_file in root.glob("*/meta.json"):
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
            items.append(
                StudioHistoryItem(
                    render_id=str(data.get("render_id") or meta_file.parent.name),
                    tool_id=str(data.get("tool_id") or "unknown"),
                    title=str(data.get("title") or meta_file.parent.name),
                    created_at=float(data.get("created_at") or meta_file.stat().st_mtime),
                    figures=[StudioFigureFile(**f) for f in (data.get("figures") or [])],
                )
            )
        except Exception as exc:
            logger.warning("读取 FigureStudio 元数据文件跳过损坏条目: %s", exc)
            continue
    items.sort(key=lambda x: x.created_at, reverse=True)
    return items[:limit]


def resolve_render_file(render_id: str, filename: str) -> Optional[Path]:
    safe_rid = Path(render_id).name
    safe_name = Path(filename).name
    base_dir = (get_studio_root_dir() / safe_rid).resolve()
    cand = (base_dir / safe_name).resolve()
    if cand.is_file() and cand.parent == base_dir:
        return cand
    return None
