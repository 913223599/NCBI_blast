# -*- coding: utf-8 -*-
"""生工 16S 测序订单一键导入检测报告工作台桥接器。"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from . import animal_knowledge as AK
from . import importer as IMP
from . import pathogen_kb as PK
from . import project_store as PS
from .constants import infer_control_category, is_control_name, is_no_hit, now_iso, prefill_no_hit_row

logger = logging.getLogger(__name__)


def _read_manifest_original_codes(order_dir: Path) -> Dict[str, str]:
    """轻量读取生工订单目录 .sangon_order_manifest.json 中的 {sample_no: original_code} 映射（不反向依赖 backend）。"""
    manifest_path = order_dir / ".sangon_order_manifest.json"
    if not manifest_path.is_file():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读取生工样本清单原始编号失败 (%s): %s", manifest_path, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    mapping: Dict[str, str] = {}
    for sample in data.get("samples") or []:
        if not isinstance(sample, dict):
            continue
        sno = str(sample.get("sample_no") or "").strip()
        ocode = str(sample.get("original_code") or "").strip()
        if sno and ocode:
            mapping[sno] = ocode
    return mapping


def import_from_sangon_order(
    order_dir: Path | str,
    store: Optional[PS.ProjectStore] = None,
    species: str = "",
) -> Dict[str, Any]:
    """直接读取生工 16S 订单目录下的 16S鉴定结果.csv 创建检测报告项目。"""
    target_dir = Path(order_dir).expanduser().resolve()
    if not target_dir.is_dir():
        raise ValueError("指定的生工 16S 订单目录不存在")

    blast_dir = target_dir / "BLAST结果"
    csv_candidates = [
        blast_dir / "16S鉴定结果.csv",
        target_dir / "16S鉴定结果.csv",
        *(sorted(blast_dir.glob("*鉴定结果*.csv")) if blast_dir.is_dir() else []),
        *sorted(target_dir.glob("*鉴定结果*.csv")),
    ]
    csv_path = next((p for p in csv_candidates if p.is_file()), None)
    if csv_path is None:
        raise ValueError("订单目录中尚未生成 16S鉴定结果.csv，请先执行 16S BLAST 分析")

    blob = csv_path.read_bytes()
    project = IMP.build_project_from_table(blob, csv_path.name)
    manifest_codes = _read_manifest_original_codes(target_dir)
    if manifest_codes:
        for row in project.get("rows", []):
            qkey = str(row.get("query") or row.get("id") or "").strip()
            if not str(row.get("original_code") or "").strip() and qkey in manifest_codes:
                ocode = manifest_codes[qkey]
                row["original_code"] = ocode
                row["source_sample_id"] = ocode
                if is_control_name(ocode):
                    grp = project["groups"].get(row["group"])
                    if isinstance(grp, dict) and grp.get("scope") != "control":
                        grp["scope"] = "control"
                        grp["category"] = infer_control_category(ocode)
                        grp["phase"] = "不适用"
                        grp["phase_source"] = "auto"
                        grp["reason"] = ""
                    row["included"] = True
                    row["exclude_reason"] = ""
                    if is_no_hit(row):
                        row["note"] = ""
                        prefill_no_hit_row(row, is_control=True)

    project["source_sangon_order"] = target_dir.name
    project["meta"]["title"] = f"{target_dir.name} 16S rRNA 基因测序检测报告"
    if species.strip():
        project["meta"]["species"] = species.strip()
        host = PK.host_name(project)
        if host:
            AK.get_store().apply_memory(project, host)
    project.setdefault("audit", []).append(
        {
            "time": now_iso(),
            "action": "从生工 16S 订单一键导入",
            "detail": target_dir.name,
        }
    )
    active_store = store or PS.ProjectStore()
    return active_store.save(project)
