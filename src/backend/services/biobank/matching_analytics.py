# -*- coding: utf-8 -*-
"""
噬菌体-宿主配型谱分析引擎：
- 点滴法裂解等级与分值映射
- 液体裂解 OD600 生长曲线梯形法 AUC 与生长抑制率计算
- 复孔聚合与基于 UPGMA 的二维配型矩阵构建
- 宿主覆盖度统计、难治宿主识别与确定性贪心集合覆盖鸡尾酒推荐
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import statistics
from collections import Counter
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Set, Tuple, Union

import numpy as np

from ....core.bio_runtime.upgma import upgma_cluster_from_distance

SPOT_GRADE_TO_SCORE: Dict[str, int] = {
    "CL": 5,
    "+++": 4,
    "++": 3,
    "+": 2,
    "±": 1,
    "+/-": 1,
    "-": 0,
}

SCORE_TO_SPOT_GRADE: Dict[int, str] = {
    5: "CL",
    4: "+++",
    3: "++",
    2: "+",
    1: "±",
    0: "-",
}

_ASSAY_DATE_PREFIX_RE = re.compile(r"^\s*(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T\s].*)?$")

ALLOWED_MATRIX_METRICS: Tuple[str, ...] = (
    "lysis_score",
    "eop",
    "growth_inhibition_pct",
    "auc_ratio",
    "plaque_diameter_mm",
    "halo_diameter_mm",
)

ALLOWED_AGGREGATIONS: Tuple[str, ...] = ("mean", "max", "median", "latest")
BEST_EFFECT_MIN_LYSIS_SCORE: float = 2.0
BEST_EFFECT_SCORE_FLOORS: Tuple[int, ...] = (2, 3, 4)


class AssayStoreProtocol(Protocol):
    """配型测定存储抽象协议，解耦分析模块与存储实现。"""

    def list_assays(
        self,
        panel_id: Optional[str] = None,
        phage_sample_id: Optional[str] = None,
        host_strain_id: Optional[str] = None,
        host_name: Optional[str] = None,
        source_type: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]: ...

    def get_record_names_by_ids(self, record_ids: Sequence[str]) -> Dict[str, str]: ...


def normalize_spot_grade_and_score(
    spot_grade: Optional[str],
    lysis_score: Any = None,
) -> Tuple[Optional[str], int]:
    """规范化点滴法等级并推导裂解分；显式传入有效 lysis_score 时优先保留。"""
    cleaned_grade = spot_grade.strip() if spot_grade is not None and spot_grade.strip() else None
    if cleaned_grade is not None and cleaned_grade.upper() == "CL":
        cleaned_grade = "CL"

    if lysis_score is not None and lysis_score != "":
        return cleaned_grade, int(float(lysis_score))

    if cleaned_grade is not None:
        lookup_key = cleaned_grade.upper() if cleaned_grade.upper() == "CL" else cleaned_grade
        if lookup_key in SPOT_GRADE_TO_SCORE:
            return cleaned_grade, SPOT_GRADE_TO_SCORE[lookup_key]

    return cleaned_grade, 0


def normalize_assay_date(raw_date: Any) -> Optional[str]:
    """规范化测定日期为 YYYY-MM-DD（剥离 00:00:00 等冗余时分秒后缀）。"""
    text = str(raw_date or "").strip()
    if not text:
        return None
    match = _ASSAY_DATE_PREFIX_RE.match(text)
    if match:
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
    return text


def extract_assay_flags(assay: Mapping[str, Any]) -> Tuple[bool, bool]:
    """提取单条测定记录的晕环 (H) 与浑浊斑 (T) 表型标记。"""
    cond = _extract_condition_dict(assay)
    has_halo = assay.get("halo_diameter_mm") is not None or bool(cond.get("has_halo"))
    is_turbid = bool(cond.get("is_turbid"))
    return has_halo, is_turbid


def format_compact_grade(
    spot_grade: Any,
    lysis_score: Any = None,
    *,
    has_halo: bool = False,
    is_turbid: bool = False,
) -> str:
    """将等级/评分与表型微标记压缩为矩阵单元格文本，如 `++(H,T)` 或 `-`。"""
    cleaned_grade = str(spot_grade or "").strip()
    if cleaned_grade.upper() == "CL":
        cleaned_grade = "CL"
    if not cleaned_grade:
        if lysis_score is None or lysis_score == "":
            return ""
        try:
            num = float(lysis_score)
        except (TypeError, ValueError):
            return ""
        rounded = int(round(num))
        if abs(num - rounded) < 1e-6 and rounded in SCORE_TO_SPOT_GRADE:
            cleaned_grade = SCORE_TO_SPOT_GRADE[rounded]
        else:
            cleaned_grade = f"{num:g}"

    if cleaned_grade == "-":
        return "-"

    flags: List[str] = []
    if has_halo:
        flags.append("H")
    if is_turbid:
        flags.append("T")
    return f"{cleaned_grade}({','.join(flags)})" if flags else cleaned_grade


_COMPACT_FLAGS_RE = re.compile(r"^(.*?)\(([^()]+)\)\s*$")


_FULLWIDTH_GRADE_TRANS = str.maketrans(
    {
        "＋": "+",
        "－": "-",
        "—": "-",
        "–": "-",
        "（": "(",
        "）": ")",
        "，": ",",
    }
)


def parse_compact_grade(raw_val: Any) -> Optional[Dict[str, Any]]:
    """解析矩阵紧凑单元格文本（如 `++(H,T)` / `CL` / `-` / 数字评分），兼容全角符号，空白或非结果跳过。"""
    text = ("" if raw_val is None else str(raw_val).strip()).translate(_FULLWIDTH_GRADE_TRANS)
    if not text or text.upper() in {"NA", "N/A", "NULL", "NONE"}:
        return None

    has_halo = False
    is_turbid = False
    core = text
    match = _COMPACT_FLAGS_RE.match(text)
    if match:
        core = match.group(1).strip()
        raw_flags = match.group(2)
        tokens = {
            tok.strip().upper()
            for tok in re.split(r"[,;/|\s]+", raw_flags)
            if tok.strip()
        }
        has_halo = any(t in {"H", "HALO", "晕环"} for t in tokens)
        is_turbid = any(t in {"T", "TURBID", "混浊", "浑浊"} for t in tokens)

    if not core:
        return None

    upper_core = core.upper()
    if upper_core in SPOT_GRADE_TO_SCORE:
        canonical = "CL" if upper_core == "CL" else core
        score = SPOT_GRADE_TO_SCORE[upper_core]
        if canonical == "-":
            has_halo = False
            is_turbid = False
        return {
            "spot_grade": canonical,
            "lysis_score": score,
            "eop": None,
            "has_halo": has_halo,
            "is_turbid": is_turbid,
        }

    try:
        num = float(core)
    except ValueError:
        return None

    if ("." in core and not core.endswith(".0")) or num > 5.0 or (0.0 < num < 1.0):
        score = (
            5
            if num >= 1.0
            else (4 if num >= 0.5 else (3 if num >= 0.1 else (2 if num >= 0.01 else (1 if num > 0 else 0))))
        )
        return {
            "spot_grade": None,
            "lysis_score": score,
            "eop": num,
            "has_halo": has_halo,
            "is_turbid": is_turbid,
        }

    int_score = max(0, min(5, int(round(num))))
    grade = SCORE_TO_SPOT_GRADE.get(int_score)
    if grade == "-":
        has_halo = False
        is_turbid = False
    return {
        "spot_grade": grade,
        "lysis_score": int_score,
        "eop": None,
        "has_halo": has_halo,
        "is_turbid": is_turbid,
    }


def _extract_xy_series(
    raw_points: Any,
    *,
    time_keys: Tuple[str, ...],
    value_keys: Tuple[str, ...],
    allow_missing_value: bool = False,
) -> List[Tuple[float, float]]:
    """从点列表中提取并按时间排序的有限 (t, od) 序列。"""
    if not isinstance(raw_points, Sequence) or isinstance(raw_points, (str, bytes)):
        return []

    parsed: List[Tuple[float, float]] = []
    for idx, item in enumerate(raw_points):
        if not isinstance(item, Mapping):
            raise ValueError(f"OD 曲线第 {idx + 1} 个数据点格式无效")
        t_val = _pick_first_present(item, time_keys)
        y_val = _pick_first_present(item, value_keys)
        if y_val is None or y_val == "":
            if allow_missing_value:
                continue
            raise ValueError(f"OD 曲线第 {idx + 1} 个数据点缺少吸光度数值")
        if t_val is None or t_val == "":
            raise ValueError(f"OD 曲线第 {idx + 1} 个数据点缺少时间值")
        t_num = float(t_val)
        y_num = float(y_val)
        if not (math.isfinite(t_num) and math.isfinite(y_num)):
            raise ValueError(f"OD 曲线第 {idx + 1} 个数据点包含 NaN 或 Inf")
        parsed.append((t_num, y_num))

    parsed.sort(key=lambda pair: pair[0])
    return parsed


def _pick_first_present(item: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in item and item[key] is not None:
            return item[key]
    return None


def _trapezoidal_auc(points: Sequence[Tuple[float, float]]) -> float:
    """使用标准梯形法则计算时间-OD 曲线下面积。"""
    if len(points) < 2:
        raise ValueError("OD 曲线有效时间点不足 2 个，无法计算 AUC")
    if points[-1][0] <= points[0][0]:
        raise ValueError("OD 曲线时间跨度必须大于 0")
    total = 0.0
    for (t1, y1), (t2, y2) in zip(points, points[1:]):
        total += 0.5 * (y1 + y2) * (t2 - t1)
    return float(total)


def compute_od_curve_metrics(
    treated_points: Sequence[Mapping[str, Any]],
    control_points: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    计算液体裂解动力学曲线指标（支持分离式与合并式两种点格式）。

    - 格式 A: treated_points=[{"t": 0.0, "od": 0.1}, ...], control_points=[{"t": 0.0, "od": 0.5}, ...]
    - 格式 B: treated_points=[{"time_h": 0.0, "treated_od": 0.1, "control_od": 0.5}, ...]
    """
    treated_series = _extract_xy_series(
        treated_points,
        time_keys=("t", "time_h", "time"),
        value_keys=("od", "treated_od", "value"),
        allow_missing_value=False,
    )
    if len(treated_series) < 2:
        raise ValueError("处理组 OD 曲线有效时间点不足 2 个，无法计算 AUC")

    auc_treated = _trapezoidal_auc(treated_series)

    if control_points is not None:
        control_series = _extract_xy_series(
            control_points,
            time_keys=("t", "time_h", "time"),
            value_keys=("od", "control_od", "value"),
            allow_missing_value=True,
        )
    else:
        control_series = _extract_xy_series(
            treated_points,
            time_keys=("time_h", "t", "time"),
            value_keys=("control_od",),
            allow_missing_value=True,
        )

    auc_control: Optional[float] = None
    auc_ratio: Optional[float] = None
    growth_inhibition_pct: Optional[float] = None

    if len(control_series) >= 2 and control_series[-1][0] > control_series[0][0]:
        auc_control_val = _trapezoidal_auc(control_series)
        auc_control = round(auc_control_val, 6)
        if auc_control_val > 0.0:
            ratio_val = auc_treated / auc_control_val
            auc_ratio = round(ratio_val, 6)
            growth_inhibition_pct = round((1.0 - ratio_val) * 100.0, 4)

    return {
        "auc_treated": round(auc_treated, 6),
        "auc_control": auc_control,
        "auc_ratio": auc_ratio,
        "growth_inhibition_pct": growth_inhibition_pct,
        "treated_point_count": len(treated_series),
        "control_point_count": len(control_series),
    }


def _aggregate_numeric_values(values: Sequence[float], aggregation: str, *, as_int: bool) -> Any:
    if not values:
        return None
    if aggregation == "mean":
        agg = sum(values) / len(values)
    elif aggregation == "max":
        agg = max(values)
    elif aggregation == "median":
        agg = float(statistics.median(values))
    elif aggregation == "latest":
        agg = float(values[-1])
    else:
        raise ValueError(f"不支持的复孔聚合方式: {aggregation}")

    if as_int and float(agg).is_integer():
        return int(agg)
    return round(float(agg), 4)


def _resolve_phage_labels(
    assays: Sequence[Mapping[str, Any]],
    store: AssayStoreProtocol,
) -> Tuple[List[str], Dict[str, str]]:
    """解析矩阵行 ID 与防重名行标签。"""
    unique_pids = sorted({str(a["phage_sample_id"]) for a in assays})
    record_names = store.get_record_names_by_ids(unique_pids)

    raw_names: Dict[str, str] = {}
    for assay in assays:
        pid = str(assay["phage_sample_id"])
        if pid in raw_names:
            continue
        rec_name = record_names.get(pid)
        assay_pname = str(assay.get("phage_name") or "").strip()
        fallback = pid[4:] if pid.startswith("ext:") else pid
        raw_names[pid] = rec_name or assay_pname or fallback

    counts: Dict[str, int] = {}
    for pid in unique_pids:
        base = raw_names.get(pid, pid)
        counts[base] = counts.get(base, 0) + 1

    pid_to_label: Dict[str, str] = {}
    for pid in unique_pids:
        base = raw_names.get(pid, pid)
        pid_to_label[pid] = f"{base} ({pid[:6]})" if counts[base] > 1 else base

    ordered_pids = sorted(unique_pids, key=lambda p: (pid_to_label[p], p))
    return ordered_pids, pid_to_label


def _resolve_host_columns(
    assays: Sequence[Mapping[str, Any]],
) -> Tuple[List[str], List[str], List[str], Dict[str, int]]:
    """收集并按物种与宿主名排序矩阵列信息。"""
    host_species_map: Dict[str, str] = {}
    host_id_map: Dict[str, str] = {}

    for assay in assays:
        h_name = str(assay["host_name"]).strip()
        h_species = str(assay.get("host_species") or "").strip()
        h_strain_id = str(assay.get("host_strain_id") or "").strip()
        if h_name not in host_species_map or (h_species and not host_species_map[h_name]):
            host_species_map[h_name] = h_species
        if h_name not in host_id_map or (h_strain_id and host_id_map[h_name].startswith("ext:")):
            host_id_map[h_name] = h_strain_id or f"ext:{h_name}"

    col_labels = sorted(host_species_map.keys(), key=lambda h: (host_species_map[h], h))
    col_groups = [host_species_map[h] for h in col_labels]
    col_ids = [host_id_map[h] for h in col_labels]
    col_index = {h: idx for idx, h in enumerate(col_labels)}
    return col_ids, col_labels, col_groups, col_index


def _extract_condition_dict(assay: Mapping[str, Any]) -> Dict[str, Any]:
    raw = assay.get("condition")
    if isinstance(raw, Mapping):
        return dict(raw)
    raw_json = assay.get("condition_json")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {}
    return {}


def _build_cell_meta(cell_assays: Sequence[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """构造稀疏配型单元格元数据；空白未测格返回 None，降低大矩阵 JSON 体积。"""
    if not cell_assays:
        return None
    consensus = resolve_pair_consensus(cell_assays)
    latest = consensus.get("latest_row") or cell_assays[-1]
    conds = [_extract_condition_dict(a) for a in cell_assays]
    has_halo = any(
        a.get("halo_diameter_mm") is not None or bool(c.get("has_halo"))
        for a, c in zip(cell_assays, conds)
    )
    is_turbid = any(bool(c.get("is_turbid")) for c in conds)
    has_od_curve = any(
        bool(a.get("od_curve"))
        or bool(a.get("od_curve_json"))
        or a.get("auc_ratio") is not None
        or a.get("growth_inhibition_pct") is not None
        for a in cell_assays
    )
    return {
        "count": len(cell_assays),
        "assay_ids": [str(a["id"]) for a in cell_assays],
        "spot_grade": consensus.get("spot_grade"),
        "lysis_score": consensus.get("lysis_score"),
        "eop": consensus.get("eop"),
        "plaque_diameter_mm": latest.get("plaque_diameter_mm"),
        "halo_diameter_mm": latest.get("halo_diameter_mm"),
        "growth_inhibition_pct": latest.get("growth_inhibition_pct"),
        "auc_ratio": latest.get("auc_ratio"),
        "moi": latest.get("moi"),
        "has_od_curve": has_od_curve,
        "has_halo": has_halo,
        "is_turbid": is_turbid,
        "has_conflict": bool(consensus.get("has_conflict")),
        "latest_assay_date": consensus.get("latest_assay_date"),
        "is_verified": all(bool(a.get("is_verified", 1)) for a in cell_assays),
    }


def _apply_upgma_reordering(
    row_ids: List[str],
    row_labels: List[str],
    col_ids: List[str],
    col_labels: List[str],
    col_groups: List[str],
    values: List[List[Any]],
    cell_meta: List[List[Optional[Dict[str, Any]]]],
    *,
    cluster_rows: bool,
    cluster_cols: bool,
) -> Tuple[Optional[str], Optional[str]]:
    """基于欧氏距离与 UPGMA 算法对矩阵行列执行聚类重排，并返回 Newick 树字符串。"""
    row_newick: Optional[str] = None
    col_newick: Optional[str] = None

    num_matrix = np.array(
        [[float(v) if v is not None else 0.0 for v in row] for row in values],
        dtype=np.float64,
    )

    if cluster_rows and len(row_ids) >= 2:
        r_count = len(row_ids)
        dist_r = np.zeros((r_count, r_count), dtype=np.float64)
        for i in range(r_count):
            for j in range(i + 1, r_count):
                d = float(np.linalg.norm(num_matrix[i] - num_matrix[j]))
                dist_r[i, j] = d
                dist_r[j, i] = d
        res_r = upgma_cluster_from_distance(dist_r, row_labels)
        order_r = [int(idx) for idx in res_r["ordered_indices"]]
        row_ids[:] = [row_ids[idx] for idx in order_r]
        row_labels[:] = [row_labels[idx] for idx in order_r]
        values[:] = [values[idx] for idx in order_r]
        cell_meta[:] = [cell_meta[idx] for idx in order_r]
        num_matrix = num_matrix[order_r, :]
        row_newick = str(res_r["newick"])

    if cluster_cols and len(col_ids) >= 2:
        c_count = len(col_ids)
        dist_c = np.zeros((c_count, c_count), dtype=np.float64)
        for i in range(c_count):
            for j in range(i + 1, c_count):
                d = float(np.linalg.norm(num_matrix[:, i] - num_matrix[:, j]))
                dist_c[i, j] = d
                dist_c[j, i] = d
        res_c = upgma_cluster_from_distance(dist_c, col_labels)
        order_c = [int(idx) for idx in res_c["ordered_indices"]]
        col_ids[:] = [col_ids[idx] for idx in order_c]
        col_labels[:] = [col_labels[idx] for idx in order_c]
        col_groups[:] = [col_groups[idx] for idx in order_c]
        for r_idx in range(len(values)):
            values[r_idx] = [values[r_idx][idx] for idx in order_c]
            cell_meta[r_idx] = [cell_meta[r_idx][idx] for idx in order_c]
        col_newick = str(res_c["newick"])

    return row_newick, col_newick


def _render_matrix_csv(row_labels: Sequence[str], col_labels: Sequence[str], values: Sequence[Sequence[Any]]) -> str:
    if not row_labels or not col_labels:
        return ""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Phage", *col_labels])
    for r_lbl, r_vals in zip(row_labels, values):
        writer.writerow([r_lbl, *[("" if v is None else v) for v in r_vals]])
    return buf.getvalue().strip()


def build_matching_matrix(
    store: AssayStoreProtocol,
    *,
    panel_id: Optional[str] = None,
    metric: str = "lysis_score",
    aggregation: str = "mean",
    phage_ids: Optional[Sequence[str]] = None,
    host_species: Optional[str] = None,
    cluster_rows: bool = False,
    cluster_cols: bool = False,
) -> Dict[str, Any]:
    """构建噬菌体(行) x 宿主菌(列)配型热图矩阵与聚类排序结果。"""
    if metric not in ALLOWED_MATRIX_METRICS:
        raise ValueError(f"不支持的矩阵指标: {metric}")
    if aggregation not in ALLOWED_AGGREGATIONS:
        raise ValueError(f"不支持的复孔聚合策略: {aggregation}")

    raw_assays = store.list_assays(panel_id=panel_id, limit=None)
    pid_filter = {p.strip() for p in (phage_ids or []) if p and p.strip()}
    known_species = {str(a.get("host_species") or "").strip() for a in raw_assays if str(a.get("host_species") or "").strip()}
    parsed_species = _split_species_filters(host_species, known_species=known_species)
    species_targets = {item.lower() for item in parsed_species}
    include_unlabeled = any(item == "未标注种属" for item in parsed_species)
    species_genera = _species_genus_mapping(raw_assays)
    species_host_counts: Dict[str, int] = {}
    host_species_of: Dict[str, str] = {}
    for assay in raw_assays:
        host_name = str(assay.get("host_name") or "").strip()
        if host_name and host_name not in host_species_of:
            host_species_of[host_name] = _normalize_species_label(assay.get("host_species"))
    for species_label in host_species_of.values():
        species_host_counts[species_label] = species_host_counts.get(species_label, 0) + 1
    available_species = sorted(species_genera.keys())

    filtered: List[Dict[str, Any]] = []
    for assay in raw_assays:
        if pid_filter and str(assay.get("phage_sample_id") or "") not in pid_filter:
            continue
        if species_targets:
            raw_species = str(assay.get("host_species") or "").strip().lower()
            if raw_species:
                if raw_species not in species_targets:
                    continue
            elif not include_unlabeled:
                continue
        filtered.append(assay)

    if not filtered:
        return {
            "panel_id": panel_id,
            "metric": metric,
            "aggregation": aggregation,
            "row_labels": [],
            "row_ids": [],
            "col_labels": [],
            "col_ids": [],
            "col_groups": [],
            "values": [],
            "cell_meta": [],
            "matrix_csv": "",
            "row_newick": None,
            "col_newick": None,
            "assay_count": 0,
            "available_species": available_species,
            "species_genera": species_genera,
            "species_host_counts": species_host_counts,
        }

    # 按时间正序保证 latest 聚合取最后一条
    filtered.sort(key=lambda a: (str(a.get("updated_at") or ""), str(a.get("created_at") or ""), str(a.get("id") or "")))

    row_ids, pid_to_label = _resolve_phage_labels(filtered, store)
    col_ids, col_labels, col_groups, col_index = _resolve_host_columns(filtered)

    # 非聚类时按编号自然顺序展示（SMPS0002 在 SMPS0010 之前），聚类时保留 UPGMA 顺序
    if not cluster_rows:
        row_ids = sorted(row_ids, key=lambda pid: _natural_sort_key(pid_to_label.get(pid, pid)))
    if not cluster_cols:
        columns = list(zip(col_ids, col_labels, col_groups))
        columns.sort(key=lambda item: _natural_sort_key(item[1]))
        col_ids = [item[0] for item in columns]
        col_labels = [item[1] for item in columns]
        col_groups = [item[2] for item in columns]
    row_labels = [pid_to_label[pid] for pid in row_ids]
    row_index = {pid: idx for idx, pid in enumerate(row_ids)}
    col_index = {label.strip(): idx for idx, label in enumerate(col_labels)}

    buckets: List[List[List[Dict[str, Any]]]] = [[[] for _ in col_labels] for _ in row_ids]
    for assay in filtered:
        r_idx = row_index[str(assay["phage_sample_id"])]
        c_idx = col_index[str(assay["host_name"]).strip()]
        buckets[r_idx][c_idx].append(assay)

    values: List[List[Any]] = []
    cell_meta: List[List[Optional[Dict[str, Any]]]] = []
    for r_idx in range(len(row_ids)):
        row_vals: List[Any] = []
        row_meta: List[Optional[Dict[str, Any]]] = []
        for c_idx in range(len(col_labels)):
            cell_assays = buckets[r_idx][c_idx]
            nums = [float(a[metric]) for a in cell_assays if a.get(metric) is not None]
            row_vals.append(_aggregate_numeric_values(nums, aggregation, as_int=(metric == "lysis_score")))
            row_meta.append(_build_cell_meta(cell_assays))
        values.append(row_vals)
        cell_meta.append(row_meta)

    row_newick, col_newick = _apply_upgma_reordering(
        row_ids,
        row_labels,
        col_ids,
        col_labels,
        col_groups,
        values,
        cell_meta,
        cluster_rows=cluster_rows,
        cluster_cols=cluster_cols,
    )

    return {
        "panel_id": panel_id,
        "metric": metric,
        "aggregation": aggregation,
        "row_labels": row_labels,
        "row_ids": row_ids,
        "col_labels": col_labels,
        "col_ids": col_ids,
        "col_groups": col_groups,
        "values": values,
        "cell_meta": cell_meta,
        "matrix_csv": _render_matrix_csv(row_labels, col_labels, values),
        "row_newick": row_newick,
        "col_newick": col_newick,
        "assay_count": len(filtered),
        "available_species": available_species,
        "species_genera": species_genera,
        "species_host_counts": species_host_counts,
    }


def _pair_row_sort_key(assay: Mapping[str, Any]) -> Tuple[int, str, str, str, str]:
    verified = 1 if bool(assay.get("is_verified", 1)) else 0
    norm_date = normalize_assay_date(assay.get("assay_date")) or ""
    updated = str(assay.get("updated_at") or "")
    created = str(assay.get("created_at") or "")
    aid = str(assay.get("id") or "")
    return (verified, norm_date, updated, created, aid)


def _select_latest_batch_rows(ordered_rows: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """从按核验与时间升序排列的配对记录中提取最新批次的同批复孔（同批重复孔位保留最新）。"""
    latest = ordered_rows[-1]
    latest_verified = 1 if bool(latest.get("is_verified", 1)) else 0
    latest_date = normalize_assay_date(latest.get("assay_date")) or ""
    latest_panel = str(latest.get("panel_id") or "").strip()
    latest_plate = str(latest.get("plate_id") or "").strip()

    same_batch: List[Mapping[str, Any]] = []
    for row in ordered_rows:
        row_verified = 1 if bool(row.get("is_verified", 1)) else 0
        row_date = normalize_assay_date(row.get("assay_date")) or ""
        row_panel = str(row.get("panel_id") or "").strip()
        row_plate = str(row.get("plate_id") or "").strip()
        if row_verified != latest_verified or row_date != latest_date or row_panel != latest_panel:
            continue
        if latest_plate and row_plate and row_plate != latest_plate:
            continue
        same_batch.append(row)

    # 同批次同复孔/同孔位存在先后覆盖写入时仅留最后一条；不同复孔序号或不同点位全部保留参与均值计算
    dedup_slots: Dict[Tuple[int, str], Mapping[str, Any]] = {}
    for row in same_batch:
        rep_raw = row.get("replicate_index")
        try:
            rep = int(rep_raw) if rep_raw is not None else 1
        except (TypeError, ValueError):
            rep = 1
        well = str(row.get("well_label") or "").strip()
        dedup_slots[(rep, well)] = row
    return list(dedup_slots.values())


def _pair_has_conflict(pair_assays: Sequence[Mapping[str, Any]]) -> bool:
    if len(pair_assays) <= 1:
        return False
    grades: Set[str] = set()
    polarities: Set[bool] = set()
    for row in pair_assays:
        grade, score = normalize_spot_grade_and_score(row.get("spot_grade"), row.get("lysis_score"))
        eop_val = row.get("eop")
        is_pos = score > 0 or (eop_val is not None and float(eop_val) > 0.0)
        polarities.add(is_pos)
        grades.add(grade if grade else f"score:{score}")
    return len(polarities) > 1 or len(grades) > 1


def resolve_pair_consensus(pair_assays: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """统一配对共识聚合入口：取最新已核验批次结论，并附带测定次数与复测分歧标记。"""
    if not pair_assays:
        return {
            "latest_row": None,
            "latest_batch_rows": [],
            "spot_grade": None,
            "lysis_score": None,
            "eop": None,
            "is_positive": False,
            "assay_count": 0,
            "has_conflict": False,
            "has_halo": False,
            "is_turbid": False,
            "compact_grade": "",
            "latest_assay_date": None,
            "max_lysis_score": None,
        }

    ordered = sorted(pair_assays, key=_pair_row_sort_key)
    latest_row = ordered[-1]
    latest_batch = _select_latest_batch_rows(ordered)
    mean_score, mean_eop = _aggregate_cell_metrics(latest_batch)

    raw_grades = [str(r.get("spot_grade") or "").strip() for r in latest_batch if str(r.get("spot_grade") or "").strip()]
    unique_grades = {("CL" if g.upper() == "CL" else g) for g in raw_grades}
    if len(latest_batch) == 1:
        spot_grade, lysis_score_val = normalize_spot_grade_and_score(
            latest_row.get("spot_grade"), latest_row.get("lysis_score")
        )
        lysis_score: Any = lysis_score_val if latest_row.get("lysis_score") is not None or spot_grade is not None else None
        eop_val: Optional[float] = float(latest_row["eop"]) if latest_row.get("eop") is not None else None
    else:
        if mean_score is not None:
            rounded_score = int(round(mean_score))
            lysis_score = int(mean_score) if abs(mean_score - rounded_score) < 1e-6 else round(mean_score, 4)
        else:
            rounded_score = 0
            lysis_score = None
        if len(unique_grades) == 1:
            spot_grade = next(iter(unique_grades))
        elif mean_score is not None:
            spot_grade = SCORE_TO_SPOT_GRADE.get(rounded_score, latest_row.get("spot_grade"))
        else:
            spot_grade = latest_row.get("spot_grade")
        eop_val = round(mean_eop, 6) if mean_eop is not None else None

    flags = [extract_assay_flags(row) for row in latest_batch]
    has_halo = any(flag[0] for flag in flags)
    is_turbid = any(flag[1] for flag in flags)
    is_positive = (
        (mean_score is not None and mean_score > 0.0)
        or (mean_eop is not None and mean_eop > 0.0)
    )

    all_scores: List[int] = []
    for row in ordered:
        _, row_score = normalize_spot_grade_and_score(row.get("spot_grade"), row.get("lysis_score"))
        all_scores.append(row_score)

    return {
        "latest_row": latest_row,
        "latest_batch_rows": latest_batch,
        "spot_grade": spot_grade,
        "lysis_score": lysis_score,
        "eop": eop_val,
        "is_positive": is_positive,
        "assay_count": len(ordered),
        "has_conflict": _pair_has_conflict(ordered),
        "has_halo": has_halo,
        "is_turbid": is_turbid,
        "compact_grade": format_compact_grade(
            spot_grade,
            lysis_score,
            has_halo=has_halo,
            is_turbid=is_turbid,
        ),
        "latest_assay_date": normalize_assay_date(latest_row.get("assay_date")),
        "max_lysis_score": max(all_scores) if all_scores else None,
    }


def _aggregate_cell_metrics(
    cell_assays: Sequence[Mapping[str, Any]],
) -> Tuple[Optional[float], Optional[float]]:
    """按复孔分别聚合有效裂解分与有效 EOP 均值（避免纯 EOP 记录的 0 占位值拉低点滴评分）。"""
    scores: List[float] = []
    eops: List[float] = []
    for assay in cell_assays:
        raw_score = assay.get("lysis_score")
        raw_eop = assay.get("eop")
        assay_type = str(assay.get("assay_type") or "").strip().lower()
        spot_grade = str(assay.get("spot_grade") or "").strip()
        if raw_eop is not None:
            eops.append(float(raw_eop))
        if raw_score is not None:
            score_val = float(raw_score)
            if assay_type == "eop" and not spot_grade and score_val == 0.0 and raw_eop is not None:
                continue
            scores.append(score_val)
    mean_score = (sum(scores) / len(scores)) if scores else None
    mean_eop = (sum(eops) / len(eops)) if eops else None
    return mean_score, mean_eop


def _is_cell_positive(
    cell_assays: Sequence[Mapping[str, Any]],
    *,
    min_lysis_score: int,
    min_eop: float,
) -> bool:
    mean_score, mean_eop = _aggregate_cell_metrics(cell_assays)
    if mean_score is not None:
        if min_lysis_score > 0:
            if mean_score >= float(min_lysis_score):
                return True
        elif mean_score > 0.0:
            return True
    if mean_eop is not None:
        if min_eop > 0.0:
            if mean_eop >= float(min_eop):
                return True
        elif mean_eop > 0.0:
            return True
    return False


def _run_greedy_set_cover(
    phage_covered: Dict[str, Set[str]],
    phage_meta_map: Dict[str, Dict[str, Any]],
    host_name_map: Dict[str, str],
    total_hosts: int,
    *,
    pair_score_map: Optional[Mapping[Tuple[str, str], float]] = None,
) -> Dict[str, Any]:
    """执行确定性贪心集合覆盖 + 冗余子集回剪，求解覆盖最大阳性宿主集合的最简噬菌体组合。"""
    scores_lookup = pair_score_map or {}
    coverable: Set[str] = set()
    for covered_set in phage_covered.values():
        coverable.update(covered_set)

    def _mean_score_on_hosts(pid: str, hosts: Set[str]) -> float:
        vals = [scores_lookup[(pid, h)] for h in hosts if (pid, h) in scores_lookup]
        if vals:
            return sum(vals) / len(vals)
        stat = phage_meta_map[pid]
        return float(stat["mean_lysis_score"]) if stat["mean_lysis_score"] is not None else -1.0

    uncovered = set(coverable)
    selected_order: List[str] = []
    used_phages: Set[str] = set()

    while uncovered:
        candidates: List[Tuple[int, float, int, float, str]] = []
        for pid, cov_set in phage_covered.items():
            if pid in used_phages:
                continue
            gain = cov_set & uncovered
            if not gain:
                continue
            gain_mean = _mean_score_on_hosts(pid, gain)
            pos_mean = _mean_score_on_hosts(pid, cov_set)
            candidates.append((len(gain), gain_mean, len(cov_set), pos_mean, pid))

        if not candidates:
            break

        # 确定性排序：新增宿主数 -> 本步新增宿主均分 -> 总覆盖宿主数 -> 阳性均分 -> 自然编号
        candidates.sort(key=lambda item: (-item[0], -item[1], -item[2], -item[3], _natural_sort_key(item[4])))
        best_pid = candidates[0][4]
        used_phages.add(best_pid)
        selected_order.append(best_pid)
        uncovered -= phage_covered[best_pid]

    # 冗余子集回剪：移除被剩余入选株完全涵盖的多余株
    pruned_order = list(selected_order)
    idx = 0
    while idx < len(pruned_order):
        other_cover: Set[str] = set()
        for j, other_pid in enumerate(pruned_order):
            if j != idx:
                other_cover.update(phage_covered[other_pid])
        if other_cover == coverable:
            pruned_order.pop(idx)
        else:
            idx += 1

    # 按边际贡献重排并生成步骤、平替株与谱型相近提示
    final_used = set(pruned_order)
    covered_so_far: Set[str] = set()
    steps: List[Dict[str, Any]] = []
    remaining = list(pruned_order)
    step_num = 1
    while remaining:
        remaining.sort(
            key=lambda pid: (
                -len(phage_covered[pid] - covered_so_far),
                -_mean_score_on_hosts(pid, phage_covered[pid] - covered_so_far),
                -len(phage_covered[pid]),
                _natural_sort_key(pid),
            )
        )
        best_pid = remaining.pop(0)
        best_gain = phage_covered[best_pid] - covered_so_far
        if not best_gain:
            continue
        covered_so_far |= best_gain
        gain_vals = [scores_lookup[(best_pid, h)] for h in best_gain if (best_pid, h) in scores_lookup]
        gain_mean_val = round(sum(gain_vals) / len(gain_vals), 2) if gain_vals else None

        # 查找覆盖本步新增宿主 >= 80% 的可平替噬菌体
        alt_candidates: List[Tuple[float, float, str]] = []
        for alt_pid, alt_cov in phage_covered.items():
            if alt_pid in final_used:
                continue
            overlap_cnt = len(alt_cov & best_gain)
            if overlap_cnt == 0:
                continue
            ratio = overlap_cnt / len(best_gain)
            if ratio >= 0.8:
                alt_candidates.append((ratio, _mean_score_on_hosts(alt_pid, alt_cov & best_gain), alt_pid))
        alt_candidates.sort(key=lambda item: (-item[0], -item[1], _natural_sort_key(item[2])))
        alternatives = [
            {
                "phage_sample_id": alt_pid,
                "phage_name": phage_meta_map[alt_pid]["phage_name"],
                "overlap_pct": round(ratio * 100.0, 1),
            }
            for ratio, _, alt_pid in alt_candidates[:3]
        ]

        # 检查与前面已选步骤是否存在高谱型重合（Jaccard >= 0.70 且共阳 >= 2）
        similar_to_steps: List[Dict[str, Any]] = []
        cur_cov = phage_covered[best_pid]
        for prev in steps:
            prev_pid = str(prev["phage_sample_id"])
            prev_cov = phage_covered[prev_pid]
            inter = len(cur_cov & prev_cov)
            union = len(cur_cov | prev_cov)
            if inter >= 2 and union > 0 and (inter / union) >= 0.70:
                similar_to_steps.append(
                    {
                        "step": prev["step"],
                        "phage_name": prev["phage_name"],
                        "jaccard_pct": round((inter / union) * 100.0, 1),
                    }
                )

        steps.append(
            {
                "step": step_num,
                "phage_sample_id": best_pid,
                "phage_name": phage_meta_map[best_pid]["phage_name"],
                "newly_covered_hosts": sorted(host_name_map[h] for h in best_gain),
                "newly_covered_count": len(best_gain),
                "gain_mean_lysis_score": gain_mean_val,
                "alternatives": alternatives,
                "similar_to_steps": similar_to_steps,
                "cumulative_covered": len(covered_so_far),
                "total_hosts": total_hosts,
                "cumulative_coverage_pct": round((len(covered_so_far) / total_hosts) * 100.0, 2) if total_hosts else 0.0,
            }
        )
        step_num += 1

    return {
        "steps": steps,
        "phage_ids": [s["phage_sample_id"] for s in steps],
        "total_covered": len(covered_so_far),
        "total_hosts": total_hosts,
        "coverage_pct": round((len(covered_so_far) / total_hosts) * 100.0, 2) if total_hosts else 0.0,
    }


def _empty_best_effect_set(total_hosts: int = 0, min_score_floor: int = 2) -> Dict[str, Any]:
    return {
        "min_score_floor": int(min_score_floor),
        "metric": "lysis_score",
        "steps": [],
        "phage_ids": [],
        "total_covered": 0,
        "total_hosts": total_hosts,
        "coverage_pct": 0.0,
        "refractory_hosts_count": total_hosts,
        "mean_best_lysis_score": None,
        "score_tier_counts": {"5": 0, "4": 0, "3": 0, "2": 0},
    }


def _score_to_tier_key(score: float) -> str:
    return str(max(2, min(5, int(round(score)))))


def _compute_best_effect_set_cover(
    row_ids: Sequence[str],
    pair_score_map: Mapping[Tuple[str, str], float],
    phage_meta_map: Dict[str, Dict[str, Any]],
    host_name_map: Dict[str, str],
    total_hosts: int,
    *,
    min_score_floor: float = BEST_EFFECT_MIN_LYSIS_SCORE,
) -> Dict[str, Any]:
    """仅按点滴裂解分（舍弃 <min_score_floor）求解不限株数、每株可覆盖宿主均达全库最高分的最佳组合。"""
    valid_pairs: Dict[Tuple[str, str], float] = {
        (pid, host): float(score)
        for (pid, host), score in pair_score_map.items()
        if score >= min_score_floor
    }
    host_max: Dict[str, float] = {}
    for (_pid, host), score in valid_pairs.items():
        prev = host_max.get(host)
        if prev is None or score > prev:
            host_max[host] = score

    if not host_max:
        return _empty_best_effect_set(total_hosts, int(min_score_floor))

    best_phage_covered: Dict[str, Set[str]] = {pid: set() for pid in row_ids}
    for (pid, host), score in valid_pairs.items():
        if pid in best_phage_covered and score >= host_max[host] - 1e-6:
            best_phage_covered[pid].add(host)

    result = _run_greedy_set_cover(
        best_phage_covered,
        phage_meta_map,
        host_name_map,
        total_hosts,
        pair_score_map=pair_score_map,
    )

    score_tier_counts: Dict[str, int] = {"5": 0, "4": 0, "3": 0, "2": 0}
    for step in result["steps"]:
        step_breakdown: Dict[str, int] = {"5": 0, "4": 0, "3": 0, "2": 0}
        host_score_entries: List[Dict[str, Any]] = []
        for host in step["newly_covered_hosts"]:
            best_sc = host_max.get(host, 0.0)
            tier = _score_to_tier_key(best_sc)
            step_breakdown[tier] += 1
            score_tier_counts[tier] += 1
            host_score_entries.append(
                {
                    "host_name": host,
                    "best_score": round(best_sc, 2),
                    "spot_grade": SCORE_TO_SPOT_GRADE.get(int(tier), ""),
                }
            )
        host_score_entries.sort(key=lambda item: (-float(item["best_score"]), _natural_sort_key(item["host_name"])))
        step["newly_covered_host_scores"] = host_score_entries
        step["newly_covered_hosts"] = [item["host_name"] for item in host_score_entries]
        step["score_breakdown"] = step_breakdown

    mean_best = round(sum(host_max.values()) / len(host_max), 2)
    return {
        "min_score_floor": int(min_score_floor),
        "metric": "lysis_score",
        "steps": result["steps"],
        "phage_ids": result["phage_ids"],
        "total_covered": result["total_covered"],
        "total_hosts": total_hosts,
        "coverage_pct": result["coverage_pct"],
        "refractory_hosts_count": max(0, total_hosts - len(host_max)),
        "mean_best_lysis_score": mean_best,
        "score_tier_counts": score_tier_counts,
    }


def _normalize_species_label(raw: Any) -> str:
    text = str(raw or "").strip()
    return text if text else "未标注种属"


_STD_STRAIN_GENUS_RE = re.compile(r"^(?:[BGPT]-)?([A-Z]{2}[BP][A-Z]|ZJ)\d{3,}$")


def _split_species_filters(
    host_species: Optional[Union[str, Sequence[str]]],
    *,
    known_species: Optional[Set[str]] = None,
) -> List[str]:
    """解析宿主种属过滤条件：优先支持 JSON 数组或序列，其次完整物种名直匹配，最后兼容逗号分隔。"""
    if not host_species:
        return []
    if not isinstance(host_species, str):
        return [item.strip() for item in host_species if item and item.strip()]
    text = host_species.strip()
    if not text:
        return []
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item or "").strip()]
        except json.JSONDecodeError:
            pass
    if known_species and any(sp.lower() == text.lower() for sp in known_species):
        return [text]
    parts = [item.strip() for item in text.split(",")]
    return [item for item in parts if item]


def _genus_of_host_name(name: Any) -> str:
    """仅从符合实验室标准编码规则的编号提取属码（如 HJBV0001 / B-QDBA0001 / ZJ0001），自由名称归入「其他」。"""
    cleaned = str(name or "").strip().upper()
    match = _STD_STRAIN_GENUS_RE.match(cleaned)
    return match.group(1) if match else "其他"


def _natural_sort_key(value: Any) -> List[Tuple[int, Any]]:
    """编号自然排序键：SMPS0002 < SMPS0010；非数字片段按小写字符串比较。"""
    parts = re.split(r"(\d+)", str(value or ""))
    key: List[Tuple[int, Any]] = []
    for part in parts:
        if not part:
            continue
        key.append((1, int(part)) if part.isdigit() else (0, part.lower()))
    return key


def _resolve_majority_genus(assays: Sequence[Mapping[str, Any]]) -> str:
    """按有效标准属码的最高频众数归类物种，避免单条外源命名覆盖整个物种。"""
    counter: Counter[str] = Counter()
    for assay in assays:
        code = _genus_of_host_name(assay.get("host_name"))
        if code != "其他":
            counter[code] += 1
    if not counter:
        return "其他"
    return sorted(counter.items(), key=lambda item: (-item[1], item[0]))[0][0]


def _species_genus_mapping(assays: Sequence[Mapping[str, Any]]) -> Dict[str, str]:
    """物种 → 属码映射（按有效标准编号众数归类）。"""
    by_species: Dict[str, List[Mapping[str, Any]]] = {}
    for assay in assays:
        species = _normalize_species_label(assay.get("host_species"))
        by_species.setdefault(species, []).append(assay)
    return {species: _resolve_majority_genus(rows) for species, rows in by_species.items()}


def filter_assays_by_host_species(
    assays: Sequence[Dict[str, Any]],
    host_species: Optional[Union[str, Sequence[str]]],
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """按宿主物种（含“未标注种属”）过滤配型测定列表；支持 JSON 数组与逗号分隔；空过滤词原样返回。"""
    known = {str(a.get("host_species") or "").strip() for a in assays if str(a.get("host_species") or "").strip()}
    targets = _split_species_filters(host_species, known_species=known)
    cleaned = ",".join(targets) if targets else None
    if cleaned is None:
        return None, list(assays)
    target_lower = {item.lower() for item in targets}
    include_unlabeled = any(item == "未标注种属" for item in targets)
    filtered: List[Dict[str, Any]] = []
    for assay in assays:
        raw = str(assay.get("host_species") or "").strip()
        if not raw:
            if include_unlabeled:
                filtered.append(assay)
            continue
        if raw.lower() in target_lower:
            filtered.append(assay)
    return cleaned, filtered


def _build_species_breakdown(
    all_assays: Sequence[Mapping[str, Any]],
    *,
    min_lysis_score: int,
    min_eop: float,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """按宿主物种分组统计覆盖率、阳性配型率与参测噬菌体/宿主数。"""
    raw_species: Set[str] = set()
    by_species: Dict[str, List[Mapping[str, Any]]] = {}
    for assay in all_assays:
        raw_sp = str(assay.get("host_species") or "").strip()
        if raw_sp:
            raw_species.add(raw_sp)
        label = raw_sp if raw_sp else "未标注种属"
        by_species.setdefault(label, []).append(assay)

    breakdown: List[Dict[str, Any]] = []
    for sp_label, sp_assays in by_species.items():
        phages: Set[str] = set()
        hosts: Set[str] = set()
        covered_hosts: Set[str] = set()
        pair_map: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
        pos_assays = 0

        for a in sp_assays:
            pid = str(a.get("phage_sample_id") or "")
            h_name = str(a.get("host_name") or "").strip()
            phages.add(pid)
            if h_name:
                hosts.add(h_name)
            pair_map.setdefault((pid, h_name), []).append(a)
            if _is_cell_positive([a], min_lysis_score=min_lysis_score, min_eop=min_eop):
                pos_assays += 1

        for (_pid, h_name), cell_assays in pair_map.items():
            consensus_rows = resolve_pair_consensus(cell_assays)["latest_batch_rows"]
            if h_name and _is_cell_positive(consensus_rows, min_lysis_score=min_lysis_score, min_eop=min_eop):
                covered_hosts.add(h_name)

        total_h = len(hosts)
        total_a = len(sp_assays)
        cov_cnt = len(covered_hosts)
        breakdown.append(
            {
                "species": sp_label,
                "genus_code": _resolve_majority_genus(sp_assays),
                "total_phages": len(phages),
                "total_hosts": total_h,
                "covered_hosts_count": cov_cnt,
                "coverage_pct": round((cov_cnt / total_h) * 100.0, 2) if total_h else 0.0,
                "total_assays": total_a,
                "positive_assays": pos_assays,
                "positive_rate_pct": round((pos_assays / total_a) * 100.0, 2) if total_a else 0.0,
            }
        )

    breakdown.sort(key=lambda item: (-int(item["total_hosts"]), str(item["species"])))
    return sorted(raw_species), breakdown


def compute_coverage_and_set_cover(
    store: AssayStoreProtocol,
    *,
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
) -> Dict[str, Any]:
    """基于真实配型测定计算噬菌体覆盖度、难治宿主清单与贪心集合覆盖鸡尾酒推荐。"""
    all_assays = store.list_assays(panel_id=panel_id, limit=None)
    available_species, species_breakdown = _build_species_breakdown(
        all_assays,
        min_lysis_score=min_lysis_score,
        min_eop=min_eop,
    )
    cleaned_species, assays = filter_assays_by_host_species(all_assays, host_species)
    species_genera = {item["species"]: item.get("genus_code") or "其他" for item in species_breakdown}
    if not assays:
        return {
            "panel_id": panel_id,
            "host_species": cleaned_species,
            "available_species": available_species,
            "species_genera": species_genera,
            "species_breakdown": species_breakdown,
            "cross_genus_warning": False,
            "min_lysis_score": min_lysis_score,
            "min_eop": min_eop,
            "total_phages": 0,
            "total_hosts": 0,
            "total_assays": 0,
            "positive_assays": 0,
            "covered_hosts_count": 0,
            "total_covered": 0,
            "coverage_pct": 0.0,
            "phage_stats": [],
            "host_stats": [],
            "refractory_hosts": [],
            "recommended_set": _empty_best_effect_set(0, max(2, int(min_lysis_score))),
            "best_effect_set": _empty_best_effect_set(0, 2),
            "best_effect_sets": {str(f): _empty_best_effect_set(0, f) for f in BEST_EFFECT_SCORE_FLOORS},
        }

    row_ids, pid_to_label = _resolve_phage_labels(assays, store)
    all_hosts = sorted({str(a["host_name"]).strip() for a in assays})
    total_hosts = len(all_hosts)

    pair_buckets: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    host_meta: Dict[str, Dict[str, Optional[str]]] = {}
    for assay in assays:
        pid = str(assay["phage_sample_id"])
        h_name = str(assay["host_name"]).strip()
        pair_buckets.setdefault((pid, h_name), []).append(assay)
        if h_name not in host_meta:
            host_meta[h_name] = {
                "host_strain_id": assay.get("host_strain_id"),
                "host_species": assay.get("host_species"),
            }
        elif assay.get("host_strain_id") and not host_meta[h_name].get("host_strain_id"):
            host_meta[h_name]["host_strain_id"] = assay.get("host_strain_id")

    phage_covered: Dict[str, Set[str]] = {pid: set() for pid in row_ids}
    host_covering: Dict[str, Set[str]] = {h: set() for h in all_hosts}
    phage_scores: Dict[str, List[float]] = {pid: [] for pid in row_ids}
    phage_eops: Dict[str, List[float]] = {pid: [] for pid in row_ids}
    phage_tested: Dict[str, Set[str]] = {pid: set() for pid in row_ids}
    host_tested: Dict[str, Set[str]] = {h: set() for h in all_hosts}
    pair_score_map: Dict[Tuple[str, str], float] = {}

    for (pid, h_name), cell_assays in pair_buckets.items():
        phage_tested[pid].add(h_name)
        host_tested[h_name].add(pid)
        consensus_rows = resolve_pair_consensus(cell_assays)["latest_batch_rows"]
        mean_cell_score, mean_cell_eop = _aggregate_cell_metrics(consensus_rows)
        if mean_cell_score is not None:
            phage_scores[pid].append(mean_cell_score)
            pair_score_map[(pid, h_name)] = mean_cell_score
        if mean_cell_eop is not None:
            phage_eops[pid].append(mean_cell_eop)
        if _is_cell_positive(consensus_rows, min_lysis_score=min_lysis_score, min_eop=min_eop):
            phage_covered[pid].add(h_name)
            host_covering[h_name].add(pid)

    phage_stats: List[Dict[str, Any]] = []
    phage_meta_map: Dict[str, Dict[str, Any]] = {}
    for pid in row_ids:
        cov_cnt = len(phage_covered[pid])
        scores_list = phage_scores[pid]
        eops_list = phage_eops[pid]
        mean_score = round(sum(scores_list) / len(scores_list), 4) if scores_list else None
        mean_eop = round(sum(eops_list) / len(eops_list), 4) if eops_list else None
        stat = {
            "phage_sample_id": pid,
            "phage_name": pid_to_label[pid],
            "covered_hosts_count": cov_cnt,
            "tested_hosts_count": len(phage_tested[pid]),
            "total_hosts": total_hosts,
            "coverage_rate": round(cov_cnt / total_hosts, 4) if total_hosts else 0.0,
            "coverage_pct": round((cov_cnt / total_hosts) * 100.0, 2) if total_hosts else 0.0,
            "mean_lysis_score": mean_score,
            "mean_eop": mean_eop,
        }
        phage_stats.append(stat)
        phage_meta_map[pid] = stat

    phage_stats.sort(
        key=lambda item: (
            -int(item["covered_hosts_count"]),
            -(float(item["mean_lysis_score"]) if item["mean_lysis_score"] is not None else -1.0),
            str(item["phage_name"]),
            str(item["phage_sample_id"]),
        )
    )

    host_stats: List[Dict[str, Any]] = []
    refractory_hosts: List[Dict[str, Any]] = []
    for h_name in all_hosts:
        cov_p_cnt = len(host_covering[h_name])
        is_ref = cov_p_cnt == 0
        h_stat = {
            "host_name": h_name,
            "host_strain_id": host_meta[h_name].get("host_strain_id"),
            "host_species": host_meta[h_name].get("host_species"),
            "covering_phages_count": cov_p_cnt,
            "tested_phages_count": len(host_tested[h_name]),
            "is_refractory": is_ref,
        }
        host_stats.append(h_stat)
        if is_ref:
            refractory_hosts.append(h_stat)

    host_name_map = {h: h for h in all_hosts}
    best_effect_sets = {
        str(floor): _compute_best_effect_set_cover(
            row_ids,
            pair_score_map,
            phage_meta_map,
            host_name_map,
            total_hosts,
            min_score_floor=float(floor),
        )
        for floor in BEST_EFFECT_SCORE_FLOORS
    }
    best_effect_set = best_effect_sets["2"]
    effective_floor = max(2, int(min_lysis_score))
    if effective_floor in BEST_EFFECT_SCORE_FLOORS:
        recommended_set = best_effect_sets[str(effective_floor)]
    else:
        recommended_set = _compute_best_effect_set_cover(
            row_ids,
            pair_score_map,
            phage_meta_map,
            host_name_map,
            total_hosts,
            min_score_floor=float(effective_floor),
        )
    covered_hosts_count = sum(1 for h in all_hosts if host_covering[h])
    positive_assays = sum(
        1
        for assay in assays
        if _is_cell_positive([assay], min_lysis_score=min_lysis_score, min_eop=min_eop)
    )
    distinct_std_genera = {code for code in (_genus_of_host_name(h) for h in all_hosts) if code != "其他"}
    cross_genus_warning = cleaned_species is None and len(distinct_std_genera) >= 2

    return {
        "panel_id": panel_id,
        "host_species": cleaned_species,
        "available_species": available_species,
        "species_genera": species_genera,
        "species_breakdown": species_breakdown,
        "cross_genus_warning": cross_genus_warning,
        "min_lysis_score": min_lysis_score,
        "min_eop": min_eop,
        "total_phages": len(row_ids),
        "total_hosts": total_hosts,
        "total_assays": len(assays),
        "positive_assays": positive_assays,
        "covered_hosts_count": covered_hosts_count,
        "total_covered": covered_hosts_count,
        "coverage_pct": round((covered_hosts_count / total_hosts) * 100.0, 2) if total_hosts else 0.0,
        "phage_stats": phage_stats,
        "host_stats": host_stats,
        "refractory_hosts": refractory_hosts,
        "recommended_set": recommended_set,
        "best_effect_set": best_effect_set,
        "best_effect_sets": best_effect_sets,
    }


def _build_custom_coverage_empty(
    *,
    panel_id: Optional[str],
    cleaned_species: Optional[str],
    min_lysis_score: int,
    min_eop: float,
    selected_phages_count: int,
) -> Dict[str, Any]:
    return {
        "panel_id": panel_id,
        "host_species": cleaned_species,
        "min_lysis_score": min_lysis_score,
        "min_eop": min_eop,
        "summary": {
            "selected_phages_count": selected_phages_count,
            "target_hosts_count": 0,
            "tested_hosts_count": 0,
            "covered_hosts_count": 0,
            "coverage_pct": 0.0,
            "tested_coverage_pct": 0.0,
            "multi_hit_hosts_count": 0,
            "multi_hit_pct": 0.0,
            "single_hit_hosts_count": 0,
            "refractory_hosts_count": 0,
            "untested_hosts_count": 0,
            "mean_best_lysis_score": None,
        },
        "phage_contributions": [],
        "host_details": [],
        "untested_pairs": [],
    }


def evaluate_custom_cocktail_coverage(
    store: AssayStoreProtocol,
    *,
    phage_ids: Sequence[str],
    host_names: Optional[Sequence[str]] = None,
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
) -> Dict[str, Any]:
    """针对用户手动勾选的噬菌体组合与目标宿主范围，测算真实覆盖率、多株协同双保险率、单株独家贡献与未测空白。"""
    selected_pids: List[str] = []
    seen_pid: Set[str] = set()
    for raw_pid in phage_ids:
        clean = str(raw_pid or "").strip()
        if clean and clean not in seen_pid:
            seen_pid.add(clean)
            selected_pids.append(clean)

    all_assays = store.list_assays(panel_id=panel_id, limit=None)
    cleaned_species, assays = filter_assays_by_host_species(all_assays, host_species)
    if not assays or not selected_pids:
        return _build_custom_coverage_empty(
            panel_id=panel_id,
            cleaned_species=cleaned_species,
            min_lysis_score=min_lysis_score,
            min_eop=min_eop,
            selected_phages_count=len(selected_pids),
        )

    _, pid_to_label = _resolve_phage_labels(assays, store)
    extra_missing = [pid for pid in selected_pids if pid not in pid_to_label]
    if extra_missing:
        extra_names = store.get_record_names_by_ids(extra_missing)
        for pid in extra_missing:
            pid_to_label[pid] = extra_names.get(pid) or pid

    host_meta: Dict[str, Dict[str, Optional[str]]] = {}
    pair_buckets: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for assay in assays:
        pid = str(assay["phage_sample_id"])
        h_name = str(assay["host_name"]).strip()
        if not h_name:
            continue
        if h_name not in host_meta:
            host_meta[h_name] = {
                "host_strain_id": assay.get("host_strain_id"),
                "host_species": assay.get("host_species"),
            }
        elif assay.get("host_strain_id") and not host_meta[h_name].get("host_strain_id"):
            host_meta[h_name]["host_strain_id"] = assay.get("host_strain_id")
        if pid in seen_pid:
            pair_buckets.setdefault((pid, h_name), []).append(assay)

    if host_names:
        explicit_hosts: List[str] = []
        seen_h: Set[str] = set()
        for raw_h in host_names:
            ch = str(raw_h or "").strip()
            if ch and ch not in seen_h:
                seen_h.add(ch)
                explicit_hosts.append(ch)
        target_hosts = explicit_hosts
    else:
        target_hosts = sorted(host_meta.keys())

    if not target_hosts:
        return _build_custom_coverage_empty(
            panel_id=panel_id,
            cleaned_species=cleaned_species,
            min_lysis_score=min_lysis_score,
            min_eop=min_eop,
            selected_phages_count=len(selected_pids),
        )

    phage_covered: Dict[str, Set[str]] = {pid: set() for pid in selected_pids}
    phage_tested: Dict[str, Set[str]] = {pid: set() for pid in selected_pids}
    phage_pos_scores: Dict[str, List[float]] = {pid: [] for pid in selected_pids}
    host_details: List[Dict[str, Any]] = []
    untested_pairs: List[Dict[str, Any]] = []
    best_scores_for_covered: List[float] = []

    for h_name in target_hosts:
        meta = host_meta.get(h_name) or {}
        hits: List[Dict[str, Any]] = []
        tested_cnt = 0
        untested_cnt = 0
        for pid in selected_pids:
            cell_rows = pair_buckets.get((pid, h_name))
            if not cell_rows:
                untested_cnt += 1
                untested_pairs.append(
                    {
                        "phage_sample_id": pid,
                        "phage_name": pid_to_label.get(pid, pid),
                        "host_strain_id": meta.get("host_strain_id"),
                        "host_name": h_name,
                        "host_species": meta.get("host_species") or "",
                    }
                )
                continue
            tested_cnt += 1
            phage_tested[pid].add(h_name)
            consensus = resolve_pair_consensus(cell_rows)
            latest_rows = consensus["latest_batch_rows"]
            mean_sc, mean_eop = _aggregate_cell_metrics(latest_rows)
            if _is_cell_positive(latest_rows, min_lysis_score=min_lysis_score, min_eop=min_eop):
                phage_covered[pid].add(h_name)
                if mean_sc is not None:
                    phage_pos_scores[pid].append(mean_sc)
                hits.append(
                    {
                        "phage_sample_id": pid,
                        "phage_name": pid_to_label.get(pid, pid),
                        "spot_grade": consensus.get("spot_grade") or "",
                        "lysis_score": round(mean_sc, 2) if mean_sc is not None else None,
                        "eop": round(mean_eop, 4) if mean_eop is not None else None,
                    }
                )

        hits.sort(
            key=lambda it: (
                -(float(it["lysis_score"]) if it["lysis_score"] is not None else -1.0),
                str(it["phage_name"]),
            )
        )
        if len(hits) >= 2:
            status = "covered_multi"
        elif len(hits) == 1:
            status = "covered_single"
        elif tested_cnt > 0:
            status = "refractory_tested"
        else:
            status = "untested"

        best_sc = hits[0]["lysis_score"] if hits else None
        if best_sc is not None:
            best_scores_for_covered.append(float(best_sc))

        host_details.append(
            {
                "host_name": h_name,
                "host_strain_id": meta.get("host_strain_id"),
                "host_species": meta.get("host_species") or "",
                "status": status,
                "covering_phages_count": len(hits),
                "tested_phages_count": tested_cnt,
                "untested_phages_count": untested_cnt,
                "best_lysis_score": best_sc,
                "covering_phages": hits,
            }
        )

    host_covering_map = {h["host_name"]: {p["phage_sample_id"] for p in h["covering_phages"]} for h in host_details}
    total_target = len(target_hosts)
    phage_contributions: List[Dict[str, Any]] = []
    for pid in selected_pids:
        cov_hosts = sorted(phage_covered[pid])
        unique_hosts = [h for h in cov_hosts if len(host_covering_map.get(h, set())) == 1]
        pos_sc = phage_pos_scores[pid]
        phage_contributions.append(
            {
                "phage_sample_id": pid,
                "phage_name": pid_to_label.get(pid, pid),
                "covered_hosts_count": len(cov_hosts),
                "tested_hosts_count": len(phage_tested[pid]),
                "coverage_pct": round((len(cov_hosts) / total_target) * 100.0, 2) if total_target else 0.0,
                "unique_hosts_count": len(unique_hosts),
                "unique_hosts": unique_hosts,
                "mean_positive_score": round(sum(pos_sc) / len(pos_sc), 2) if pos_sc else None,
            }
        )

    phage_contributions.sort(
        key=lambda item: (-int(item["unique_hosts_count"]), -int(item["covered_hosts_count"]), str(item["phage_name"]))
    )

    status_rank = {"refractory_tested": 0, "untested": 1, "covered_single": 2, "covered_multi": 3}
    host_details.sort(key=lambda item: (status_rank.get(str(item["status"]), 9), str(item["host_species"]), str(item["host_name"])))

    covered_cnt = sum(1 for h in host_details if h["status"] in {"covered_single", "covered_multi"})
    multi_cnt = sum(1 for h in host_details if h["status"] == "covered_multi")
    single_cnt = sum(1 for h in host_details if h["status"] == "covered_single")
    refractory_cnt = sum(1 for h in host_details if h["status"] == "refractory_tested")
    untested_cnt = sum(1 for h in host_details if h["status"] == "untested")
    tested_hosts_cnt = total_target - untested_cnt

    return {
        "panel_id": panel_id,
        "host_species": cleaned_species,
        "min_lysis_score": min_lysis_score,
        "min_eop": min_eop,
        "summary": {
            "selected_phages_count": len(selected_pids),
            "target_hosts_count": total_target,
            "tested_hosts_count": tested_hosts_cnt,
            "covered_hosts_count": covered_cnt,
            "coverage_pct": round((covered_cnt / total_target) * 100.0, 2) if total_target else 0.0,
            "tested_coverage_pct": round((covered_cnt / tested_hosts_cnt) * 100.0, 2) if tested_hosts_cnt else 0.0,
            "multi_hit_hosts_count": multi_cnt,
            "multi_hit_pct": round((multi_cnt / total_target) * 100.0, 2) if total_target else 0.0,
            "single_hit_hosts_count": single_cnt,
            "refractory_hosts_count": refractory_cnt,
            "untested_hosts_count": untested_cnt,
            "mean_best_lysis_score": round(sum(best_scores_for_covered) / len(best_scores_for_covered), 2)
            if best_scores_for_covered
            else None,
        },
        "phage_contributions": phage_contributions,
        "host_details": host_details,
        "untested_pairs": untested_pairs[:500],
    }
