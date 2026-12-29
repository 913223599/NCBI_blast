# -*- coding: utf-8 -*-
"""生工 16S 测序订单一键导入检测报告工作台桥接器。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from . import animal_knowledge as AK
from . import importer as IMP
from . import pathogen_kb as PK
from . import project_store as PS
from .constants import now_iso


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
