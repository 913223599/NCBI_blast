# -*- coding: utf-8 -*-
"""
Phold 3D 结构注释适配原语 (src.core.bio_runtime.phold_adapter)

提供 Phold 数据库标记校验、proteins-predict / proteins-compare 命令参数构建、
``phold_per_cds_predictions.tsv`` 统一解析，以及复用 core 层显存回收原语。
"""
from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..bio_db_markers import PHOLD_DB_MARKERS, find_missing_markers
from ..task_db import release_gpu_memory

HOST_ADVERSARIAL_SOURCES = frozenset({"card", "vfdb", "defensefinder", "netflax"})


def check_phold_db_ready(db_dir: Path) -> Tuple[bool, List[str]]:
    """校验 Phold 数据库目录是否完整就绪，返回 ``(is_ready, missing_markers)``。"""
    base = Path(db_dir)
    if not base.is_dir():
        return False, list(PHOLD_DB_MARKERS)
    missing = find_missing_markers(base, PHOLD_DB_MARKERS)
    return len(missing) == 0, missing


def build_phold_proteins_predict_cmd(
    input_faa: str,
    out_dir: str,
    db_dir: str,
    *,
    threads: int = 4,
    cpu_only: bool = False,
    batch_size: Optional[int] = None,
    omit_probs: bool = False,
    force: bool = True,
) -> List[str]:
    """构建 ``phold proteins-predict`` CLI 参数数组。"""
    cmd: List[str] = [
        "phold",
        "proteins-predict",
        "-i",
        str(input_faa),
        "-o",
        str(out_dir),
        "-d",
        str(db_dir),
        "-t",
        str(max(1, int(threads))),
    ]
    if batch_size is not None:
        cmd.extend(["--batch_size", str(max(1, int(batch_size)))])
    if cpu_only:
        cmd.append("--cpu")
    if omit_probs:
        cmd.append("--omit_probs")
    if force:
        cmd.append("-f")
    return cmd


def build_phold_proteins_compare_cmd(
    input_faa: str,
    pred_dir: str,
    out_dir: str,
    db_dir: str,
    *,
    threads: int = 4,
    evalue: float = 1e-3,
    force: bool = True,
) -> List[str]:
    """构建 ``phold proteins-compare`` CLI 参数数组。"""
    cmd: List[str] = [
        "phold",
        "proteins-compare",
        "-i",
        str(input_faa),
        "--predictions_dir",
        str(pred_dir),
        "-o",
        str(out_dir),
        "-d",
        str(db_dir),
        "-t",
        str(max(1, int(threads))),
        "-e",
        str(float(evalue)),
    ]
    if force:
        cmd.append("-f")
    return cmd


def classify_phold_source_type(phrog_val: str) -> str:
    """识别 Phold 输出中的 ``phrog`` 来源标识（phrog / card / vfdb / defensefinder / acr / netflax / none）。"""
    pv = (phrog_val or "").strip().lower()
    if not pv or pv in {"no_phrog", "none", "nan"}:
        return "none"
    if pv.isdigit() or pv.startswith("phrog_"):
        return "phrog"
    for known in ("card", "vfdb", "defensefinder", "acr", "netflax"):
        if known in pv:
            return known
    return pv


def _normalize_phold_phrog_id(phrog_raw: str) -> str:
    raw = (phrog_raw or "").strip()
    lower = raw.lower()
    if not raw or lower in {"no_phrog", "none", "nan"}:
        return ""
    if lower.startswith("phrog_"):
        return "phrog_" + raw[6:]
    if raw.isdigit():
        return f"phrog_{raw}"
    return raw


def _safe_float(val: Any, default: float) -> float:
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def parse_phold_predictions_text(tsv_text: str) -> Dict[str, Dict[str, Any]]:
    """
    直接从 TSV 文本解析 ``phold_per_cds_predictions.tsv`` 结果。

    返回字典同时兼容 ``phold_teacher.py`` 与 ``sequence_annotator.py`` 所需键名：
    ``product``, ``category``, ``phrog_category``, ``function``, ``phrog``, ``phrog_id``,
    ``evalue``, ``bitscore``, ``score``, ``prostt5_confidence``, ``source_type``,
    ``confidence``, ``annotation_confidence``, ``tophit_protein``。
    """
    out: Dict[str, Dict[str, Any]] = {}
    if not tsv_text or not tsv_text.strip():
        return out

    reader = csv.DictReader(io.StringIO(tsv_text), delimiter="\t")
    for row in reader:
        qid = str(row.get("cds_id") or "").strip()
        if not qid:
            continue

        phrog_raw = str(row.get("phrog") or "").strip()
        func_raw = str(row.get("function") or row.get("category") or "").strip()
        prod_raw = str(row.get("product") or "").strip()
        conf_raw = str(row.get("annotation_confidence") or "").strip().lower()
        src_type = classify_phold_source_type(phrog_raw)

        if (
            src_type == "none"
            and func_raw.lower() in {"", "unknown function"}
            and prod_raw.lower() in {"", "hypothetical protein", "unknown function", "na"}
        ):
            continue

        bitscore = _safe_float(row.get("bitscore") if row.get("bitscore") is not None else row.get("score"), 0.0)
        evalue = _safe_float(row.get("evalue"), 1.0)
        prostt5_conf = _safe_float(row.get("prostt5_confidence"), 0.0)
        phrog_norm = _normalize_phold_phrog_id(phrog_raw)

        out[qid] = {
            "source_type": src_type,
            "phrog": phrog_raw,
            "phrog_id": phrog_norm,
            "function": func_raw,
            "category": func_raw,
            "phrog_category": func_raw,
            "product": prod_raw,
            "confidence": conf_raw,
            "annotation_confidence": conf_raw,
            "bitscore": bitscore,
            "score": bitscore,
            "evalue": evalue,
            "prostt5_confidence": prostt5_conf,
            "tophit_protein": str(row.get("tophit_protein") or "").strip(),
        }
    return out


def parse_phold_predictions_tsv(tsv_path: Path) -> Dict[str, Dict[str, Any]]:
    """解析 ``phold_per_cds_predictions.tsv`` 文件；文件不存在时返回空字典。"""
    path = Path(tsv_path)
    if not path.is_file():
        return {}
    return parse_phold_predictions_text(path.read_text(encoding="utf-8", errors="replace"))


__all__ = [
    "HOST_ADVERSARIAL_SOURCES",
    "build_phold_proteins_compare_cmd",
    "build_phold_proteins_predict_cmd",
    "check_phold_db_ready",
    "classify_phold_source_type",
    "parse_phold_predictions_text",
    "parse_phold_predictions_tsv",
    "release_gpu_memory",
]
